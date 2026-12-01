"""Offline contracts for the full prepared public sample; no model or AWS."""
from __future__ import annotations
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aws_app import prepared_demo as demo, worker, guest_demo
from aws_app.test_worker import FakeS3, config, media_pipeline


class PreparedDemoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root / "original.mp4"
        self.video.write_bytes(b"fixed public sample test fixture")
        self.bundle = self.root / "bundle"
        self.bundle.mkdir()
        (self.bundle / "report.html").write_text("<html><body>Measured public sample</body></html>")
        (self.bundle / "metrics.json").write_text(json.dumps({"rowers": [{"seat": "R1", "strokes": [{"catch_seconds": 1}]}]}))
        (self.bundle / "mistake_frames.json").write_text(json.dumps({"version": 1, "rowers": {}}))
        (self.bundle / "original_annotated.mp4").write_bytes(b"\x00\x00\x00\x18ftypisomvideo data")
        self.seal()

    def seal(self):
        manifest = {**demo._identity(), "files": {
            p.name: demo._file_info(p, demo.LIMITS.get(p.name, demo.PHOTO_LIMIT))
            for p in self.bundle.iterdir() if p.name != "manifest.json"
        }}
        (self.bundle / "manifest.json").write_text(json.dumps(manifest))

    def test_identity_matches_public_api(self):
        self.assertEqual(demo.SAMPLE_SHA256, guest_demo.SAMPLE_SHA)
        self.assertEqual(demo.SAMPLE_BYTES, guest_demo.SAMPLE_BYTES)

    def test_exact_sample_copies_verified_assets_without_live_pose(self):
        with patch.object(demo, "matches", return_value=True), patch.object(demo, "BUNDLE", self.bundle), \
             patch.object(worker, "_run_real_pipeline") as live:
            results = self.root / "output"
            self.assertTrue(worker._prepare_measurements(self.video, results, 60))
            live.assert_not_called()
            copied = results / "prepared-public-demo"
            for name in demo.REQUIRED:
                self.assertEqual((copied / name).read_bytes(), (self.bundle / name).read_bytes())
            self.assertFalse((copied / "manifest.json").exists())

    def test_different_video_uses_live_pipeline(self):
        with patch.object(worker, "_run_real_pipeline") as live:
            self.assertFalse(worker._prepare_measurements(self.video, self.root / "output", 60, threads=4))
            live.assert_called_once_with(self.video, self.root / "output", 60, threads=4)

    def test_matching_length_but_changed_content_cannot_reuse(self):
        with patch.object(demo, "SAMPLE_BYTES", self.video.stat().st_size):
            self.assertFalse(demo.matches(self.video))

    def test_corrupt_bundle_fails_closed_without_live_pose(self):
        (self.bundle / "metrics.json").write_text("{}")
        with patch.object(demo, "matches", return_value=True), patch.object(demo, "BUNDLE", self.bundle), \
             patch.object(worker, "_run_real_pipeline") as live:
            with self.assertRaisesRegex(worker.WorkerError, "prepared_demo_unavailable"):
                worker._prepare_measurements(self.video, self.root / "output", 60)
            live.assert_not_called()

    def test_precomputed_llm_output_is_rejected(self):
        (self.bundle / "report.html").write_text('<html data-strokesense-llm="summary">stale</html>')
        self.seal()
        with patch.object(demo, "matches", return_value=True):
            with self.assertRaises(demo.PreparedDemoError):
                demo.restore(self.video, self.root / "output", bundle=self.bundle)

    def test_batch_demo_attempts_qwen_and_keeps_private_report_contract(self):
        store = FakeS3()
        with patch.object(demo, "matches", return_value=True), patch.object(demo, "BUNDLE", self.bundle), \
             patch.object(worker, "_run_real_pipeline") as live, patch.object(worker, "_video_duration_ms") as decode, \
             patch.object(worker, "_enrich_coaching", return_value={"state": "unavailable", "reason": "time_budget"}) as qwen:
            worker.run_job(env=config(STROKESENSE_LLM_FEEDBACK="1"), s3=store)
            live.assert_not_called()
            decode.assert_not_called()
            qwen.assert_called_once()
        report = json.loads(store.puts[-1]["Body"])
        self.assertEqual(report["measurement_source"], "prepared_public_sample")
        self.assertEqual(report["sample_processing"]["prepared_sampled_frames"], 200)
        self.assertEqual(report["sample_processing"]["live_pose_frames"], 0)
        self.assertIn("rule-based cues", report["report_html"])
        self.assertEqual(store.puts[-1]["Key"], config()["STROKESENSE_REPORT_KEY"])
        self.assertTrue(any(p["Key"].endswith("/annotated.mp4") for p in store.puts))
        self.assertTrue(all(p["CacheControl"] == "private, no-store" for p in store.puts))


if __name__ == "__main__":
    unittest.main()
