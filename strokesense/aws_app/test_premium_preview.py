"""Private CPU preview authorization, quota and infrastructure contracts."""

from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from aws_app.core import ApiError, AwsBackend, FREE_BYTES, FREE_WEEK_SECONDS, Settings, _user_hash
from aws_app.handler import lambda_handler
from aws_app.test_backend import FakeS3, MemoryDynamo
from aws_app.test_cpu_tiers import RecordingBatch


class PremiumPreviewTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.ddb, self.s3, self.batch = MemoryDynamo(), FakeS3(), RecordingBatch()
        self.cfg = Settings("media", "users", "jobs", "queue", "definition", free_allowance_mode="weekly",
                            premium_cpu_preview_enabled=True, premium_cpu_preview_subs=("alice",))
        self.backend = self.service(self.cfg)
        self.body = {"tier": "free", "content_type": "video/mp4", "size_bytes": 100_000_000,
                     "compute_mode": "premium_preview"}

    def service(self, cfg):
        return AwsBackend(cfg, self.ddb, self.s3, self.batch, clock=lambda: self.now)

    def upload(self, body=None, owner="alice"):
        video = self.backend.start_upload(owner, self.body if body is None else body)["video_id"]
        parts = [{"part_number": number, "etag": '"' + "a" * 32 + '"'}
                 for number in range(1, self.ddb.jobs[video]["part_count"] + 1)]
        self.backend.complete_upload(owner, {"video_id": video, "parts": parts})
        return video

    def assert_profile(self, vcpus, mode):
        overrides = self.batch.submissions[-1]["containerOverrides"]
        self.assertEqual(overrides["resourceRequirements"], [
            {"type": "VCPU", "value": str(vcpus)}, {"type": "MEMORY", "value": str(vcpus * 2048)},
        ])
        env = {item["name"]: item["value"] for item in overrides["environment"]}
        self.assertEqual(env["STROKESENSE_ANALYSIS_TIER"], "free")
        self.assertEqual(env["STROKESENSE_COMPUTE_MODE"], mode)
        self.assertEqual(env["STROKESENSE_ENABLE_PREMIUM_PREVIEW"], "true" if mode == "premium_preview" else "false")
        self.assertEqual(env["STROKESENSE_ENABLE_PAID_CPU"], "false")
        for key in ("STROKESENSE_CPU_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            self.assertEqual(env[key], str(vcpus))

    def test_preview_defaults_are_off_and_allowlist_contains_only_sub_identifiers(self):
        env = {"S3_BUCKET": "media", "USERS_TABLE": "users", "JOBS_TABLE": "jobs"}
        with patch.dict(os.environ, env, clear=True):
            cfg = Settings.from_env()
        self.assertFalse(cfg.premium_cpu_preview_enabled)
        self.assertEqual(cfg.premium_cpu_preview_subs, ())
        with patch.dict(os.environ, {**env, "PREMIUM_CPU_PREVIEW_ENABLED": "true",
                                    "PREMIUM_CPU_PREVIEW_SUBS": "alice,bob"}, clear=True):
            cfg = Settings.from_env()
        self.assertTrue(cfg.premium_cpu_preview_enabled)
        self.assertEqual(cfg.premium_cpu_preview_subs, ("alice", "bob"))
        self.assertFalse(cfg.paid_billing_enabled)
        self.assertFalse(cfg.paid_cpu_enabled)
        with self.assertRaises(ApiError):
            replace(cfg, premium_cpu_preview_subs=("owner@example.com",))

    def test_authorized_preview_uses_free_reservation_report_path_and_four_cpu_profile(self):
        video = self.upload()
        record = self.ddb.jobs[video]
        self.assertEqual((record["tier"], record["compute_mode"]), ("free", "premium_preview"))
        self.assertEqual(record["report_key"], f"reports/free/{_user_hash('alice')}/{video}/report.json")
        balance = self.backend.account_status("alice")["allowance"]
        self.assertEqual((balance["remaining_bytes"], balance["reserved_bytes"]), (200_000_000, 100_000_000))
        self.backend.submit_analysis("alice", {"video_id": video, "tier": "paid", "vcpus": 32, "threads": 32})
        self.assert_profile(4, "premium_preview")
        self.assertEqual(tuple(self.ddb.accounts["alice"][key] for key in (
            "paid_credits_available", "paid_credits_reserved", "paid_credits_used",
        )), (0, 0, 0))
        self.batch.status = "SUCCEEDED"
        self.s3.objects[record["report_key"]] = 1024
        current = self.backend.job_status("alice", video)
        self.assertEqual(current["compute_mode"], "premium_preview")
        self.assertEqual(current["tier"], "free")
        self.assertEqual(current["report_expires_at"], self.now + self.cfg.free_report_ttl)
        balance = self.backend.account_status("alice")["allowance"]
        self.assertEqual((balance["remaining_bytes"], balance["reserved_bytes"], balance["used_bytes"]),
                         (200_000_000, 0, 100_000_000))

    def test_standard_and_preview_share_one_weekly_budget(self):
        self.upload()
        self.upload({**self.body, "compute_mode": "standard"})
        self.upload()
        with self.assertRaises(ApiError) as denied:
            self.upload({**self.body, "size_bytes": 1})
        self.assertEqual(denied.exception.code, "free_quota_exhausted")
        balance = self.backend.account_status("alice")["allowance"]
        self.assertEqual((balance["remaining_bytes"], balance["reserved_bytes"]), (0, FREE_BYTES))
        self.now += FREE_WEEK_SECONDS
        self.assertEqual(self.backend.account_status("alice")["allowance"]["remaining_bytes"], FREE_BYTES)

    def test_request_metadata_cannot_grant_preview_or_paid_access(self):
        forged = {**self.body, "user_id": "alice", "sub": "alice", "email": "owner@example.com",
                  "email_verified": True, "premium_cpu_preview": True,
                  "capabilities": {"premium_cpu_preview": True}, "paid_credits_available": 100}
        with self.assertRaises(ApiError) as denied:
            self.backend.start_upload("bob", forged)
        self.assertEqual((denied.exception.status, denied.exception.code), (403, "premium_preview_forbidden"))
        self.assertEqual(self.ddb.accounts, {})
        self.assertEqual(self.ddb.jobs, {})
        with self.assertRaises(ApiError) as denied:
            self.backend.start_upload("alice", {**forged, "tier": "paid"})
        self.assertEqual(denied.exception.code, "billing_not_configured")
        self.assertFalse(self.backend.account_status("bob")["capabilities"]["premium_cpu_preview"])

    def test_disabled_gate_and_missing_compute_do_not_create_uploads(self):
        for change in ({"premium_cpu_preview_enabled": False}, {"batch_queue": ""}, {"batch_definition": ""}):
            with self.subTest(change=change):
                service = self.service(replace(self.cfg, **change))
                self.assertFalse(service.account_status("alice")["capabilities"]["premium_cpu_preview"])
                with self.assertRaises(ApiError) as denied:
                    service.start_upload("alice", self.body)
                self.assertEqual(denied.exception.code, "premium_preview_unavailable")
                self.assertEqual(self.ddb.accounts, {})
                self.assertEqual(self.ddb.jobs, {})

    def test_standard_requests_and_legacy_rows_cannot_upgrade_at_submit(self):
        video = self.upload({key: value for key, value in self.body.items() if key != "compute_mode"})
        self.assertEqual(self.ddb.jobs[video]["compute_mode"], "standard")
        # Old rows have no compute_mode and retain the original 2-vCPU behavior.
        del self.ddb.jobs[video]["compute_mode"]
        self.backend.submit_analysis("alice", {"video_id": video, "compute_mode": "premium_preview",
                                               "vcpus": 4, "threads": 4, "premium_cpu_preview": True})
        self.assert_profile(2, "standard")

    def test_access_revocation_at_submit_preserves_reservation_for_safe_abort(self):
        video = self.upload()
        for change, code in (({"premium_cpu_preview_enabled": False}, "premium_preview_unavailable"),
                             ({"premium_cpu_preview_subs": ()}, "premium_preview_forbidden")):
            with self.subTest(change=change):
                service = self.service(replace(self.cfg, **change))
                with self.assertRaises(ApiError) as denied:
                    service.submit_analysis("alice", {"video_id": video, "compute_mode": "standard"})
                self.assertEqual(denied.exception.code, code)
                self.assertEqual(self.ddb.jobs[video]["status"], "uploaded")
                self.assertEqual(self.batch.submissions, [])
                self.assertFalse(any(key.startswith("__strokesense_cpu_admissions__/") for key in self.ddb.accounts))
        service.abort_upload("alice", {"video_id": video})
        self.assertEqual(service.account_status("alice")["allowance"]["remaining_bytes"], FREE_BYTES)

    def test_invalid_modes_and_larger_files_never_create_uploads(self):
        for mode in (None, True, "paid", "gpu", "", {}, []):
            with self.subTest(mode=mode), self.assertRaises(ApiError) as denied:
                self.backend.start_upload("alice", {**self.body, "compute_mode": mode})
            self.assertEqual(denied.exception.code, "invalid_compute_mode")
        with self.assertRaises(ApiError) as denied:
            self.backend.start_upload("alice", {**self.body, "size_bytes": 100_000_001})
        self.assertEqual(denied.exception.code, "video_too_large")
        self.assertEqual(self.ddb.accounts, {})
        self.assertEqual(self.ddb.jobs, {})

    def test_corrupt_stored_mode_never_submits_or_consumes_global_slots(self):
        video = self.upload()
        self.ddb.jobs[video]["compute_mode"] = "unknown"
        with self.assertRaises(ApiError) as denied:
            self.backend.submit_analysis("alice", {"video_id": video, "compute_mode": "premium_preview"})
        self.assertEqual(denied.exception.code, "invalid_state")
        self.assertEqual(self.batch.submissions, [])

    def test_authenticated_upload_route_rejects_body_subject_spoofing(self):
        event = {"rawPath": "/uploads/start", "requestContext": {"http": {"method": "POST"},
                 "authorizer": {"jwt": {"claims": {"sub": "bob", "email": "owner@example.com", "email_verified": "true"}}}},
                 "body": json.dumps({**self.body, "sub": "alice", "user_id": "alice"})}
        with patch("aws_app.handler._build_service", return_value=self.backend):
            result = lambda_handler(event, None)
        self.assertEqual(result["statusCode"], 403)
        self.assertEqual(json.loads(result["body"])["error"]["code"], "premium_preview_forbidden")
        self.assertEqual(self.ddb.accounts, {})


class PreviewInfrastructureTests(unittest.TestCase):
    def test_account_route_is_jwt_protected_and_preview_defaults_are_separate_from_paid(self):
        root = Path(__file__).resolve().parents[2] / "infra" / "aws"
        api = (root / "api.tf").read_text("utf-8")
        variables = (root / "variables.tf").read_text("utf-8")
        self.assertIn('"GET /account"', api.split('authenticated_routes = toset([', 1)[1].split('])', 1)[0])
        self.assertIn('authorization_type = "JWT"', api)
        self.assertRegex(api, r'PAID_BILLING_ENABLED\s*=\s*"false"')
        self.assertRegex(api, r'PAID_GPU_ENABLED\s*=\s*"false"')
        self.assertRegex(api, r'PREMIUM_CPU_PREVIEW_SUBS\s*=\s*join\(",", var.premium_cpu_preview_subs\)')
        enabled = variables.split('variable "enable_premium_cpu_preview"', 1)[1].split('\n}', 1)[0]
        subjects = variables.split('variable "premium_cpu_preview_subs"', 1)[1].split('\n}', 1)[0]
        self.assertRegex(enabled, r'default\s*=\s*false')
        self.assertRegex(subjects, r'default\s*=\s*\[\]')
        self.assertRegex(subjects, r'sensitive\s*=\s*true')
        self.assertIn('!var.enable_premium_cpu_preview || (var.enable_cpu_analysis && !var.enable_cpu_smoke_queue && var.cpu_max_vcpus >= 4)', api)


if __name__ == "__main__":
    unittest.main()
