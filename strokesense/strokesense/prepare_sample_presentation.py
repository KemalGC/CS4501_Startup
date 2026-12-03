"""Prepare real presentation assets in the pinned, offline CPU image."""
from __future__ import annotations

import argparse
from pathlib import Path
import tempfile

from .cli import analyse_video
from .sample_cache import SAMPLE_BYTES, SAMPLE_SHA256, file_sha256


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.video.is_symlink() or args.video.stat().st_size != SAMPLE_BYTES or file_sha256(args.video) != SAMPLE_SHA256:
        raise ValueError("not_the_verified_public_sample")
    with tempfile.TemporaryDirectory(prefix="sample-presentation-") as results:
        result = analyse_video(args.video, out_dir=results, fps=10, dominant=True,
                               reuse=False, threads=2, prepared_sample_cache=True,
                               record_presentation=args.out)
        if result is None or not (args.out / "manifest.json").is_file():
            raise ValueError("sample_presentation_missing")
    print("Verified fixed-sample presentation assets; no complete report is bundled.")


if __name__ == "__main__":
    main()
