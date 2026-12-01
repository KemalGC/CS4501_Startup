"""Public-sample reuse isolation, integrity, fresh-tail and privacy regressions."""
import builtins
import hashlib
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

import numpy as np

from strokesense import pose, sample_cache as cache
from strokesense.prepare_sample_cache import write_bundle


class FakeDetector:
    conf, iou, size = .25, .5, 640

    def __init__(self):
        self.calls = []
        self.sess = types.SimpleNamespace(get_providers=lambda: ["CPUExecutionProvider"])

    def __call__(self, frame, tiles=None):
        self.calls.append((frame.copy(), tiles))
        return (np.array([[10., 11., 12., 13.]]), np.array([.7]), np.full((1, 17, 3), .6))


class CheckedInSampleCacheTests(unittest.TestCase):
    def test_checked_in_artifact_matches_current_runtime_source_and_public_video(self):
        # No model is downloaded or instantiated. The production reader checks
        # the committed source/runtime identity, NPZ digest and bounded arrays.
        video = Path(__file__).resolve().parents[2] / "website-aws-dev/sample-media/rowing-20s.mp4"
        self.assertEqual(video.stat().st_size, cache.SAMPLE_BYTES)
        self.assertEqual(cache.file_sha256(video), cache.SAMPLE_SHA256)
        self.assertEqual(cache.PREFIX_SECONDS, 19)
        # The historical 16-second fixture is integrity-checked with its own
        # cutoff, but must never be accepted as the expanded 19-second cache.
        manifest = json.loads((cache.CACHE_DIRECTORY / "rowing-20s-prefix.json").read_text())
        self.assertEqual(manifest["prefix_seconds"], 16)
        with patch.object(cache, "PREFIX_SECONDS", 16):
            entries = cache._read_bundle(cache.CACHE_DIRECTORY)
        self.assertEqual(len(entries), 164)
        source_frames = {entry[0] for entry in entries.values()}
        self.assertTrue(all(0 <= frame < 480 for frame in source_frames))
        self.assertTrue(set(range(0, 480, 3)) <= source_frames)
        with self.assertRaisesRegex(ValueError, "incompatible_sample_cache_prefix"):
            cache._read_bundle(cache.CACHE_DIRECTORY)


class SampleCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.video, self.model = self.root / "original.mp4", self.root / "model.onnx"
        self.video.write_bytes(b"exact sample contents")
        self.model.write_bytes(b"exact model contents")
        for target, name, value in (
            (cache, "SAMPLE_BYTES", self.video.stat().st_size),
            (cache, "SAMPLE_SHA256", cache.file_sha256(self.video)),
            (pose, "MODEL_BYTES", self.model.stat().st_size),
            (pose, "MODEL_SHA256", cache.file_sha256(self.model)),
            (cache, "WIDTH", 3), (cache, "HEIGHT", 2),
        ):
            mocked = patch.object(target, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.prefix = np.full((2, 3, 3), 17, np.uint8)
        self.tail = np.full((2, 3, 3), 23, np.uint8)
        digest = cache.frame_sha256(self.prefix)
        self.entries = [{"key": cache.call_key(digest, None), "frame_sha256": digest,
                         "source_frame": 0, "tiles": None}]
        self.values = [(np.array([[0., 0., 2., 2.]]), np.array([.9]), np.full((1, 17, 3), .8))]
        write_bundle(self.entries, self.values, self.root)
        self.detector = FakeDetector()

    def wrap(self):
        return cache.prepared_sample_detector(self.video, self.detector,
                                              model_path=self.model, directory=self.root)

    def change_manifest(self, update):
        path = self.root / "rowing-20s-prefix.json"
        manifest = json.loads(path.read_text())
        update(manifest)
        path.write_text(json.dumps(manifest))

    def test_exact_prefix_reused_but_tail_and_new_tiles_invoke_model(self):
        wrapped = self.wrap()
        self.assertIsInstance(wrapped, cache.PreparedSampleDetector)
        original = wrapped.detect_at_frame(self.prefix, source_frame=0)
        np.testing.assert_array_equal(original[0], self.values[0][0])
        original[0][0, 0] = 999  # A consumer cannot corrupt future cache reads.
        np.testing.assert_array_equal(wrapped.detect_at_frame(self.prefix, source_frame=0)[0], self.values[0][0])
        wrapped.detect_at_frame(self.tail, source_frame=570)
        wrapped.detect_at_frame(self.prefix, source_frame=0, tiles=[(0, 0, 3, 2)])
        self.assertEqual(len(self.detector.calls), 2)
        metadata = wrapped.reuse_statistics()
        self.assertEqual(metadata["reused_prefix_detector_calls"], 2)
        self.assertEqual(metadata["fresh_detector_calls"], 2)
        self.assertEqual(metadata["reuse_eligible_prefix_seconds"], 19)
        self.assertEqual(metadata["always_fresh_tail_seconds"], 1)
        self.assertNotIn("full_clip_measurements_recomputed", metadata)

    def test_full_clip_provenance_requires_complete_extraction_and_fresh_tail(self):
        wrapped = self.wrap()
        with self.assertRaises(ValueError):
            wrapped.processing_metadata(sampled_frames=200, analysis_fps=10)
        for source_frame in range(570, 600, 3):
            wrapped.detect_at_frame(self.prefix, source_frame=source_frame)
        for count, fps in ((199, 10), (200, 15)):
            with self.subTest(count=count, fps=fps), self.assertRaises(ValueError):
                wrapped.processing_metadata(sampled_frames=count, analysis_fps=fps)
        metadata = wrapped.processing_metadata(sampled_frames=200, analysis_fps=10)
        self.assertEqual(metadata["observed_fresh_tail_sampled_frames"], 10)
        self.assertEqual(metadata["report_scope_seconds"], 20)
        self.assertEqual(metadata["reused_prefix_detector_calls"], 0)
        self.assertTrue(metadata["full_clip_measurements_recomputed"])

    def test_different_runtime_version_falls_back_to_real_inference(self):
        self.change_manifest(lambda manifest: manifest["detector"]["runtime"].update(onnxruntime="0.0"))
        self.assertIs(self.wrap(), self.detector)

    def test_identical_tail_pixels_and_unindexed_calls_still_invoke_model(self):
        wrapped = self.wrap()
        for source_frame in (569, 570, 599, None, -1, True):
            wrapped.detect_at_frame(self.prefix, source_frame=source_frame)
        wrapped(self.prefix)
        self.assertEqual(len(self.detector.calls), 7)
        self.assertEqual(wrapped.reused_calls, 0)

    def test_same_filename_and_length_cannot_reuse_another_videos_detections(self):
        self.video.write_bytes(b"other sample contents")
        self.assertEqual(self.video.stat().st_size, cache.SAMPLE_BYTES)
        self.assertIs(self.wrap(), self.detector)

    def test_same_length_model_replacement_is_rejected(self):
        self.model.write_bytes(b"other model contents")
        self.assertEqual(self.model.stat().st_size, pose.MODEL_BYTES)
        self.assertIs(self.wrap(), self.detector)

    def test_detector_settings_and_non_cpu_provider_fall_back(self):
        for attribute, value in (("conf", .4), ("iou", .7), ("size", 320)):
            with self.subTest(attribute=attribute), patch.object(self.detector, attribute, value):
                self.assertIs(self.wrap(), self.detector)
        self.detector.sess = types.SimpleNamespace(get_providers=lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"])
        self.assertIs(self.wrap(), self.detector)

    def test_missing_or_corrupted_artifact_falls_back(self):
        path = self.root / "rowing-20s-prefix.npz"
        data = path.read_bytes()
        path.write_bytes(data[:-8])
        self.assertIs(self.wrap(), self.detector)
        path.unlink()
        self.assertIs(self.wrap(), self.detector)

    def test_changed_detector_implementation_does_not_reuse_prepared_output(self):
        self.change_manifest(lambda manifest: manifest["detector"].update(pose_sha256="0" * 64))
        self.assertIs(self.wrap(), self.detector)

    def test_manifest_must_not_contain_any_tail_frame(self):
        self.change_manifest(lambda manifest: manifest["entries"][0].update(source_frame=570))
        self.assertIs(self.wrap(), self.detector)

    def test_last_prefix_frame_can_reuse_but_first_tail_frame_always_runs_model(self):
        self.change_manifest(lambda manifest: manifest["entries"][0].update(source_frame=569))
        wrapped = self.wrap()
        self.assertIsInstance(wrapped, cache.PreparedSampleDetector)
        np.testing.assert_array_equal(
            wrapped.detect_at_frame(self.prefix, source_frame=569)[0], self.values[0][0])
        wrapped.detect_at_frame(self.prefix, source_frame=570)
        self.assertEqual(wrapped.reused_frames, {569})
        self.assertEqual(wrapped.fresh_frames, {570})
        self.assertEqual(len(self.detector.calls), 1)

    def test_unrecognized_bundle_prefix_is_rejected(self):
        self.change_manifest(lambda manifest: manifest.update(prefix_seconds=17))
        self.assertIs(self.wrap(), self.detector)

    def test_legacy_bundle_cannot_claim_nineteen_seconds(self):
        self.change_manifest(lambda manifest: manifest.update(prefix_seconds=16))
        self.assertIs(self.wrap(), self.detector)

    def test_no_live_tail_cache_even_with_direct_detector_wrapper(self):
        # Even if a caller creates a wrapper directly with a forged tail entry,
        # the frame-index guard must invoke the underlying detector.
        digest = cache.frame_sha256(self.prefix)
        key = cache.call_key(digest, None)
        wrapped = cache.PreparedSampleDetector(self.detector, {key: (570, *self.values[0])})
        wrapped.detect_at_frame(self.prefix, source_frame=570)
        self.assertEqual(wrapped.reused_calls, 0)
        self.assertEqual(wrapped.fresh_frames, {570})
        self.assertEqual(len(self.detector.calls), 1)

    def test_manifest_key_must_match_actual_frame_and_tiles(self):
        self.change_manifest(lambda manifest: manifest["entries"][0].update(frame_sha256="0" * 64))
        self.assertIs(self.wrap(), self.detector)

    def test_bad_arrays_never_reach_the_analysis(self):
        path = self.root / "rowing-20s-prefix.npz"
        for boxes in (np.full((1, 4), np.nan), np.zeros((1, 5)), np.array([[object()]], dtype=object)):
            with self.subTest(dtype=str(boxes.dtype), shape=boxes.shape):
                np.savez_compressed(path, counts=np.array([1], np.int32), boxes=boxes,
                                    scores=self.values[0][1], keypoints=self.values[0][2])
                self.change_manifest(lambda manifest: manifest.update(arrays_sha256=cache.file_sha256(path)))
                self.assertIs(self.wrap(), self.detector)

    def test_different_frame_shape_never_reuses_matching_raw_bytes(self):
        wrapped = self.wrap()
        wrapped.detect_at_frame(self.prefix.reshape(3, 2, 3), source_frame=0)
        self.assertEqual(len(self.detector.calls), 1)

    def test_source_identity_is_unchanged_by_windows_checkout_line_endings(self):
        expected = cache.detector_identity()
        from strokesense import pose_merge
        for module in (pose, pose_merge):
            target = self.root / Path(module.__file__).name
            target.write_bytes(Path(module.__file__).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            mocked = patch.object(module, "__file__", str(target))
            mocked.start()
            self.addCleanup(mocked.stop)
        self.assertEqual(cache.detector_identity(), expected)


class PosePrivacyTests(unittest.TestCase):
    def test_telemetry_disabled_before_ort_import_and_session_creation(self):
        events = []
        real_import = builtins.__import__

        def imported(name, *args, **kwargs):
            if name == "onnxruntime":
                self.assertEqual(os.environ.get("ORT_DISABLE_TELEMETRY"), "1")
                events.append("import")
                return fake_ort
            return real_import(name, *args, **kwargs)

        def session(*args, **kwargs):
            self.assertEqual(events, ["import", "disable"])
            events.append("session")
            return types.SimpleNamespace(get_inputs=lambda: [types.SimpleNamespace(name="input")])

        fake_ort = types.SimpleNamespace(
            disable_telemetry_events=lambda: events.append("disable"),
            get_available_providers=lambda: ["CPUExecutionProvider"],
            SessionOptions=lambda: types.SimpleNamespace(), InferenceSession=session,
        )
        with patch.dict(os.environ, {"ORT_DISABLE_TELEMETRY": "0"}), \
                patch("builtins.__import__", side_effect=imported), \
                patch.object(pose, "ensure_model", return_value=Path("local-model.onnx")):
            pose.PoseDetector(threads=2)
        self.assertEqual(events, ["import", "disable", "session"])


if __name__ == "__main__":
    unittest.main()
