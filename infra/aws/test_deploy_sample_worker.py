import unittest
from unittest.mock import MagicMock, patch
import deploy_sample_worker as worker
import deploy_premium_preview as preview
import deploy_weekly_allowance as base


class SampleWorkerRolloutTests(unittest.TestCase):
    def test_exact_revision_permissions_preserve_previous(self):
        old, new = preview.DEFINITION_PREFIX + "1", preview.DEFINITION_PREFIX + "2"
        policy = worker.scoped_policy(old, new)
        self.assertEqual(set(policy["Statement"][0]["Resource"]), {preview.QUEUE, old, new})
        self.assertEqual(policy["Statement"][0]["Action"], "batch:SubmitJob")
        self.assertEqual(worker.scoped_policy(old, new, policy), policy)

    def test_wildcard_or_other_worker_is_refused(self):
        old, new = preview.DEFINITION_PREFIX + "1", preview.DEFINITION_PREFIX + "2"
        with self.assertRaises(base.DeploymentError):
            worker.scoped_policy(old, "*")
        policy = worker.scoped_policy(old, new)
        policy["Statement"][0]["Resource"].append("*")
        with self.assertRaises(base.DeploymentError):
            worker.scoped_policy(old, new, policy)

    def test_prepare_build_uses_fixed_sample_context_and_verified_tail(self):
        commit = "a" * 40
        image = "sha256:" + "b" * 64
        local = MagicMock()
        local.commit.return_value = commit
        local.inspect_image.return_value = image
        local.powershell = "powershell.exe"

        def run(args, **kwargs):
            if args[:2] == ["docker", "info"]:
                return "linux"
            if args[:3] == ["docker", "image", "ls"]:
                return ""
            if args[:2] == ["docker", "build"]:
                self.assertIn("--build-context", args)
                self.assertEqual(args[args.index("--build-context") + 1],
                                 "sample_media=" + str(preview.SAMPLE.parent))
                return ""
            if args[0] == local.powershell:
                self.assertIn(image, args)
                self.assertIn("-SkipBuild", args)
                return ("CPU container benchmark PASSED.\n"
                        "Prepared sample 19-second prefix reuse and fresh final one second verified.\n"
                        "Fast sample indexed prefix and verified presentation assets confirmed.\n"
                        "Qwen coaching verified.\n"
                        "Elapsed seconds: 23.0\nUsable strokes: 45\n")
            self.fail("Unexpected command")
        local.run.side_effect = run
        with patch.object(preview, "sha256", return_value=preview.SAMPLE_SHA256):
            result = worker.prepare_worker(local, commit)
        self.assertEqual(result.image_id, image)
        self.assertEqual(result.benchmarks["cached_sampled_frames"], 190)
        self.assertEqual(result.benchmarks["fresh_tail_sampled_frames"], 10)
        self.assertTrue(result.benchmarks["verified_presentation_assets_reused"])
        self.assertTrue(result.benchmarks["verified_qwen_coaching"])
        self.assertTrue(result.benchmarks["local_target_met"])

    def test_old_image_verification_is_not_accepted(self):
        local = MagicMock()
        local.commit.return_value = "a" * 40
        local.inspect_image.return_value = "sha256:" + "b" * 64
        local.powershell = "powershell.exe"
        local.run.side_effect = ["linux", "existing", "CPU container benchmark PASSED.\n"
                                  "Prepared sample 15-second prefix reuse and fresh final five seconds verified.\n"
                                  "Elapsed seconds: 70.0\nUsable strokes: 45\n"]
        with patch.object(preview, "sha256", return_value=preview.SAMPLE_SHA256):
            with self.assertRaisesRegex(base.DeploymentError, "190 cached extraction frames"):
                worker.prepare_worker(local, "a" * 40)

    def test_pose_only_success_is_not_accepted_without_real_qwen(self):
        local = MagicMock()
        local.commit.return_value = "a" * 40
        local.inspect_image.return_value = "sha256:" + "b" * 64
        local.powershell = "powershell.exe"
        local.run.side_effect = ["linux", "existing", "CPU container benchmark PASSED.\n"
                                 "Prepared sample 19-second prefix reuse and fresh final one second verified.\n"
                                 "Fast sample indexed prefix and verified presentation assets confirmed.\n"
                                 "Elapsed seconds: 24.0\nUsable strokes: 45\n"]
        with patch.object(preview, "sha256", return_value=preview.SAMPLE_SHA256):
            with self.assertRaisesRegex(base.DeploymentError, "real Qwen coaching"):
                worker.prepare_worker(local, "a" * 40)

    def test_prepare_mode_does_not_create_an_aws_client(self):
        local = MagicMock()
        local.commit.return_value = "a" * 40
        prepared = MagicMock()
        prepared.image_id = "sha256:" + "b" * 64
        prepared.benchmarks = {"cached_sampled_frames": 190, "fresh_tail_sampled_frames": 10}
        with patch.object(preview, "LocalBuild", return_value=local), \
                patch.object(preview, "PreviewAwsCli") as aws, \
                patch.object(worker, "prepare_worker", return_value=prepared):
            self.assertEqual(worker.main(["--mode", "Prepare"]), 0)
            aws.assert_not_called()

    def test_worker_binding_preserves_entire_environment(self):
        old, new = preview.DEFINITION_PREFIX + "1", preview.DEFINITION_PREFIX + "2"
        env = {"CPU_BATCH_JOB_DEFINITION": old, "FREE_ALLOWANCE_MODE": "per_video",
               "CPU_GLOBAL_DAILY_LIMIT": "15", "CPU_GLOBAL_MONTHLY_LIMIT": "50",
               "PREMIUM_CPU_PREVIEW_ENABLED": "false", "other": "preserve"}
        expected = dict(env, CPU_BATCH_JOB_DEFINITION=new)
        self.assertEqual(worker.worker_environment(env, new), expected)
        self.assertEqual(env["CPU_BATCH_JOB_DEFINITION"], old)


if __name__ == "__main__":
    unittest.main()
