"""Prepare and verify the public sample's real prefix detections, entirely locally.

Run from the repository root with PYTHONPATH=strokesense:
  python -m strokesense.prepare_sample_cache website-aws-dev/sample-media/rowing-20s.mp4

This runs the existing pinned model on the whole clip for a baseline, retains
only prefix detector outputs, then verifies an independent run with a fresh tail.
It never connects to AWS or creates a user's analysis.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import cv2
import numpy as np

from . import sample_cache as cache
from .dominant import run_video
from .pose import PoseDetector


def prefix_frame_indices(video):
    """Exclude any prefix pixels that also occur in the tail from cache reuse."""
    cap = cv2.VideoCapture(str(video))
    prefix, tail, index = {}, set(), 0
    try:
        if not cap.isOpened() or cap.get(cv2.CAP_PROP_FPS) != cache.SOURCE_FPS:
            raise ValueError("sample_source_fps_changed")
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if frame.shape != (cache.HEIGHT, cache.WIDTH, 3):
                raise ValueError("sample_source_dimensions_changed")
            digest = cache.frame_sha256(frame)
            if index < cache.PREFIX_SECONDS * cache.SOURCE_FPS:
                prefix.setdefault(digest, index)
            else:
                tail.add(digest)
            index += 1
            if index > cache.SOURCE_FRAMES:
                raise ValueError("sample_source_length_changed")
    finally:
        cap.release()
    if index != cache.SOURCE_FRAMES:
        raise ValueError("sample_source_length_changed")
    for digest in tail:
        prefix.pop(digest, None)
    return prefix


class RecordingDetector:
    def __init__(self, detector, prefix_frames):
        self.detector, self.prefix_frames = detector, prefix_frames
        self.entries, self.arrays = [], []
        self.keys = set()

    def __call__(self, frame, tiles=None):
        values = self.detector(frame, tiles=tiles)
        digest = cache.frame_sha256(frame)
        key = cache.call_key(digest, tiles)
        if digest in self.prefix_frames and key not in self.keys:
            self.keys.add(key)
            self.entries.append({
                "key": key, "frame_sha256": digest,
                "source_frame": self.prefix_frames[digest],
                "tiles": None if tiles is None else [[int(v) for v in tile] for tile in tiles],
            })
            self.arrays.append(tuple(array.copy() for array in values))
        return values


def write_bundle(entries, arrays, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    array_path = directory / "rowing-20s-prefix.npz"
    np.savez_compressed(
        array_path, counts=np.asarray([len(b) for b, _, _ in arrays], dtype=np.int32),
        boxes=np.concatenate([b for b, _, _ in arrays]),
        scores=np.concatenate([s for _, s, _ in arrays]),
        keypoints=np.concatenate([k for _, _, k in arrays]),
    )
    manifest = {
        "version": cache.FORMAT_VERSION, "source_sha256": cache.SAMPLE_SHA256,
        "source_bytes": cache.SAMPLE_BYTES, "source_frames": cache.SOURCE_FRAMES,
        "source_fps": cache.SOURCE_FPS, "width": cache.WIDTH, "height": cache.HEIGHT,
        "prefix_seconds": cache.PREFIX_SECONDS, "detector": cache.detector_identity(),
        "arrays_sha256": cache.file_sha256(array_path), "entries": entries,
    }
    (directory / "rowing-20s-prefix.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    cache._read_bundle(directory)  # The production reader must accept the artifact.


def verify_equal(baseline, repeated):
    left_dets, left_meta, left_audit = baseline
    right_dets, right_meta, right_audit = repeated
    if left_meta != right_meta or left_audit != right_audit or len(left_dets) != len(right_dets):
        raise ValueError("sample_cache_changed_full_clip_extraction")
    for left, right in zip(left_dets, right_dets):
        for a, b in zip(left, right):
            if not np.array_equal(a, b):
                raise ValueError("sample_cache_changed_detections")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("video")
    ap.add_argument("--out", default=str(cache.CACHE_DIRECTORY))
    ap.add_argument("--threads", type=int, default=2)
    args = ap.parse_args(argv)
    video = Path(args.video)
    if video.stat().st_size != cache.SAMPLE_BYTES or cache.file_sha256(video) != cache.SAMPLE_SHA256:
        raise ValueError("not_the_verified_public_sample")
    prefix = prefix_frame_indices(video)
    detector = PoseDetector(threads=args.threads)
    if detector.sess.get_providers() != ["CPUExecutionProvider"]:
        raise ValueError("prepare_sample_on_cpu_only")
    recorder = RecordingDetector(detector, prefix)
    before = time.monotonic()
    baseline = run_video(video, recorder, target_fps=10,
                         progress=lambda i, n: print(f"Baseline frames {i}/{n}", flush=True))
    baseline_seconds = time.monotonic() - before
    write_bundle(recorder.entries, recorder.arrays, args.out)
    wrapped = cache.prepared_sample_detector(video, detector, directory=args.out)
    if not isinstance(wrapped, cache.PreparedSampleDetector):
        raise ValueError("sample_cache_not_loaded")
    before = time.monotonic()
    repeated = run_video(video, wrapped, target_fps=10,
                         progress=lambda i, n: print(f"Verified frames {i}/{n}", flush=True))
    repeated_seconds = time.monotonic() - before
    verify_equal(baseline, repeated)
    # Four cached pilot calls, 190 cached extraction calls, one fresh pilot
    # call and 10 fresh extraction calls. Check the actual frame sets too.
    boundary = cache.PREFIX_SECONDS * cache.SOURCE_FPS
    if (wrapped.reused_calls != 194 or wrapped.fresh_calls != 11
            or not set(range(0, boundary, 3)) <= wrapped.reused_frames
            or not set(range(boundary, cache.SOURCE_FRAMES, 3)) <= wrapped.fresh_frames
            or any(frame >= boundary for frame in wrapped.reused_frames)
            or any(frame < boundary for frame in wrapped.fresh_frames)):
        raise ValueError("unexpected_sample_reuse_coverage")
    print(json.dumps({
        "status": "VERIFIED", "baseline_seconds": baseline_seconds,
        "prefix_reuse_seconds": repeated_seconds,
        "full_clip_detections_identical": True,
        "processing": wrapped.processing_metadata(sampled_frames=len(repeated[0]), analysis_fps=repeated[1]["fps"]),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
