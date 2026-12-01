"""Build-time measured assets for one exact, fixed public demo clip.

No uploaded video can reuse this bundle unless its bytes exactly match the
known public clip. The bundle contains real measurements, never generated LLM
feedback, and is verified before copying into a fresh per-job directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

SAMPLE_BYTES = 7_773_815
SAMPLE_SHA256 = "05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b"
SAMPLE_SECONDS = 20
SAMPLED_FRAMES = 200
ANALYSIS_FPS = 10
SCHEMA = "strokesense-prepared-demo-v1"
BUNDLE = Path("/app/prepared-demo")
COACHING_BUNDLE = Path("/app/prepared-demo-coaching.json")
REQUIRED = frozenset(("report.html", "metrics.json", "mistake_frames.json", "original_annotated.mp4"))
LIMITS = {"report.html": 24 * 1024 * 1024, "metrics.json": 16 * 1024 * 1024,
          "mistake_frames.json": 64 * 1024, "original_annotated.mp4": 120 * 1024 * 1024}
PHOTO_LIMIT = 2 * 1024 * 1024
PHOTO_TOTAL_LIMIT = 36 * 1024 * 1024
PHOTO_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}\.jpg\Z")


class PreparedDemoError(ValueError):
    pass


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def matches(video):
    video = Path(video)
    return (video.suffix.lower() == ".mp4" and not video.is_symlink()
            and video.is_file() and video.stat().st_size == SAMPLE_BYTES
            and file_sha256(video) == SAMPLE_SHA256)


def _file_info(path, maximum):
    if path.is_symlink() or not path.is_file():
        raise PreparedDemoError("missing_prepared_asset")
    size = path.stat().st_size
    if not 0 < size <= maximum:
        raise PreparedDemoError("invalid_prepared_asset_size")
    return {"bytes": size, "sha256": file_sha256(path)}


def _identity():
    return {"schema": SCHEMA, "source_sha256": SAMPLE_SHA256, "source_bytes": SAMPLE_BYTES,
            "source_seconds": SAMPLE_SECONDS, "analysis_fps": ANALYSIS_FPS,
            "sampled_frames": SAMPLED_FRAMES, "live_pose_frames": 0}


def _verify(bundle):
    from . import artifacts
    bundle = Path(bundle)
    if bundle.is_symlink() or not bundle.is_dir():
        raise PreparedDemoError("missing_prepared_bundle")
    manifest_file = bundle / "manifest.json"
    _file_info(manifest_file, 64 * 1024)
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or any(manifest.get(k) != v for k, v in _identity().items()):
        raise PreparedDemoError("invalid_prepared_identity")
    files = manifest.get("files")
    if not isinstance(files, dict) or not REQUIRED <= files.keys() or len(files) > len(REQUIRED) + 128:
        raise PreparedDemoError("invalid_prepared_files")
    photo_total = 0
    for name, expected in files.items():
        if name not in REQUIRED and not PHOTO_NAME.fullmatch(name):
            raise PreparedDemoError("invalid_prepared_filename")
        actual = _file_info(bundle / name, LIMITS.get(name, PHOTO_LIMIT))
        if actual != expected:
            raise PreparedDemoError("prepared_asset_integrity")
        if name not in REQUIRED:
            photo_total += actual["bytes"]
    if photo_total > PHOTO_TOTAL_LIMIT:
        raise PreparedDemoError("prepared_photos_too_large")
    if {p.name for p in bundle.iterdir()} != set(files) | {"manifest.json"}:
        raise PreparedDemoError("unexpected_prepared_files")
    gallery = json.loads((bundle / "mistake_frames.json").read_text(encoding="utf-8"))
    if type(gallery.get("version")) is not int or gallery["version"] != 1:
        raise PreparedDemoError("invalid_prepared_gallery")
    names = artifacts.frame_names(artifacts.validate_rowers(gallery.get("rowers")))
    if names != set(files) - REQUIRED:
        raise PreparedDemoError("prepared_gallery_mismatch")
    report = (bundle / "report.html").read_bytes()
    if b"data-strokesense-llm" in report:
        raise PreparedDemoError("unexpected_precomputed_llm_feedback")
    return manifest


def restore(video, results, *, bundle=None):
    """Return true only for the exact verified demo; other clips get full inference."""
    if not matches(video):
        return False
    bundle = Path(bundle) if bundle is not None else BUNDLE
    try:
        manifest = _verify(bundle)
        results = Path(results)
        destination = results / "prepared-public-demo"
        destination.mkdir(parents=True, exist_ok=False)
        try:
            for name, expected in manifest["files"].items():
                target = destination / name
                shutil.copyfile(bundle / name, target)
                if _file_info(target, LIMITS.get(name, PHOTO_LIMIT)) != expected:
                    raise PreparedDemoError("prepared_copy_integrity")
        except Exception:
            shutil.rmtree(destination, ignore_errors=True)
            raise
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise PreparedDemoError("prepared_demo_unavailable") from exc
    return True


def prepare(video, out):
    """Execute the full real pinned pose pipeline offline during the image build."""
    from strokesense.cli import analyse_video
    from . import worker
    video, out = Path(video), Path(out)
    if not matches(video):
        raise PreparedDemoError("not_the_verified_public_sample")
    with tempfile.TemporaryDirectory(prefix="demo-measurements-") as work:
        root = Path(work)
        result = analyse_video(video, out_dir=root, fps=ANALYSIS_FPS, dominant=True,
                               reuse=False, threads=2, prepared_sample_cache=False)
        if result is None:
            raise PreparedDemoError("demo_has_no_usable_measurements")
        pose = result["pose"]
        if pose.n_frames != SAMPLED_FRAMES or pose.fps != ANALYSIS_FPS or pose.start != 0:
            raise PreparedDemoError("incomplete_demo_measurements")
        worker._report_payload(root, "0" * 32)
        media, specs = worker._media_manifest(root)
        if not media["video_available"]:
            raise PreparedDemoError("demo_annotation_missing")
        source = result["dir"]
        out.mkdir(parents=True, exist_ok=False)
        for name in REQUIRED:
            shutil.copyfile(source / name, out / name)
        for path, key, _, _ in specs:
            if key.startswith("frames/"):
                shutil.copyfile(path, out / path.name)
        report = out / "report.html"
        html = report.read_text(encoding="utf-8").replace(" · generated ", " · measurements prepared ", 1)
        if "<main>" not in html:
            raise PreparedDemoError("invalid_demo_report")
        html = html.replace("<main>", '<main><section class="card wide"><h2>Prepared demo measurements</h2>'
                            '<p>Pose tracking, technique metrics and annotated footage were computed '
                            'in advance for this fixed public sample. Some Qwen coaching is also prepared '
                            'in advance; the remaining feedback is generated when you run the demo.</p></section>', 1)
        report.write_text(html, encoding="utf-8")
        manifest = {**_identity(), "files": {
            path.name: _file_info(path, LIMITS.get(path.name, PHOTO_LIMIT))
            for path in sorted(out.iterdir())
        }}
        (out / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2), encoding="utf-8")
        _verify(out)
    print("Verified all 200 real sample measurements and presentation assets; no LLM output bundled.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("prepare", "measure"):
        command = sub.add_parser(mode)
        command.add_argument("video", type=Path)
        command.add_argument("--out", required=True, type=Path)
        if mode == "measure":
            command.add_argument("--threads", type=int, choices=(2, 4), default=2)
    args = parser.parse_args()
    if args.mode == "prepare":
        prepare(args.video, args.out)
    else:
        from . import worker
        reused = worker._prepare_measurements(args.video, args.out,
                                              worker.DEFAULT_ANALYSIS_TIMEOUT_SECONDS, threads=args.threads)
        if reused:
            print("Verified full 20-second prepared demo; zero live pose frames.")


if __name__ == "__main__":
    main()
