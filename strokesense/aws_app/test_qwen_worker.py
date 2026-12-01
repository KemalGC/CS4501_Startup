"""Offline AWS Qwen integration contracts; no weights, network or AWS."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from aws_app import worker
from aws_app.test_worker import FakeS3, config, valid_pipeline
from strokesense import llm_feedback, local_llm


class QwenWorkerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        video = self.root / "original.mp4"
        video.write_bytes(b"synthetic bytes for contract test")
        self.results = self.root / "results"
        self.results.mkdir()
        valid_pipeline(video, self.results, worker.DEFAULT_ANALYSIS_TIMEOUT_SECONDS)
        self.report = self.results / "analysis" / "report.html"
        self.original = self.report.read_bytes()
        self.metrics = self.report.with_name("metrics.json").read_bytes()

    def fake_qwen(self, command, **kwargs):
        candidate = Path(command[-1])
        self.assertNotEqual(candidate, self.report)
        self.assertEqual(kwargs["env"]["STROKESENSE_LLM_OFFLINE"], "1")
        self.assertEqual(candidate.with_name("metrics.json").read_bytes(), self.metrics)
        candidate.write_text('<html><body><section data-strokesense-llm="summary">Generated test prose</section></body></html>')
        candidate.with_name(llm_feedback.SIDECAR_NAME).write_text(json.dumps({
            "model": local_llm.MODEL_NAME, "model_revision": local_llm.MODEL_REVISION,
            "model_sha256": local_llm.MODEL_SHA256,
        }))
        return subprocess.CompletedProcess(command, 0)

    def status(self):
        return {"state": "generated", "generated_at": "2026-12-01T00:00:00+00:00",
                "input_sha256": "a" * 64, "report_sha256": "b" * 64}

    def test_success_replaces_only_report_and_records_model(self):
        with patch.object(worker.subprocess, "run", side_effect=self.fake_qwen), \
             patch.object(llm_feedback, "feedback_status", return_value=self.status()):
            state = worker._enrich_coaching(self.results, 900)
        self.assertEqual(state["state"], "generated")
        self.assertEqual(state["model"], local_llm.MODEL_NAME)
        self.assertIn(b"Generated test prose", self.report.read_bytes())
        self.assertEqual(self.report.with_name("metrics.json").read_bytes(), self.metrics)
        self.assertEqual(len(list(self.results.rglob("report.html"))), 1)

    def test_invalid_generation_cannot_replace_measured_report(self):
        with patch.object(worker.subprocess, "run", side_effect=self.fake_qwen), \
             patch.object(llm_feedback, "feedback_status", return_value={"state": "outdated"}):
            state = worker._enrich_coaching(self.results, 60)
        self.assertEqual(state["state"], "unavailable")
        self.assertEqual(self.report.read_bytes(), self.original)

    def test_timeout_cannot_replace_measured_report(self):
        with patch.object(worker.subprocess, "run", side_effect=subprocess.TimeoutExpired("qwen", 60)):
            state = worker._enrich_coaching(self.results, 60)
        self.assertEqual(state["reason"], "time_budget")
        self.assertEqual(self.report.read_bytes(), self.original)

    def test_low_time_budget_never_launches_qwen(self):
        with patch.object(worker.subprocess, "run") as run:
            self.assertEqual(worker._enrich_coaching(self.results, 1)["reason"], "time_budget")
            run.assert_not_called()

    def test_job_publishes_measured_fallback_with_explicit_status(self):
        store = FakeS3()
        with patch.object(worker, "_enrich_coaching", return_value={"state": "unavailable", "reason": "time_budget"}) as enrich:
            worker.run_job(env=config(STROKESENSE_LLM_FEEDBACK="1"), s3=store, pipeline=valid_pipeline)
        enrich.assert_called_once()
        report = json.loads(store.puts[-1]["Body"])
        self.assertEqual(report["coaching"]["state"], "unavailable")
        self.assertIn("rule-based cues", report["report_html"])
        self.assertIn("Measured technique", report["report_html"])

    def test_offline_model_integrity_failure_never_downloads(self):
        with patch.dict("os.environ", {"STROKESENSE_LLM_OFFLINE": "1"}), \
             patch.object(local_llm, "_verified", return_value=False), \
             patch.object(local_llm.urllib.request, "urlopen") as download:
            with self.assertRaises(local_llm.LocalLLMError):
                local_llm.ensure_model(self.root / "missing")
            download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
