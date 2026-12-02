"""Offline tests for the AWS scaffold; no credentials or AWS resources used."""

from __future__ import annotations

import copy
import io
import json
import os
import unittest
from datetime import datetime, timezone
from functools import wraps
from threading import RLock
from unittest.mock import patch

from aws_app.core import (
    ApiError,
    AwsBackend,
    Settings,
    UPLOAD_TTL_SECONDS,
    _decode,
    _item,
    _account_admission_key,
)
from aws_app.artifacts import SCHEMA as MEDIA_SCHEMA
from aws_app.handler import lambda_handler
from aws_app.reconcile import reconcile_due, lambda_handler as reconciliation_lambda_handler


class FakeAwsError(Exception):
    def __init__(self, code: str, reasons: list[dict] | None = None):
        super().__init__(code)
        self.response = {"Error": {"Code": code}, "CancellationReasons": reasons or []}


def _serialized(method):
    """Give the fake the same indivisible transaction boundary as DynamoDB."""
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return call


class MemoryDynamo:
    """Only the DynamoDB operations and atomic conditions used by this service."""

    def __init__(self):
        self._lock = RLock()
        self.accounts: dict[str, dict] = {}
        self.jobs: dict[str, dict] = {}
        self.admin_audits: dict[str, dict] = {}
        self.transactions: list[list[dict]] = []

    @_serialized
    def put_item(self, **kwargs):
        account = _decode(kwargs["Item"])
        uid = account["user_id"]
        if uid in self.accounts:
            raise FakeAwsError("ConditionalCheckFailedException")
        self.accounts[uid] = account

    @_serialized
    def get_item(self, **kwargs):
        field = "user_id" if "user_id" in kwargs["Key"] else "job_id"
        records = self.accounts if field == "user_id" else self.jobs
        key = kwargs["Key"][field]["S"]
        return {"Item": _item(records[key])} if key in records else {}

    @_serialized
    def query(self, **kwargs):
        values = kwargs["ExpressionAttributeValues"]
        if kwargs["IndexName"] == "user_id-created_at-index":
            if "FilterExpression" in kwargs:
                uid = values[":uid"]["S"]
                now = int(values[":now"]["N"])
                return {"Items": [
                    _item(job)
                    for job in self.jobs.values()
                    if job["user_id"] == uid
                    and job["status"] in ("uploading", "uploaded")
                    and job["expires_at"] < now
                ]}
            records = [job for job in self.jobs.values() if job["user_id"] == values[":partition"]["S"]] if ":partition" in values else []
        elif kwargs["IndexName"] == "admin_partition-created_at-index":
            records = [job for job in self.jobs.values() if job.get("admin_partition") == values[":partition"]["S"]]
        else:
            assert kwargs["IndexName"] == "status-expires_at-index"
            now = int(values[":now"]["N"])
            state = values[":state"]["S"]
            records = sorted(
                (job for job in self.jobs.values() if job["status"] == state and job["expires_at"] < now),
                key=lambda job: (job["expires_at"], job["job_id"]),
            )
            if kwargs.get("ExclusiveStartKey"):
                last = kwargs["ExclusiveStartKey"]
                marker = (int(last["expires_at"]["N"]), last["job_id"]["S"])
                records = [job for job in records if (job["expires_at"], job["job_id"]) > marker]
            limit = kwargs.get("Limit", len(records))
            page = records[:limit]
            result = {"Items": [_item(job) for job in page]}
            if len(records) > limit:
                result["LastEvaluatedKey"] = {"job_id": {"S": page[-1]["job_id"]}, "expires_at": {"N": str(page[-1]["expires_at"])}}
            return result
        records.sort(key=lambda job: (job["created_at"], job["job_id"]), reverse=not kwargs.get("ScanIndexForward", True))
        if kwargs.get("ExclusiveStartKey"):
            last = kwargs["ExclusiveStartKey"]
            marker = (last["created_at"]["S"], last["job_id"]["S"])
            records = [job for job in records if (job["created_at"], job["job_id"]) < marker]
        limit = kwargs.get("Limit", len(records))
        page = records[:limit]
        result = {"Items": [_item(job) for job in page]}
        if len(records) > limit:
            result["LastEvaluatedKey"] = {
                "job_id": {"S": page[-1]["job_id"]},
                "created_at": {"S": page[-1]["created_at"]},
                ("admin_partition" if kwargs["IndexName"].startswith("admin_partition") else "user_id"): {
                    "S": ("OPTED_IN" if kwargs["IndexName"].startswith("admin_partition") else page[-1]["user_id"])
                },
            }
        return result

    @staticmethod
    def _conditional_failure():
        raise FakeAwsError("TransactionCanceledException", [{"Code": "ConditionalCheckFailed"}])

    @_serialized
    def transact_write_items(self, **kwargs):
        accounts = copy.deepcopy(self.accounts)
        jobs = copy.deepcopy(self.jobs)
        admin_audits = copy.deepcopy(self.admin_audits)
        changes = kwargs["TransactItems"]
        for action in changes:
            if "ConditionCheck" in action:
                check = action["ConditionCheck"]
                record = jobs.get(check["Key"]["job_id"]["S"], {})
                now = int(check["ExpressionAttributeValues"][":now"]["N"])
                expiry_field = "report_expires_at" if "report_expires_at" in check["ConditionExpression"] else "video_expires_at"
                if (not record or record.get("allow_admin_review") is not True
                        or record.get("admin_partition") != "OPTED_IN"
                        or record.get("status") == "aborted"
                        or (expiry_field == "report_expires_at" and record.get("status") != "succeeded")
                        or record.get(expiry_field, 0) <= now):
                    self._conditional_failure()
                continue
            if "Put" in action:
                if action["Put"].get("TableName") == "audit":
                    entry = _decode(action["Put"]["Item"])
                    admin_audits[entry["audit_id"]] = entry
                    continue
                record = _decode(action["Put"]["Item"])
                if record["job_id"] in jobs:
                    self._conditional_failure()
                jobs[record["job_id"]] = record
                continue
            update = action["Update"]
            expression = update["UpdateExpression"]
            values = update["ExpressionAttributeValues"]
            if update["TableName"] == "users":
                user_id = update["Key"]["user_id"]["S"]
                if user_id.startswith("__strokesense_cpu_admissions__/"):
                    counter = accounts.setdefault(user_id, {"user_id": user_id, "cpu_job_count": 0})
                    if counter["cpu_job_count"] >= int(values[":limit"]["N"]):
                        self._conditional_failure()
                    counter["cpu_job_count"] += 1
                    continue
                account = accounts.get(user_id)
                if account is None:
                    self._conditional_failure()
                if expression == "SET free_weekly_anchor = :anchor":
                    if "free_weekly_anchor" in account:
                        self._conditional_failure()
                    account["free_weekly_anchor"] = int(values[":anchor"]["N"])
                    continue
                if ":quota_owner" in values:
                    if (account.get("quota_owner_id") != values[":quota_owner"]["S"]
                            or account.get("quota_policy") != values[":quota_policy"]["S"]
                            or account.get("quota_period_start") != int(values[":quota_period"]["N"])):
                        self._conditional_failure()
                amount = int(values[":amount"]["N"])
                is_free = "free_" in expression
                prefix = "free_" if is_free else "paid_credits_"
                available = prefix + ("available_bytes" if is_free else "available")
                reserved = prefix + ("reserved_bytes" if is_free else "reserved")
                used = prefix + ("used_bytes" if is_free else "used")
                if expression.startswith(f"SET {available}"):
                    if account[available] < amount:
                        self._conditional_failure()
                    account[available] -= amount
                    account[reserved] += amount
                elif f"{used} = {used} + :amount" in expression:
                    if account[reserved] < amount:
                        self._conditional_failure()
                    account[reserved] -= amount
                    account[used] += amount
                else:
                    if account[reserved] < amount:
                        self._conditional_failure()
                    account[reserved] -= amount
                    account[available] += amount
            else:
                job_id = update["Key"]["job_id"]["S"]
                record = jobs[job_id]
                if record["user_id"] != values[":uid"]["S"]:
                    self._conditional_failure()
                expected = [value["S"] for key, value in values.items() if key.startswith(":state")]
                if record["status"] not in expected:
                    self._conditional_failure()
                if "attribute_not_exists(free_quota_policy)" in update["ConditionExpression"]:
                    if "free_quota_policy" in record or "free_quota_period_start" in record:
                        self._conditional_failure()
                elif ":quota_policy" in values:
                    if record.get("free_quota_policy") != values[":quota_policy"]["S"]:
                        self._conditional_failure()
                    if (":quota_period" in values
                            and record.get("free_quota_period_start") != int(values[":quota_period"]["N"])):
                        self._conditional_failure()
                    if ("attribute_not_exists(free_quota_period_start)" in update["ConditionExpression"]
                            and "free_quota_period_start" in record):
                        self._conditional_failure()
                record["status"] = values[":next"]["S"]
                if ":day" in values:
                    record["admission_day"] = values[":day"]["S"]
                if ":month" in values:
                    record["admission_month"] = values[":month"]["S"]
                if ":admission_policy" in values:
                    record["admission_policy"] = values[":admission_policy"]["S"]
                    record["admission_scope"] = values[":admission_scope"]["S"]
                if ":ttl" in values:
                    record["ttl_epoch"] = int(values[":ttl"]["N"])
                if ":report_expires" in values:
                    record["report_expires_at"] = int(values[":report_expires"]["N"])
                for placeholder, value in values.items():
                    if placeholder.startswith(":timing_"):
                        record[placeholder[len(":timing_"):]] = int(value["N"])
        self.transactions.append(changes)
        self.accounts = accounts
        self.jobs = jobs
        self.admin_audits = admin_audits

    @_serialized
    def update_item(self, **kwargs):
        job_id = kwargs["Key"]["job_id"]["S"]
        job = self.jobs[job_id]
        values = kwargs["ExpressionAttributeValues"]
        if job["user_id"] != values[":uid"]["S"]:
            raise FakeAwsError("ConditionalCheckFailedException")
        expected = None
        if ":uploading" in values:
            expected = "uploading"
        elif ":submitting" in values and ":submitted" in values:
            expected = "submitting"
        elif ":submitting" in values:
            expected = "uploaded"
        elif ":uploaded" in values and ":updated" not in values:
            expected = "submitting"
        elif ":uploaded" in values:
            expected = "uploading"
        if expected and job["status"] != expected:
            raise FakeAwsError("ConditionalCheckFailedException")
        if ":upload_id" in values:
            job["s3_upload_id"] = values[":upload_id"]["S"]
        if ":uploaded" in values:
            job["status"] = "uploaded"
            if ":video_expiry" in values:
                job["video_expires_at"] = int(values[":video_expiry"]["N"])
            if ":updated" in values:
                job["uploaded_at"] = values[":updated"]["S"]
        if ":submitting" in values and ":submitted" not in values:
            job["status"] = "submitting"
        if ":submitted" in values:
            job["status"] = "submitted"
            job["batch_job_id"] = values[":batch_id"]["S"]
            job["submitted_at"] = values[":updated"]["S"]
        if ":consent" in values:
            job["allow_admin_review"] = values[":consent"]["BOOL"]
            job["admin_review_decided_at"] = values[":updated"]["S"]
            if job["allow_admin_review"]:
                job["admin_partition"] = "OPTED_IN"
            else:
                job.pop("admin_partition", None)


