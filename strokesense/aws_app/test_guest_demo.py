"""Offline guest admission, independent results and retry isolation."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from aws_app import guest_demo as guest
from aws_app.core import ApiError, _decode
from aws_app.handler import lambda_handler


class ConditionalFailure(Exception):
    response = {"Error": {"Code": "TransactionCanceledException"},
                "CancellationReasons": [{"Code": "ConditionalCheckFailed"}]}


A, B, C = ("a" * 64, "b" * 64, "c" * 64)


class GuestTests(unittest.TestCase):
    def setUp(self):
        self.service = MagicMock()
        self.service._now.return_value = 1796083200
        self.service.cfg.free_allowance_mode = "per_video"
        self.service.cfg.free_video_bytes = 100_000_000
        self.service.cfg.raw_upload_ttl_seconds = 86400
        self.service.cfg.bucket = "test"
        self.service.cfg.jobs_table = "jobs"
        self.service.cfg.users_table = "users"
        self.service.cfg.batch_queue = "queue"
        self.service.cfg.batch_definition = "definition"
        self.service.batch = MagicMock()
        enabled = patch.object(guest, "_enabled", return_value=True)
        enabled.start()
        self.addCleanup(enabled.stop)
        sample = patch.object(guest, "_sample_bytes", return_value=b"sample")
        sample.start()
        self.addCleanup(sample.stop)
        self.records, self.counts, self.lock = {}, {}, Lock()
        self.service._record.side_effect = self.read
        self.service.ddb.transact_write_items.side_effect = self.reserve
        self.service.ddb.update_item.side_effect = self.uploaded
        self.service.submit_analysis.side_effect = self.submit
        self.service.job_status.side_effect = lambda owner, job: {"status": self.read(job, owner)["status"]}

    def read(self, job, owner):
        with self.lock:
            if job not in self.records or self.records[job]["user_id"] != owner:
                raise ApiError(404, "not_found", "Not found")
            return dict(self.records[job])

    def reserve(self, **kwargs):
        with self.lock:
            actions = kwargs["TransactItems"]
            assert len(actions) == 3
            record = _decode(actions[-1]["Put"]["Item"])
            assert actions[-1]["Put"]["ConditionExpression"] == "attribute_not_exists(job_id)"
            counters = [(a["Update"]["Key"]["user_id"]["S"],
                         int(a["Update"]["ExpressionAttributeValues"][":limit"]["N"])) for a in actions[:2]]
            for action in actions[:2]:
                assert action["Update"]["ConditionExpression"] == "attribute_not_exists(#count) OR #count < :limit"
            if record["job_id"] in self.records or any(self.counts.get(k, 0) >= limit for k, limit in counters):
                raise ConditionalFailure()
            self.records[record["job_id"]] = dict(record)
            for key, _ in counters:
                self.counts[key] = self.counts.get(key, 0) + 1

    def uploaded(self, **kwargs):
        with self.lock:
            self.records[kwargs["Key"]["job_id"]["S"]]["status"] = "uploaded"

    def submit(self, owner, body):
        with self.lock:
            record = self.records[body["video_id"]]
            assert record["user_id"] == owner
            if record["status"] != "uploaded":
                raise ApiError(409, "invalid_state", "Already submitted")
            record["status"] = "submitted"
            return {"status": "submitted"}

    def start(self, token):
        return guest.sample_demo(self.service, token=token, start=True)

    def test_health_has_no_visitor_report_or_writes(self):
        result = guest.sample_demo(self.service)
        self.assertEqual(result["mode"], guest.GUEST_MODE)
        self.assertEqual(result["status"], "ready")
        self.service._record.assert_not_called()
        self.service.submit_analysis.assert_not_called()
        self.service.s3.put_object.assert_not_called()

    def test_two_visitors_get_two_jobs_and_retries_do_not_duplicate(self):
        first, second = self.start(A), self.start(B)
        self.assertNotEqual(first["job_id"], second["job_id"])
        for _ in range(5):
            self.assertEqual(self.start(A), first)
            self.assertEqual(guest.sample_demo(self.service, token=B), second)
        self.assertEqual(len(self.records), 2)
        self.assertEqual(self.service.s3.put_object.call_count, 2)
        self.assertEqual(self.service.submit_analysis.call_count, 2)
        self.assertEqual(sorted(self.counts.values()), [2, 2])
        for token, result in ((A, first), (B, second)):
            record = self.records[result["job_id"]]
            self.assertEqual(record["user_id"], guest._identity(token)[0])
            self.assertNotIn(token, str(record))
            self.assertEqual(record["free_quota_policy"], "per-video-v1")
            self.assertFalse(record["allow_admin_review"])
            self.assertEqual(record["compute_mode"], "standard")

    def test_concurrent_same_token_reserves_one_job_and_other_tokens_are_bounded(self):
        with patch.object(guest, "GUEST_DAILY_LIMIT", 2), ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.start(A), range(8)))
            self.assertEqual(len({r["job_id"] for r in results}), 1)
            self.assertEqual(self.service.s3.put_object.call_count, 1)
            self.assertEqual(sorted(self.counts.values()), [1, 1])
            self.start(B)
            with self.assertRaises(ApiError) as denied:
                self.start(C)
        self.assertEqual(denied.exception.status, 429)
        self.assertEqual(self.service.s3.put_object.call_count, 2)
        self.assertEqual(self.service.submit_analysis.call_count, 2)

    def test_monthly_limit_after_day_rollover(self):
        with patch.object(guest, "GUEST_MONTHLY_LIMIT", 1):
            first = self.start(A)
            self.service._now.return_value += 86400
            with self.assertRaises(ApiError) as denied:
                self.start(B)
            self.assertEqual(denied.exception.status, 429)
            self.assertEqual(self.start(A)["job_id"], first["job_id"])
        self.assertEqual(self.service.s3.put_object.call_count, 1)

    def test_reports_are_isolated_and_fixed_keys_required(self):
        first, second = self.start(A), self.start(B)
        job = first["job_id"]
        owner = guest._identity(A)[0]
        self.records[job]["status"] = "succeeded"
        self.service.report_url.return_value = {"download_url": "https://sample"}
        self.service.report_artifacts.return_value = {"video_url": "https://video"}
        self.assertEqual(guest.sample_demo(self.service, token=A)["report_url"], "https://sample")
        self.assertNotIn("report_url", guest.sample_demo(self.service, token=B))
        self.assertNotIn("report_url", guest.sample_demo(self.service))
        self.assertEqual(guest.sample_demo(self.service, token=C)["status"], "ready")
        self.service.report_url.assert_called_once_with(owner, job)
        self.records[job]["report_key"] = "reports/free/other/private/report.json"
        with self.assertRaises(ApiError):
            guest.sample_demo(self.service, token=A)
        self.assertEqual(second["status"], "submitted")
        self.assertEqual(lambda_handler({"rawPath": "/reports/" + job,
            "requestContext": {"http": {"method": "GET"}}}, None)["statusCode"], 401)

    def test_header_only_and_reserved_owners_rejected(self):
        for event in ({"body": '{"video_id":"anything"}'},
                      {"queryStringParameters": {"job": "anything"}},
                      {"headers": {guest.TOKEN_HEADER: A, guest.TOKEN_HEADER.upper(): B}}):
            event.update(rawPath="/public/sample", requestContext={"http": {"method": "POST"}})
            with patch("aws_app.handler._build_service") as build:
                self.assertEqual(lambda_handler(event, None)["statusCode"], 400)
                build.assert_not_called()
        for owner in (guest.OWNER_PREFIX + "rowing-20s-v1", guest._identity(A)[0]):
            event = {"rawPath": "/account", "requestContext": {"http": {"method": "GET"},
                "authorizer": {"jwt": {"claims": {"sub": owner}}}}}
            self.assertEqual(lambda_handler(event, None)["statusCode"], 401)

    def test_guest_route_public_personal_upload_private_and_token_required(self):
        with patch("aws_app.handler._build_service", return_value=self.service):
            event = {"rawPath": "/public/sample", "requestContext": {"http": {"method": "GET"}}}
            self.assertEqual(lambda_handler(event, None)["statusCode"], 200)
            event["requestContext"]["http"]["method"] = "POST"
            for value in (None, "bad", A + "," + B):
                event["headers"] = {} if value is None else {guest.TOKEN_HEADER: value}
                self.assertEqual(lambda_handler(event, None)["statusCode"], 400)
            event["headers"] = {guest.TOKEN_HEADER.upper(): A}
            self.assertEqual(lambda_handler(event, None)["statusCode"], 200)
            self.assertEqual(lambda_handler({"rawPath": "/uploads/start",
                "requestContext": {"http": {"method": "POST"}}}, None)["statusCode"], 401)
        self.service.s3.put_object.assert_called_once()

    def test_failed_job_is_not_retried_on_same_token(self):
        first = self.start(A)
        self.records[first["job_id"]]["status"] = "failed"
        self.assertEqual(self.start(A)["status"], "failed")
        self.service._now.return_value += 86400
        self.assertEqual(self.start(A)["status"], "failed")
        self.service.submit_analysis.assert_called_once()


    def test_stalled_sample_copy_is_resumed_on_next_start(self):
        self.service.s3.put_object.side_effect = [RuntimeError("S3 unavailable"), None]
        with self.assertRaises(ApiError) as failed:
            self.start(A)
        self.assertEqual(failed.exception.status, 503)
        job = guest._identity(A)[1]
        self.assertEqual(self.records[job]["status"], "uploading")
        # A retry inside the in-flight grace window never races the first copy.
        self.assertEqual(self.start(A)["status"], "uploading")
        self.assertEqual(self.service.s3.put_object.call_count, 1)
        self.service._now.return_value += guest.STALLED_UPLOAD_GRACE_SECONDS
        self.assertEqual(self.start(A)["status"], "submitted")
        self.assertEqual(self.service.s3.put_object.call_count, 2)
        self.service.submit_analysis.assert_called_once()
        self.assertEqual(sorted(self.counts.values()), [1, 1], "a resumed run spends no new guest slot")

    def test_expired_stalled_sample_is_left_for_reconciliation(self):
        self.service.s3.put_object.side_effect = RuntimeError("S3 unavailable")
        with self.assertRaises(ApiError):
            self.start(A)
        self.service._now.return_value += guest.UPLOAD_TTL_SECONDS
        self.assertEqual(self.start(A)["status"], "uploading")
        self.assertEqual(self.service.s3.put_object.call_count, 1)
        self.assertEqual(guest.sample_demo(self.service, token=A)["status"], "uploading")
        self.assertEqual(self.service.s3.put_object.call_count, 1, "GET never writes")


class SampleIntegrityTests(unittest.TestCase):
    def test_corrupt_sample_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.mp4"
            path.write_bytes(b"not the sample")
            with patch.object(guest, "SAMPLE_PATH", path):
                with self.assertRaises(ApiError):
                    guest._sample_bytes()


if __name__ == "__main__":
    unittest.main()
