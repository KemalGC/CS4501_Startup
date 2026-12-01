"""Offline contracts for partial demo coaching, not real-model benchmarks."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from strokesense import llm_feedback as llm
from aws_app import worker, prepared_demo


def metrics_fixture():
    return {"rowers": [{"seat": f"R{i}", "summary": {"n_strokes": 5,
            "issues": [{"code": "late_body_prep" if i == 7 else "short_catch", "frac": 0.8}]}}
            for i in range(1, 9)]}


class PreparedCoachingTests(unittest.TestCase):
    def setUp(self):
        self.metrics = metrics_fixture()
        self.calls = []

    def generate(self, prompt, **options):
        properties = options["response_schema"]["properties"]
        if "crew_summary" in properties:
            self.calls.append("crew")
            value = {"crew_summary": "In this short sample, review the measured technique findings."}
        else:
            seat = json.loads(prompt.split("\nEVIDENCE:\n", 1)[1])["seat"]
            self.calls.append(seat)
            code = properties["evidence_codes"]["items"]["enum"][0]
            value = {"observation": "The sample suggests a possible technique issue.",
                     "cue": "Review the movement sequence with controlled body preparation.",
                     "evidence_codes": [code]}
        return {"text": json.dumps(value), **llm._pinned_model()}

    def test_six_real_prepared_responses_and_three_live_calls_contract(self):
        cache = llm.prepare_demo_coaching(self.metrics, generate=self.generate)
        self.assertEqual(self.calls, [f"R{i}" for i in range(1, 7)])
        self.calls.clear()
        result = llm.generate_feedback(self.metrics, generate=self.generate, prepared_cache=cache)
        self.assertEqual(self.calls, ["R7", "R8", "crew"])
        self.assertEqual(result["usage"]["model_calls"], 3)
        self.assertEqual(len(result["feedback"]["rowers"]), 8)
        self.assertEqual(result["prepared_coaching"]["prepared_rowers"], 6)
        self.assertTrue(result["prepared_coaching"]["live_crew_summary"])
        for seat, value in cache["rowers"].items():
            self.assertEqual(result["feedback"]["rowers"][seat], value)

    def test_normal_report_runs_all_rowers_and_crew(self):
        result = llm.generate_feedback(self.metrics, generate=self.generate)
        self.assertEqual(self.calls, [f"R{i}" for i in range(1, 9)] + ["crew"])
        self.assertNotIn("prepared_coaching", result)

    def test_cache_tampering_and_other_measurements_rejected_before_inference(self):
        cache = llm.prepare_demo_coaching(self.metrics, generate=self.generate)
        self.calls.clear()
        changed = copy.deepcopy(self.metrics)
        changed["rowers"][0]["summary"]["n_strokes"] = 6
        with self.assertRaises(llm.FeedbackError):
            llm.generate_feedback(changed, generate=self.generate, prepared_cache=cache)
        corrupted = copy.deepcopy(cache)
        corrupted["rowers"]["R1"]["cue"] = "Incorrect replacement"
        with self.assertRaises(llm.FeedbackError):
            llm.generate_feedback(self.metrics, generate=self.generate, prepared_cache=corrupted)
        self.assertEqual(self.calls, [])

    def test_invalid_cached_evidence_rejected_even_with_recomputed_checksum(self):
        cache = llm.prepare_demo_coaching(self.metrics, generate=self.generate)
        cache["rowers"]["R1"]["evidence_codes"] = ["early_arms"]
        cache["cache_sha256"] = llm._sha(llm._canonical({k: v for k, v in cache.items() if k != "cache_sha256"}))
        with self.assertRaises(llm.FeedbackError):
            llm.validate_prepared_demo_coaching(cache, llm.build_feedback_request(self.metrics))

    def test_worker_requires_prepared_bundle_and_preserves_measured_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "report.html").write_text("<html><body>Measured</body></html>")
            (root / "metrics.json").write_text(json.dumps(self.metrics))
            with patch.object(prepared_demo, "COACHING_BUNDLE", root / "missing.json"), \
                 patch.object(worker.subprocess, "run") as run:
                result = worker._enrich_coaching(root, 60, prepared_sample=True)
            run.assert_not_called()
            self.assertEqual(result["state"], "unavailable")
            self.assertEqual((root / "report.html").read_text(), "<html><body>Measured</body></html>")


if __name__ == "__main__":
    unittest.main()
