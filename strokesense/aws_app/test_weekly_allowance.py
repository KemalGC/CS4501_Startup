"""Offline reservation/settlement invariants for the seven-day Free allowance."""

from __future__ import annotations

import copy
import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

from aws_app.core import ApiError, AwsBackend, FREE_BYTES, FREE_WEEK_SECONDS, Settings, _decode
from aws_app.handler import lambda_handler
from aws_app.reconcile import reconcile_due
from aws_app.test_backend import FakeBatch, FakeS3, MemoryDynamo


class WeeklyAllowanceTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.ddb = MemoryDynamo()
        self.s3 = FakeS3()
        self.batch = FakeBatch()
        self.cfg = Settings("media", "users", "jobs", "queue", "definition", free_allowance_mode="weekly")
        self.backend = AwsBackend(self.cfg, self.ddb, self.s3, self.batch, clock=lambda: self.now)
        self.body = {"content_type": "video/mp4", "size_bytes": 100_000_000, "tier": "free"}

    def start(self, *, owner="alice", backend=None):
        return (backend or self.backend).start_upload(owner, self.body)["video_id"]

    def submit(self, video, *, backend=None):
        backend = backend or self.backend
        record = self.ddb.jobs[video]
        parts = [{"part_number": part, "etag": '"' + "a" * 32 + '"'} for part in range(1, record["part_count"] + 1)]
        backend.complete_upload(record["user_id"], {"video_id": video, "parts": parts})
        backend.submit_analysis(record["user_id"], {"video_id": video})

    def ledger(self, video):
        record = self.ddb.jobs[video]
        return self.ddb.accounts[self.backend._weekly_ledger_key(record["user_id"], record["free_quota_period_start"])]

    def balances(self, account):
        return tuple(account[name] for name in ("free_available_bytes", "free_reserved_bytes", "free_used_bytes"))

    def succeed(self, video):
        self.batch.status = "SUCCEEDED"
        self.s3.objects[self.ddb.jobs[video]["report_key"]] = 1024
        return self.backend.job_status("alice", video)

    def test_first_reservation_anchors_the_account_without_resetting_legacy_or_paid_balances(self):
        self.backend._account("alice")
        self.ddb.accounts["alice"].update({
            "free_available_bytes": 0, "free_used_bytes": FREE_BYTES,
            "paid_credits_available": 7, "paid_credits_reserved": 2,
        })
        before = copy.deepcopy(self.ddb.accounts["alice"])
        video = self.start()
        account = self.ddb.accounts["alice"]
        self.assertEqual({k: v for k, v in account.items() if k != "free_weekly_anchor"}, before)
        self.assertEqual(account["free_weekly_anchor"], self.now)
        self.assertEqual(self.ddb.jobs[video]["free_quota_policy"], "weekly-v1")
        self.assertEqual(self.balances(self.ledger(video)), (200_000_000, 100_000_000, 0))
        self.assertNotIn("ttl_epoch", self.ledger(video))
        self.assertNotIn("ttl_epoch", self.ddb.jobs[video])

    def test_new_user_gets_its_own_window_and_one_atomic_anchor_reservation_job(self):
        first = self.start()
        self.now += 123
        second = self.start(owner="bob")
        self.assertEqual(self.ddb.accounts["alice"]["free_weekly_anchor"], self.now - 123)
        self.assertEqual(self.ddb.accounts["bob"]["free_weekly_anchor"], self.now)
        self.assertNotEqual(self.ledger(first)["user_id"], self.ledger(second)["user_id"])
        for transaction in self.ddb.transactions:
            puts = [entry["Put"] for entry in transaction if "Put" in entry]
            if puts:
                self.assertEqual(len(transaction), 3)
                self.assertEqual(sum("free_weekly_anchor" in item.get("Update", {}).get("UpdateExpression", "") for item in transaction), 1)

    def test_full_allowance_replenishes_at_exact_seven_day_boundary(self):
        videos = [self.start() for _ in range(3)]
        for video in videos:
            self.submit(video)
            self.assertEqual(self.succeed(video)["status"], "succeeded")
        self.assertEqual(self.balances(self.ledger(videos[0])), (0, 0, FREE_BYTES))
        self.now += FREE_WEEK_SECONDS - 1
        with self.assertRaises(ApiError) as exhausted:
            self.start()
        self.assertEqual(exhausted.exception.code, "free_quota_exhausted")
        self.now += 1
        fresh = self.start()
        self.assertEqual(self.ddb.jobs[fresh]["free_quota_period_start"], self.now)
        self.assertEqual(self.balances(self.ledger(fresh)), (200_000_000, 100_000_000, 0))
        self.assertEqual(self.balances(self.ledger(videos[0])), (0, 0, FREE_BYTES))

    def test_unused_allowance_does_not_accumulate_and_anchor_does_not_move(self):
        old = self.start()
        anchor = self.ddb.accounts["alice"]["free_weekly_anchor"]
        self.backend.abort_upload("alice", {"video_id": old})
        self.now += 10 * FREE_WEEK_SECONDS + 75
        fresh = self.start()
        self.assertEqual(self.ddb.accounts["alice"]["free_weekly_anchor"], anchor)
        self.assertEqual(self.ddb.jobs[fresh]["free_quota_period_start"], anchor + 10 * FREE_WEEK_SECONDS)
        self.assertEqual(self.balances(self.ledger(fresh)), (200_000_000, 100_000_000, 0))
        self.assertEqual(self.balances(self.ledger(old)), (FREE_BYTES, 0, 0))

    def test_late_success_and_refund_only_change_the_original_period(self):
        success, failed = self.start(), self.start()
        self.submit(success)
        self.submit(failed)
        self.now += FREE_WEEK_SECONDS
        current = self.start()
        before = copy.deepcopy(self.ledger(current))
        self.assertEqual(self.succeed(success)["status"], "succeeded")
        self.batch.status = "FAILED"
        self.assertEqual(self.backend.job_status("alice", failed)["status"], "failed")
        self.assertEqual(self.ledger(current), before)
        self.assertEqual(self.balances(self.ledger(success)), (200_000_000, 0, 100_000_000))

    def test_returning_user_stale_upload_refund_does_not_top_up_new_window(self):
        abandoned = self.start()
        self.now += FREE_WEEK_SECONDS
        current = self.start()  # _expire_stale refunds the old uploading job.
        self.assertEqual(self.ddb.jobs[abandoned]["status"], "aborted")
        self.assertEqual(self.balances(self.ledger(abandoned)), (FREE_BYTES, 0, 0))
        self.assertEqual(self.balances(self.ledger(current)), (200_000_000, 100_000_000, 0))

    def test_legacy_jobs_after_activation_still_consume_and_refund_the_lifetime_ledger(self):
        self.backend.cfg = replace(self.cfg, free_allowance_mode="lifetime")
        success, aborted = self.start(), self.start()
        self.submit(success)
        self.backend.cfg = self.cfg
        current = self.start()
        before = copy.deepcopy(self.ledger(current))
        self.succeed(success)
        self.backend.abort_upload("alice", {"video_id": aborted})
        self.assertEqual(self.ledger(current), before)
        self.assertEqual(self.balances(self.ddb.accounts["alice"]), (200_000_000, 0, 100_000_000))
        self.assertNotIn("free_quota_policy", self.ddb.jobs[success])

    def test_disabling_weekly_admission_keeps_weekly_settlement_and_anchor(self):
        weekly = self.start()
        self.submit(weekly)
        anchor = self.ddb.accounts["alice"]["free_weekly_anchor"]
        self.backend.cfg = replace(self.cfg, free_allowance_mode="lifetime")
        legacy = self.start()
        legacy_before = self.balances(self.ddb.accounts["alice"])
        self.succeed(weekly)
        self.assertEqual(self.balances(self.ddb.accounts["alice"]), legacy_before)
        self.assertNotIn("free_quota_policy", self.ddb.jobs[legacy])
        self.assertEqual(self.balances(self.ledger(weekly)), (200_000_000, 0, 100_000_000))
        self.backend.cfg = self.cfg
        resumed = self.start()
        self.assertEqual(self.ddb.accounts["alice"]["free_weekly_anchor"], anchor)
        self.assertEqual(self.ddb.jobs[resumed]["free_quota_period_start"], anchor)
        self.assertEqual(self.balances(self.ledger(resumed)), (100_000_000, 100_000_000, 100_000_000))

    def test_background_reconciler_with_lifetime_flag_settles_weekly_reservation(self):
        video = self.start()
        self.submit(video)
        self.now += FREE_WEEK_SECONDS
        current = self.start()
        current_before = copy.deepcopy(self.ledger(current))
        self.backend.cfg = replace(self.cfg, free_allowance_mode="lifetime")
        self.batch.status = "FAILED"
        first = reconcile_due(self.backend)
        second = reconcile_due(self.backend)
        self.assertEqual(first["failed"], 1)
        self.assertEqual(first["errors"], 0)
        self.assertEqual(second["failed"], 0)
        self.assertEqual(self.balances(self.ledger(video)), (FREE_BYTES, 0, 0))
        self.assertEqual(self.ledger(current), current_before)

    def test_multipart_creation_failure_refunds_the_same_weekly_ledger_once(self):
        with patch.object(self.s3, "create_multipart_upload", side_effect=RuntimeError("S3 unavailable")):
            with self.assertRaisesRegex(RuntimeError, "S3 unavailable"):
                self.start()
        video = next(iter(self.ddb.jobs))
        self.assertEqual(self.ddb.jobs[video]["status"], "aborted")
        self.assertEqual(self.balances(self.ledger(video)), (FREE_BYTES, 0, 0))
        self.backend.abort_upload("alice", {"video_id": video})
        self.assertEqual(self.balances(self.ledger(video)), (FREE_BYTES, 0, 0))

    def test_concurrent_first_reservations_with_different_clocks_share_one_anchor(self):
        class FirstAnchorRace(MemoryDynamo):
            def __init__(self):
                super().__init__()
                self.first_reads = threading.Barrier(2)
                self.read_count = 0
                self.read_lock = threading.Lock()

            def get_item(self, **kwargs):
                snapshot = super().get_item(**kwargs)
                wait = False
                if (kwargs["Key"].get("user_id") == {"S": "alice"}
                        and "free_weekly_anchor" not in _decode(snapshot.get("Item", {}))):
                    with self.read_lock:
                        self.read_count += 1
                        wait = self.read_count <= 2
                if wait:
                    self.first_reads.wait(timeout=5)
                return snapshot

        self.ddb = FirstAnchorRace()
        self.backend.ddb = self.ddb

        def competitor(offset):
            def clock():
                # Both first-anchor reads race, independently of other reads
                # before reservation. After a winning CAS, both clocks
                # progress past either proposal before the loser retries.
                anchored = "free_weekly_anchor" in self.ddb.accounts.get("alice", {})
                return self.now + (2 if anchored else offset)
            backend = AwsBackend(self.cfg, self.ddb, FakeS3(), self.batch, clock=clock)
            return self.start(backend=backend)

        with ThreadPoolExecutor(max_workers=2) as pool:
            videos = list(pool.map(competitor, [0, 1]))
        anchor = self.ddb.accounts["alice"]["free_weekly_anchor"]
        self.assertIn(anchor, (self.now, self.now + 1))
        self.assertEqual({self.ddb.jobs[video]["free_quota_period_start"] for video in videos}, {anchor})
        self.assertEqual(self.balances(self.ledger(videos[0])), (100_000_000, 200_000_000, 0))
        self.now += 2
        self.start()
        with self.assertRaises(ApiError) as exhausted:
            self.start()
        self.assertEqual(exhausted.exception.code, "free_quota_exhausted")
        self.assertEqual(len(self.ddb.jobs), 3)
        # A losing proposal may have an empty initialized row, but no job can
        # spend it. No partially committed anchor transaction can grant quota.
        referenced = {self.backend._weekly_ledger_key("alice", job["free_quota_period_start"]) for job in self.ddb.jobs.values()}
        self.assertEqual(len(referenced), 1)
        for key, account in self.ddb.accounts.items():
            if key.startswith("__strokesense_free_weekly__/") and key not in referenced:
                self.assertEqual(self.balances(account), (FREE_BYTES, 0, 0))

    def test_concurrent_uploads_cannot_reserve_more_than_one_weekly_allowance(self):
        self.start()
        barrier = threading.Barrier(6)
        def attempt(_):
            barrier.wait(timeout=5)
            try:
                return self.start()
            except ApiError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(attempt, range(6)))
        self.assertEqual(results.count("free_quota_exhausted"), 4)
        self.assertEqual(len(self.ddb.jobs), 3)
        self.assertEqual(self.balances(self.ledger(next(iter(self.ddb.jobs)))), (0, FREE_BYTES, 0))

    def test_concurrent_success_settlement_consumes_exactly_once(self):
        video = self.start()
        self.submit(video)
        snapshot = copy.deepcopy(self.ddb.jobs[video])
        barrier = threading.Barrier(5)
        def settle(_):
            barrier.wait(timeout=5)
            self.backend._settle(snapshot, succeeded=True, batch_detail={})
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(settle, range(5)))
        self.assertEqual(self.balances(self.ledger(video)), (200_000_000, 0, 100_000_000))
        self.assertEqual(self.ddb.jobs[video]["status"], "succeeded")

    def test_concurrent_abort_refunds_exactly_once(self):
        video = self.start()
        snapshot = copy.deepcopy(self.ddb.jobs[video])
        barrier = threading.Barrier(5)
        def abort(_):
            barrier.wait(timeout=5)
            return self.backend._abort_record(snapshot)
        with ThreadPoolExecutor(max_workers=5) as pool:
            outcomes = list(pool.map(abort, range(5)))
        self.assertEqual(outcomes.count(True), 1)
        self.assertEqual(self.balances(self.ledger(video)), (FREE_BYTES, 0, 0))

    def test_missing_ledger_does_not_fall_back_to_lifetime_account(self):
        video = self.start()
        self.submit(video)
        record = copy.deepcopy(self.ddb.jobs[video])
        self.ddb.accounts.pop(self.ledger(video)["user_id"])
        legacy = copy.deepcopy(self.ddb.accounts["alice"])
        with self.assertRaises(ApiError) as problem:
            self.backend._settle(record, succeeded=False, batch_detail={})
        self.assertEqual(problem.exception.code, "job_changed")
        self.assertEqual(self.ddb.accounts["alice"], legacy)
        self.assertEqual(self.ddb.jobs[video]["status"], "submitted")

    def test_stale_job_marker_cannot_settle_a_different_period_or_legacy_balance(self):
        # Keep an unrelated legacy reservation available to refund. The job's
        # marker condition, not a zero legacy balance, must stop wrong routing.
        self.backend.cfg = replace(self.cfg, free_allowance_mode="lifetime")
        legacy = self.start()
        self.submit(legacy)
        self.backend.cfg = self.cfg
        old = self.start()
        self.submit(old)
        self.now += FREE_WEEK_SECONDS
        fresh = self.start()
        before = copy.deepcopy(self.ddb.accounts)
        stale = copy.deepcopy(self.ddb.jobs[old])
        stale["free_quota_period_start"] = self.ddb.jobs[fresh]["free_quota_period_start"]
        with self.assertRaises(ApiError):
            self.backend._settle(stale, succeeded=False, batch_detail={})
        legacy_stale = {k: v for k, v in stale.items() if not k.startswith("free_quota_")}
        with self.assertRaises(ApiError):
            self.backend._settle(legacy_stale, succeeded=False, batch_detail={})
        self.assertEqual(self.ddb.accounts, before)
        self.assertEqual(self.ddb.jobs[old]["status"], "submitted")

    def test_malformed_marker_and_invalid_future_anchor_fail_closed(self):
        video = self.start()
        before = copy.deepcopy(self.ddb.accounts)
        for change in ({"free_quota_policy": "unknown"}, {"free_quota_period_start": None}, {"tier": "paid"}):
            with self.subTest(change=change), self.assertRaises(ApiError) as problem:
                self.backend._abort_record({**self.ddb.jobs[video], **change})
            self.assertEqual(problem.exception.code, "invalid_quota_state")
        self.assertEqual(self.ddb.accounts, before)
        self.ddb.accounts["alice"]["free_weekly_anchor"] = self.now + 10
        with self.assertRaises(ApiError) as future:
            self.start()
        self.assertEqual(future.exception.code, "allowance_clock_unavailable")
        self.assertEqual(len(self.ddb.jobs), 1)

    def test_weekly_mode_does_not_enable_premium_or_change_submission_counts(self):
        with self.assertRaises(ApiError) as disabled:
            self.backend.start_upload("alice", {**self.body, "tier": "paid"})
        self.assertEqual(disabled.exception.code, "billing_not_configured")
        self.assertEqual((self.cfg.cpu_global_daily_limit, self.cfg.cpu_global_monthly_limit), (15, 50))


