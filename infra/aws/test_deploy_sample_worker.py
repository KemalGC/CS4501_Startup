import unittest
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
