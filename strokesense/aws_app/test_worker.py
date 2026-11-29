"""Offline contract tests for the Fargate CPU worker (no AWS or ONNX needed)."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from aws_app import worker


JOB = "a" * 32
USER = "b" * 24
BUCKET = "strokesense-aws-test"
INPUT = f"uploads/{USER}/{JOB}/original.mp4"
REPORT = f"reports/free/{USER}/{JOB}/report.json"


def config(**changes):
    settings = {
        "STROKESENSE_JOB_ID": JOB,
        "STROKESENSE_USER_HASH": USER,
        "STROKESENSE_S3_BUCKET": BUCKET,
        "STROKESENSE_INPUT_KEY": INPUT,
        "STROKESENSE_REPORT_KEY": REPORT,
    }
    settings.update(changes)
    return settings


def paid_config(**changes):
    settings = config(
        STROKESENSE_ANALYSIS_TIER="paid",
        STROKESENSE_ENABLE_PAID_CPU="true",
        STROKESENSE_CPU_THREADS="4",
        STROKESENSE_REPORT_KEY=f"reports/paid/{USER}/{JOB}/report.json",
    )
    settings.update(changes)
    return settings


def preview_config(**changes):
    settings = config(
        STROKESENSE_ANALYSIS_TIER="free", STROKESENSE_COMPUTE_MODE="premium_preview",
        STROKESENSE_ENABLE_PREMIUM_PREVIEW="true", STROKESENSE_ENABLE_PAID_CPU="false",
        STROKESENSE_CPU_THREADS="4",
    )
    settings.update(changes)
    return settings


class FakeS3:
    def __init__(self, data=b"synthetic bytes for contract test", expected_length=None):
        self.data = data
        self.expected_length = len(data) if expected_length is None else expected_length
        self.puts = []
        self.gets = []

    def head_object(self, **kwargs):
        self.gets.append(("head", kwargs))
        return {"ContentLength": self.expected_length}

    def get_object(self, **kwargs):
        self.gets.append(("get", kwargs))
        return {"Body": io.BytesIO(self.data)}

    def put_object(self, **kwargs):
        body = kwargs["Body"]
        kwargs["Body"] = body.read() if hasattr(body, "read") else body
        self.puts.append(kwargs)


def valid_pipeline(video: Path, results: Path, timeout: int):
    assert video.read_bytes() == b"synthetic bytes for contract test"
    assert timeout == worker.DEFAULT_ANALYSIS_TIMEOUT_SECONDS
    directory = results / "analysis"
    directory.mkdir()
    (directory / "report.html").write_text(
        "<html><body><h1>Measured technique</h1></body></html>", encoding="utf-8"
    )
    (directory / "metrics.json").write_text(
        json.dumps({"rowers": [{"seat": "R1", "strokes": [{"catch_seconds": 1}]}]}),
        encoding="utf-8",
    )


def media_pipeline(video: Path, results: Path, timeout: int):
    valid_pipeline(video, results, timeout)
    folder = results / "analysis"
    (folder / "original_annotated.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + b"video data")
    for name in ("seat_R1_catch.jpg", "fault_1_early_body.jpg", "fault_1_early_body_before.jpg"):
        (folder / name).write_bytes(b"\xff\xd8\xff\xe0jpeg data\xff\xd9")
    (folder / "mistake_frames.json").write_text(json.dumps({
        "version": 1,
        "rowers": {"R1": {
            "snapshots": [{"label": "Catch reference", "time_seconds": 1.2, "filename": "seat_R1_catch.jpg"}],
            "mistake_sequences": [{"code": "early_body", "stroke": 2, "frames": [
                {"label": "Before", "time_seconds": 1.1, "filename": "fault_1_early_body_before.jpg"},
                {"label": "Flagged moment", "time_seconds": 1.3, "filename": "fault_1_early_body.jpg"},
            ]}],
        }},
    }), encoding="utf-8")


class CpuWorkerContractTests(unittest.TestCase):
    def test_uploaded_media_are_private_bounded_and_report_is_last(self):
        store = FakeS3()
        worker.run_job(env=config(), s3=store, pipeline=media_pipeline)
        keys = [obj["Key"] for obj in store.puts]
        prefix = REPORT.removesuffix("report.json")
        self.assertEqual(keys[-3:], [prefix + "artifacts.json", prefix + "runtime-metrics.json", REPORT])
        self.assertEqual(set(keys[:-3]), {
            prefix + "annotated.mp4",
            prefix + "frames/seat_R1_catch.jpg",
            prefix + "frames/fault_1_early_body.jpg",
            prefix + "frames/fault_1_early_body_before.jpg",
        })
        for obj in store.puts:
            self.assertEqual(obj["ServerSideEncryption"], "AES256")
            self.assertEqual(obj["CacheControl"], "private, no-store")
            self.assertEqual(obj["Bucket"], BUCKET)
        self.assertEqual(next(obj for obj in store.puts if obj["Key"].endswith("annotated.mp4"))["ContentType"], "video/mp4")
        manifest = json.loads(store.puts[-3]["Body"])
        self.assertTrue(manifest["video_available"])
        self.assertEqual(manifest["rowers"]["R1"]["mistake_sequences"][0]["frames"][1]["label"], "Flagged moment")
        timing = json.loads(store.puts[-2]["Body"])
        self.assertEqual(timing["job_id"], JOB)
        self.assertNotIn("artifacts", json.loads(store.puts[-1]["Body"]))

    def test_unsafe_gallery_filename_never_publishes_anything(self):
        def unsafe(video, results, timeout):
            media_pipeline(video, results, timeout)
            manifest = results / "analysis" / "mistake_frames.json"
            raw = json.loads(manifest.read_text())
            raw["rowers"]["R1"]["snapshots"][0]["filename"] = "../../another-user/photo.jpg"
            manifest.write_text(json.dumps(raw))
        store = FakeS3()
        with self.assertRaisesRegex(worker.WorkerError, "invalid_media_manifest"):
            worker.run_job(env=config(), s3=store, pipeline=unsafe)
        self.assertEqual(store.puts, [])

    def test_media_upload_failure_does_not_commit_success_report(self):
        store = FakeS3()
        def fail_media(**kwargs):
            if kwargs["Key"].endswith(".jpg"):
                raise OSError("fake S3 write failure")
            store.puts.append(kwargs)
        with patch.object(store, "put_object", side_effect=fail_media):
            with self.assertRaises(OSError):
                worker.run_job(env=config(), s3=store, pipeline=media_pipeline)
        self.assertTrue(all(item["Key"] != REPORT for item in store.puts))

    def test_oversized_annotated_video_does_not_commit_success(self):
        store = FakeS3()
        with patch.object(worker.artifacts, "MAX_VIDEO_BYTES", 12):
            with self.assertRaisesRegex(worker.WorkerError, "invalid_media_artifact_size"):
                worker.run_job(env=config(), s3=store, pipeline=media_pipeline)
        self.assertEqual(store.puts, [])

    def test_uses_private_input_and_commits_valid_report_last(self):
        store = FakeS3()
        worker.run_job(env=config(), s3=store, pipeline=valid_pipeline)
        self.assertEqual([action for action, _ in store.gets], ["head", "get"])
        self.assertEqual(len(store.puts), 2)
        timing = store.puts[0]
        self.assertEqual(timing["Key"], REPORT.replace("report.json", "runtime-metrics.json"))
        measured = json.loads(timing["Body"])
        self.assertEqual(measured["job_id"], JOB)
        self.assertGreaterEqual(measured["analysis_wall_ms"], 0)
        self.assertGreaterEqual(measured["cpu_time_ms"], 0)
        saved = store.puts[1]
        self.assertEqual(saved["Bucket"], BUCKET)
        self.assertEqual(saved["Key"], REPORT)
        self.assertEqual(saved["ServerSideEncryption"], "AES256")
        self.assertIn("application/json", saved["ContentType"])
        payload = json.loads(saved["Body"])
        self.assertEqual(payload["job_id"], JOB)
        self.assertEqual(payload["tier"], "free")
        self.assertEqual(payload["schema_version"], "strokesense-free-report-v1")
        self.assertEqual(payload["compute_profile"], {"vcpus": 2, "memory_mib": 4096, "threads": 2})
        self.assertFalse(payload["coach_validated"])
        self.assertIn("Measured technique", payload["report_html"])
        self.assertEqual(payload["metrics"]["rowers"][0]["seat"], "R1")

    def test_rejects_report_from_another_owner_or_paid_lane(self):
        for bad in (
            config(STROKESENSE_USER_HASH="c" * 24),
            config(STROKESENSE_INPUT_KEY=f"uploads/{USER}/{'c' * 32}/original.mp4"),
            config(STROKESENSE_REPORT_KEY=f"reports/paid/{USER}/{JOB}/report.json"),
            config(STROKESENSE_REPORT_KEY=f"reports/free/{'c' * 24}/{JOB}/report.json"),
        ):
            with self.subTest(bad=bad):
                store = FakeS3()
                with self.assertRaises(worker.WorkerError):
                    worker.run_job(env=bad, s3=store, pipeline=valid_pipeline)
                self.assertEqual(store.gets, [])
                self.assertEqual(store.puts, [])

    def test_rejects_oversized_media_before_download(self):
        store = FakeS3(expected_length=worker.FREE_MAX_VIDEO_BYTES + 1)
        with self.assertRaisesRegex(worker.WorkerError, "invalid_media_size"):
            worker.run_job(env=config(), s3=store, pipeline=valid_pipeline)
        self.assertEqual([action for action, _ in store.gets], ["head"])
        self.assertEqual(store.puts, [])

    def test_rejects_truncated_media_and_does_not_publish(self):
        store = FakeS3(expected_length=999)
        with self.assertRaisesRegex(worker.WorkerError, "incomplete_video_download"):
            worker.run_job(env=config(), s3=store, pipeline=valid_pipeline)
        self.assertEqual(store.puts, [])

    def test_pipeline_failure_does_not_publish(self):
        store = FakeS3()

        def fail(*_args):
            raise worker.WorkerError("analysis_failed")

        with self.assertRaisesRegex(worker.WorkerError, "analysis_failed"):
            worker.run_job(env=config(), s3=store, pipeline=fail)
        self.assertEqual(store.puts, [])

    def test_missing_or_empty_report_does_not_publish(self):
        for case in ("missing", "empty"):
            store = FakeS3()

            def pipeline(_video, results, _timeout):
                folder = results / "run"
                folder.mkdir()
                if case == "empty":
                    (folder / "report.html").write_text("<html></html>", encoding="utf-8")
                    (folder / "metrics.json").write_text(
                        '{"rowers":[{"strokes":[]}]}', encoding="utf-8"
                    )

            with self.subTest(case=case):
                with self.assertRaises(worker.WorkerError):
                    worker.run_job(env=config(), s3=store, pipeline=pipeline)
                self.assertEqual(store.puts, [])

    def test_real_command_uses_existing_bounded_cpu_analyzer(self):
        with patch.object(worker.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            worker._run_real_pipeline(Path("/tmp/test.mp4"), Path("/tmp/results"), 60)
        args = run.call_args.args[0]
        self.assertEqual(args[:4], [worker.sys.executable, "-u", "-m", "strokesense.cli"])
        self.assertIn("--bounded-media", args)
        self.assertIn("--dominant-crew", args)
        self.assertIn("--prepared-sample-cache", args)
        self.assertIn("--fresh", args)
        self.assertIn("--threads", args)
        self.assertEqual(args[args.index("--threads") + 1], "2")
        self.assertEqual(run.call_args.kwargs["timeout"], 60)
        self.assertEqual(run.call_args.kwargs["env"]["ORT_DISABLE_TELEMETRY"], "1")

    def test_paid_job_runs_four_threads_and_publishes_private_paid_report(self):
        store = FakeS3()

        def fake_command(command, **kwargs):
            valid_pipeline(Path(command[4]), Path(command[command.index("--out") + 1]), kwargs["timeout"])
            return subprocess.CompletedProcess(command, 0)

        with patch.object(worker.subprocess, "run", side_effect=fake_command) as run:
            worker.run_job(env=paid_config(), s3=store)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--threads") + 1], "4")
        for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            self.assertEqual(run.call_args.kwargs["env"][name], "4")
        payload = json.loads(store.puts[-1]["Body"])
        self.assertEqual(payload["tier"], "paid")
        self.assertEqual(payload["schema_version"], "strokesense-paid-report-v1")
        self.assertEqual(payload["compute_profile"], {"vcpus": 4, "memory_mib": 8192, "threads": 4})
        self.assertTrue(all(item["Key"].startswith(f"reports/paid/{USER}/{JOB}/") for item in store.puts))
        self.assertEqual(store.puts[-1]["Key"], paid_config()["STROKESENSE_REPORT_KEY"])
        timing = json.loads(store.puts[-2]["Body"])
        self.assertEqual((timing["allocated_vcpus"], timing["allocated_memory_mib"], timing["inference_threads"]), (4, 8192, 4))

    def test_paid_media_uses_same_validated_owner_and_tier_prefix(self):
        store = FakeS3()
        worker.run_job(env=paid_config(), s3=store, pipeline=media_pipeline)
        self.assertTrue(any(item["Key"].endswith("annotated.mp4") for item in store.puts))
        self.assertTrue(all(item["Key"].startswith(f"reports/paid/{USER}/{JOB}/") for item in store.puts))
        self.assertEqual(store.puts[-1]["Key"], paid_config()["STROKESENSE_REPORT_KEY"])

    def test_private_preview_uses_four_threads_but_retains_free_report_and_media_contract(self):
        store = FakeS3()

        def fake_command(command, **kwargs):
            media_pipeline(Path(command[4]), Path(command[command.index("--out") + 1]), kwargs["timeout"])
            return subprocess.CompletedProcess(command, 0)

        with patch.object(worker.subprocess, "run", side_effect=fake_command) as run:
            worker.run_job(env=preview_config(), s3=store)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--threads") + 1], "4")
        for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            self.assertEqual(run.call_args.kwargs["env"][name], "4")
        payload = json.loads(store.puts[-1]["Body"])
        self.assertEqual((payload["tier"], payload["compute_mode"], payload["schema_version"]),
                         ("free", "premium_preview", "strokesense-free-report-v1"))
        self.assertEqual(payload["compute_profile"], {"vcpus": 4, "memory_mib": 8192, "threads": 4})
        self.assertTrue(all(item["Key"].startswith(f"reports/free/{USER}/{JOB}/") for item in store.puts))
        self.assertEqual(store.puts[-1]["Key"], REPORT)
        self.assertTrue(any(item["Key"].endswith("annotated.mp4") for item in store.puts))

    def test_private_preview_rejects_missing_gate_wrong_threads_or_paid_path_before_s3(self):
        for bad in (
            preview_config(STROKESENSE_ENABLE_PREMIUM_PREVIEW="false"),
            preview_config(STROKESENSE_ENABLE_PREMIUM_PREVIEW="TRUE"),
            preview_config(STROKESENSE_ENABLE_PREMIUM_PREVIEW=""),
            preview_config(STROKESENSE_CPU_THREADS="2"),
            preview_config(STROKESENSE_CPU_THREADS="8"),
            preview_config(STROKESENSE_ANALYSIS_TIER="paid"),
            preview_config(STROKESENSE_COMPUTE_MODE="standard"),
            preview_config(STROKESENSE_COMPUTE_MODE="unknown"),
            preview_config(STROKESENSE_REPORT_KEY=f"reports/paid/{USER}/{JOB}/report.json"),
            preview_config(STROKESENSE_REPORT_KEY=f"reports/free/{'c' * 24}/{JOB}/report.json"),
        ):
            with self.subTest(config=bad):
                store = FakeS3()
                with self.assertRaises(worker.WorkerError):
                    worker.run_job(env=bad, s3=store, pipeline=valid_pipeline)
                self.assertEqual(store.gets, [])
                self.assertEqual(store.puts, [])

    def test_private_preview_keeps_the_100_mb_download_cap(self):
        store = FakeS3(expected_length=100_000_001)
        with self.assertRaisesRegex(worker.WorkerError, "invalid_media_size"):
            worker.run_job(env=preview_config(), s3=store, pipeline=valid_pipeline)
        self.assertEqual([action for action, _ in store.gets], ["head"])
        self.assertEqual(store.puts, [])

    def test_paid_requires_explicit_gate_and_matching_tier_and_threads_before_s3(self):
        for bad in (
            paid_config(STROKESENSE_ENABLE_PAID_CPU="false"),
            paid_config(STROKESENSE_ENABLE_PAID_CPU=""),
            paid_config(STROKESENSE_ENABLE_PAID_CPU="TRUE"),
            paid_config(STROKESENSE_ANALYSIS_TIER="premium"),
            paid_config(STROKESENSE_ANALYSIS_TIER="free"),
            paid_config(STROKESENSE_CPU_THREADS="2"),
            paid_config(STROKESENSE_CPU_THREADS="8"),
            paid_config(STROKESENSE_REPORT_KEY=REPORT),
            paid_config(STROKESENSE_REPORT_KEY=f"reports/paid/{'c' * 24}/{JOB}/report.json"),
            config(STROKESENSE_CPU_THREADS="4"),
        ):
            with self.subTest(config=bad):
                store = FakeS3()
                with self.assertRaises(worker.WorkerError):
                    worker.run_job(env=bad, s3=store, pipeline=valid_pipeline)
                self.assertEqual(store.gets, [])
                self.assertEqual(store.puts, [])

    def test_paid_download_uses_750_mb_cap_and_checks_actual_stream_length(self):
        for length, error, actions in (
            (750_000_001, "invalid_media_size", ["head"]),
            (750_000_000, "incomplete_video_download", ["head", "get"]),
            (100_000_001, "incomplete_video_download", ["head", "get"]),
        ):
            with self.subTest(length=length):
                store = FakeS3(expected_length=length)
                with self.assertRaisesRegex(worker.WorkerError, error):
                    worker.run_job(env=paid_config(), s3=store, pipeline=valid_pipeline)
                self.assertEqual([action for action, _ in store.gets], actions)
                self.assertEqual(store.puts, [])

    def test_download_stops_when_stream_exceeds_limit_despite_small_metadata(self):
        store = FakeS3(data=b"x" * 33, expected_length=8)
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "original.mp4"
            with self.assertRaisesRegex(worker.WorkerError, "invalid_media_size"):
                worker._download_bounded(store, BUCKET, INPUT, destination, max_video_bytes=16)
            self.assertLessEqual(destination.stat().st_size, 16)

    def test_paid_command_replaces_image_native_thread_defaults(self):
        native = {name: "2" for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")}
        with patch.dict(worker.os.environ, native):
            with patch.object(worker.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
                worker._run_real_pipeline(Path("/tmp/test.mp4"), Path("/tmp/results"), 60, threads=4)
            for name in native:
                self.assertEqual(run.call_args.kwargs["env"][name], "4")
                self.assertEqual(worker.os.environ[name], "2")

    def test_invalid_thread_count_never_starts_command(self):
        for threads in (0, 1, 8, True, "4"):
            with self.subTest(threads=threads):
                with patch.object(worker.subprocess, "run") as run:
                    with self.assertRaisesRegex(worker.WorkerError, "invalid_cpu_thread_configuration"):
                        worker._run_real_pipeline(Path("/tmp/test.mp4"), Path("/tmp/results"), 60, threads=threads)
                    run.assert_not_called()

    def test_real_command_failure_remains_failure(self):
        with patch.object(worker.subprocess, "run", return_value=subprocess.CompletedProcess([], 3)):
            with self.assertRaisesRegex(worker.WorkerError, "analysis_failed"):
                worker._run_real_pipeline(Path("/tmp/test.mp4"), Path("/tmp/results"), 60)


if __name__ == "__main__":
    unittest.main()
