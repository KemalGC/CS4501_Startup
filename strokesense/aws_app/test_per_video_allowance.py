"""Per-video Free uploads, personal admission caps and legacy settlement."""

from __future__ import annotations

import copy
import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import patch

from aws_app.core import (
    ApiError, AwsBackend, FREE_BYTES, FREE_PER_VIDEO_POLICY, FREE_VIDEO_BYTES,
    FREE_WEEK_SECONDS, Settings, UPLOAD_TTL_SECONDS, _account_admission_key,
)
from aws_app.handler import lambda_handler
from aws_app.reconcile import reconcile_due
from aws_app.test_backend import FakeS3, MemoryDynamo
from aws_app.test_cpu_tiers import RecordingBatch


class PerVideoAllowanceTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.ddb, self.s3, self.batch = MemoryDynamo(), FakeS3(), RecordingBatch()
        self.cfg = Settings("media", "users", "jobs", "queue", "definition", free_allowance_mode="per_video")
        self.backend = self.service(self.cfg)
        self.body = {"tier": "free", "content_type": "video/mp4", "size_bytes": FREE_VIDEO_BYTES}

    def service(self, cfg):
        return AwsBackend(cfg, self.ddb, self.s3, self.batch, clock=lambda: self.now)

    def start(self, *, owner="alice", backend=None, body=None):
        return (backend or self.backend).start_upload(owner, self.body if body is None else body)["video_id"]

    def complete(self, video, *, backend=None):
        record = self.ddb.jobs[video]
        parts = [{"part_number": number, "etag": '"' + "a" * 32 + '"'}
                 for number in range(1, record["part_count"] + 1)]
        return (backend or self.backend).complete_upload(record["user_id"], {"video_id": video, "parts": parts})

    def submit(self, video, *, backend=None):
        self.complete(video, backend=backend)
        return (backend or self.backend).submit_analysis(self.ddb.jobs[video]["user_id"], {"video_id": video})

    def succeed(self, video, *, backend=None):
        self.batch.status = "SUCCEEDED"
        record = self.ddb.jobs[video]
        self.s3.objects[record["report_key"]] = 1024
        return (backend or self.backend).job_status(record["user_id"], video)

    def counter_key(self, period, owner="alice"):
        utc = datetime.fromtimestamp(self.now, timezone.utc)
        value = utc.strftime("day/%Y-%m-%d" if period == "daily" else "month/%Y-%m")
        return _account_admission_key(owner, value)

    def set_counter(self, period, used, owner="alice"):
        key = self.counter_key(period, owner)
        self.ddb.accounts[key] = {"user_id": key, "cpu_job_count": used}

    def assert_only_admission_rows(self):
        for key, record in self.ddb.accounts.items():
            self.assertTrue(key.startswith("__strokesense_cpu_admissions__/account/"))
            self.assertFalse(any(field.startswith("free_") for field in record))

    def test_five_complete_100mb_analyses_do_not_create_or_consume_a_byte_balance(self):
        videos = []
        for _ in range(5):
            video = self.start()
            videos.append(video)
            self.submit(video)
            self.assertEqual(self.succeed(video)["status"], "succeeded")
        self.assertEqual(sum(self.ddb.jobs[video]["size_bytes"] for video in videos), 500_000_000)
        self.assert_only_admission_rows()
        self.assertEqual(len(self.ddb.accounts), 2)
        self.assertEqual(self.backend.account_status("alice")["admission"]["daily"]["used"], 5)
        for video in videos:
            record = self.ddb.jobs[video]
            self.assertEqual(record["free_quota_policy"], FREE_PER_VIDEO_POLICY)
            self.assertNotIn("free_quota_period_start", record)
            self.assertEqual(record["report_expires_at"], self.now + self.cfg.free_report_ttl)

    def test_six_concurrent_100mb_uploads_can_submit_with_atomic_personal_counts(self):
        barrier = threading.Barrier(6)

        def upload_and_submit(_):
            video = self.start()
            barrier.wait(timeout=5)
            self.submit(video)
            return video

        with ThreadPoolExecutor(max_workers=6) as pool:
            videos = list(pool.map(upload_and_submit, range(6)))
        self.assertEqual(len(set(videos)), 6)
        self.assertEqual(len(self.batch.submissions), 6)
        self.assertEqual(sum(record["size_bytes"] for record in self.ddb.jobs.values()), 600_000_000)
        self.assertTrue(all(record["status"] == "submitted" for record in self.ddb.jobs.values()))
        self.assert_only_admission_rows()
        self.assertEqual(self.ddb.accounts[self.counter_key("daily")]["cpu_job_count"], 6)
        self.assertEqual(self.ddb.accounts[self.counter_key("monthly")]["cpu_job_count"], 6)

    def test_100mb_exact_is_allowed_but_one_extra_byte_never_opens_an_upload(self):
        self.start()
        before = copy.deepcopy((self.ddb.accounts, self.ddb.jobs, self.ddb.transactions))
        with patch.object(self.s3, "create_multipart_upload") as create, self.assertRaises(ApiError) as denied:
            self.start(body={**self.body, "size_bytes": FREE_VIDEO_BYTES + 1})
        self.assertEqual((denied.exception.status, denied.exception.code), (413, "video_too_large"))
        create.assert_not_called()
        self.assertEqual(before, (self.ddb.accounts, self.ddb.jobs, self.ddb.transactions))

    def test_s3_size_verification_and_abort_keep_the_per_video_limit_authoritative(self):
        video = self.start()
        self.s3.final_size = FREE_VIDEO_BYTES + 1
        with self.assertRaises(ApiError) as denied:
            self.complete(video)
        self.assertEqual(denied.exception.code, "upload_size_mismatch")
        self.assertEqual(self.ddb.jobs[video]["status"], "aborted")
        self.assertIn(self.ddb.jobs[video]["s3_key"], self.s3.deleted)
        self.assertEqual(self.ddb.accounts, {})
        self.assertEqual(self.batch.submissions, [])

    def test_abort_and_multipart_failure_do_not_create_or_refund_a_byte_ledger(self):
        for completed in (False, True):
            with self.subTest(completed=completed):
                video = self.start()
                if completed:
                    self.complete(video)
                self.assertEqual(self.backend.abort_upload("alice", {"video_id": video})["status"], "aborted")
                transactions = len(self.ddb.transactions)
                self.backend.abort_upload("alice", {"video_id": video})
                self.assertEqual(len(self.ddb.transactions), transactions)
        with patch.object(self.s3, "create_multipart_upload", side_effect=RuntimeError("unavailable")):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                self.start()
        self.assertTrue(all(record["status"] == "aborted" for record in self.ddb.jobs.values()))
        self.assertEqual(self.ddb.accounts, {})
        self.assertEqual(self.batch.submissions, [])

    def test_failed_and_missing_report_jobs_keep_submission_counts_without_byte_refunds(self):
        for batch_status in ("FAILED", "SUCCEEDED"):
            with self.subTest(batch_status=batch_status):
                video = self.start()
                self.submit(video)
                self.batch.status = batch_status  # Deliberately no S3 report.
                self.assertEqual(self.backend.job_status("alice", video)["status"], "failed")
                self.assertEqual(self.backend.job_status("alice", video)["status"], "failed")
        self.assert_only_admission_rows()
        self.assertEqual(self.backend.account_status("alice")["admission"]["daily"]["used"], 2)

    def test_daily_and_monthly_final_slot_races_do_not_submit_twice(self):
        for period, limit in (("daily", 15), ("monthly", 50)):
            with self.subTest(period=period):
                self.setUp()
                self.set_counter(period, limit - 1)
                videos = [self.start(), self.start()]
                for video in videos:
                    self.complete(video)
                barrier = threading.Barrier(2)

                def compete(video):
                    barrier.wait(timeout=5)
                    try:
                        self.backend.submit_analysis("alice", {"video_id": video})
                        return "submitted"
                    except ApiError as exc:
                        return exc.code

                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(compete, videos))
                self.assertCountEqual(results, ["submitted", "account_analysis_limit_reached"])
                self.assertEqual(len(self.batch.submissions), 1)
                self.assertEqual(self.ddb.accounts[self.counter_key(period)]["cpu_job_count"], limit)
                self.assertFalse(self.backend.account_status("alice")["admission"]["allowed"])
                before = copy.deepcopy((self.ddb.accounts, self.ddb.jobs))
                with patch.object(self.s3, "create_multipart_upload") as create, self.assertRaises(ApiError) as denied:
                    self.start()
                self.assertEqual(denied.exception.status, 429)
                create.assert_not_called()
                self.assertEqual(before, (self.ddb.accounts, self.ddb.jobs))
                other = self.start(owner="bob")
                self.submit(other)
                self.assertEqual(self.backend.account_status("bob")["admission"]["daily"]["used"], 1)

    def test_daily_reset_does_not_reset_the_monthly_counter(self):
        self.now = int(datetime(2026, 11, 28, 23, 59, tzinfo=timezone.utc).timestamp())
        self.set_counter("daily", 15)
        self.set_counter("monthly", 20)
        self.now += 60
        status = self.backend.account_status("alice")["admission"]
        self.assertEqual((status["daily"]["remaining"], status["monthly"]["remaining"]), (15, 30))
        video = self.start()
        self.submit(video)
        self.assertEqual(self.backend.account_status("alice")["admission"]["monthly"]["used"], 21)

    def test_legacy_lifetime_and_weekly_jobs_still_settle_their_original_reservations(self):
        for legacy_mode in ("lifetime", "weekly"):
            with self.subTest(mode=legacy_mode):
                self.setUp()
                legacy = self.service(replace(self.cfg, free_allowance_mode=legacy_mode))
                succeeded = self.start(backend=legacy)
                failed = self.start(backend=legacy)
                self.submit(succeeded, backend=legacy)
                self.submit(failed, backend=legacy)
                original = self.ddb.jobs[succeeded]
                key = (legacy._weekly_ledger_key("alice", original["free_quota_period_start"])
                       if legacy_mode == "weekly" else "alice")
                untouched = copy.deepcopy(self.ddb.accounts["alice"]) if legacy_mode == "weekly" else None
                self.now += FREE_WEEK_SECONDS
                fresh = self.start()
                self.submit(fresh)
                self.succeed(succeeded)
                self.batch.status = "FAILED"
                self.assertEqual(self.backend.job_status("alice", failed)["status"], "failed")
                self.succeed(fresh)
                balance = self.ddb.accounts[key]
                self.assertEqual(tuple(balance[field] for field in (
                    "free_available_bytes", "free_reserved_bytes", "free_used_bytes",
                )), (200_000_000, 0, 100_000_000))
                if untouched is not None:
                    self.assertEqual(self.ddb.accounts["alice"], untouched)
                self.assertEqual(self.ddb.jobs[fresh]["free_quota_policy"], FREE_PER_VIDEO_POLICY)

    def test_reconciler_in_legacy_mode_can_abort_and_settle_new_per_video_jobs(self):
        abandoned = self.start()
        submitted = self.start()
        self.submit(submitted)
        self.batch.status = "FAILED"
        self.now += UPLOAD_TTL_SECONDS + 1
        old_mode_service = self.service(replace(self.cfg, free_allowance_mode="weekly"))
        outcome = reconcile_due(old_mode_service)
        self.assertEqual((outcome["aborted"], outcome["failed"], outcome["errors"]), (1, 1, 0))
        self.assertEqual(self.ddb.jobs[abandoned]["status"], "aborted")
        self.assertEqual(self.ddb.jobs[submitted]["status"], "failed")
        self.assert_only_admission_rows()
        again = reconcile_due(old_mode_service)
        self.assertEqual((again["aborted"], again["failed"]), (0, 0))

    def test_account_contract_ignores_legacy_balances_and_never_creates_rows(self):
        self.ddb.accounts["alice"] = {"user_id": "alice", "free_available_bytes": "broken legacy value"}
        before = copy.deepcopy(self.ddb.accounts)
        with patch.object(self.ddb, "get_item", wraps=self.ddb.get_item) as reads, \
                patch.object(self.ddb, "put_item", side_effect=AssertionError("read-only")), \
                patch.object(self.ddb, "transact_write_items", side_effect=AssertionError("read-only")):
            response = self.backend.account_status("alice")
        self.assertEqual(response["allowance"], {
            "policy_version": FREE_PER_VIDEO_POLICY, "max_video_bytes": 100_000_000,
            "limit_bytes": None, "remaining_bytes": None, "reserved_bytes": None, "used_bytes": None,
            "period_seconds": None, "period_start": None, "period_end": None,
        })
        self.assertEqual(response["admission"]["scope"], "account")
        self.assertTrue(response["admission"]["allowed"])
        self.assertEqual(self.ddb.accounts, before)
        self.assertEqual(reads.call_count, 2)
        self.assertTrue(all(call.kwargs["ConsistentRead"] for call in reads.call_args_list))
        video = self.start()
        self.submit(video)
        self.succeed(video)
        self.assertEqual(self.ddb.accounts["alice"], before["alice"])

    def test_exhausted_legacy_byte_ledgers_do_not_block_new_free_or_preview_uploads(self):
        legacy = self.service(replace(self.cfg, free_allowance_mode="weekly"))
        for _ in range(3):
            video = self.start(backend=legacy)
            self.submit(video, backend=legacy)
            self.succeed(video, backend=legacy)
        legacy_accounts = copy.deepcopy({key: value for key, value in self.ddb.accounts.items()
                                         if not key.startswith("__strokesense_cpu_admissions__/")})
        self.backend.cfg = replace(self.cfg, premium_cpu_preview_enabled=True, premium_cpu_preview_subs=("alice",))
        for mode in ("standard", "premium_preview"):
            video = self.start(body={**self.body, "compute_mode": mode})
            self.submit(video)
            self.succeed(video)
        self.assertEqual({key: self.ddb.accounts[key] for key in legacy_accounts}, legacy_accounts)
        with self.assertRaises(ApiError) as denied:
            self.start(owner="bob", body={**self.body, "compute_mode": "premium_preview", "user_id": "alice"})
        self.assertEqual(denied.exception.code, "premium_preview_forbidden")

    def test_paid_credit_gates_and_settlement_are_unchanged(self):
        with self.assertRaises(ApiError) as denied:
            self.start(body={**self.body, "tier": "paid"})
        self.assertEqual(denied.exception.code, "billing_not_configured")
        paid = self.service(replace(self.cfg, paid_billing_enabled=True, paid_cpu_enabled=True))
        paid._account("alice")
        self.ddb.accounts["alice"]["paid_credits_available"] = 1
        video = self.start(backend=paid, body={**self.body, "tier": "paid"})
        self.assertNotIn("free_quota_policy", self.ddb.jobs[video])
        self.submit(video, backend=paid)
        self.succeed(video, backend=paid)
        account = self.ddb.accounts["alice"]
        self.assertEqual((account["paid_credits_available"], account["paid_credits_reserved"], account["paid_credits_used"]), (0, 0, 1))
        self.assertEqual((account["free_available_bytes"], account["free_reserved_bytes"], account["free_used_bytes"]), (FREE_BYTES, 0, 0))

    def test_invalid_job_policy_cannot_silently_skip_legacy_accounting(self):
        video = self.start()
        original = copy.deepcopy(self.ddb.jobs[video])
        for change in (
            {"tier": "paid"}, {"size_bytes": True}, {"size_bytes": "100000000"},
            {"size_bytes": FREE_VIDEO_BYTES + 1}, {"size_bytes": 0},
            {"free_quota_period_start": self.now}, {"free_quota_period_start": None},
            {"free_quota_policy": "unknown-v1"}, {"free_quota_policy": "weekly-v1"},
        ):
            with self.subTest(change=change):
                bad = {**original, **change}
                before = copy.deepcopy((self.ddb.accounts, self.ddb.jobs, self.ddb.transactions))
                with self.assertRaises(ApiError) as denied:
                    self.backend._abort_record(bad)
                self.assertEqual(denied.exception.code, "invalid_quota_state")
                self.assertEqual(before, (self.ddb.accounts, self.ddb.jobs, self.ddb.transactions))

    def test_stale_or_forged_policy_snapshot_cannot_alter_a_persisted_job_or_balance(self):
        legacy = self.service(replace(self.cfg, free_allowance_mode="lifetime"))
        old = self.start(backend=legacy)
        new = self.start()
        forged_new = {**self.ddb.jobs[old], "free_quota_policy": FREE_PER_VIDEO_POLICY}
        stale_legacy = copy.deepcopy(self.ddb.jobs[new])
        stale_legacy.pop("free_quota_policy")
        for snapshot in (forged_new, stale_legacy):
            with self.subTest(job=snapshot["job_id"]):
                before = copy.deepcopy((self.ddb.accounts, self.ddb.jobs, self.ddb.transactions))
                self.assertFalse(self.backend._abort_record(snapshot))
                self.assertEqual(before, (self.ddb.accounts, self.ddb.jobs, self.ddb.transactions))

    def test_malformed_submission_counter_still_blocks_status_and_new_uploads(self):
        for bad in (True, -1, "3"):
            with self.subTest(counter=bad):
                self.set_counter("daily", bad)
                for action in (lambda: self.backend.account_status("alice"), self.start):
                    with self.assertRaises(ApiError) as denied:
                        action()
                    self.assertEqual(denied.exception.code, "analysis_limit_unavailable")
        self.assertEqual(self.ddb.jobs, {})

    def test_uploaded_video_and_reports_remain_owner_only(self):
        video = self.start()
        with self.assertRaises(ApiError) as denied:
            self.backend.abort_upload("bob", {"video_id": video})
        self.assertEqual(denied.exception.status, 404)
        self.submit(video)
        self.succeed(video)
        with self.assertRaises(ApiError) as denied:
            self.backend.report_url("bob", video)
        self.assertEqual(denied.exception.status, 404)
        self.assertEqual(self.backend.report_url("alice", video)["expires_in"], 900)
        self.now += self.cfg.free_report_ttl + 1
        with self.assertRaises(ApiError) as expired:
            self.backend.report_url("alice", video)
        self.assertEqual(expired.exception.status, 410)