class FakeS3:
    def __init__(self):
        self.objects: dict[str, int] = {}
        self.object_bodies: dict[str, bytes] = {}
        self.completed: list[str] = []
        self.deleted: list[str] = []
        self.aborted: list[str] = []
        self.final_size: int = 100_000_000
        self.presigned_params: dict = {}
        self.presigned_calls: list[dict] = []

    def create_multipart_upload(self, **kwargs):
        return {"UploadId": "fake-upload-id"}

    def abort_multipart_upload(self, **kwargs):
        self.aborted.append(kwargs["Key"])

    def complete_multipart_upload(self, **kwargs):
        self.completed.append(kwargs["Key"])
        self.objects[kwargs["Key"]] = self.final_size

    def head_object(self, **kwargs):
        key = kwargs["Key"]
        if key not in self.objects:
            raise FakeAwsError("NoSuchKey")
        return {"ContentLength": self.objects[key]}

    def get_object(self, **kwargs):
        key = kwargs["Key"]
        if key not in self.object_bodies:
            raise FakeAwsError("NoSuchKey")
        value = self.object_bodies[key]
        return {"Body": io.BytesIO(value), "ContentLength": len(value)}

    def delete_object(self, **kwargs):
        key = kwargs["Key"]
        self.deleted.append(key)
        self.objects.pop(key, None)

    def generate_presigned_url(self, operation, **kwargs):
        self.presigned_params = kwargs["Params"]
        self.presigned_calls.append({"operation": operation, **kwargs})
        return f"https://signed.example.invalid/{operation}/{kwargs['Params']['Key']}"


