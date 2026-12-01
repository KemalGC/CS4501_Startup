"""Verify the live guest smoke check without contacting AWS."""
import io
import json
import unittest
from urllib.error import HTTPError
from unittest.mock import MagicMock, patch
import deploy_guest_demo as guest
import deploy_weekly_allowance as base


def response(payload):
    obj = MagicMock()
    obj.status = 200
    obj.read.return_value = json.dumps(payload).encode()
    context = MagicMock()
    context.__enter__.return_value = obj
    return context


class GuestEndpointTests(unittest.TestCase):
    def test_read_only_get_and_no_signed_url_output(self):
        data = {"sample": "rowing-20s-v1", "mode": "per-visitor-v1", "status": "ready",
                "daily_limit": 50, "monthly_limit": 250}
        with patch.object(guest, "urlopen", return_value=response(data)) as mock:
            self.assertEqual(guest.read_public_sample_status(), "ready")
        req = mock.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.full_url, base.API_BASE + "/public/sample")
        self.assertIsNone(req.data)
        self.assertIsNone(req.get_header("Authorization"))

    def test_missing_route_is_not_success(self):
        error = HTTPError(base.API_BASE + "/public/sample", 404, "Not Found", {}, io.BytesIO(b"{}"))
        with patch.object(guest, "urlopen", side_effect=error):
            with self.assertRaisesRegex(base.DeploymentError, "HTTP 404"):
                guest.read_public_sample_status()

    def test_invalid_response_is_not_success(self):
        with patch.object(guest, "urlopen", return_value=response({"status": "ok"})):
            with self.assertRaises(base.DeploymentError):
                guest.read_public_sample_status()

    def test_retry_after_auto_deployment(self):
        rollout = guest.GuestRollout(MagicMock(), guest.ACCOUNT, sleep=MagicMock())
        with patch.object(guest, "read_public_sample_status",
                          side_effect=[base.DeploymentError("HTTP 404"), "ready"]) as mock:
            self.assertEqual(rollout.verify_public_route(), "ready")
            self.assertEqual(mock.call_count, 2)

    def test_fail_closed_if_route_never_becomes_live(self):
        rollout = guest.GuestRollout(MagicMock(), guest.ACCOUNT, sleep=MagicMock())
        with patch.object(guest, "read_public_sample_status",
                          side_effect=base.DeploymentError("HTTP 404")) as mock:
            with self.assertRaisesRegex(base.DeploymentError, "live GET verification failed"):
                rollout.verify_public_route()
            self.assertEqual(mock.call_count, 5)


if __name__ == "__main__":
    unittest.main()
