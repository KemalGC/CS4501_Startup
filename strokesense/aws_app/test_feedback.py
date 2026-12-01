"""Offline weekly feedback contract and atomic admission tests."""

from __future__ import annotations

import copy
import json
import os
import sys
import types
import unittest
from unittest.mock import patch

from aws_app.core import ApiError
from aws_app.feedback import (
    COUNTER_RETENTION_SECONDS, FEEDBACK_RETENTION_SECONDS,
    FEEDBACK_COOLDOWN_SECONDS, FeedbackCooldownError,
    MAX_DAILY_SUBMISSIONS, MAX_PER_SOURCE_DAILY,
    feedback_status, save_feedback, validate_feedback,
)
from aws_app.handler import lambda_handler


class ConditionalFailure(Exception):
    response = {
        "Error": {"Code": "TransactionCanceledException"},
        "CancellationReasons": [{"Code": "ConditionalCheckFailed"}],
    }


class MemoryFeedbackDynamo:
    def __init__(self):
        self.records: dict[str, dict] = {}
        self.reads = []
        self.transactions = []
        self.before_transaction = None

    def get_item(self, **kwargs):
        self.reads.append(kwargs)
        item = self.records.get(kwargs["Key"]["feedback_id"]["S"])
        return {"Item": {name: {"N": str(value)} if type(value) is int else {"S": value}
                         for name, value in item.items()}} if item else {}

    def transact_write_items(self, *, TransactItems):
        self.transactions.append(TransactItems)
        if self.before_transaction:
            callback, self.before_transaction = self.before_transaction, None
            callback()
        records = copy.deepcopy(self.records)
        for action in TransactItems:
            if "Update" in action:
                update = action["Update"]
                key = update["Key"]["feedback_id"]["S"]
                values = update["ExpressionAttributeValues"]
                limit = int(values[":limit"]["N"])
                count = records.get(key, {}).get("submissions", 0)
                if count >= limit:
                    raise ConditionalFailure
                records[key] = {
                    "feedback_id": key, "submissions": count + 1,
                    "ttl_epoch": int(values[":ttl"]["N"]),
                }
            else:
                put = action["Put"]
                item = put["Item"]
                key = item["feedback_id"]["S"]
                existing = records.get(key)
                if key.startswith("cooldown#"):
                    now = int(put["ExpressionAttributeValues"][":now"]["N"])
                    if existing and existing["next_allowed_at"] > now:
                        raise ConditionalFailure
                elif existing:
                    raise ConditionalFailure
                records[key] = {
                    name: int(value["N"]) if "N" in value else value["S"]
                    for name, value in item.items()
                }
        self.records = records

    def reviews(self):
        return [item for key, item in self.records.items() if key.startswith("feedback#")]


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.ddb = MemoryFeedbackDynamo()
        self.now = 1_800_000_000

    def submit(self, rating=5, comment="Really useful", source="192.0.2.1", user="owner-1", now=None):
        return save_feedback(
            {"rating": rating, "comment": comment}, dynamodb=self.ddb,
            table_name="feedback", source_ip=source, user_id=user,
            now=self.now if now is None else now,
        )

    def status(self, user="owner-1", now=None):
        return feedback_status(dynamodb=self.ddb, table_name="feedback", user_id=user,
                               now=self.now if now is None else now)

    def test_rating_and_optional_comment_strictly_validated(self):
        self.assertEqual(validate_feedback({"rating": 1}), (1, ""))
        self.assertEqual(validate_feedback({"rating": 5, "comment": "  Works  "}), (5, "Works"))
        invalid = [
            {}, {"rating": 0}, {"rating": 6}, {"rating": "3"}, {"rating": 3.5},
            {"rating": True}, {"rating": 2, "comment": None},
            {"rating": 3, "comment": "a" * 1001}, {"rating": 3, "email": "private@example.com"},
            {"rating": 3, "user_id": "another-user"}, {"rating": 3, "next_allowed_at": 0},
        ]
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(ApiError) as context:
                validate_feedback(payload)
            self.assertEqual(context.exception.status, 400)
        self.assertEqual(self.ddb.records, {})

    def test_new_account_status_is_read_only_and_exposes_no_reviews(self):
        result = self.status()
        self.assertEqual(result, {"feedback_policy_version": "weekly-v1", "cooldown_seconds": 604800,
                                 "can_submit": True, "next_allowed_at": None, "retry_after_seconds": 0})
        self.assertEqual(self.ddb.records, {})
        self.assertTrue(self.ddb.reads[0]["ConsistentRead"])
        self.assertTrue(self.ddb.reads[0]["Key"]["feedback_id"]["S"].startswith("cooldown#"))

    def test_saves_separate_hashed_cooldown_without_identity_or_video_in_review(self):
        result = self.submit()
        self.assertTrue(result["submitted"])
        self.assertFalse(result["can_submit"])
        self.assertEqual(result["next_allowed_at"], self.now + FEEDBACK_COOLDOWN_SECONDS)
        self.assertEqual(result["retry_after_seconds"], FEEDBACK_COOLDOWN_SECONDS)
        review = self.ddb.reviews()[0]
        self.assertEqual(review["rating"], 5)
        self.assertEqual(review["comment"], "Really useful")
        self.assertEqual(review["ttl_epoch"], self.now + FEEDBACK_RETENTION_SECONDS)
        self.assertEqual(review["created_at"], "2027-01-15T08:00:00+00:00")
        self.assertNotIn("192.0.2.1", json.dumps(self.ddb.records))
        self.assertNotIn("owner-1", json.dumps(self.ddb.records))
        for private_field in ("user_id", "email", "ip_address", "video_id", "job_id", "cooldown_id"):
            self.assertNotIn(private_field, review)
        counters = [r for k, r in self.ddb.records.items() if k.startswith("limit#")]
        self.assertEqual(len(counters), 2)
        self.assertTrue(all(r["ttl_epoch"] == self.now + COUNTER_RETENTION_SECONDS for r in counters))
        cooldowns = [r for k, r in self.ddb.records.items() if k.startswith("cooldown#")]
        self.assertEqual(len(cooldowns), 1)
        self.assertGreater(cooldowns[0]["ttl_epoch"], result["next_allowed_at"])
        self.assertEqual(len(self.ddb.transactions[0]), 4)

    def test_repeat_is_blocked_for_exactly_seven_days_across_sources(self):
        self.submit()
        before = copy.deepcopy(self.ddb.records)
        with self.assertRaises(FeedbackCooldownError) as blocked:
            self.submit(source="198.51.100.2", now=self.now + FEEDBACK_COOLDOWN_SECONDS - 1)
        self.assertEqual(blocked.exception.eligibility["retry_after_seconds"], 1)
        self.assertEqual(self.ddb.records, before)
        self.assertTrue(self.submit(now=self.now + FEEDBACK_COOLDOWN_SECONDS)["submitted"])
        self.assertEqual(len(self.ddb.reviews()), 2)

    def test_separate_accounts_have_independent_cooldowns(self):
        self.submit(user="one")
        self.assertTrue(self.status(user="two")["can_submit"])
        self.submit(user="two")
        self.assertEqual(len(self.ddb.reviews()), 2)

    def test_simultaneous_requests_only_accept_one_review(self):
        self.ddb.before_transaction = lambda: self.submit(comment="Other tab")
        with self.assertRaises(FeedbackCooldownError):
            self.submit(comment="First tab")
        self.assertEqual([r["comment"] for r in self.ddb.reviews()], ["Other tab"])
        self.assertTrue(all(r["submissions"] == 1 for k, r in self.ddb.records.items() if k.startswith("limit#")))

    def test_source_daily_cap_rejection_does_not_consume_account_cooldown(self):
        for i in range(MAX_PER_SOURCE_DAILY):
            self.submit(user=f"owner-{i}")
        before = copy.deepcopy(self.ddb.records)
        with self.assertRaises(ApiError) as blocked:
            self.submit(user="rejected-owner")
        self.assertEqual(blocked.exception.code, "feedback_limit_reached")
        self.assertEqual(self.ddb.records, before)
        self.assertTrue(self.status(user="rejected-owner")["can_submit"])
        self.assertTrue(self.submit(user="rejected-owner", now=self.now + 86400)["submitted"])

    def test_global_daily_limit_enforced_atomically(self):
        for i in range(MAX_DAILY_SUBMISSIONS):
            self.submit(user=f"owner-{i}", source=f"2001:db8::{i}")
        before = copy.deepcopy(self.ddb.records)
        with self.assertRaises(ApiError) as blocked:
            self.submit(user="rejected-owner", source="2001:db8::next")
        self.assertEqual(blocked.exception.status, 429)
        self.assertEqual(self.ddb.records, before)
        self.assertTrue(self.status(user="rejected-owner")["can_submit"])

    def test_invalid_request_and_transaction_failure_do_not_start_cooldown(self):
        with self.assertRaises(ApiError):
            self.submit(rating=9)
        self.assertEqual(self.ddb.records, {})
        with patch.object(self.ddb, "transact_write_items", side_effect=RuntimeError("offline")):
            with self.assertRaises(RuntimeError):
                self.submit()
        self.assertTrue(self.status()["can_submit"])

    def test_unconfigured_or_invalid_identity_fail_closed(self):
        with self.assertRaises(ApiError) as unconfigured:
            save_feedback({"rating": 4}, dynamodb=self.ddb, table_name="", source_ip="192.0.2.1", user_id="owner-1")
        self.assertEqual(unconfigured.exception.status, 503)
        for user in (None, "", "  ", "a" * 257):
            with self.assertRaises(ApiError) as rejected:
                self.status(user=user)
            self.assertEqual(rejected.exception.status, 401)
        self.assertEqual(self.ddb.records, {})

    def test_corrupt_cooldown_fails_closed(self):
        self.submit()
        marker = next(r for key, r in self.ddb.records.items() if key.startswith("cooldown#"))
        marker["next_allowed_at"] = "bad"
        with self.assertRaises(ApiError) as rejected:
            self.status()
        self.assertEqual(rejected.exception.status, 503)

    def test_feedback_routes_require_verified_gateway_claims(self):
        fake_boto3 = types.SimpleNamespace(client=lambda service: self.ddb)
        event = {
            "requestContext": {"http": {"method": "POST", "sourceIp": "192.0.2.5"}},
            "rawPath": "/feedback", "body": json.dumps({"rating": 4, "comment": "Neat!"}),
            "headers": {"Authorization": "Bearer browser-supplied-jwt-is-not-trusted"},
        }
        with patch.dict(sys.modules, {"boto3": fake_boto3}), patch.dict(os.environ, {"FEEDBACK_TABLE": "feedback"}):
            self.assertEqual(lambda_handler(event, None)["statusCode"], 401)
            get_event = {**event, "requestContext": {"http": {"method": "GET"}}}
            self.assertEqual(lambda_handler(get_event, None)["statusCode"], 401)
            self.assertEqual(self.ddb.records, {})

            event["requestContext"]["authorizer"] = {"jwt": {"claims": {"sub": "owner-1"}}}
            response = lambda_handler(event, None)
            self.assertEqual(response["statusCode"], 201)
            saved = json.loads(response["body"])
            self.assertTrue(saved["submitted"])
            self.assertEqual(saved["cooldown_seconds"], 604800)
            again = lambda_handler(event, None)
            self.assertEqual(again["statusCode"], 429)
            self.assertEqual(json.loads(again["body"])["error"]["code"], "feedback_cooldown")
            self.assertGreater(int(again["headers"]["retry-after"]), 0)
            self.assertEqual(json.loads(again["body"])["feedback"]["next_allowed_at"], saved["next_allowed_at"])

            status_event = {**event, "requestContext": {**event["requestContext"], "http": {"method": "GET"}}}
            status = lambda_handler(status_event, None)
            self.assertEqual(status["statusCode"], 200)
            self.assertFalse(json.loads(status["body"])["can_submit"])
            self.assertNotIn("Neat!", status["body"])
            oversized = {**event, "body": " " * 4100}
            self.assertEqual(lambda_handler(oversized, None)["statusCode"], 413)


if __name__ == "__main__":
    unittest.main()
