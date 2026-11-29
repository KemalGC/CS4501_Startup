"""Per-account analysis admission isolation, concurrency and migration."""
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from aws_app.core import ApiError, AwsBackend, Settings
from aws_app.test_backend import FakeBatch, FakeS3, MemoryDynamo


class AccountAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.now = int(datetime(2026, 11, 29, 13, 45, tzinfo=timezone.utc).timestamp())
        self.ddb, self.s3, self.batch = MemoryDynamo(), FakeS3(), FakeBatch()
        self.s3.final_size = 1_000_000
        self.service = self.backend()

    def backend(self, daily=15, monthly=50):
        return AwsBackend(Settings("media", "users", "jobs", "queue", "definition",
                                   cpu_global_daily_limit=daily, cpu_global_monthly_limit=monthly,
                                   free_allowance_mode="weekly"),
                          self.ddb, self.s3, self.batch, clock=lambda: self.now)

    def upload(self, owner="alice", name="same-name.mp4"):
        video = self.service.start_upload(owner, {"content_type": "video/mp4", "size_bytes": 1_000_000,
                                                  "filename": name, "user_id": "untrusted-owner"})["video_id"]
        self.service.complete_upload(owner, {"video_id": video, "parts": [{"part_number": 1, "etag": '"etag"'}]})
        return owner, video

    def submit(self, job):
        try:
            return self.service.submit_analysis(job[0], {"video_id": job[1], "user_id": "untrusted-owner"})["status"]
        except ApiError as exc:
            return exc.code

    def admission(self, owner="alice"):
        return self.service.account_status(owner)["admission"]

    def test_old_shared_counters_do_not_block_or_change_for_any_owner(self):
        old = {}
        for period in ("day/2026-11-29", "month/2026-11"):
            key = "__strokesense_cpu_admissions__/" + period
            old[key] = {"user_id": key, "cpu_job_count": 99999}
        self.ddb.accounts.update(copy.deepcopy(old))
        for owner in ("alice", "bob"):
            job = self.upload(owner)
            self.assertEqual(self.submit(job), "submitted")
            result = self.admission(owner)
            self.assertEqual((result["daily"]["used"], result["monthly"]["used"]), (1, 1))
            self.assertEqual(result["scope"], "account")
            self.assertEqual(self.ddb.jobs[job[1]]["user_id"], owner)
            self.assertEqual(self.ddb.jobs[job[1]]["admission_policy"], "account-v1")
            self.assertEqual(self.ddb.jobs[job[1]]["admission_scope"], "account")
        self.assertEqual({key: self.ddb.accounts[key] for key in old}, old)
        self.assertNotIn("untrusted-owner", self.ddb.accounts)
        self.assertEqual(self.admission("third-owner")["daily"]["remaining"], 15)

    def test_concurrent_submissions_take_only_the_owners_last_slot(self):
        self.service = self.backend(daily=1, monthly=1)
        jobs = [self.upload(name=name) for name in ("first.mp4", "second.mp4")]
        with patch.object(self.batch, "submit_job", wraps=self.batch.submit_job) as batch, ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(self.submit, jobs))
        self.assertCountEqual(results, ["submitted", "account_analysis_limit_reached"])
        self.assertEqual(batch.call_count, 1)
        self.assertEqual((self.admission()["daily"]["used"], self.admission()["monthly"]["used"]), (1, 1))
        self.assertTrue(self.admission("bob")["allowed"])
        losing = next(job for job in jobs if self.ddb.jobs[job[1]]["status"] == "uploaded")
        self.service.abort_upload(losing[0], {"video_id": losing[1]})
        self.assertEqual(self.admission()["daily"]["used"], 1)
        self.assertEqual(self.service.account_status("alice")["allowance"]["reserved_bytes"], 1_000_000)

    def test_two_accounts_submit_concurrently_without_sharing_the_last_slot(self):
        self.service = self.backend(daily=1, monthly=1)
        jobs = [self.upload(owner) for owner in ("alice", "bob")]
        with patch.object(self.batch, "submit_job", wraps=self.batch.submit_job) as batch, ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(self.submit, jobs))
        self.assertEqual(results, ["submitted", "submitted"])
        self.assertEqual(batch.call_count, 2)
        for owner, _ in jobs:
            result = self.admission(owner)
            self.assertEqual((result["daily"]["used"], result["monthly"]["used"]), (1, 1))

    def test_same_job_concurrent_retries_only_consume_one_slot(self):
        job = self.upload()
        with patch.object(self.batch, "submit_job", wraps=self.batch.submit_job) as batch, ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(self.submit, [job, job]))
        self.assertCountEqual(results, ["submitted", "invalid_state"])
        self.assertEqual(batch.call_count, 1)
        self.assertEqual(self.admission()["daily"]["used"], 1)

    def test_renaming_or_forging_payload_owner_does_not_bypass_own_limit(self):
        self.service = self.backend(daily=1)
        self.assertEqual(self.submit(self.upload()), "submitted")
        before = copy.deepcopy((self.ddb.accounts, self.ddb.jobs))
        with self.assertRaises(ApiError) as denied:
            self.upload("alice", "completely-new-name.mp4")
        self.assertEqual(denied.exception.code, "account_analysis_limit_reached")
        self.assertEqual((self.ddb.accounts, self.ddb.jobs), before)
        self.assertEqual(self.submit(self.upload("bob", "same-name.mp4")), "submitted")

    def test_legacy_inflight_job_finishes_without_a_new_account_slot(self):
        _, video = self.upload()
        record = self.ddb.jobs[video]
        record.update(status="submitted", batch_job_id="legacy-job", admission_day="2026-11-29", admission_month="2026-11")
        self.assertEqual(self.service.job_status("alice", video)["status"], "running")
        self.batch.status = "SUCCEEDED"
        self.s3.objects[record["report_key"]] = 1024
        self.assertEqual(self.service.job_status("alice", video)["status"], "succeeded")
        self.assertEqual(self.admission()["daily"]["used"], 0)
        balance = self.service.account_status("alice")["allowance"]
        self.assertEqual((balance["remaining_bytes"], balance["used_bytes"], balance["reserved_bytes"]), (299_000_000, 1_000_000, 0))
        self.assertFalse(any(key.startswith("__strokesense_cpu_admissions__/account/") for key in self.ddb.accounts))

    def test_other_owner_full_or_malformed_counter_does_not_affect_this_owner(self):
        self.assertEqual(self.submit(self.upload("alice")), "submitted")
        own_keys = [key for key in self.ddb.accounts if key.startswith("__strokesense_cpu_admissions__/account/")]
        for key in own_keys:
            self.ddb.accounts[key]["cpu_job_count"] = "invalid-account-count"
        with self.assertRaises(ApiError) as failed:
            self.admission("alice")
        self.assertEqual(failed.exception.code, "analysis_limit_unavailable")
        bob = self.admission("bob")
        self.assertEqual((bob["daily"]["remaining"], bob["monthly"]["remaining"]), (15, 50))
        self.assertTrue(bob["allowed"])

    def test_default_monthly_allowance_rejects_fifty_first_only_for_that_account(self):
        first_day = int(datetime(2026, 11, 10, 12, tzinfo=timezone.utc).timestamp())
        for index in range(50):
            self.now = first_day + (index // 15) * 86400
            self.assertEqual(self.submit(self.upload()), "submitted")
        self.assertEqual(self.admission()["monthly"]["used"], 50)
        self.assertEqual(self.admission()["daily"]["used"], 5)
        self.assertFalse(self.admission()["allowed"])
        before = copy.deepcopy((self.ddb.accounts, self.ddb.jobs))
        with self.assertRaises(ApiError) as denied:
            self.upload()
        self.assertEqual(denied.exception.code, "account_analysis_limit_reached")
        self.assertEqual((self.ddb.accounts, self.ddb.jobs), before)
        self.assertEqual(self.admission("bob")["monthly"]["remaining"], 50)
        self.assertEqual(self.submit(self.upload("bob")), "submitted")

    def test_failed_job_refunds_its_bytes_without_reusing_the_submission_slot(self):
        _, video = self.upload()
        self.assertEqual(self.submit(("alice", video)), "submitted")
        self.batch.status = "FAILED"
        self.assertEqual(self.service.job_status("alice", video)["status"], "failed")
        self.assertEqual(self.service.job_status("alice", video)["status"], "failed")
        balance = self.service.account_status("alice")["allowance"]
        self.assertEqual((balance["remaining_bytes"], balance["used_bytes"], balance["reserved_bytes"]), (300_000_000, 0, 0))
        self.assertEqual((self.admission()["daily"]["used"], self.admission()["monthly"]["used"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