class FakeBatch:
    status = "RUNNING"

    def submit_job(self, **kwargs):
        return {"jobId": "fake-batch-job"}

    def describe_jobs(self, **kwargs):
        return {"jobs": [{"status": self.status}]}


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.ddb = MemoryDynamo()
        self.s3 = FakeS3()
        self.batch = FakeBatch()
        self.now = 1_800_000_000
        self.cfg = Settings("video-bucket", "users", "jobs", batch_queue="cpu-queue", batch_definition="cpu-def")
        self.backend = AwsBackend(self.cfg, self.ddb, self.s3, self.batch, clock=lambda: self.now)
        self.free_body = {"content_type": "video/mp4", "size_bytes": 100_000_000, "tier": "free"}

    def _complete(self, video_id):
        record = self.ddb.jobs[video_id]
        count = record["part_count"]
        parts = [{"part_number": part, "etag": '"' + "a" * 32 + '"'} for part in range(1, count + 1)]
        return self.backend.complete_upload("alice", {"video_id": video_id, "parts": parts})

    def _succeeded(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(video)
        self.backend.submit_analysis("alice", {"video_id": video})
        self.batch.status = "SUCCEEDED"
        self.s3.objects[self.ddb.jobs[video]["report_key"]] = 2048
        self.backend.job_status("alice", video)
        return video

    def test_owner_artifact_gallery_presigns_only_fixed_job_prefix(self):
        video = self._succeeded()
        prefix = self.ddb.jobs[video]["report_key"].removesuffix("report.json")
        self.s3.object_bodies[prefix + "artifacts.json"] = json.dumps({
            "schema_version": MEDIA_SCHEMA, "video_available": True,
            "rowers": {"R1": {
                "snapshots": [{"label": "Catch reference", "time_seconds": 1.2, "filename": "seat_R1_catch.jpg"}],
                "mistake_sequences": [{"code": "early_body", "stroke": 2, "frames": [
                    {"label": "Before", "time_seconds": 1.1, "filename": "fault_1_early_body_before.jpg"},
                    {"label": "Flagged moment", "time_seconds": 1.3, "filename": "fault_1_early_body.jpg"},
                ]}],
            }},
        }).encode()
        for member in ("mallory", "bob"):
            with self.subTest(member=member), self.assertRaises(ApiError) as blocked:
                self.backend.report_artifacts(member, video)
            self.assertEqual(blocked.exception.status, 404)
        self.assertEqual(len(self.s3.presigned_calls), 0)

        response = self.backend.report_artifacts("alice", video)
        self.assertEqual(response["job_id"], video)
        self.assertEqual(response["expires_in"], 900)
        self.assertIn("/annotated.mp4", response["video_url"])
        self.assertEqual(len(response["rowers"]["R1"]["snapshots"]), 1)
        self.assertIn("/frames/fault_1_early_body.jpg", response["rowers"]["R1"]["mistake_sequences"][0]["frames"][1]["url"])
        self.assertEqual({url["Params"]["Key"] for url in self.s3.presigned_calls}, {
            prefix + "annotated.mp4", prefix + "frames/seat_R1_catch.jpg",
            prefix + "frames/fault_1_early_body_before.jpg", prefix + "frames/fault_1_early_body.jpg",
        })

        self.now += 72 * 3600 - 40
        self.assertEqual(self.backend.report_artifacts("alice", video)["expires_in"], 40)
        self.now += 41
        with self.assertRaises(ApiError) as expired:
            self.backend.report_artifacts("alice", video)
        self.assertEqual(expired.exception.status, 410)

    def test_legacy_reports_have_empty_media_without_exposing_other_objects(self):
        video = self._succeeded()
        result = self.backend.report_artifacts("alice", video)
        self.assertIsNone(result["video_url"])
        self.assertEqual(result["rowers"], {})
        self.assertEqual(self.s3.presigned_calls, [])

    def test_malicious_artifact_manifest_cannot_presign_foreign_keys(self):
        video = self._succeeded()
        prefix = self.ddb.jobs[video]["report_key"].removesuffix("report.json")
        self.s3.object_bodies[prefix + "artifacts.json"] = json.dumps({
            "schema_version": MEDIA_SCHEMA, "video_available": True,
            "rowers": {"R1": {"snapshots": [
                {"label": "Catch reference", "time_seconds": 1.0, "filename": "../../mallory/private.jpg"},
            ], "mistake_sequences": []}},
        }).encode()
        with self.assertRaises(ApiError) as invalid:
            self.backend.report_artifacts("alice", video)
        self.assertEqual((invalid.exception.status, invalid.exception.code), (503, "media_unavailable"))
        self.assertEqual(self.s3.presigned_calls, [])

    def test_atomic_lifetime_quota_and_abort_refund(self):
        ids = [self.backend.start_upload("alice", self.free_body)["video_id"] for _ in range(3)]
        account = self.ddb.accounts["alice"]
        self.assertEqual((account["free_available_bytes"], account["free_reserved_bytes"], account["free_used_bytes"]), (0, 300_000_000, 0))
        with self.assertRaises(ApiError) as blocked:
            self.backend.start_upload("alice", self.free_body)
        self.assertEqual(blocked.exception.code, "free_quota_exhausted")
        self.assertEqual(len(self.ddb.jobs), 3)  # Put and quota update share transaction.
        self.backend.abort_upload("alice", {"video_id": ids[0]})
        self.backend.abort_upload("alice", {"video_id": ids[0]})  # idempotent
        self.assertEqual(account["free_reserved_bytes"], 300_000_000)  # Snapshot prior to transaction.
        self.assertEqual(self.ddb.accounts["alice"]["free_available_bytes"], 100_000_000)
        self.backend.start_upload("alice", self.free_body)
        self.assertEqual(self.ddb.accounts["alice"]["free_available_bytes"], 0)

    def test_unconfigured_paid_fails_closed_and_server_side_credits(self):
        with self.assertRaises(ApiError) as denied:
            self.backend.start_upload("alice", {"content_type": "video/mp4", "size_bytes": 1, "tier": "paid"})
        self.assertEqual(denied.exception.code, "billing_not_configured")
        paid = AwsBackend(Settings("video-bucket", "users", "jobs", paid_billing_enabled=True, paid_cpu_enabled=True), self.ddb, self.s3, clock=lambda: self.now)
        paid._account("alice")
        self.ddb.accounts["alice"]["paid_credits_available"] = 1  # Simulate future verified webhook.
        video = paid.start_upload("alice", {"content_type": "video/mp4", "size_bytes": 750_000_000, "tier": "paid"})
        self.assertEqual(self.ddb.accounts["alice"]["paid_credits_reserved"], 1)
        self.assertEqual(video["part_count"], 90)
        with self.assertRaises(ApiError) as insufficient:
            paid.start_upload("alice", {"content_type": "video/mp4", "size_bytes": 1, "tier": "paid"})
        self.assertEqual(insufficient.exception.code, "paid_credits_exhausted")
        with self.assertRaises(ApiError) as too_large:
            paid.start_upload("alice", {"content_type": "video/mp4", "size_bytes": 750_000_001, "tier": "paid"})
        self.assertEqual(too_large.exception.status, 413)

    def test_free_per_video_limit_is_decimal_100mb(self):
        for size in (100_000_001, -1, "100000000", True, 0):
            with self.subTest(size=size), self.assertRaises(ApiError):
                self.backend.start_upload("alice", {**self.free_body, "size_bytes": size})

    def test_other_user_cannot_presign_complete_abort_or_view(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        operations = [
            lambda: self.backend.presign_part("mallory", {"video_id": video, "part_number": 1}),
            lambda: self.backend.complete_upload("mallory", {"video_id": video, "parts": []}),
            lambda: self.backend.abort_upload("mallory", {"video_id": video}),
            lambda: self.backend.job_status("mallory", video),
            lambda: self.backend.report_url("mallory", video),
        ]
        for operation in operations:
            with self.assertRaises(ApiError) as denied:
                operation()
            self.assertEqual(denied.exception.status, 404)

    def test_multipart_parts_are_bounded_and_completion_size_verified(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        url = self.backend.presign_part("alice", {"video_id": video, "part_number": 1})
        self.assertIn("/upload_part/", url["url"])
        self.assertEqual(url["required_size_bytes"], 8 * 1024 * 1024)
        self.assertEqual(self.s3.presigned_params["ContentLength"], 8 * 1024 * 1024)
        self.assertEqual(
            self.backend.presign_part("alice", {"video_id": video, "part_number": 12})["required_size_bytes"],
            100_000_000 - 11 * 8 * 1024 * 1024,
        )
        with self.assertRaises(ApiError):
            self.backend.presign_part("alice", {"video_id": video, "part_number": 999})
        self.s3.final_size = 99_999_999
        with self.assertRaises(ApiError) as mismatch:
            self._complete(video)
        self.assertEqual(mismatch.exception.code, "upload_size_mismatch")
        self.assertEqual(self.ddb.jobs[video]["status"], "aborted")
        self.assertEqual(self.ddb.accounts["alice"]["free_available_bytes"], 300_000_000)
        self.assertTrue(self.s3.deleted)

    def test_stale_incomplete_upload_refunds_on_next_request(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self.now += UPLOAD_TTL_SECONDS + 1
        self.backend.start_upload("alice", self.free_body)
        self.assertEqual(self.ddb.jobs[old]["status"], "aborted")
        self.assertEqual(self.ddb.accounts["alice"]["free_reserved_bytes"], 100_000_000)

    def test_stale_completed_upload_without_analysis_refunds(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(old)
        self.now += UPLOAD_TTL_SECONDS + 1
        self.backend.start_upload("alice", self.free_body)
        self.assertEqual(self.ddb.jobs[old]["status"], "aborted")
        self.assertIn(self.ddb.jobs[old]["s3_key"], self.s3.deleted)
        self.assertEqual(self.ddb.accounts["alice"]["free_available_bytes"], 200_000_000)

    def test_success_charges_only_after_report_and_enforces_expiry(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(video)
        submitted = self.backend.submit_analysis("alice", {"video_id": video})
        self.assertEqual(submitted["status"], "submitted")
        self.assertEqual(self.ddb.accounts["alice"]["free_used_bytes"], 0)
        self.assertEqual(self.backend.job_status("alice", video)["status"], "running")
        self.batch.status = "SUCCEEDED"
        self.s3.objects[self.ddb.jobs[video]["report_key"]] = 1280
        self.assertEqual(self.backend.job_status("alice", video)["status"], "succeeded")
        self.assertEqual(self.backend.job_status("alice", video)["status"], "succeeded")  # no double-consume
        self.assertEqual(self.ddb.accounts["alice"]["free_used_bytes"], 100_000_000)
        self.assertEqual(self.ddb.accounts["alice"]["free_reserved_bytes"], 0)
        self.assertIn("/get_object/", self.backend.report_url("alice", video)["download_url"])
        self.now += 72 * 3600 + 1
        with self.assertRaises(ApiError) as expired:
            self.backend.report_url("alice", video)
        self.assertEqual(expired.exception.status, 410)

    def test_account_daily_limit_admits_fifteen_and_blocks_sixteenth_without_batch_cost(self):
        self.s3.final_size = 1_000_000
        test_body = {**self.free_body, "size_bytes": 1_000_000}
        # Sixteen uploads can legitimately start while account capacity is still
        # available. The submit transaction must arbitrate the final slot.
        videos = []
        for _ in range(16):
            video = self.backend.start_upload("alice", test_body)["video_id"]
            self._complete(video)
            videos.append(video)
        for video in videos[:15]:
            self.backend.submit_analysis("alice", {"video_id": video})
        counters = [v for k, v in self.ddb.accounts.items() if k.startswith("__strokesense_cpu_admissions__/")]
        self.assertEqual(len(counters), 2)
        self.assertEqual([v["cpu_job_count"] for v in counters], [15, 15])

        video = videos[-1]
        with patch.object(self.batch, "submit_job", wraps=self.batch.submit_job) as submit:
            with self.assertRaises(ApiError) as denied:
                self.backend.submit_analysis("alice", {"video_id": video})
        self.assertEqual((denied.exception.status, denied.exception.code), (429, "account_analysis_limit_reached"))
        submit.assert_not_called()
        self.assertEqual(self.ddb.jobs[video]["status"], "uploaded")
        self.assertTrue(all(v["cpu_job_count"] == 15 for v in counters))

        # Once the full cap is known, do not create another upload or reserve
        # any bytes, even when the caller bypasses the website's disabled CTA.
        before = copy.deepcopy((self.ddb.accounts, self.ddb.jobs, self.ddb.transactions))
        with patch.object(self.s3, "create_multipart_upload") as create, \
                patch.object(self.s3, "generate_presigned_url") as presign, \
                patch.object(self.batch, "submit_job") as submit:
            with self.assertRaises(ApiError) as denied:
                self.backend.start_upload("alice", {**test_body, "filename": "a-different-name.mp4"})
        self.assertEqual((denied.exception.status, denied.exception.code), (429, "account_analysis_limit_reached"))
        self.assertEqual(before, (self.ddb.accounts, self.ddb.jobs, self.ddb.transactions))
        create.assert_not_called()
        presign.assert_not_called()
        submit.assert_not_called()

        # Another account gets its own fifteen slots even though Alice is full.
        bob_video = self.backend.start_upload("bob", test_body)["video_id"]
        record = self.ddb.jobs[bob_video]
        self.backend.complete_upload("bob", {"video_id": bob_video, "parts": [
            {"part_number": part, "etag": '"' + "a" * 32 + '"'} for part in range(1, record["part_count"] + 1)
        ]})
        self.backend.submit_analysis("bob", {"video_id": bob_video})
        self.assertEqual(self.backend.account_status("bob")["admission"]["daily"]["remaining"], 14)
        self.assertEqual(self.backend.account_status("alice")["admission"]["daily"]["remaining"], 0)

    def test_admitted_job_can_finish_when_account_submission_and_free_limits_are_full(self):
        self.backend = AwsBackend(
            Settings("video-bucket", "users", "jobs", batch_queue="cpu-queue", batch_definition="cpu-def",
                     cpu_global_daily_limit=3, cpu_global_monthly_limit=3),
            self.ddb, self.s3, self.batch, clock=lambda: self.now,
        )
        videos = []
        for _ in range(3):
            video = self.backend.start_upload("alice", self.free_body)["video_id"]
            self._complete(video)
            self.backend.submit_analysis("alice", {"video_id": video})
            videos.append(video)
        account = self.backend.account_status("alice")
        self.assertEqual(account["allowance"]["remaining_bytes"], 0)
        self.assertFalse(account["admission"]["allowed"])

        # Admission governs a new attempt, not an analysis already admitted.
        video = videos[0]
        self.assertEqual(self.backend.job_status("alice", video)["status"], "running")
        self.batch.status = "SUCCEEDED"
        self.s3.objects[self.ddb.jobs[video]["report_key"]] = 1024
        self.assertEqual(self.backend.job_status("alice", video)["status"], "succeeded")
        self.assertIn("/get_object/", self.backend.report_url("alice", video)["download_url"])
        account = self.backend.account_status("alice")
        self.assertEqual(account["allowance"]["remaining_bytes"], 0)
        self.assertEqual(account["allowance"]["used_bytes"], 100_000_000)
        self.assertEqual(account["allowance"]["reserved_bytes"], 200_000_000)
        self.assertFalse(account["admission"]["allowed"])

    def test_account_monthly_limit_persists_across_day_rollover_then_resets(self):
        self.now = int(datetime(2026, 11, 19, 12, tzinfo=timezone.utc).timestamp())
        self.s3.final_size = 1_000_000
        self.backend = AwsBackend(
            Settings("video-bucket", "users", "jobs", batch_queue="cpu-queue", batch_definition="cpu-def",
                     cpu_global_daily_limit=3, cpu_global_monthly_limit=2),
            self.ddb, self.s3, self.batch, clock=lambda: self.now,
        )
        test_body = {**self.free_body, "size_bytes": 1_000_000}

        def submit():
            video = self.backend.start_upload("alice", test_body)["video_id"]
            self._complete(video)
            self.backend.submit_analysis("alice", {"video_id": video})

        submit()
        self.now += 86400
        submit()
        self.now += 86400
        with self.assertRaises(ApiError) as denied:
            submit()
        self.assertEqual(denied.exception.code, "account_analysis_limit_reached")
        self.assertTrue(self.backend.account_status("bob")["admission"]["allowed"])
        self.now = int(datetime(2026, 12, 1, 12, tzinfo=timezone.utc).timestamp())
        submit()
        self.assertEqual(self.ddb.accounts[_account_admission_key("alice", "month/2026-11")]["cpu_job_count"], 2)
        self.assertEqual(self.ddb.accounts[_account_admission_key("alice", "month/2026-12")]["cpu_job_count"], 1)

    def test_ambiguous_batch_error_holds_job_and_single_admission_slot(self):
        self.s3.final_size = 1_000_000
        video = self.backend.start_upload("alice", {**self.free_body, "size_bytes": 1_000_000})["video_id"]
        self._complete(video)
        with patch.object(self.batch, "submit_job", side_effect=TimeoutError("network timeout")) as submit:
            with patch("aws_app.core.LOGGER.exception"):
                with self.assertRaises(ApiError) as uncertain:
                    self.backend.submit_analysis("alice", {"video_id": video})
            with self.assertRaises(ApiError) as repeated:
                self.backend.submit_analysis("alice", {"video_id": video})
        self.assertEqual(uncertain.exception.code, "submission_uncertain")
        self.assertEqual(repeated.exception.code, "invalid_state")
        self.assertEqual(self.ddb.jobs[video]["status"], "submitting")
        self.assertEqual(submit.call_count, 1)
        counters = [v["cpu_job_count"] for k, v in self.ddb.accounts.items()
                    if k.startswith("__strokesense_cpu_admissions__/")]
        self.assertEqual(counters, [1, 1])

    def test_missing_report_after_batch_success_refunds_as_failure(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(video)
        self.backend.submit_analysis("alice", {"video_id": video})
        self.batch.status = "SUCCEEDED"
        self.assertEqual(self.backend.job_status("alice", video)["status"], "failed")
        self.assertEqual(self.ddb.accounts["alice"]["free_available_bytes"], 300_000_000)

    def test_temporary_s3_error_does_not_refund_successful_batch(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(video)
        self.backend.submit_analysis("alice", {"video_id": video})
        self.batch.status = "SUCCEEDED"
        with patch.object(self.s3, "head_object", side_effect=FakeAwsError("ServiceUnavailable")):
            with self.assertRaises(FakeAwsError):
                self.backend.job_status("alice", video)
        self.assertEqual(self.ddb.jobs[video]["status"], "submitted")
        self.assertEqual(self.ddb.accounts["alice"]["free_reserved_bytes"], 100_000_000)

    def test_batch_failure_refunds_quota_once(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(video)
        self.backend.submit_analysis("alice", {"video_id": video})
        self.batch.status = "FAILED"
        self.assertEqual(self.backend.job_status("alice", video)["status"], "failed")
        self.assertEqual(self.backend.job_status("alice", video)["status"], "failed")
        self.assertEqual(self.ddb.accounts["alice"]["free_available_bytes"], 300_000_000)

    def test_terminal_records_have_ttl_pending_records_do_not(self):
        uploading = self.backend.start_upload("alice", self.free_body)["video_id"]
        self.assertNotIn("ttl_epoch", self.ddb.jobs[uploading])
        self.backend.abort_upload("alice", {"video_id": uploading})
        self.assertGreater(self.ddb.jobs[uploading]["ttl_epoch"], self.now)
        succeeded = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(succeeded)
        self.backend.submit_analysis("alice", {"video_id": succeeded})
        self.batch.status = "SUCCEEDED"
        self.s3.objects[self.ddb.jobs[succeeded]["report_key"]] = 1024
        self.backend.job_status("alice", succeeded)
        self.assertGreater(self.ddb.jobs[succeeded]["ttl_epoch"], self.ddb.jobs[succeeded]["report_expires_at"])


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        BackendTests.setUp(self)

    def _complete(self, video_id):
        return BackendTests._complete(self, video_id)

    def test_background_refunds_abandoned_upload_without_polling(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self.now += UPLOAD_TTL_SECONDS + 1
        first = reconcile_due(self.backend)
        self.assertEqual(first["aborted"], 1)
        self.assertEqual(self.ddb.jobs[old]["status"], "aborted")
        self.assertEqual(self.ddb.accounts["alice"]["free_available_bytes"], 300_000_000)
        second = reconcile_due(self.backend)
        self.assertEqual(second["aborted"], 0)

    def test_background_refunds_uploaded_clip_without_analysis(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(old)
        self.now += UPLOAD_TTL_SECONDS + 1
        result = reconcile_due(self.backend)
        self.assertEqual(result["aborted"], 1)
        self.assertEqual(self.ddb.jobs[old]["status"], "aborted")
        self.assertIn(self.ddb.jobs[old]["s3_key"], self.s3.deleted)

    def test_background_refunds_failed_batch_without_browser_poll(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(old)
        self.backend.submit_analysis("alice", {"video_id": old})
        self.batch.status = "FAILED"
        self.now += UPLOAD_TTL_SECONDS + 1
        result = reconcile_due(self.backend)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(self.ddb.jobs[old]["status"], "failed")
        self.assertEqual(self.ddb.accounts["alice"]["free_available_bytes"], 300_000_000)
        self.assertEqual(reconcile_due(self.backend)["failed"], 0)

    def test_background_alarms_on_submitted_job_batch_no_longer_knows(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(old)
        self.backend.submit_analysis("alice", {"video_id": old})
        self.batch.describe_jobs = lambda **kwargs: {"jobs": []}
        self.now += UPLOAD_TTL_SECONDS + 1
        # Fresh submissions may briefly be missing from DescribeJobs.
        with patch("aws_app.reconcile.datetime") as clock:
            clock.fromisoformat.return_value = datetime.fromtimestamp(self.now - 60, timezone.utc)
            fresh = reconcile_due(self.backend)
        self.assertEqual((fresh["pending"], fresh["manual_review"]), (1, 0))
        stale = reconcile_due(self.backend)
        self.assertEqual((stale["pending"], stale["manual_review"]), (0, 1))
        self.assertEqual(self.ddb.jobs[old]["status"], "submitted", "never guessed as failed or succeeded")

    def test_report_and_video_expiry_never_outlive_s3_object_age(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        started = self.now
        self.now += 600  # the upload takes ten minutes
        original_head = self.s3.head_object
        created = {}

        def head(**kwargs):
            result = dict(original_head(**kwargs))
            if kwargs["Key"] in created:
                result["LastModified"] = datetime.fromtimestamp(created[kwargs["Key"]], timezone.utc)
            return result

        self.s3.head_object = head
        created[self.ddb.jobs[video]["s3_key"]] = started  # S3 dates multipart objects from initiation
        self._complete(video)
        self.assertEqual(self.ddb.jobs[video]["video_expires_at"], started + self.cfg.raw_upload_ttl_seconds)
        self.backend.submit_analysis("alice", {"video_id": video})
        report_key = self.ddb.jobs[video]["report_key"]
        self.s3.objects[report_key] = 1024
        written = self.now + 300
        created[report_key] = written
        self.batch.status = "SUCCEEDED"
        self.now = written + 15 * 60  # settled by the reconciler fifteen minutes later
        self.now += UPLOAD_TTL_SECONDS
        reconcile_due(self.backend)
        self.assertEqual(self.ddb.jobs[video]["status"], "succeeded")
        self.assertEqual(self.ddb.jobs[video]["report_expires_at"], written + self.cfg.free_report_ttl)

    def test_missing_object_timestamps_fall_back_to_settlement_time(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(video)
        self.assertEqual(self.ddb.jobs[video]["video_expires_at"], self.now + self.cfg.raw_upload_ttl_seconds)
        self.backend.submit_analysis("alice", {"video_id": video})
        self.s3.objects[self.ddb.jobs[video]["report_key"]] = 1024
        self.batch.status = "SUCCEEDED"
        self.assertEqual(self.backend.job_status("alice", video)["status"], "succeeded")
        self.assertEqual(self.ddb.jobs[video]["report_expires_at"], self.now + self.cfg.free_report_ttl)

    def test_background_consumes_only_verified_success(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(old)
        self.backend.submit_analysis("alice", {"video_id": old})
        self.s3.objects[self.ddb.jobs[old]["report_key"]] = 1024
        self.batch.status = "SUCCEEDED"
        self.now += UPLOAD_TTL_SECONDS + 1
        result = reconcile_due(self.backend)
        self.assertEqual(result["succeeded"], 1)
        self.assertEqual(self.ddb.accounts["alice"]["free_used_bytes"], 100_000_000)

    def test_background_does_not_refund_running_batch(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(old)
        self.backend.submit_analysis("alice", {"video_id": old})
        self.batch.status = "RUNNING"
        self.now += UPLOAD_TTL_SECONDS + 1
        result = reconcile_due(self.backend)
        self.assertEqual(result["pending"], 1)
        self.assertEqual(self.ddb.jobs[old]["status"], "submitted")
        self.assertEqual(self.ddb.accounts["alice"]["free_reserved_bytes"], 100_000_000)

    def test_background_preserves_ambiguous_submit(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(old)
        self.ddb.jobs[old]["status"] = "submitting"
        self.now += UPLOAD_TTL_SECONDS + 1
        with patch("aws_app.reconcile.LOGGER.warning"):
            result = reconcile_due(self.backend)
        self.assertEqual(result["manual_review"], 1)
        self.assertEqual(self.ddb.accounts["alice"]["free_reserved_bytes"], 100_000_000)

    def test_background_preserves_submitted_record_without_batch_id(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(old)
        self.ddb.jobs[old]["status"] = "submitted"
        self.now += UPLOAD_TTL_SECONDS + 1
        with patch("aws_app.reconcile.LOGGER.warning"):
            result = reconcile_due(self.backend)
        self.assertEqual(result["manual_review"], 1)
        self.assertEqual(self.ddb.accounts["alice"]["free_reserved_bytes"], 100_000_000)

    def test_background_transient_head_failure_keeps_reservation(self):
        old = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(old)
        self.backend.submit_analysis("alice", {"video_id": old})
        self.batch.status = "SUCCEEDED"
        self.now += UPLOAD_TTL_SECONDS + 1
        with patch.object(self.s3, "head_object", side_effect=FakeAwsError("ServiceUnavailable")):
            with patch("aws_app.reconcile.LOGGER.exception"):
                result = reconcile_due(self.backend)
        self.assertEqual(result["errors"], 1)
        self.assertEqual(self.ddb.jobs[old]["status"], "submitted")
        self.assertEqual(self.ddb.accounts["alice"]["free_reserved_bytes"], 100_000_000)

    def test_background_limits_each_state_batch(self):
        for _ in range(3):
            self.backend.start_upload("alice", self.free_body)
        self.now += UPLOAD_TTL_SECONDS + 1
        result = reconcile_due(self.backend, per_state_limit=2)
        self.assertEqual(result["aborted"], 2)
        self.assertEqual(result["truncated_states"], 1)
        second = reconcile_due(self.backend, per_state_limit=2)
        self.assertEqual(second["aborted"], 1)

    def test_reconcile_lambda_rejects_untrusted_direct_invocation(self):
        with self.assertRaises(ValueError):
            reconciliation_lambda_handler({}, None)

    def test_abort_race_with_submit_does_not_claim_quota_refund(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(video)

        def competing_submit(**_kwargs):
            self.ddb.jobs[video]["status"] = "submitting"
            raise FakeAwsError("TransactionCanceledException", [{"Code": "ConditionalCheckFailed"}])

        with patch.object(self.ddb, "transact_write_items", side_effect=competing_submit):
            with self.assertRaises(ApiError) as race:
                self.backend.abort_upload("alice", {"video_id": video})
        self.assertEqual(race.exception.status, 409)
        self.assertEqual(self.ddb.jobs[video]["status"], "submitting")

    def test_losing_settlement_race_does_not_report_opposite_outcome(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(video)
        self.backend.submit_analysis("alice", {"video_id": video})

        def competing_failure(**_kwargs):
            self.ddb.jobs[video]["status"] = "failed"
            raise FakeAwsError("TransactionCanceledException", [{"Code": "ConditionalCheckFailed"}])

        with patch.object(self.ddb, "transact_write_items", side_effect=competing_failure):
            with self.assertRaises(ApiError) as race:
                self.backend._settle(self.ddb.jobs[video], succeeded=True)
        self.assertEqual(race.exception.status, 409)
        self.assertEqual(race.exception.code, "job_changed")

    def test_completion_race_with_abort_cleans_up_completed_object(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        real_update = self.ddb.update_item

        def abort_while_completing(**kwargs):
            if "SET #state = :uploaded" in kwargs["UpdateExpression"]:
                self.ddb.jobs[video]["status"] = "aborted"
                raise FakeAwsError("ConditionalCheckFailedException")
            return real_update(**kwargs)

        with patch.object(self.ddb, "update_item", side_effect=abort_while_completing):
            with self.assertRaises(ApiError) as race:
                self._complete(video)
        self.assertEqual(race.exception.code, "upload_changed")
        self.assertIn(self.ddb.jobs[video]["s3_key"], self.s3.deleted)

    def test_compute_unconfigured_never_submits(self):
        video = self.backend.start_upload("alice", self.free_body)["video_id"]
        self._complete(video)
        backend = AwsBackend(Settings("video-bucket", "users", "jobs"), self.ddb, self.s3, clock=lambda: self.now)
        with self.assertRaises(ApiError) as missing:
            backend.submit_analysis("alice", {"video_id": video})
        self.assertEqual(missing.exception.code, "compute_not_configured")
        self.assertEqual(self.ddb.jobs[video]["status"], "uploaded")


class HandlerTests(unittest.TestCase):
    def event(self, path="/uploads/start", method="POST", user="alice", body=None):
        return {
            "version": "2.0",
            "rawPath": path,
            "requestContext": {
                "http": {"method": method},
                "authorizer": {"jwt": {"claims": {"sub": user}}} if user is not None else {},
            },
            "body": json.dumps(body or {}),
        }

    def test_missing_gateway_jwt_claims_denied(self):
        with patch("aws_app.handler._build_service") as make:
            result = lambda_handler(self.event(user=None), None)
        self.assertEqual(result["statusCode"], 401)
        make.assert_not_called()

    def test_health_needs_no_credentials_and_does_not_connect_to_aws(self):
        with patch.dict(os.environ, {"S3_BUCKET": "media", "USERS_TABLE": "users", "JOBS_TABLE": "jobs"}, clear=True), \
                patch("aws_app.handler._build_service") as make:
            result = lambda_handler(self.event(path="/health", method="GET", user=None), None)
        self.assertEqual(result["statusCode"], 200)
        self.assertEqual(json.loads(result["body"])["free_allowance"]["policy_version"], "lifetime-v1")
        make.assert_not_called()

    def test_route_passes_authorizer_subject_not_user_body(self):
        with patch("aws_app.handler._build_service") as make:
            make.return_value.start_upload.return_value = {"video_id": "good"}
            result = lambda_handler(self.event(body={"user_id": "mallory", "size_bytes": 2}), None)
        self.assertEqual(result["statusCode"], 201)
        make.return_value.start_upload.assert_called_once_with("alice", {"user_id": "mallory", "size_bytes": 2})

    def test_artifact_endpoint_is_authenticated_and_passes_only_job_id(self):
        job_id = "a" * 32
        path = f"/reports/{job_id}/artifacts"
        with patch("aws_app.handler._build_service") as make:
            denied = lambda_handler(self.event(path=path, method="GET", user=None), None)
        self.assertEqual(denied["statusCode"], 401)
        make.assert_not_called()
        with patch("aws_app.handler._build_service") as make:
            make.return_value.report_artifacts.return_value = {"video_url": None, "rowers": {}}
            allowed = lambda_handler(self.event(path=path, method="GET"), None)
        self.assertEqual(allowed["statusCode"], 200)
        make.return_value.report_artifacts.assert_called_once_with("alice", job_id)

    def test_invalid_body_is_rejected(self):
        event = self.event()
        event["body"] = "not JSON"
        with patch("aws_app.handler._build_service"):
            result = lambda_handler(event, None)
        self.assertEqual(result["statusCode"], 400)


if __name__ == "__main__":
    unittest.main()
