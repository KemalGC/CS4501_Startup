"""Offline rollout tests. All cloud operations and elapsed waits are simulated."""

import base64
from copy import deepcopy
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import deploy_weekly_allowance as deploy


ACCOUNT = "851226124502"


def config(name):
    return {
        "FunctionName": name,
        "FunctionArn": f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:{name}",
        "Runtime": "python3.12", "Architectures": ["arm64"], "PackageType": "Zip",
        "Handler": "aws_app.handler.lambda_handler" if name == deploy.API_NAME else "aws_app.reconcile.lambda_handler",
        "Version": "$LATEST", "RevisionId": "initial-" + name, "CodeSha256": "old-package",
        "State": "Active", "LastUpdateStatus": "Successful", "MemorySize": 512,
        "Timeout": 120 if name == deploy.RECONCILE_NAME else 25, "Role": f"arn:aws:iam::{ACCOUNT}:role/{name}",
        "Environment": {"Variables": {
            "PAID_BILLING_ENABLED": "false", "PAID_GPU_ENABLED": "false",
            "FREE_LIFETIME_BYTES": "300000000", "FREE_MAX_VIDEO_BYTES": "100000000",
            "S3_BUCKET": "strokesense-aws-dev-851226124502-us-east-1",
            "USERS_TABLE": "strokesense-aws-dev-users", "JOBS_TABLE": "strokesense-aws-dev-jobs",
            "PRIVATE_KEEP": "do-not-print-this-value",
        }},
    }


class FakeAws:
    def __init__(self, digest):
        self.digest = digest
        self.configs = {name: config(name) for name in (deploy.API_NAME, deploy.RECONCILE_NAME)}
        self.mutations = []
        self.fail_code = None
        self.pending_old = {}
        self.activation_failed = False
        self.concurrent_change = False

    def call(self, *args):
        if args[:2] == ("sts", "get-caller-identity"):
            return {"Account": ACCOUNT}
        if args[:2] == ("apigatewayv2", "get-integrations"):
            return {"Items": [{"IntegrationId": "test", "IntegrationUri": self.configs[deploy.API_NAME]["FunctionArn"]}]}
        if args[:2] == ("apigatewayv2", "get-routes"):
            return {"Items": [{"RouteKey": key, "Target": "integrations/test"} for key in deploy.REQUIRED_ROUTES]}
        if args[:2] == ("events", "list-targets-by-rule"):
            return {"Targets": [{"Arn": self.configs[deploy.RECONCILE_NAME]["FunctionArn"]}]}
        name = args[args.index("--function-name") + 1]
        if args[:2] == ("lambda", "get-function-configuration"):
            if name in self.pending_old:
                return self.pending_old.pop(name)
            return deepcopy(self.configs[name])
        if args[:2] == ("lambda", "update-function-code"):
            if name == self.fail_code:
                raise deploy.DeploymentError("Simulated code update failure")
            current = self.configs[name]
            self.assert_revision(args[args.index("--revision-id") + 1], current)
            previous = deepcopy(current)
            previous["LastUpdateStatus"] = "InProgress"
            self.pending_old[name] = previous
            self.mutations.append(("code", name))
            current.update(CodeSha256=self.digest, RevisionId="code-" + name)
            return deepcopy(current)
        raise AssertionError("Unexpected cloud operation: " + repr(args[:2]))

    @staticmethod
    def assert_revision(revision, current):
        if revision != current["RevisionId"]:
            raise deploy.DeploymentError("Simulated revision conflict")

    def set_environment(self, name, revision, variables):
        current = self.configs[name]
        self.assert_revision(revision, current)
        self.mutations.append(("environment", name, dict(variables)))
        current["Environment"]["Variables"] = dict(variables)
        current["RevisionId"] = "environment-" + str(len(self.mutations))
        return deepcopy(current)

    def health(self):
        current = self.configs[deploy.API_NAME]
        if current["CodeSha256"] != self.digest:
            return {"status": "ok"}
        weekly = current["Environment"]["Variables"].get("FREE_ALLOWANCE_MODE") == "weekly"
        if weekly and self.activation_failed:
            self.activation_failed = False
            if self.concurrent_change:
                current["RevisionId"] = "other-operator-revision"
                current["Environment"]["Variables"]["OTHER_CHANGE"] = "keep"
            raise deploy.DeploymentError("Simulated health verification failure")
        return {"status": "ok", "quota_ledger_version": 1, "free_allowance": {
            "policy_version": "weekly-v1" if weekly else "lifetime-v1",
            "period_seconds": 604800 if weekly else None,
            "limit_bytes": 300000000, "max_video_bytes": 100000000,
        }}


class WeeklyRolloutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.package = self.root / "test.zip"
        self.package.write_bytes(b"test package bytes")
        self.digest = base64.b64encode(hashlib.sha256(self.package.read_bytes()).digest()).decode()
        self.aws = FakeAws(self.digest)
        self.elapsed = 0
        self.messages = []
        self.rollout = deploy.Rollout(self.aws, ACCOUNT, health=self.aws.health,
                                     sleep=self.sleep, monotonic=lambda: self.elapsed,
                                     announce=self.messages.append)

    def sleep(self, seconds):
        self.elapsed += seconds

    def test_rollout_updates_both_code_packages_before_activation_and_preserves_environment(self):
        api, reconcile = self.rollout.preflight()
        policy = self.rollout.deploy(self.package, self.digest, api, reconcile)
        self.assertEqual([entry[:2] for entry in self.aws.mutations], [
            ("code", deploy.RECONCILE_NAME), ("code", deploy.API_NAME), ("environment", deploy.API_NAME),
        ])
        self.assertEqual(policy["policy_version"], "weekly-v1")
        for name in (deploy.API_NAME, deploy.RECONCILE_NAME):
            self.assertEqual(self.aws.configs[name]["CodeSha256"], self.digest)
            self.assertEqual(self.aws.configs[name]["Environment"]["Variables"]["PRIVATE_KEEP"], "do-not-print-this-value")
        self.assertGreaterEqual(self.elapsed, 125)
        self.assertNotIn("do-not-print-this-value", " ".join(self.messages))
        # FakeAws exposed the old hash/revision during InProgress; both settled
        # to the expected new revision without ignoring any third-party update.
        self.assertEqual(self.aws.pending_old, {})

    def test_reconciler_or_api_failure_never_activates_weekly_admission(self):
        for name in (deploy.RECONCILE_NAME, deploy.API_NAME):
            with self.subTest(name=name):
                aws = FakeAws(self.digest)
                aws.fail_code = name
                rollout = deploy.Rollout(aws, ACCOUNT, health=aws.health, sleep=self.sleep,
                                        monotonic=lambda: self.elapsed, announce=self.messages.append)
                api, reconcile = rollout.preflight()
                with self.assertRaises(deploy.DeploymentError):
                    rollout.deploy(self.package, self.digest, api, reconcile)
                self.assertFalse(any(item[0] == "environment" for item in aws.mutations))

    def test_failed_health_restores_only_gate_and_keeps_new_ledger_aware_code(self):
        self.aws.activation_failed = True
        api, reconcile = self.rollout.preflight()
        before = deepcopy(api["Environment"]["Variables"])
        with self.assertRaisesRegex(deploy.DeploymentError, "gate was restored"):
            self.rollout.deploy(self.package, self.digest, api, reconcile)
        self.assertEqual(self.aws.configs[deploy.API_NAME]["Environment"]["Variables"], before)
        self.assertEqual(sum(item[0] == "code" for item in self.aws.mutations), 2)
        self.assertEqual(sum(item[0] == "environment" for item in self.aws.mutations), 2)
        self.assertTrue(all(item["CodeSha256"] == self.digest for item in self.aws.configs.values()))

    def test_concurrent_configuration_change_prevents_unsafe_automatic_rollback(self):
        self.aws.activation_failed = True
        self.aws.concurrent_change = True
        api, reconcile = self.rollout.preflight()
        with self.assertRaisesRegex(deploy.DeploymentError, "automatic gate rollback was not safe"):
            self.rollout.deploy(self.package, self.digest, api, reconcile)
        self.assertEqual(sum(item[0] == "environment" for item in self.aws.mutations), 1)
        self.assertEqual(self.aws.configs[deploy.API_NAME]["Environment"]["Variables"]["OTHER_CHANGE"], "keep")

    def test_wait_rejects_unrelated_revision_and_never_accepts_old_success_as_new_code(self):
        before = deepcopy(self.aws.configs[deploy.API_NAME])
        self.aws.configs[deploy.API_NAME]["RevisionId"] = "other-operator"
        with self.assertRaisesRegex(deploy.DeploymentError, "changed after"):
            self.rollout.wait_ready(deploy.API_NAME, self.digest, "expected-new", before)
        self.aws.configs[deploy.API_NAME] = deepcopy(before)
        with self.assertRaisesRegex(deploy.DeploymentError, "within 3 minutes"):
            self.rollout.wait_ready(deploy.API_NAME, self.digest, "expected-new", before)

    def test_different_package_is_not_deployed_while_weekly_admission_is_active(self):
        self.aws.configs[deploy.API_NAME]["Environment"]["Variables"]["FREE_ALLOWANCE_MODE"] = "weekly"
        api, reconcile = self.rollout.preflight()
        with self.assertRaisesRegex(deploy.DeploymentError, "DisableWeekly first"):
            self.rollout.deploy(self.package, self.digest, api, reconcile)
        self.assertEqual(self.aws.mutations, [])

    def test_disable_mode_keeps_both_code_packages_and_their_other_settings(self):
        self.rollout.deploy(self.package, self.digest, *self.rollout.preflight())
        self.aws.mutations.clear()
        policy = self.rollout.disable(*self.rollout.preflight())
        self.assertEqual(policy["policy_version"], "lifetime-v1")
        self.assertEqual([item[:2] for item in self.aws.mutations], [("environment", deploy.API_NAME)])
        self.assertTrue(all(item["CodeSha256"] == self.digest for item in self.aws.configs.values()))

    def test_wrong_account_function_or_paid_gate_is_rejected_before_writes(self):
        wrong = deploy.Rollout(self.aws, "000000000000", health=self.aws.health)
        with self.assertRaisesRegex(deploy.DeploymentError, "not the expected account"):
            wrong.preflight()
        for flag in ("PAID_BILLING_ENABLED", "PAID_GPU_ENABLED", "PAID_CPU_ANALYSIS_ENABLED"):
            with self.subTest(flag=flag):
                self.aws.configs[deploy.API_NAME]["Environment"]["Variables"][flag] = "true"
                with self.assertRaisesRegex(deploy.DeploymentError, "paid/GPU gate"):
                    self.rollout.preflight()
                self.aws.configs[deploy.API_NAME]["Environment"]["Variables"][flag] = "false"
        self.assertEqual(self.aws.mutations, [])

    def test_reconciler_invalid_weekly_bytes_or_data_bindings_block_migration(self):
        for key, value in (("FREE_WEEKLY_BYTES", "0"), ("JOBS_TABLE", "another-project"), ("USERS_TABLE", "")):
            with self.subTest(key=key):
                current = config(deploy.RECONCILE_NAME)
                current["Environment"]["Variables"][key] = value
                with self.assertRaises(deploy.DeploymentError):
                    deploy.validate_function(current, deploy.RECONCILE_NAME, ACCOUNT)

    def test_disable_can_close_gate_when_public_health_is_unavailable(self):
        self.rollout.deploy(self.package, self.digest, *self.rollout.preflight())
        self.aws.mutations.clear()
        self.rollout.health = lambda: (_ for _ in ()).throw(deploy.DeploymentError("health unavailable"))
        with self.assertRaisesRegex(deploy.DeploymentError, "gate is disabled in verified Lambda configuration"):
            self.rollout.disable(*self.rollout.preflight())
        self.assertEqual(self.aws.configs[deploy.API_NAME]["Environment"]["Variables"]["FREE_ALLOWANCE_MODE"], "lifetime")
        self.assertEqual(len(self.aws.mutations), 1)

    def test_old_qualified_upload_route_or_duplicate_reconciler_target_blocks_migration(self):
        original = self.aws.call
        for bad_route in (True, False):
            def altered(*args):
                result = original(*args)
                if bad_route and args[:2] == ("apigatewayv2", "get-routes"):
                    for item in result["Items"]:
                        if item["RouteKey"] == "POST /uploads/start":
                            item["Target"] = "integrations/old-qualified-function"
                if not bad_route and args[:2] == ("events", "list-targets-by-rule"):
                    result["Targets"].append({"Arn": self.aws.configs[deploy.RECONCILE_NAME]["FunctionArn"] + ":1"})
                return result
            with patch.object(self.aws, "call", side_effect=altered), self.assertRaises(deploy.DeploymentError):
                self.rollout.preflight()
        self.assertEqual(self.aws.mutations, [])

    def test_private_environment_request_is_removed_even_when_the_update_fails(self):
        path = None
        with self.assertRaisesRegex(RuntimeError, "simulated"):
            with deploy.private_request({"Environment": {"Variables": {"PRIVATE_KEEP": "example"}}}) as path:
                self.assertEqual(json.loads(path.read_text())["Environment"]["Variables"]["PRIVATE_KEEP"], "example")
                if deploy.os.name != "nt":
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                    self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
                raise RuntimeError("simulated")
        self.assertFalse(path.exists())

    def test_zip_verification_rejects_stale_application_sources_and_missing_dependencies(self):
        source = self.root / "aws_app"
        source.mkdir()
        for name, content in {"core.py": 'POLICY = "weekly-v1"\n', "handler.py": "# handler\n", "reconcile.py": "# reconcile\n"}.items():
            (source / name).write_text(content)
        with zipfile.ZipFile(self.package, "w") as archive:
            for item in source.iterdir():
                archive.write(item, "aws_app/" + item.name)
            archive.writestr("boto3/__init__.py", "# test dependency\n")
            archive.writestr("botocore/config.py", "# test dependency\n")
        self.assertTrue(deploy.package_hash(self.package, source))
        (source / "handler.py").write_text("# changed source\n")
        with self.assertRaisesRegex(deploy.DeploymentError, "differs from this checkout"):
            deploy.package_hash(self.package, source)
        with zipfile.ZipFile(self.package, "w") as archive:
            for item in source.iterdir():
                archive.write(item, "aws_app/" + item.name)
        with self.assertRaisesRegex(deploy.DeploymentError, "include boto3"):
            deploy.package_hash(self.package, source)


if __name__ == "__main__":
    unittest.main()
