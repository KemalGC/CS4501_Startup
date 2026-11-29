"""Build a public, read-only sample report from the exact shipped 20-second clip.

Run from the repository root after installing strokesense/requirements-demo-hosted.txt:
    python website-aws-dev/build_public_sample.py

This does real CPU inference with the verified 16-second prepared detection prefix,
then recomputes the last four seconds. It publishes NOTHING if any required
artifact is missing or the source/video identity differs. No AWS jobs are started.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website-aws-dev"
SOURCE = WEBSITE / "sample-media" / "rowing-20s.mp4"
DEST = WEBSITE / "sample-media" / "public-results"
SOURCE_BYTES = 7_773_815
SOURCE_SHA256 = "05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build() -> None:
    if not SOURCE.is_file() or SOURCE.stat().st_size != SOURCE_BYTES or sha256(SOURCE) != SOURCE_SHA256:
        raise RuntimeError("Public sample changed: refusing to publish a report for a different recording")
    if DEST.exists():
        raise RuntimeError("Remove the previous public-results directory explicitly before replacing a published report")
    with tempfile.TemporaryDirectory(prefix="strokesense-public-sample-") as tmp:
        tmp_path = Path(tmp)
        cmd = [
            sys.executable, "-m", "strokesense.cli", str(SOURCE),
            "--out", str(tmp_path), "--fps", "10", "--dominant-crew",
            "--fresh", "--prepared-sample-cache",
        ]
        subprocess.run(cmd, cwd=ROOT / "strokesense", check=True)
        candidates = [item for item in tmp_path.iterdir() if item.is_dir()]
        if len(candidates) != 1:
            raise RuntimeError("Expected exactly one generated analysis directory")
        result = candidates[0]
        report = result / "report.html"
        metrics = result / "metrics.json"
        videos = list(result.glob("*_annotated.mp4"))
        if not report.is_file() or not metrics.is_file() or len(videos) != 1:
            raise RuntimeError("Sample analysis did not produce both the complete report and annotated video")
        data = json.loads(metrics.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not data:
            raise RuntimeError("Generated metrics are empty")
        processing = (data.get("sync") or {}).get("sample_processing") or {}
        if (processing.get("source_sha256") != SOURCE_SHA256
                or processing.get("reuse_eligible_prefix_seconds") != 16
                or processing.get("always_fresh_tail_seconds") != 4
                or processing.get("observed_fresh_tail_sampled_frames") != 40
                or processing.get("full_clip_measurements_recomputed") is not True
                or processing.get("reused_prefix_source_frames", 0) < 120):
            raise RuntimeError("Prepared cache or fresh four-second tail was not verified; refusing to publish")
        if report.stat().st_size == 0 or videos[0].stat().st_size == 0:
            raise RuntimeError("Generated sample artifacts are empty")
        staging = tmp_path / "publish"
        staging.mkdir()
        for src, name in [(report, "report.html"), (metrics, "metrics.json"),
                          (videos[0], "annotated.mp4")]:
            shutil.copyfile(src, staging / name)
        manifest = {
            "version": 1,
            "source_sha256": SOURCE_SHA256,
            "clip_seconds": 20,
            "mode": "precomputed-full-result",
            "fresh_tail_seconds_at_build": 4,
            "report_sha256": sha256(staging / "report.html"),
            "annotated_sha256": sha256(staging / "annotated.mp4"),
        }
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        # Publish only after all output is verified. Static website never
        # launches analysis for an anonymous browser or accesses private S3.
        staging.rename(DEST)


if __name__ == "__main__":
    build()
