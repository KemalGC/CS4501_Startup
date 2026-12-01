"""Verified pose reuse for the first 19 seconds of one public sample.

Only detector outputs are reused. The last second still invokes the model,
and tracking, stroke measurements, annotation and the report run over all twenty
seconds together. Personal uploads cannot select a cache by a name or API field.
"""
from __future__ import annotations

import hashlib
from importlib.metadata import PackageNotFoundError, version as package_version
import json
import math
from pathlib import Path
from zipfile import BadZipFile, ZipFile
import zlib

import numpy as np

SAMPLE_SHA256 = "05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b"
SAMPLE_BYTES = 7_773_815
SAMPLE_SECONDS = 20
PREFIX_SECONDS = 19
# An older checked-in artifact is a historical test fixture, not a complete
# 19-second cache. CPU worker builds generate the new bundle offline.
SOURCE_FPS = 30
SOURCE_FRAMES = 600
WIDTH, HEIGHT = 1920, 1080
FORMAT_VERSION = 1
CACHE_DIRECTORY = Path(__file__).with_name("sample_data")
MAX_CACHE_BYTES = 4 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024
MAX_EXPANDED_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 220
MAX_DETECTIONS_PER_CALL = 128


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def detector_identity():
    """Invalidate prepared output when the pinned model or detector code changes."""
    from . import pose, pose_merge
    import cv2
    return {
        "model_sha256": pose.MODEL_SHA256,
        "input_size": 640, "confidence": 0.25, "iou": 0.5,
        # Git may convert source line endings in the user's Windows checkout
        # before Docker copies it. Normalize source text only, never media/model.
        "pose_sha256": hashlib.sha256(Path(pose.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "postprocess_sha256": hashlib.sha256(Path(pose_merge.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "postprocess_version": pose_merge.VERSION,
        "runtime": {"onnxruntime": package_version("onnxruntime"),
                    "opencv": cv2.__version__, "numpy": np.__version__},
    }


def frame_sha256(frame):
    return hashlib.sha256(np.ascontiguousarray(frame).tobytes()).hexdigest()


def call_key(frame_digest, tiles):
    # The dominant-crew pilot and extraction use different tile plans even for
    # the same frame. Never reuse detections from a different set of crops.
    crops = None if tiles is None else [[int(v) for v in tile] for tile in tiles]
    value = json.dumps([frame_digest, crops], separators=(",", ":"))
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _hex_digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _tiles_key(tiles):
    return None if tiles is None else tuple(tuple(int(v) for v in tile) for tile in tiles)


class PreparedEntries(dict):
    """Validated entries also indexed by source frame and exact crop plan."""
    def __init__(self, entries, by_frame_tiles):
        super().__init__(entries)
        self.by_frame_tiles = by_frame_tiles


def _read_bundle(directory):
    directory = Path(directory)
    manifest_path, array_path = directory / "rowing-20s-prefix.json", directory / "rowing-20s-prefix.npz"
    for path, maximum in ((manifest_path, MAX_MANIFEST_BYTES), (array_path, MAX_CACHE_BYTES)):
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= maximum:
            raise ValueError("invalid_sample_cache_file")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = {
        "version": FORMAT_VERSION, "source_sha256": SAMPLE_SHA256,
        "source_bytes": SAMPLE_BYTES, "source_frames": SOURCE_FRAMES,
        "source_fps": SOURCE_FPS,
        "width": WIDTH, "height": HEIGHT, "detector": detector_identity(),
    }
    if not isinstance(manifest, dict) or any(manifest.get(k) != v for k, v in expected.items()):
        raise ValueError("incompatible_sample_cache")
    bundle_prefix = manifest.get("prefix_seconds")
    if type(bundle_prefix) is not int or bundle_prefix != PREFIX_SECONDS:
        raise ValueError("incompatible_sample_cache_prefix")
    if manifest.get("arrays_sha256") != file_sha256(array_path):
        raise ValueError("sample_cache_integrity_failed")
    entries = manifest.get("entries")
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_ENTRIES:
        raise ValueError("invalid_sample_cache_entries")
    keys = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid_sample_cache_entry")
        index = entry.get("source_frame")
        if type(index) is not int or not 0 <= index < bundle_prefix * SOURCE_FPS:
            raise ValueError("sample_cache_includes_live_tail")
        digest, tiles, key = entry.get("frame_sha256"), entry.get("tiles"), entry.get("key")
        if not _hex_digest(digest) or not _hex_digest(key) or key in keys:
            raise ValueError("invalid_sample_cache_key")
        if tiles is not None:
            if not isinstance(tiles, list) or len(tiles) > 128:
                raise ValueError("invalid_sample_cache_tiles")
            for tile in tiles:
                if (not isinstance(tile, list) or len(tile) != 4
                        or any(type(v) is not int for v in tile)
                        or not 0 <= tile[0] < tile[2] <= WIDTH
                        or not 0 <= tile[1] < tile[3] <= HEIGHT):
                    raise ValueError("invalid_sample_cache_tile")
        if key != call_key(digest, tiles):
            raise ValueError("invalid_sample_cache_key")
        keys.add(key)
    # Check expanded ZIP sizes before NumPy allocates arrays; never unpickle data.
    with ZipFile(array_path) as archive:
        members = archive.infolist()
        if (len(members) != 4 or {i.filename for i in members} != {
                "counts.npy", "boxes.npy", "scores.npy", "keypoints.npy"}
                or sum(i.file_size for i in members) > MAX_EXPANDED_BYTES):
            raise ValueError("invalid_sample_cache_archive")
        for member in members:
            with archive.open(member) as stream:
                version = np.lib.format.read_magic(stream)
                if version == (1, 0):
                    shape, _, dtype = np.lib.format.read_array_header_1_0(stream)
                elif version == (2, 0):
                    shape, _, dtype = np.lib.format.read_array_header_2_0(stream)
                else:
                    raise ValueError("invalid_sample_cache_array_version")
                if member.filename == "counts.npy":
                    valid = shape == (len(entries),) and dtype.kind in "iu"
                else:
                    suffix = {"boxes.npy": (4,), "scores.npy": (), "keypoints.npy": (17, 3)}[member.filename]
                    valid = (len(shape) == len(suffix) + 1 and shape[1:] == suffix
                             and 0 <= shape[0] <= len(entries) * MAX_DETECTIONS_PER_CALL
                             and dtype.kind == "f")
                if (not valid or dtype.itemsize not in (4, 8)
                        or stream.tell() + math.prod(shape) * dtype.itemsize != member.file_size):
                    raise ValueError("invalid_sample_cache_array_header")
    with np.load(array_path, allow_pickle=False) as arrays:
        counts = arrays["counts"]
        if (counts.shape != (len(entries),) or counts.dtype.kind not in "iu"
                or np.any(counts < 0) or np.any(counts > MAX_DETECTIONS_PER_CALL)):
            raise ValueError("invalid_sample_cache_counts")
        total = int(counts.sum())
        boxes, scores, keypoints = (arrays[k] for k in ("boxes", "scores", "keypoints"))
        for array, shape in ((boxes, (total, 4)), (scores, (total,)), (keypoints, (total, 17, 3))):
            if array.shape != shape or array.dtype.kind != "f" or not np.isfinite(array).all():
                raise ValueError("invalid_sample_cache_detections")
        if (np.any(scores < 0) or np.any(scores > 1)
                or np.any(keypoints[..., 2] < 0) or np.any(keypoints[..., 2] > 1)):
            raise ValueError("invalid_sample_cache_confidence")
        offsets = np.r_[0, np.cumsum(counts)]
        # Never expose a source frame at or beyond the final-second boundary.
        data = {entry["key"]: (entry["source_frame"], boxes[a:b].copy(), scores[a:b].copy(), keypoints[a:b].copy())
                for entry, a, b in zip(entries, offsets[:-1], offsets[1:])}
        indexed = {(entry["source_frame"], _tiles_key(entry["tiles"])): data[entry["key"]]
                   for entry in entries}
        if len(indexed) != len(entries):
            raise ValueError("ambiguous_sample_frame_tile_plan")
        return PreparedEntries(data, indexed)


class PreparedSampleDetector:
    """Return immutable prepared prefix detections, forwarding every cache miss."""
    def __init__(self, detector, entries, *, verified_video=None):
        self.detector = detector
        self.entries = entries
        self.verified_video = verified_video
        self.indexed_prefix_frames = 0
        self.reused_calls = self.fresh_calls = 0
        self.reused_frames = set()
        self.fresh_frames = set()

    def __call__(self, frame, tiles=None):
        return self.detect_at_frame(frame, tiles=tiles, source_frame=None)

    def detect_at_frame(self, frame, *, tiles=None, source_frame=None):
        cached = None
        if (type(source_frame) is int and 0 <= source_frame < PREFIX_SECONDS * SOURCE_FPS
                and frame.dtype == np.uint8 and frame.shape == (HEIGHT, WIDTH, 3)):
            cached = self.entries.get(call_key(frame_sha256(frame), tiles))
        if cached is None or cached[0] != source_frame:
            self.fresh_calls += 1
            if type(source_frame) is int:
                self.fresh_frames.add(source_frame)
            return self.detector(frame, tiles=tiles)
        source_frame, *arrays = cached
        self.reused_calls += 1
        self.reused_frames.add(source_frame)
        # Downstream code may mutate detections. Each call owns its arrays.
        return tuple(array.copy() for array in arrays)

    def extract_fixed_video(self, video, *, tiles, target_fps, start, duration, progress=None):
        """Skip decoding verified prefix frames; seek and infer the actual tail.

        The exact source hash and pinned decoder/model are verified before
        constructing the wrapper. Recheck the source here, require the entire
        indexed prefix for the *live pilot's* tile plan, and verify frame
        positions after seeking. Any incompatibility uses normal extraction.
        """
        if (self.verified_video is None or not isinstance(self.entries, PreparedEntries)
                or target_fps != 10 or start != 0 or duration is not None
                or Path(video).resolve() != self.verified_video):
            return None
        video = Path(video)
        try:
            if video.is_symlink() or video.stat().st_size != SAMPLE_BYTES or file_sha256(video) != SAMPLE_SHA256:
                return None
        except OSError:
            return None
        boundary = PREFIX_SECONDS * SOURCE_FPS
        indices = range(0, boundary, 3)
        tile_key = _tiles_key(tiles)
        prefix = [self.entries.by_frame_tiles.get((i, tile_key)) for i in indices]
        if any(entry is None or entry[0] != i for i, entry in zip(indices, prefix)):
            return None
        import cv2
        cap = cv2.VideoCapture(str(video))
        tail = []
        try:
            if (not cap.isOpened() or cap.get(cv2.CAP_PROP_FPS) != SOURCE_FPS
                    or cap.get(cv2.CAP_PROP_FRAME_COUNT) != SOURCE_FRAMES
                    or not cap.set(cv2.CAP_PROP_POS_FRAMES, boundary)):
                return None
            for i in range(boundary, SOURCE_FRAMES):
                if int(round(cap.get(cv2.CAP_PROP_POS_FRAMES))) != i:
                    return None
                ok, frame = cap.read()
                if not ok or frame is None or frame.shape != (HEIGHT, WIDTH, 3):
                    return None
                if i % 3 == 0:
                    tail.append((i, frame))
            if len(tail) != (SOURCE_FRAMES - boundary) // 3:
                return None
        except (cv2.error, OSError, ValueError):
            return None
        finally:
            cap.release()
        # Only commit counters after successful validation of the seek.
        detections = [(entry[1].copy(), entry[3].copy()) for entry in prefix]
        self.reused_calls += len(prefix)
        self.indexed_prefix_frames += len(prefix)
        self.reused_frames.update(indices)
        for i, frame in tail:
            boxes, _, points = self.detect_at_frame(frame, tiles=tiles, source_frame=i)
            detections.append((boxes, points))
            if progress and len(detections) % 10 == 0:
                progress(len(detections), SOURCE_FRAMES // 3)
        return detections, {"fps": SOURCE_FPS / 3, "width": WIDTH, "height": HEIGHT,
                            "start": start, "stride": 3}

    def reuse_statistics(self):
        return {
            "version": FORMAT_VERSION, "sample": "rowing-20s",
            "source_sha256": SAMPLE_SHA256,
            "reuse_eligible_prefix_seconds": PREFIX_SECONDS,
            "always_fresh_tail_seconds": SAMPLE_SECONDS - PREFIX_SECONDS,
            "reused_prefix_detector_calls": self.reused_calls,
            "reused_prefix_source_frames": len(self.reused_frames),
            "fresh_detector_calls": self.fresh_calls,
            "indexed_prefix_frames": self.indexed_prefix_frames,
        }

    def processing_metadata(self, *, sampled_frames, analysis_fps):
        tail = set(range(PREFIX_SECONDS * SOURCE_FPS, SOURCE_FRAMES, 3))
        if sampled_frames != 200 or analysis_fps != 10 or not tail <= self.fresh_frames:
            raise ValueError("incomplete_prepared_sample_analysis")
        return {**self.reuse_statistics(), "report_scope_seconds": SAMPLE_SECONDS,
                "observed_fresh_tail_sampled_frames": len(tail),
                "full_clip_measurements_recomputed": True}


def prepared_sample_detector(video, detector, *, model_path=None, directory=CACHE_DIRECTORY):
    """Use only the bundled cache for exact source/model bytes; otherwise infer."""
    from .pose import DEFAULT_MODEL, MODEL_BYTES, MODEL_SHA256
    video, model = Path(video), Path(model_path or DEFAULT_MODEL)
    try:
        if (video.is_symlink() or video.stat().st_size != SAMPLE_BYTES
                or file_sha256(video) != SAMPLE_SHA256
                or model.is_symlink() or model.stat().st_size != MODEL_BYTES
                or file_sha256(model) != MODEL_SHA256
                or detector.conf != .25 or detector.iou != .5 or detector.size != 640
                or detector.sess.get_providers() != ["CPUExecutionProvider"]):
            return detector
        return PreparedSampleDetector(detector, _read_bundle(directory), verified_video=video.resolve())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, BadZipFile,
            PackageNotFoundError, zlib.error):
        # An absent/outdated/invalid optimization never replaces a real analysis.
        return detector