class AllowanceConfigurationTests(unittest.TestCase):
    env = {"S3_BUCKET": "media", "USERS_TABLE": "users", "JOBS_TABLE": "jobs"}

    def health(self):
        return lambda_handler({"rawPath": "/health", "requestContext": {"http": {"method": "GET"}}}, None)

    def test_gate_defaults_to_lifetime_and_health_advertises_effective_limit_without_clients(self):
        with patch.dict(os.environ, {**self.env, "FREE_LIFETIME_BYTES": "200000000"}, clear=True), \
                patch("aws_app.handler._build_service") as make:
            response = self.health()
        make.assert_not_called()
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(json.loads(response["body"]), {
            "status": "ok", "quota_ledger_version": 1,
            "free_allowance": {"policy_version": "lifetime-v1", "period_seconds": None, "limit_bytes": 200_000_000, "max_video_bytes": 100_000_000},
            "feedback": {"policy_version": "weekly-v1", "cooldown_seconds": 604800, "sign_in_required": True},
            "analysis_admission": {"policy_version": "account-v1", "scope": "account", "daily_limit": 15, "monthly_limit": 50},
        })

    def test_active_health_announces_seven_days_and_300_decimal_mb(self):
        with patch.dict(os.environ, {**self.env, "FREE_ALLOWANCE_MODE": "weekly"}, clear=True):
            response = self.health()
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(json.loads(response["body"])["free_allowance"], {
            "policy_version": "weekly-v1", "period_seconds": 604800, "limit_bytes": 300_000_000, "max_video_bytes": 100_000_000,
        })

    def test_invalid_allowance_mode_or_size_never_advertises_weekly_readiness(self):
        for extra in (
            {"FREE_ALLOWANCE_MODE": "Weekly"}, {"FREE_ALLOWANCE_MODE": ""},
            {"FREE_WEEKLY_BYTES": "0"}, {"FREE_WEEKLY_BYTES": "3000000000"},
            {"FREE_WEEKLY_BYTES": "abc"}, {"FREE_MAX_VIDEO_BYTES": "0"},
        ):
            with self.subTest(extra=extra), patch.dict(os.environ, {**self.env, **extra}, clear=True):
                response = self.health()
            self.assertEqual(response["statusCode"], 503)
            self.assertEqual(json.loads(response["body"])["error"]["code"], "invalid_allowance_configuration")

    def test_health_cannot_advertise_ready_without_backend_resource_configuration(self):
        with patch.dict(os.environ, {"FREE_ALLOWANCE_MODE": "weekly"}, clear=True):
            response = self.health()
        self.assertEqual(response["statusCode"], 503)
        self.assertNotIn("free_allowance", json.loads(response["body"]))


if __name__ == "__main__":
    unittest.main()
