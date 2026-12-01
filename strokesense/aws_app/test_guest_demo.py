"""No AWS calls. Exercise guest identity, daily admission and failure isolation."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from aws_app import guest_demo as guest
from aws_app.core import ApiError
from aws_app.handler import lambda_handler


class GuestTests(unittest.TestCase):
    def setUp(self):
        self.service = MagicMock()
        self.service._now.return_value = 1796083200
        self.service.cfg.free_allowance_mode = "per_video"
        self.service.cfg.free_video_bytes = 100_000_000
        self.service.cfg.raw_upload_ttl_seconds = 86400
        self.service.cfg.bucket = "test"
        self.service.cfg.jobs_table = "jobs"
        self.service.cfg.batch_queue = "queue"
        self.service.cfg.batch_definition = "definition"
        self.service.batch = MagicMock()
        self.enabled = patch.object(guest, "_enabled", return_value=True)
        self.enabled.start()
        self.addCleanup(self.enabled.stop)
        self.records = {}
        self.service._record.side_effect = self.read
        self.service._quota_transaction.side_effect = self.reserve
        self.service.ddb.update_item.side_effect = self.uploaded
        self.service.submit_analysis.side_effect = self.submit
        self.service.job_status.side_effect = lambda owner, job: {"status": self.records[job]["status"]}
    def read(self, job, owner):
        if job not in self.records or self.records[job]["user_id"] != owner:
            raise ApiError(404, "not_found", "Not found")
        return dict(self.records[job])
    def reserve(self, record, operation):
        assert operation == "reserve"
        assert record["job_id"] not in self.records
        self.records[record["job_id"]] = dict(record)
    def uploaded(self, **kwargs):
        job = kwargs["Key"]["job_id"]["S"]
        self.records[job]["status"] = "uploaded"
    def submit(self, owner, body):
        assert owner == guest.OWNER
        self.records[body["video_id"]]["status"] = "submitted"
        return {"status": "submitted"}
    def test_read_only_status(self):
        self.assertEqual(guest.sample_demo(self.service)["status"], "ready")
        self.service.submit_analysis.assert_not_called()
        self.service.s3.put_object.assert_not_called()
    def test_fixed_bytes_and_one_job_for_many_guests(self):
        with patch.object(guest, "_sample_bytes", return_value=b"sample"):
            first = guest.sample_demo(self.service, start=True)
            for _ in range(5):
                self.assertEqual(guest.sample_demo(self.service, start=True), first)
        self.assertEqual(first["status"], "submitted")
        self.assertEqual(len(self.records), 1)
        self.service.s3.put_object.assert_called_once()
        self.service.submit_analysis.assert_called_once()
        record = self.records[first["job_id"]]
        self.assertEqual(record["user_id"], guest.OWNER)
        self.assertEqual(record["free_quota_policy"], "per-video-v1")
        self.assertFalse(record["allow_admin_review"])
        self.assertEqual(record["compute_mode"], "standard")
    def test_corrupt_sample_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.mp4"
            path.write_bytes(b"not the sample")
            with patch.object(guest, "SAMPLE_PATH", path):
                with self.assertRaises(ApiError):
                    guest._sample_bytes()
        self.service.submit_analysis.assert_not_called()
    def test_wrong_report_key_fails_closed(self):
        with patch.object(guest, "_sample_bytes", return_value=b"sample"):
            result = guest.sample_demo(self.service, start=True)
        self.records[result["job_id"]]["report_key"] = "reports/free/other/private/report.json"
        with self.assertRaises(ApiError):
            guest.sample_demo(self.service)
        self.service.report_url.assert_not_called()
    def test_shared_result_no_private_routes(self):
        with patch.object(guest, "_sample_bytes", return_value=b"sample"):
            result = guest.sample_demo(self.service, start=True)
        job = result["job_id"]
        self.records[job]["status"] = "succeeded"
        self.service.report_url.return_value = {"download_url": "https://sample"}
        self.service.report_artifacts.return_value = {"video_url": "https://video"}
        self.assertEqual(guest.sample_demo(self.service)["report_url"], "https://sample")
        self.service.report_url.assert_called_once_with(guest.OWNER, job)
        self.assertEqual(lambda_handler({"rawPath": "/reports/" + job,
            "requestContext": {"http": {"method": "GET"}}}, None)["statusCode"], 401)
    def test_no_parameters_or_forged_owner(self):
        for event in (
            {"body": '{"video_id":"anything"}'},
            {"queryStringParameters": {"job": "anything"}},
        ):
            event.update(rawPath="/public/sample", requestContext={"http": {"method": "POST"}})
            with patch("aws_app.handler._build_service") as build:
                self.assertEqual(lambda_handler(event, None)["statusCode"], 400)
                build.assert_not_called()
        event = {"rawPath": "/account", "requestContext": {"http": {"method": "GET"},
            "authorizer": {"jwt": {"claims": {"sub": guest.OWNER}}}}}
        self.assertEqual(lambda_handler(event, None)["statusCode"], 401)
    def test_guest_route_is_public_and_personal_upload_stays_private(self):
        with patch("aws_app.handler._build_service", return_value=self.service):
            self.assertEqual(lambda_handler({"rawPath": "/public/sample",
                "requestContext": {"http": {"method": "GET"}}}, None)["statusCode"], 200)
            self.assertEqual(lambda_handler({"rawPath": "/uploads/start",
                "requestContext": {"http": {"method": "POST"}}}, None)["statusCode"], 401)
    def test_day_changes_but_existing_failed_job_is_not_retried(self):
        with patch.object(guest, "_sample_bytes", return_value=b"sample"):
            first = guest.sample_demo(self.service, start=True)
            self.records[first["job_id"]]["status"] = "failed"
            self.assertEqual(guest.sample_demo(self.service, start=True)["status"], "failed")
            self.service.submit_analysis.assert_called_once()
            self.service._now.return_value += 86400
            second = guest.sample_demo(self.service, start=True)
            self.assertNotEqual(first["job_id"], second["job_id"])
            self.assertEqual(self.service.submit_analysis.call_count, 2)


if __name__ == "__main__":
    unittest.main()
