"""Real SDK presigning regression with fake credentials and no cloud requests.

Install aws_app/requirements.txt before running these tests. Creating a signed
URL is local computation; any attempted HTTP request fails the test immediately.
"""

import io
import json
import os
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import boto3

from aws_app import artifacts, handler
from aws_app.core import Settings, _user_hash


BUCKET = "strokesense-media-signing-test"
USER = "offline-test-owner"
JOB = "a" * 32
PREFIX = f"reports/free/{_user_hash(USER)}/{JOB}/"
NOW = 1_900_000_000


class MediaSigningTests(unittest.TestCase):
    def setUp(self):
        no_network = patch(
            "botocore.endpoint.Endpoint.make_request",
            side_effect=AssertionError("Presigning must not contact AWS"),
        )
        no_network.start()
        self.addCleanup(no_network.stop)
        no_metadata = patch.dict(os.environ, {
            "AWS_EC2_METADATA_DISABLED": "true",
            "AWS_S3_US_EAST_1_REGIONAL_ENDPOINT": "regional",
        })
        no_metadata.start()
        self.addCleanup(no_metadata.stop)
        self.session = boto3.Session(
            region_name="us-east-1",
            aws_access_key_id="fake-access-key-not-real",
            aws_secret_access_key="fake-secret-key-not-real",
            aws_session_token="fake-session-token-not-real",
        )

    def service(self):
        def make_client(service, **kwargs):
            if service == "s3":
                return self.session.client(service, **kwargs)
            return object()

        settings = Settings(bucket=BUCKET, users_table="test-users", jobs_table="test-jobs")
        with patch.object(handler.Settings, "from_env", return_value=settings), \
                patch.object(boto3, "client", side_effect=make_client):
            service = handler._build_service()
        service.clock = lambda: NOW
        return service

    def assert_browser_media_signature(self, value, key, expires):
        url = urlsplit(value)
        query = parse_qs(url.query)
        self.assertEqual(url.scheme, "https")
        self.assertIn(url.hostname, (BUCKET + ".s3.amazonaws.com", BUCKET + ".s3.us-east-1.amazonaws.com"))
        self.assertEqual(url.path, "/" + key)
        self.assertEqual(query.get("X-Amz-Algorithm"), ["AWS4-HMAC-SHA256"])
        self.assertEqual(query.get("X-Amz-Expires"), [str(expires)])
        self.assertEqual(query.get("X-Amz-SignedHeaders"), ["host"])
        self.assertRegex(query.get("X-Amz-Signature", [""])[0], r"^[0-9a-f]{64}$")
        self.assertNotIn("Signature", query)
        self.assertNotIn("AWSAccessKeyId", query)
        self.assertEqual(query.get("X-Amz-Security-Token"), ["fake-session-token-not-real"])

    def test_owner_artifacts_have_browser_compatible_video_and_frame_signatures(self):
        service = self.service()
        record = {
            "job_id": JOB, "user_id": USER, "tier": "free",
            "report_key": PREFIX + "report.json", "report_expires_at": NOW + 3600,
        }
        manifest = json.dumps({
            "schema_version": artifacts.SCHEMA, "video_available": True,
            "rowers": {"R1": {"snapshots": [{
                "filename": "seat_R1_catch.jpg", "label": "Catch reference", "time_seconds": 1.2,
            }], "mistake_sequences": []}},
        }).encode()
        with patch.object(service, "job_status", return_value={"status": "succeeded"}), \
                patch.object(service, "_record", return_value=record), \
                patch.object(service.s3, "get_object", return_value={
                    "ContentLength": len(manifest), "Body": io.BytesIO(manifest),
                }) as read_manifest:
            response = service.report_artifacts(USER, JOB)

        read_manifest.assert_called_once_with(Bucket=BUCKET, Key=PREFIX + artifacts.MANIFEST_NAME)
        self.assert_browser_media_signature(response["video_url"], PREFIX + "annotated.mp4", response["expires_in"])
        self.assert_browser_media_signature(
            response["rowers"]["R1"]["snapshots"][0]["url"],
            PREFIX + "frames/seat_R1_catch.jpg", response["expires_in"],
        )

    def test_same_client_keeps_multipart_upload_part_presigning_compatible(self):
        service = self.service()
        key = f"uploads/{_user_hash(USER)}/{JOB}/original.mp4"
        url = service.s3.generate_presigned_url(
            "upload_part",
            Params={"Bucket": BUCKET, "Key": key, "UploadId": "fake-upload-id", "PartNumber": 1},
            ExpiresIn=300, HttpMethod="PUT",
        )
        self.assert_browser_media_signature(url, key, 300)
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["uploadId"], ["fake-upload-id"])
        self.assertEqual(query["partNumber"], ["1"])


if __name__ == "__main__":
    unittest.main()
