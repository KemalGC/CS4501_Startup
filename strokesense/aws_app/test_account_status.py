"""Read-only balance and authenticated account response contracts."""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

from aws_app.core import ApiError, AwsBackend, FREE_BYTES, FREE_WEEK_SECONDS, Settings, _account_admission_key
from aws_app.handler import lambda_handler
from aws_app.test_backend import FakeBatch, FakeS3, MemoryDynamo


class AccountStatusTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.ddb, self.s3, self.batch = MemoryDynamo(), FakeS3(), FakeBatch()
        self.cfg = Settings("media", "users", "jobs", "queue", "definition", free_allowance_mode="weekly",
                            premium_cpu_preview_enabled=True, premium_cpu_preview_subs=("alice",))
        self.backend = self.service(self.cfg)

    def service(self, cfg):
        return AwsBackend(cfg, self.ddb, self.s3, self.batch, clock=lambda: self.now)

    def reserve(self):
        return self.backend.start_upload("alice", {
            "tier": "free", "content_type": "video/mp4", "size_bytes": 100_000_000,
        })["video_id"]

    def readonly(self, user="alice", service=None):
        before = copy.deepcopy((self.ddb.accounts, self.ddb.jobs, self.ddb.transactions))
        with patch.object(self.ddb, "put_item", side_effect=AssertionError("GET must not initialize an account")), \
                patch.object(self.ddb, "update_item", side_effect=AssertionError("GET must not anchor or update")), \
                patch.object(self.ddb, "transact_write_items", side_effect=AssertionError("GET must not settle quota")), \
                patch.object(self.ddb, "query", side_effect=AssertionError("GET must not expire uploads")), \
                patch.object(self.ddb, "get_item", wraps=self.ddb.get_item) as reads:
            try:
                return (service or self.backend).account_status(user)
            finally:
                self.assertEqual(before, (self.ddb.accounts, self.ddb.jobs, self.ddb.transactions))
                self.assertTrue(reads.call_count)
                for call in reads.call_args_list:
                    self.assertIs(call.kwargs["ConsistentRead"], True)
                    self.assertEqual(call.kwargs["TableName"], "users")

    def assert_balance(self, result, remaining, reserved, used, start=None, end=None, weekly=True):
        self.assertEqual(result["allowance"], {
            "policy_version": "weekly-v1" if weekly else "lifetime-v1",
            "limit_bytes": FREE_BYTES, "remaining_bytes": remaining,
            "reserved_bytes": reserved, "used_bytes": used,
            "period_seconds": FREE_WEEK_SECONDS if weekly else None,
            "period_start": start, "period_end": end,
        })

    def test_new_account_read_does_not_create_or_anchor_it(self):
        result = self.readonly()
        self.assert_balance(result, FREE_BYTES, 0, 0)
        self.assertEqual(result["capabilities"], {"premium_cpu_preview": True})
        self.assertEqual(self.ddb.accounts, {})
        self.assertEqual(self.readonly("bob")["capabilities"], {"premium_cpu_preview": False})
        self.assertEqual(set(result), {"capabilities", "allowance", "admission"})

    def set_counter(self, period, count, user="alice"):
        key = _account_admission_key(user, period)
        self.ddb.accounts[key] = {"user_id": key, "cpu_job_count": count}

    def test_absent_admission_counters_report_full_capacity_without_creating_rows(self):
        self.now = int(datetime(2026, 11, 29, 13, 45, tzinfo=timezone.utc).timestamp())
        self.assertEqual(self.readonly()["admission"], {
            "policy_version": "account-v1", "scope": "account", "allowed": True,
            "daily": {"limit": 15, "used": 0, "remaining": 15,
                      "resets_at": int(datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp())},
            "monthly": {"limit": 50, "used": 0, "remaining": 50,
                        "resets_at": int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())},
        })
        self.assertEqual(self.ddb.accounts, {})

    def test_actual_account_counts_and_reduced_caps_are_reported_without_writes(self):
        self.now = int(datetime(2026, 11, 29, 13, 45, tzinfo=timezone.utc).timestamp())
        self.set_counter("day/2026-11-29", 2)
        self.set_counter("month/2026-11", 12)
        result = self.readonly()["admission"]
        self.assertTrue(result["allowed"])
        self.assertEqual((result["daily"]["used"], result["daily"]["remaining"]), (2, 13))
        self.assertEqual((result["monthly"]["used"], result["monthly"]["remaining"]), (12, 38))
        for period, field, used in (("day/2026-11-29", "daily", 15),
                                   ("day/2026-11-29", "daily", 18),
                                   ("month/2026-11", "monthly", 50),
                                   ("month/2026-11", "monthly", 53)):
            with self.subTest(period=period, used=used):
                self.set_counter("day/2026-11-29", 2)
                self.set_counter("month/2026-11", 12)
                self.set_counter(period, used)
                result = self.readonly()["admission"]
                self.assertFalse(result["allowed"])
                self.assertEqual((result[field]["used"], result[field]["remaining"]), (used, 0))

    def test_admission_uses_current_utc_windows_at_day_month_and_year_rollover(self):
        self.now = int(datetime(2026, 12, 30, 23, 59, 59, tzinfo=timezone.utc).timestamp())
        self.set_counter("day/2026-12-30", 15)
        self.set_counter("month/2026-12", 50)
        self.assertFalse(self.readonly()["admission"]["allowed"])
        self.now += 1
        result = self.readonly()["admission"]
        self.assertEqual(result["daily"]["remaining"], 15)
        self.assertEqual(result["monthly"]["remaining"], 0)
        self.assertFalse(result["allowed"])
        next_year = int(datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp())
        self.assertEqual(result["daily"]["resets_at"], next_year)
        self.assertEqual(result["monthly"]["resets_at"], next_year)
        self.now = next_year
        result = self.readonly()["admission"]
        self.assertTrue(result["allowed"])
        self.assertEqual(result["monthly"]["remaining"], 50)
        self.assertEqual(result["monthly"]["resets_at"], int(datetime(2027, 2, 1, tzinfo=timezone.utc).timestamp()))

    def test_weekly_allowance_renewal_does_not_clear_the_accounts_monthly_limit(self):
        self.now = int(datetime(2026, 11, 10, 12, tzinfo=timezone.utc).timestamp())
        self.reserve()
        anchor = self.now
        self.set_counter("month/2026-11", 50)
        self.now += FREE_WEEK_SECONDS
        result = self.readonly()
        self.assert_balance(result, FREE_BYTES, 0, 0, self.now, self.now + FREE_WEEK_SECONDS)
        self.assertFalse(result["admission"]["allowed"])
        self.assertEqual(result["admission"]["monthly"]["remaining"], 0)
        self.assertNotIn(self.backend._weekly_ledger_key("alice", self.now), self.ddb.accounts)
        self.assertEqual(self.ddb.accounts[self.backend._weekly_ledger_key("alice", anchor)]["free_reserved_bytes"], 100_000_000)

    def test_malformed_or_unavailable_admission_counter_fails_closed(self):
        self.now = int(datetime(2026, 11, 29, 12, tzinfo=timezone.utc).timestamp())
        key = _account_admission_key("alice", "day/2026-11-29")
        get_item = self.ddb.get_item
        malformed = (
            None, {}, {"user_id": {"S": key}},
            {"user_id": {"S": "another-counter"}, "cpu_job_count": {"N": "0"}},
            *({"user_id": {"S": key}, "cpu_job_count": value} for value in (
                {"N": "-1"}, {"N": "1.5"}, {"N": "01"}, {"N": "1e2"},
                {"N": "0", "S": "0"}, {"S": "0"}, {"BOOL": False}, {"N": 0},
            )),
        )
        for item in malformed:
            def read(**kwargs):
                return {"Item": item} if kwargs["Key"]["user_id"]["S"] == key else get_item(**kwargs)
            with self.subTest(item=item), patch.object(self.ddb, "get_item", side_effect=read):
                with self.assertRaises(ApiError) as denied:
                    self.readonly()
                self.assertEqual((denied.exception.status, denied.exception.code), (503, "analysis_limit_unavailable"))
                with self.assertRaises(ApiError) as denied:
                    self.reserve()
                self.assertEqual((denied.exception.status, denied.exception.code), (503, "analysis_limit_unavailable"))
                self.assertEqual((self.ddb.accounts, self.ddb.jobs), ({}, {}))

        def unavailable(**kwargs):
            if kwargs["Key"]["user_id"]["S"] == key:
                raise RuntimeError("unavailable internal AWS response")
            return get_item(**kwargs)
        with patch.object(self.ddb, "get_item", side_effect=unavailable):
            with self.assertRaises(ApiError) as denied:
                self.readonly()
            self.assertEqual((denied.exception.status, denied.exception.code), (503, "analysis_limit_unavailable"))
            self.assertNotIn("internal AWS", denied.exception.message)

    def test_legacy_account_without_weekly_anchor_gets_unanchored_weekly_balance(self):
        self.backend._account("alice")
        self.ddb.accounts["alice"].update(free_available_bytes=0, free_used_bytes=FREE_BYTES)
        self.assert_balance(self.readonly(), FREE_BYTES, 0, 0)
        self.assertNotIn("free_weekly_anchor", self.ddb.accounts["alice"])

    def test_current_window_returns_actual_reserved_and_consumed_balances(self):
        video = self.reserve()
        anchor = self.now
        self.assert_balance(self.readonly(), 200_000_000, 100_000_000, 0, anchor, anchor + FREE_WEEK_SECONDS)
        record = self.ddb.jobs[video]
        parts = [{"part_number": number, "etag": '"' + "a" * 32 + '"'}
                 for number in range(1, record["part_count"] + 1)]
        self.backend.complete_upload("alice", {"video_id": video, "parts": parts})
        self.backend.submit_analysis("alice", {"video_id": video})
        self.batch.status = "SUCCEEDED"
        self.s3.objects[record["report_key"]] = 1024
        self.backend.job_status("alice", video)
        self.assert_balance(self.readonly(), 200_000_000, 0, 100_000_000, anchor, anchor + FREE_WEEK_SECONDS)

    def test_renewed_window_is_reported_without_creating_a_ledger_or_refunding_old_jobs(self):
        video = self.reserve()
        anchor = self.now
        self.now = anchor + FREE_WEEK_SECONDS - 1
        self.assert_balance(self.readonly(), 200_000_000, 100_000_000, 0, anchor, anchor + FREE_WEEK_SECONDS)
        for windows in (1, 4):
            self.now = anchor + windows * FREE_WEEK_SECONDS
            start = self.now
            self.assert_balance(self.readonly(), FREE_BYTES, 0, 0, start, start + FREE_WEEK_SECONDS)
            self.assertNotIn(self.backend._weekly_ledger_key("alice", start), self.ddb.accounts)
        self.assertEqual(self.ddb.jobs[video]["status"], "uploading")
        old = self.ddb.accounts[self.backend._weekly_ledger_key("alice", anchor)]
        self.assertEqual(old["free_reserved_bytes"], 100_000_000)

    def test_missing_first_window_ledger_is_an_error_not_a_new_budget(self):
        self.reserve()
        del self.ddb.accounts[self.backend._weekly_ledger_key("alice", self.now)]
        with self.assertRaises(ApiError) as denied:
            self.readonly()
        self.assertEqual((denied.exception.status, denied.exception.code), (503, "invalid_quota_state"))

    def test_lifetime_uses_actual_balance_with_null_period_fields(self):
        service = self.service(replace(self.cfg, free_allowance_mode="lifetime"))
        self.assert_balance(self.readonly(service=service), FREE_BYTES, 0, 0, weekly=False)
        service._account("alice")
        self.ddb.accounts["alice"].update(free_available_bytes=120_000_000,
                                          free_reserved_bytes=80_000_000, free_used_bytes=100_000_000)
        self.assert_balance(self.readonly(service=service), 120_000_000, 80_000_000, 100_000_000, weekly=False)

    def test_invalid_anchor_never_advertises_an_allowance(self):
        self.backend._account("alice")
        for anchor in (self.now + 1, 0, -1, "1800000000", True):
            with self.subTest(anchor=anchor):
                self.ddb.accounts["alice"]["free_weekly_anchor"] = anchor
                with self.assertRaises(ApiError) as denied:
                    self.readonly()
                self.assertEqual((denied.exception.status, denied.exception.code), (503, "invalid_quota_state"))

    def test_invalid_balances_or_ledger_identity_fail_closed(self):
        self.reserve()
        key = self.backend._weekly_ledger_key("alice", self.now)
        original = copy.deepcopy(self.ddb.accounts[key])
        changes = (
            {"free_available_bytes": -1}, {"free_available_bytes": True},
            {"free_available_bytes": "200000000"}, {"free_reserved_bytes": 99_000_000},
            {"free_used_bytes": FREE_BYTES + 1}, {"quota_owner_id": "bob"},
            {"quota_policy": "unknown"}, {"quota_period_start": self.now + 1},
            {"quota_period_end": self.now + FREE_WEEK_SECONDS + 1}, {"quota_limit_bytes": FREE_BYTES + 1},
        )
        for change in changes:
            with self.subTest(change=change):
                self.ddb.accounts[key] = {**original, **change}
                with self.assertRaises(ApiError) as denied:
                    self.readonly()
                self.assertEqual((denied.exception.status, denied.exception.code), (503, "invalid_quota_state"))
        self.ddb.accounts[key] = {field: value for field, value in original.items() if field != "free_reserved_bytes"}
        with self.assertRaises(ApiError):
            self.readonly()

    def test_malformed_dynamodb_values_are_not_silently_treated_as_missing(self):
        base = {"user_id": {"S": "alice"}, "free_available_bytes": {"N": str(FREE_BYTES)},
                "free_reserved_bytes": {"N": "0"}, "free_used_bytes": {"N": "0"}}
        for item in ({}, {**base, "user_id": {"S": "bob"}},
                     {**base, "free_weekly_anchor": {"NULL": True}},
                     {**base, "free_used_bytes": {"N": "0.5"}},
                     {**base, "free_used_bytes": {"N": "0", "S": "0"}}):
            with self.subTest(item=item), patch.object(self.ddb, "get_item", return_value={"Item": item}):
                with self.assertRaises(ApiError) as denied:
                    self.backend.account_status("alice")
                self.assertEqual(denied.exception.status, 503)

    def test_expired_reservation_still_counts_until_normal_settlement(self):
        self.reserve()
        anchor = self.now
        self.now += 3601
        self.assert_balance(self.readonly(), 200_000_000, 100_000_000, 0, anchor, anchor + FREE_WEEK_SECONDS)


class AccountRouteTests(unittest.TestCase):
    @staticmethod
    def event(user="alice"):
        return {"rawPath": "/account", "requestContext": {"http": {"method": "GET"},
                "authorizer": {"jwt": {"claims": {"sub": user}}} if user else {}},
                "body": json.dumps({"user_id": "mallory", "email": "owner@example.com", "premium": True})}

    def test_account_route_uses_only_verified_gateway_subject(self):
        with patch("aws_app.handler._build_service") as make:
            make.return_value.account_status.return_value = {"allowance": {}, "capabilities": {}}
            response = lambda_handler(self.event(), None)
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(response["headers"]["cache-control"], "no-store")
        make.return_value.account_status.assert_called_once_with("alice")
        with patch("aws_app.handler._build_service") as make:
            response = lambda_handler(self.event(None), None)
        self.assertEqual(response["statusCode"], 401)
        make.assert_not_called()


if __name__ == "__main__":
    unittest.main()
