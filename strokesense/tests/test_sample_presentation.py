"""Offline regression tests for the exact-state presentation fast path."""
from dataclasses import dataclass
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

import numpy as np

from strokesense import sample_presentation as media
from strokesense import sample_cache as cache


@dataclass
class State:
    points: np.ndarray
    label: str


class PresentationTests(unittest.TestCase):
    def test_fingerprint_changes_for_pose_strokes_and_sync_but_not_provenance(self):
        pose = State(np.array([[1.0, 2.0]]), "pose")
        row = State(np.array([3., 4.]), "row")
        sync = {"per_seat": {"R1": 1.0}, "sample_processing": {"old": True}}
        expected = media.fingerprint(pose, [row], sync)
        self.assertEqual(expected, media.fingerprint(pose, [row], {**sync, "sample_processing": {"new": True}, "media": {}}))
        self.assertNotEqual(expected, media.fingerprint(State(pose.points + 1, "pose"), [row], sync))
        self.assertNotEqual(expected, media.fingerprint(pose, [State(row.points, "changed")], sync))
        self.assertNotEqual(expected, media.fingerprint(pose, [row], {"per_seat": {"R1": 2.0}}))

    def test_record_copy_and_reject_changed_state_or_tampered_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "bundle"
            video = root / "video.mp4"
            photo = root / "seat_R1_catch.jpg"
            video.write_bytes(b"video")
            photo.write_bytes(b"photo")
            key = "a" * 64
            recorder = media.Recorder(bundle, key)
            recorder.record_video(video)
            rower = types.SimpleNamespace(tid=0)
            req = [(1, rower, photo)]
            recorder.record_snapshots(req, {photo})
            recorder.chart("chart_sync.png", lambda: "data:image/png;base64,iVBORw0KGgo=")
            recorder.finish()
            self.assertIsNone(media.load("b" * 64, bundle))
            loaded = media.load(key, bundle)
            target = root / "out"
            target.mkdir()
            self.assertEqual(loaded.copy_video(target / "new.mp4").read_bytes(), b"video")
            target_photo = target / photo.name
            self.assertEqual(loaded.copy_snapshots([(1, rower, target_photo)]), {target_photo})
            self.assertEqual(target_photo.read_bytes(), b"photo")
            self.assertIsNone(loaded.copy_snapshots([(2, rower, target_photo)]))
            self.assertEqual(loaded.chart("chart_sync.png", lambda: self.fail("chart was regenerated")), "data:image/png;base64,iVBORw0KGgo=")
            self.assertEqual(loaded.charts_reused, 1)
            (bundle / "annotated.mp4").write_bytes(b"other")
            self.assertIsNone(media.load(key, bundle))

    def test_live_tail_required_before_presentation_eligibility(self):
        data = {"source_sha256": media.SAMPLE_SHA256, "reuse_eligible_prefix_seconds": 19,
                "observed_fresh_tail_sampled_frames": 10, "reused_prefix_detector_calls": 194,
                "fresh_detector_calls": 11, "report_scope_seconds": 20,
                "full_clip_measurements_recomputed": True}
        self.assertTrue(media.eligible(data))
        for key, value in (("fresh_detector_calls", 0), ("observed_fresh_tail_sampled_frames", 9),
                           ("full_clip_measurements_recomputed", False), ("source_sha256", "other")):
            self.assertFalse(media.eligible({**data, key: value}))


class IndexedExtractionTests(unittest.TestCase):
    def test_exact_prefix_indices_seek_and_infer_every_tail_frame(self):
        import cv2
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "sample.mp4"
            video.write_bytes(b"sample")
            frame = np.full((2, 3, 3), 17, np.uint8)
            tiles = [(0, 0, 3, 2)]
            values = (np.zeros((1, 4)), np.ones(1), np.zeros((1, 17, 3)))
            entries = {(i, cache._tiles_key(tiles)): (i, *values) for i in range(0, 570, 3)}
            decoded, inferred = [], []

            class Capture:
                def __init__(self, path):
                    self.pos = 0
                def isOpened(self):
                    return True
                def get(self, field):
                    return {cv2.CAP_PROP_FPS: 30, cv2.CAP_PROP_FRAME_COUNT: 600,
                            cv2.CAP_PROP_POS_FRAMES: self.pos}[field]
                def set(self, field, value):
                    self.pos = value
                    return True
                def read(self):
                    decoded.append(self.pos)
                    self.pos += 1
                    return True, frame.copy()
                def release(self):
                    pass

            def infer(image, tiles=None):
                inferred.append(1)
                return tuple(a.copy() for a in values)

            wrapped = cache.PreparedSampleDetector(infer, cache.PreparedEntries({}, entries), verified_video=video.resolve())
            with patch.object(cache, "SAMPLE_BYTES", video.stat().st_size), \
                    patch.object(cache, "SAMPLE_SHA256", cache.file_sha256(video)), \
                    patch.object(cache, "WIDTH", 3), patch.object(cache, "HEIGHT", 2), \
                    patch.object(cv2, "VideoCapture", Capture):
                self.assertIsNone(wrapped.extract_fixed_video(video, tiles=None, target_fps=10, start=0, duration=None))
                result = wrapped.extract_fixed_video(video, tiles=tiles, target_fps=10, start=0, duration=None)
            dets, metadata = result
            self.assertEqual(len(dets), 200)
            self.assertEqual(metadata["fps"], 10)
            self.assertEqual(decoded, list(range(570, 600)))
            self.assertEqual(len(inferred), 10)
            self.assertEqual(wrapped.indexed_prefix_frames, 190)
            self.assertEqual(wrapped.fresh_frames, set(range(570, 600, 3)))
            self.assertEqual(wrapped.reused_calls, 190)


if __name__ == "__main__":
    unittest.main()
