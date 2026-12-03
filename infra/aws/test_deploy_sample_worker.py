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

    def test_revision_limit_allows_upgrade_without_revoking_any_old_grants(self):
        revisions = [preview.DEFINITION_PREFIX + str(i) for i in range(1, 10)]
        policy = worker.scoped_policy(revisions[0], revisions[1])
        for i in range(2, 8):
            policy = worker.scoped_policy(revisions[i - 1], revisions[i], policy)
        self.assertEqual(set(policy["Statement"][0]["Resource"]), {preview.QUEUE, *revisions[:8]})
        with self.assertRaisesRegex(base.DeploymentError, "Too many retained worker revisions"):
            worker.scoped_policy(revisions[7], revisions[8], policy)

    def test_reuse_commit_accepts_only_ancestor_with_helper_only_changes(self):
        old, new = "a" * 40, "b" * 40
        local = MagicMock()
        local.commit.return_value = new
        local.run.side_effect = ["", "infra/aws/deploy_sample_worker.py\ninfra/aws/test_deploy_sample_worker.py\n"]
        self.assertEqual(worker.verify_worker_source(local, old), old)
        self.assertEqual(local.run.call_args_list[0].args[0], ["git", "merge-base", "--is-ancestor", old, new])
        local.run.side_effect = ["", "website-aws-dev/index.html\nwebsite-aws-dev/assets/report-frame.js\n"]
        self.assertEqual(worker.verify_worker_source(local, old), old)
        local.run.side_effect = ["", "website-aws-dev/sample-media/rowing-20s.mp4\n"]
        with self.assertRaisesRegex(base.DeploymentError, "Worker source"):
            worker.verify_worker_source(local, old)
        local.run.side_effect = ["", "strokesense/aws_app/worker.py\n"]
        with self.assertRaisesRegex(base.DeploymentError, "Worker source"):
            worker.verify_worker_source(local, old)
        local.run.side_effect = base.DeploymentError("Not an ancestor")
        with self.assertRaises(base.DeploymentError):
            worker.verify_worker_source(local, old)

    def test_reuse_commit_uses_original_image_and_refuses_to_rebuild_it(self):
        old, new = "a" * 40, "b" * 40
        image = "sha256:" + "c" * 64
        local = MagicMock()
        local.commit.return_value = new
        local.inspect_image.return_value = image
        local.powershell = "powershell.exe"

        def run(args, **kwargs):
            if args[:2] == ["git", "merge-base"]:
                return ""
            if args[:2] == ["git", "diff"]:
                return "infra/aws/deploy_sample_worker.py\n"
            if args[:2] == ["docker", "info"]:
                return "linux"
            if args[:3] == ["docker", "image", "ls"]:
                self.assertIn("reference=strokesense-aws-cpu:preview-" + old, args)
                return image
            if args[0] == local.powershell:
                self.assertIn(image, args)
                return ("CPU container benchmark PASSED.\n"
                        "Full 20-second prepared demo verified; zero live pose frames.\n"
                        "Qwen coaching verified.\n"
                        "Prepared Qwen coaching verified: six cached rowers, two live rowers and live crew summary.\n"
                        "Elapsed seconds: 53.9\nUsable strokes: 45\n")
            self.fail("Ancestor image must not be rebuilt")
        local.run.side_effect = run
        with patch.object(preview, "sha256", return_value=preview.SAMPLE_SHA256):
            result = worker.prepare_worker(local, old)
        self.assertEqual(result.commit, old)
        self.assertEqual(result.image_id, image)
        self.assertEqual(result.tag, "preview-" + old)
        local.inspect_image.assert_called_with("strokesense-aws-cpu:preview-" + old, old)

        def missing(args, **kwargs):
            if args[:3] == ["docker", "image", "ls"]:
                return ""
            return run(args, **kwargs)
        local.run.side_effect = missing
        with patch.object(preview, "sha256", return_value=preview.SAMPLE_SHA256):
            with self.assertRaisesRegex(base.DeploymentError, "Previously prepared local image is missing"):
                worker.prepare_worker(local, old)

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
                        "Full 20-second prepared demo verified; zero live pose frames.\n"
                        "Qwen coaching verified.\n"
                        "Prepared Qwen coaching verified: six cached rowers, two live rowers and live crew summary.\n"
                        "Elapsed seconds: 23.0\nUsable strokes: 45\n")
            self.fail("Unexpected command")
        local.run.side_effect = run
        with patch.object(preview, "sha256", return_value=preview.SAMPLE_SHA256):
            result = worker.prepare_worker(local, commit)
        self.assertEqual(result.image_id, image)
        self.assertEqual(result.benchmarks["prepared_sampled_frames"], 200)
        self.assertEqual(result.benchmarks["live_pose_frames"], 0)
        self.assertTrue(result.benchmarks["verified_presentation_assets_reused"])
        self.assertTrue(result.benchmarks["verified_qwen_coaching"])
        self.assertEqual(result.benchmarks["prepared_coaching_rowers"], 6)
        self.assertEqual(result.benchmarks["live_coaching_rowers"], 2)
        self.assertTrue(result.benchmarks["live_crew_summary"])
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
            with self.assertRaisesRegex(base.DeploymentError, "full 20-second prepared demo"):
                worker.prepare_worker(local, "a" * 40)

    def test_pose_only_success_is_not_accepted_without_real_qwen(self):
        local = MagicMock()
        local.commit.return_value = "a" * 40
        local.inspect_image.return_value = "sha256:" + "b" * 64
        local.powershell = "powershell.exe"
        local.run.side_effect = ["linux", "existing", "CPU container benchmark PASSED.\n"
                                 "Full 20-second prepared demo verified; zero live pose frames.\n"
                                 "Elapsed seconds: 24.0\nUsable strokes: 45\n"]
        with patch.object(preview, "sha256", return_value=preview.SAMPLE_SHA256):
            with self.assertRaisesRegex(base.DeploymentError, "real Qwen coaching"):
                worker.prepare_worker(local, "a" * 40)

    def test_prepare_mode_does_not_create_an_aws_client(self):
        local = MagicMock()
        local.commit.return_value = "a" * 40
        prepared = MagicMock()
        prepared.image_id = "sha256:" + "b" * 64
        prepared.benchmarks = {"prepared_sampled_frames": 200, "live_pose_frames": 0}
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