class PerVideoConfigurationTests(unittest.TestCase):
    env = {"S3_BUCKET": "media", "USERS_TABLE": "users", "JOBS_TABLE": "jobs", "FREE_ALLOWANCE_MODE": "per_video"}

    def health(self):
        return lambda_handler({"rawPath": "/health", "requestContext": {"http": {"method": "GET"}}}, None)

    def test_health_explicitly_disables_aggregate_bytes_and_keeps_personal_caps(self):
        with patch.dict(os.environ, self.env, clear=True), patch("aws_app.handler._build_service") as make:
            response = self.health()
        make.assert_not_called()
        self.assertEqual(response["statusCode"], 200)
        payload = json.loads(response["body"])
        self.assertEqual(payload["free_allowance"], {
            "policy_version": "per-video-v1", "period_seconds": None,
            "limit_bytes": None, "max_video_bytes": 100_000_000,
        })
        self.assertEqual(payload["analysis_admission"], {
            "policy_version": "account-v1", "scope": "account", "daily_limit": 15, "monthly_limit": 50,
        })
        self.assertEqual(payload["feedback"]["cooldown_seconds"], 604800)

    def test_per_video_mode_requires_exact_100mb_limit(self):
        for value in (1, 99_999_999, 100_000_001, 300_000_000, True, 100_000_000.0):
            with self.subTest(value=value), self.assertRaises(ApiError) as invalid:
                Settings("media", "users", "jobs", free_allowance_mode="per_video", free_video_bytes=value)
            self.assertEqual(invalid.exception.code, "invalid_allowance_configuration")
        with patch.dict(os.environ, {**self.env, "FREE_MAX_VIDEO_BYTES": "100000001"}, clear=True):
            response = self.health()
        self.assertEqual(response["statusCode"], 503)
        self.assertNotIn("free_allowance", json.loads(response["body"]))

    def test_new_mode_is_not_enabled_by_default_or_a_misspelled_flag(self):
        with patch.dict(os.environ, {key: value for key, value in self.env.items() if key != "FREE_ALLOWANCE_MODE"}, clear=True):
            self.assertEqual(Settings.from_env().free_allowance_mode, "lifetime")
        for mode in ("unlimited", "per-video", "Per_video"):
            with self.subTest(mode=mode), self.assertRaises(ApiError):
                Settings("media", "users", "jobs", free_allowance_mode=mode)


if __name__ == "__main__":
    unittest.main()
