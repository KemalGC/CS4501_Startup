"""Verified, fixed-sample presentation assets; never a cached analysis report.

Only the exact public clip with freshly evaluated final-second poses can use
these assets. Every run recomputes the complete crew tracking and measurements;
the current pose, rowers, stroke data, synchronization and code identity must
match the build-time reference exactly. Any miss renders the actual live result.
"""
from __future__ import annotations

import base64
from dataclasses import is_dataclass
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct

import numpy as np

from .sample_cache import CACHE_DIRECTORY, SAMPLE_SHA256, file_sha256

DIRECTORY = CACHE_DIRECTORY / "presentation"
MAX_FILES = 256
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 80 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024
VIDEO_NAME = "annotated.mp4"
PHOTO = re.compile(r"(?:crew_catch|seat_R[0-9]{1,2}_(?:catch|finish)|fault_[0-9]{1,2}_[a-z_]+)\.jpg")
CHART = re.compile(r"chart_(?:(?:sequence|trunk)_[0-9]{1,2}|sync)(?:_phone)?\.png")


def _allowed(name):
    return isinstance(name, str) and (name == VIDEO_NAME or PHOTO.fullmatch(name) or CHART.fullmatch(name))


def _feed(digest, value):
    """Length-framed, type-tagged hashing; no pickle or executable cache data."""
    def put(kind, raw):
        digest.update(kind)
        digest.update(struct.pack(">Q", len(raw)))
        digest.update(raw)

    if isinstance(value, np.ndarray):
        if value.dtype.hasobject:
            raise ValueError("unsupported_presentation_array")
        array = np.ascontiguousarray(value)
        put(b"A", array.dtype.str.encode("ascii"))
        _feed(digest, array.shape)
        put(b"B", array.tobytes())
    elif isinstance(value, np.generic):
        _feed(digest, value.item())
    elif is_dataclass(value) and not isinstance(value, type):
        put(b"C", type(value).__qualname__.encode("utf-8"))
        _feed(digest, vars(value))
    elif isinstance(value, dict):
        put(b"D", str(len(value)).encode("ascii"))
        for key in sorted(value, key=lambda k: (type(k).__name__, repr(k))):
            _feed(digest, key)
            _feed(digest, value[key])
    elif isinstance(value, (list, tuple)):
        put(b"L" if isinstance(value, list) else b"T", str(len(value)).encode("ascii"))
        for item in value:
            _feed(digest, item)
    elif isinstance(value, (set, frozenset)):
        _feed(digest, sorted(value, key=lambda v: (type(v).__name__, repr(v))))
    elif value is None:
        put(b"N", b"")
    elif type(value) is bool:
        put(b"Q", b"1" if value else b"0")
    elif isinstance(value, int):
        put(b"I", str(value).encode("ascii"))
    elif isinstance(value, float):
        put(b"F", struct.pack(">d", value))
    elif isinstance(value, str):
        put(b"S", value.encode("utf-8"))
    elif isinstance(value, bytes):
        put(b"Y", value)
    else:
        raise TypeError("unsupported_presentation_state")


def fingerprint(pose, rowers, sync):
    digest = hashlib.sha256()
    # The reference and final image contain identical source/runtime. A
    # modified module or changed computed state cannot silently reuse assets.
    code = {p.name: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for p in sorted(Path(__file__).parent.glob("*.py"))}
    state = {key: value for key, value in sync.items() if key not in ("sample_processing", "media")}
    _feed(digest, (SAMPLE_SHA256, code, pose, rowers, state))
    return digest.hexdigest()


def eligible(processing):
    return bool(processing and processing.get("source_sha256") == SAMPLE_SHA256
                and processing.get("reuse_eligible_prefix_seconds") == 19
                and processing.get("observed_fresh_tail_sampled_frames") == 10
                and processing.get("reused_prefix_detector_calls") == 194
                and processing.get("fresh_detector_calls") == 11
                and processing.get("report_scope_seconds") == 20
                and processing.get("full_clip_measurements_recomputed") is True)


def _snapshot_plan(requests):
    plan = [[int(frame), None if rower is None else int(rower.tid), Path(path).name]
            for frame, rower, path in requests]
    if (len(plan) > MAX_FILES or any(not PHOTO.fullmatch(row[2]) for row in plan)
            or len({row[2] for row in plan}) != len(plan)):
        raise ValueError("invalid_presentation_snapshot_plan")
    return plan


