"""Offline authorization and resource-selection tests for Premium CPU jobs."""

from __future__ import annotations

from dataclasses import replace
import json
import os
import unittest
from unittest.mock import patch

from aws_app.artifacts import SCHEMA as MEDIA_SCHEMA
from aws_app.core import ApiError, AwsBackend, Settings, _user_hash
from aws_app.test_backend import FakeBatch, FakeS3, MemoryDynamo


class RecordingBatch(FakeBatch):
    def __init__(self):
        self.submissions = []

    def submit_job(self, **kwargs):
        self.submissions.append(kwargs)
        return super().submit_job(**kwargs)


class CpuTierTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.ddb = MemoryDynamo()
        self.s3 = FakeS3()
        self.batch = RecordingBatch()
        self.cfg = Settings("video-bucket", "users", "jobs", batch_queue="cpu-queue", batch_definition="cpu-def:3")
        self.backend = self.service(self.cfg)

    def service(self, cfg):
        return AwsBackend(cfg, self.ddb, self.s3, self.batch, clock=lambda: self.now)

    def paid_service(self, credits=1, **settings):
        cfg = replace(self.cfg, paid_billing_enabled=True, paid_cpu_enabled=True, **settings)
        service = self.service(cfg)
        service._account("alice")
        self.ddb.accounts["alice"]["paid_credits_available"] = credits
        return service

    def upload(self, service, tier="free"):
        video = service.start_upload("alice", {
            "content_type": "video/mp4", "size_bytes": 100_000_000, "tier": tier,
        })["video_id"]
        parts = [
            {"part_number": part, "etag": '"' + "a" * 32 + '"'}
            for part in range(1, self.ddb.jobs[video]["part_count"] + 1)
        ]
        service.complete_upload("alice", {"video_id": video, "parts": parts})
        return video

    def account_balances(self):
        account = self.ddb.accounts["alice"]
        return tuple(account[name] for name in (
            "paid_credits_available", "paid_credits_reserved", "paid_credits_used",
        ))

    def assert_allocation(self, video, tier, vcpus, memory_mib, threads):
        submitted = self.batch.submissions[-1]
        self.assertEqual(submitted["jobQueue"], "cpu-queue")
        self.assertEqual(submitted["jobDefinition"], "cpu-def:3")
        overrides = submitted["containerOverrides"]
        self.assertEqual(overrides["resourceRequirements"], [
            {"type": "VCPU", "value": str(vcpus)},
            {"type": "MEMORY", "value": str(memory_mib)},
        ])
        self.assertNotIn("vcpus", overrides)
        self.assertNotIn("memory", overrides)
        environment = {item["name"]: item["value"] for item in overrides["environment"]}
        self.assertEqual(environment["STROKESENSE_ANALYSIS_TIER"], tier)
        self.assertEqual(environment["STROKESENSE_ENABLE_PAID_CPU"], "true" if tier == "paid" else "false")
        for name in ("STROKESENSE_CPU_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            self.assertEqual(environment[name], str(threads))
        self.assertEqual(environment["STROKESENSE_JOB_ID"], video)
        self.assertEqual(environment["STROKESENSE_USER_HASH"], _user_hash("alice"))
        self.assertEqual(environment["STROKESENSE_S3_BUCKET"], "video-bucket")
        self.assertEqual(environment["STROKESENSE_INPUT_KEY"], self.ddb.jobs[video]["s3_key"])
        self.assertEqual(environment["STROKESENSE_REPORT_KEY"], self.ddb.jobs[video]["report_key"])

    def test_environment_defaults_keep_paid_cpu_and_billing_disabled(self):
        env = {"S3_BUCKET": "video-bucket", "USERS_TABLE": "users", "JOBS_TABLE": "jobs"}
        with patch.dict(os.environ, env, clear=True):
            cfg = Settings.from_env()
        self.assertFalse(cfg.paid_cpu_enabled)
        self.assertFalse(cfg.paid_billing_enabled)
        with patch.dict(os.environ, {**env, "PAID_CPU_ANALYSIS_ENABLED": "true"}, clear=True):
            cfg = Settings.from_env()
        self.assertTrue(cfg.paid_cpu_enabled)
        self.assertFalse(cfg.paid_billing_enabled)

    def test_free_uses_two_vcpus_even_with_paid_credit_and_forged_request(self):
        service = self.paid_service()
        video = self.upload(service)
        service.submit_analysis("alice", {
            "video_id": video, "tier": "paid", "premium": True, "vcpus": 16,
            "containerOverrides": {
                "resourceRequirements": [{"type": "VCPU", "value": "16"}],
                "environment": [{"name": "STROKESENSE_ENABLE_PAID_CPU", "value": "true"}],
            },
        })
        self.assert_allocation(video, "free", 2, 4096, 2)
        self.assertEqual(self.account_balances(), (1, 0, 0))

    def test_free_remains_available_while_paid_is_disabled(self):
        video = self.upload(self.backend)
        self.backend.submit_analysis("alice", {"video_id": video})
        self.assert_allocation(video, "free", 2, 4096, 2)

    def test_paid_credit_reservation_gets_four_vcpus_and_four_threads(self):
        service = self.paid_service()
        video = self.upload(service, "paid")
        self.assertEqual(self.account_balances(), (0, 1, 0))
        # The stored tier remains authoritative even when the request differs.
        service.submit_analysis("alice", {"video_id": video, "tier": "free", "threads": 1})
        self.assert_allocation(video, "paid", 4, 8192, 4)
        self.assertEqual(self.account_balances(), (0, 1, 0))
        self.assertEqual(self.ddb.accounts["alice"]["free_available_bytes"], 300_000_000)

    def test_paid_upload_requires_both_independent_activation_gates(self):
        for billing, cpu, code in (
            (False, False, "billing_not_configured"),
            (False, True, "billing_not_configured"),
            (True, False, "paid_compute_not_configured"),
        ):
            with self.subTest(billing=billing, cpu=cpu):
                service = self.service(replace(self.cfg, paid_billing_enabled=billing, paid_cpu_enabled=cpu))
                with patch.object(self.s3, "create_multipart_upload") as create, self.assertRaises(ApiError) as denied:
                    service.start_upload("alice", {"tier": "paid", "content_type": "video/mp4", "size_bytes": 1})
                self.assertEqual(denied.exception.code, code)
                create.assert_not_called()
                self.assertEqual(self.ddb.accounts, {})
                self.assertEqual(self.ddb.jobs, {})

    def test_paid_activation_never_creates_credits_from_browser_claims(self):
        service = self.paid_service(credits=0)
        with patch.object(self.s3, "create_multipart_upload") as create, self.assertRaises(ApiError) as denied:
            service.start_upload("alice", {
                "tier": "paid", "content_type": "video/mp4", "size_bytes": 1,
                "paid_credits_available": 100, "payment_verified": True, "premium": True,
            })
        self.assertEqual(denied.exception.code, "paid_credits_exhausted")
        create.assert_not_called()
        self.assertEqual(self.ddb.jobs, {})
        self.assertEqual(self.account_balances(), (0, 0, 0))

    def test_paid_gates_are_rechecked_before_submission_or_admission(self):
        service = self.paid_service()
        video = self.upload(service, "paid")
        before = len(self.ddb.transactions)
        for setting, code in (
            ("paid_billing_enabled", "billing_not_configured"),
            ("paid_cpu_enabled", "paid_compute_not_configured"),
        ):
            with self.subTest(setting=setting):
                disabled = self.service(replace(service.cfg, **{setting: False}))
                with self.assertRaises(ApiError) as denied:
                    disabled.submit_analysis("alice", {"video_id": video, "tier": "free"})
                self.assertEqual(denied.exception.code, code)
                self.assertEqual(len(self.ddb.transactions), before)
                self.assertEqual(self.ddb.jobs[video]["status"], "uploaded")
                self.assertEqual(self.batch.submissions, [])
                self.assertEqual(self.account_balances(), (0, 1, 0))
        # A paused launch must not prevent the owner reclaiming the credit.
        disabled.abort_upload("alice", {"video_id": video})
        self.assertEqual(self.account_balances(), (1, 0, 0))

    def test_unknown_or_missing_stored_tier_never_submits_or_consumes_slots(self):
        video = self.upload(self.backend)
        before = len(self.ddb.transactions)
        for tier in (None, "premium", "gpu", "", 4, {}):
            with self.subTest(tier=tier):
                self.ddb.jobs[video]["tier"] = tier
                with self.assertRaises(ApiError) as denied:
                    self.backend.submit_analysis("alice", {"video_id": video, "tier": "free"})
                self.assertEqual(denied.exception.code, "invalid_state")
                self.assertEqual(len(self.ddb.transactions), before)
                self.assertEqual(self.batch.submissions, [])

    def test_paid_success_consumes_one_credit_even_after_launch_gate_closes(self):
        service = self.paid_service()
        video = self.upload(service, "paid")
        service.submit_analysis("alice", {"video_id": video})
        self.batch.status = "SUCCEEDED"
        self.s3.objects[self.ddb.jobs[video]["report_key"]] = 2048
        disabled = self.service(replace(service.cfg, paid_cpu_enabled=False, paid_billing_enabled=False))
        for _ in range(2):
            self.assertEqual(disabled.job_status("alice", video)["status"], "succeeded")
            self.assertEqual(self.account_balances(), (0, 0, 1))
        self.assertEqual(self.ddb.jobs[video]["report_expires_at"], self.now + 30 * 86400)
        self.assertEqual(self.ddb.accounts["alice"]["free_available_bytes"], 300_000_000)

    def test_paid_failure_and_missing_report_refund_exactly_once(self):
        service = self.paid_service(credits=2)
        for batch_state in ("FAILED", "SUCCEEDED"):
            with self.subTest(batch_state=batch_state):
                video = self.upload(service, "paid")
                service.submit_analysis("alice", {"video_id": video})
                self.batch.status = batch_state
                for _ in range(2):
                    self.assertEqual(service.job_status("alice", video)["status"], "failed")
                    self.assertEqual(self.account_balances(), (2, 0, 0))

    def test_free_and_paid_share_the_same_accounts_submission_limits(self):
        service = self.paid_service(credits=2, cpu_global_daily_limit=2)
        # Upload this competitor while a slot remains; the atomic submit
        # guard must still reject it after the other two submissions win.
        blocked_video = self.upload(service, "paid")
        for tier in ("free", "paid"):
            video = self.upload(service, tier)
            service.submit_analysis("alice", {"video_id": video})
        with self.assertRaises(ApiError) as denied:
            service.submit_analysis("alice", {"video_id": blocked_video})
        self.assertEqual(denied.exception.code, "account_analysis_limit_reached")
        self.assertEqual(len(self.batch.submissions), 2)
        self.assertEqual(self.ddb.jobs[blocked_video]["status"], "uploaded")

    def test_ambiguous_paid_submission_cannot_retry_as_free(self):
        service = self.paid_service()
        video = self.upload(service, "paid")
        with patch.object(self.batch, "submit_job", side_effect=TimeoutError("simulated timeout")) as submit:
            with self.assertLogs("aws_app.core", level="ERROR"), self.assertRaises(ApiError) as first:
                service.submit_analysis("alice", {"video_id": video})
            self.assertEqual(first.exception.code, "submission_uncertain")
            with self.assertRaises(ApiError) as retry:
                service.submit_analysis("alice", {"video_id": video, "tier": "free"})
            self.assertEqual(retry.exception.code, "invalid_state")
            self.assertEqual(submit.call_count, 1)
        self.assertEqual(self.ddb.jobs[video]["status"], "submitting")
        self.assertEqual(self.account_balances(), (0, 1, 0))

    def test_paid_artifact_urls_remain_owner_scoped_and_expire(self):
        service = self.paid_service()
        video = self.upload(service, "paid")
        service.submit_analysis("alice", {"video_id": video})
        self.batch.status = "SUCCEEDED"
        key = self.ddb.jobs[video]["report_key"]
        self.s3.objects[key] = 2048
        service.job_status("alice", video)
        prefix = key.removesuffix("report.json")
        self.s3.object_bodies[prefix + "artifacts.json"] = json.dumps({
            "schema_version": MEDIA_SCHEMA, "video_available": True, "rowers": {},
        }).encode()
        with self.assertRaises(ApiError) as denied:
            service.report_artifacts("bob", video)
        self.assertEqual(denied.exception.status, 404)
        self.assertEqual(self.s3.presigned_calls, [])
        media = service.report_artifacts("alice", video)
        self.assertIn(f"/reports/paid/{_user_hash('alice')}/{video}/annotated.mp4", media["video_url"])
        self.s3.presigned_calls.clear()
        # A malformed server record cannot point the gallery at another owner.
        self.ddb.jobs[video]["report_key"] = f"reports/paid/{_user_hash('bob')}/{video}/report.json"
        self.assertIsNone(service.report_artifacts("alice", video)["video_url"])
        self.assertEqual(self.s3.presigned_calls, [])
        self.ddb.jobs[video]["report_key"] = key
        self.now += 30 * 86400
        with self.assertRaises(ApiError) as expired:
            service.report_artifacts("alice", video)
        self.assertEqual(expired.exception.code, "report_expired")


if __name__ == "__main__":
    unittest.main()