def _file_info(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("invalid_presentation_file")
    size = path.stat().st_size
    if not 0 < size <= MAX_FILE_BYTES:
        raise ValueError("invalid_presentation_size")
    return {"bytes": size, "sha256": file_sha256(path)}


class Presentation:
    def __init__(self, directory, manifest):
        self.directory = Path(directory)
        self.manifest = manifest
        self.charts_reused = 0

    def copy_video(self, target):
        shutil.copyfile(self.directory / VIDEO_NAME, target)
        return Path(target)

    def copy_snapshots(self, requests):
        try:
            if _snapshot_plan(requests) != self.manifest["snapshot_plan"]:
                return None
        except (ValueError, TypeError):
            return None
        written = set()
        for _, _, target in requests:
            target = Path(target)
            if target.name in self.manifest["files"]:
                shutil.copyfile(self.directory / target.name, target)
                written.add(target)
        return written

    def chart(self, name, generate):
        if name in self.manifest["files"] and CHART.fullmatch(name):
            self.charts_reused += 1
            return "data:image/png;base64," + base64.b64encode((self.directory / name).read_bytes()).decode("ascii")
        return generate()


def load(state_sha, directory=DIRECTORY):
    """Return None for any mismatch; all actual analysis is still available."""
    try:
        directory = Path(directory)
        path = directory / "manifest.json"
        if directory.is_symlink() or path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_MANIFEST_BYTES:
            return None
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(manifest, dict) or manifest.get("version") != 1
                or manifest.get("source_sha256") != SAMPLE_SHA256
                or manifest.get("state_sha256") != state_sha):
            return None
        entries = manifest.get("files")
        plan = manifest.get("snapshot_plan")
        if (not isinstance(entries, dict) or not 1 <= len(entries) <= MAX_FILES
                or VIDEO_NAME not in entries or not isinstance(plan, list)
                or len(plan) > MAX_FILES):
            return None
        if any(not isinstance(row, list) or len(row) != 3 or type(row[0]) is not int
               or not 0 <= row[0] < 200 or (row[1] is not None and type(row[1]) is not int)
               or not isinstance(row[2], str) or not PHOTO.fullmatch(row[2]) for row in plan):
            return None
        names = {row[2] for row in plan}
        if len(names) != len(plan):
            return None
        total = 0
        for name, expected in entries.items():
            if not _allowed(name) or (PHOTO.fullmatch(name) and name not in names):
                return None
            actual = _file_info(directory / name)
            if expected != actual:
                return None
            total += actual["bytes"]
            if total > MAX_TOTAL_BYTES:
                return None
        return Presentation(directory, manifest)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


class Recorder:
    """Build-time only, populated by a genuine local analysis."""
    def __init__(self, directory, state_sha):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.manifest = {"version": 1, "source_sha256": SAMPLE_SHA256,
                         "state_sha256": state_sha, "files": {}, "snapshot_plan": []}

    def _record(self, name, source):
        if not _allowed(name):
            raise ValueError("invalid_presentation_filename")
        target = self.directory / name
        shutil.copyfile(source, target)
        self.manifest["files"][name] = _file_info(target)

    def record_video(self, source):
        if source is None:
            raise ValueError("sample_reference_video_missing")
        self._record(VIDEO_NAME, source)

    def record_snapshots(self, requests, written):
        self.manifest["snapshot_plan"] = _snapshot_plan(requests)
        for path in sorted(written or ()):
            self._record(Path(path).name, path)

    def chart(self, name, generate):
        result = generate()
        if result is not None:
            if not CHART.fullmatch(name) or not result.startswith("data:image/png;base64,"):
                raise ValueError("invalid_reference_chart")
            target = self.directory / name
            data = base64.b64decode(result.split(",", 1)[1], validate=True)
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("invalid_reference_chart")
            target.write_bytes(data)
            self.manifest["files"][name] = _file_info(target)
        return result

    def finish(self):
        (self.directory / "manifest.json").write_text(json.dumps(self.manifest, indent=2), encoding="utf-8")
        if load(self.manifest["state_sha256"], self.directory) is None:
            raise ValueError("sample_presentation_verification_failed")
