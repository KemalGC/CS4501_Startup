"""Offline API-only rollout tests; no real AWS requests or elapsed waits."""

from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import deploy_api_update as update
import deploy_premium_preview as preview
import deploy_weekly_allowance as weekly
from test_deploy_premium_preview import FakeAws, SUBJECT


class ApiUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.package = Path(temporary.name) / "downloaded-api.zip"
        with zipfile.ZipFile(self.package, "w") as archive:
            for source in (weekly.ROOT / "strokesense/aws_app").glob("*.py"):
                if not source.name.startswith("test_"):
                    archive.writestr("aws_app/" + source.name, source.read_bytes())
            archive.writestr("boto3/__init__.py", "")
            archive.writestr("botocore/config.py", "")
        self.digest = weekly.package_hash(self.package, weekly.ROOT / "strokesense/aws_app")
        self.aws = FakeAws(self.digest)
        self.elapsed = 0
        self.output = []
        self.rollout = update.ApiRollout(self.aws, update.ACCOUNT, health=self.health,
                                        sleep=self.sleep, monotonic=lambda: self.elapsed,
                                        announce=self.output.append)

    def sleep(self, seconds):
        self.elapsed += seconds

    def health(self):
        mode = self.aws.configs[weekly.API_NAME]["Environment"]["Variables"].get("FREE_ALLOWANCE_MODE")
        return {"status": "ok", "quota_ledger_version": 1, "free_allowance": {
            "policy_version": "weekly-v1" if mode == "weekly" else "lifetime-v1",
            "period_seconds": 604800, "limit_bytes": 300000000, "max_video_bytes": 100000000,
        }}

    def plan(self):
        return self.rollout.preflight_update(self.package)

    def test_downloaded_zip_accepts_only_platform_newlines_and_retains_exact_archive_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            source_dir = Path(directory) / "aws_app"
            source_dir.mkdir()
            for source in (weekly.ROOT / "strokesense/aws_app").glob("*.py"):
                if not source.name.startswith("test_"):
                    (source_dir / source.name).write_bytes(source.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            with self.assertRaises(weekly.DeploymentError):
                weekly.package_hash(self.package, source_dir)
            self.assertEqual(weekly.package_hash(self.package, source_dir, allow_platform_newlines=True), self.digest)
            handler = source_dir / "handler.py"
            handler.write_bytes(handler.read_bytes() + b"\r\n# Local source change\r\n")
            with self.assertRaises(weekly.DeploymentError):
                weekly.package_hash(self.package, source_dir, allow_platform_newlines=True)

    def test_check_is_read_only_and_redacted(self):
        before = deepcopy(self.aws.configs)
        result = self.rollout.summary(self.plan())
        self.assertEqual(result["status"], "READY_TO_UPDATE_API")
        self.assertFalse(result["changes_made"])
        self.assertTrue(result["api_code_update_required"])
        self.assertTrue(result["account_route_create_required"])
        self.assertEqual(self.aws.configs, before)
        self.assertEqual(self.aws.mutations, [])
        self.assertTrue(all(call[:2] in update.READ_ACTIONS for call in self.aws.calls))
        self.assertNotIn("do-not-print-this-value", json.dumps(result))
        self.assertNotIn("Environment", json.dumps(result))

    def test_deploy_changes_only_api_code_and_missing_authenticated_route(self):
        api_before = deepcopy(self.aws.configs[weekly.API_NAME])
        reconcile_before = deepcopy(self.aws.configs[weekly.RECONCILE_NAME])
        result = self.rollout.deploy_update(self.plan(), self.package)
        self.assertEqual(result["status"], "API_UPDATE_VERIFIED")
        self.assertEqual([entry[0] for entry in self.aws.mutations], ["code", "route"])
        self.assertEqual(self.aws.mutations[0], ("code", weekly.API_NAME))
        self.assertEqual(self.aws.configs[weekly.RECONCILE_NAME], reconcile_before)
        after = self.aws.configs[weekly.API_NAME]
        self.assertEqual(after["CodeSha256"], self.digest)
        self.assertEqual(weekly.environment_of(after), weekly.environment_of(api_before))
        self.assertEqual(weekly.preserved_configuration(after), weekly.preserved_configuration(api_before))
        self.assertEqual(self.aws.account_route, {"RouteKey": "GET /account", "RouteId": "account123", **self.aws.upload_security})
        self.assertEqual(result["terraform_reconciliation"], {"account_route_import_id": weekly.API_ID + "/account123"})
        self.assertEqual(result["free_allowance"]["policy_version"], "weekly-v1")
        for field in ("environment_changed", "private_preview_settings_changed", "worker_or_gpu_changes",
                      "reconciler_changes", "user_data_edits"):
            self.assertFalse(result[field])
        self.assertEqual(result["batch_jobs_submitted"], 0)
        self.assertTrue(all(call[:2] in update.READ_ACTIONS | update.WRITE_ACTIONS for call in self.aws.calls))
        self.assertGreater(self.elapsed, 0)  # Async acceptance and settled revisions differ in this fake.
        self.assertEqual(self.aws.mutation_guards, [("code", weekly.API_NAME, api_before["RevisionId"])])

    def test_existing_private_preview_grant_and_worker_binding_are_preserved(self):
        variables = self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]
        variables.update(PREMIUM_CPU_PREVIEW_ENABLED="true", PREMIUM_CPU_PREVIEW_SUBS=SUBJECT,
                         CPU_BATCH_JOB_DEFINITION=preview.DEFINITION_PREFIX + "12")
        before = deepcopy(variables)
        result = self.rollout.deploy_update(self.plan(), self.package)
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME]), before)
        self.assertNotIn(SUBJECT, json.dumps(result))
        self.assertEqual(self.aws.definitions.keys(), {preview.DEFINITION_PREFIX + "1"})
        self.assertIsNone(self.aws.preview_policy)

    def test_identical_package_and_existing_route_are_a_no_op(self):
        self.aws.configs[weekly.API_NAME]["CodeSha256"] = self.digest
        self.aws.account_route = {"RouteKey": "GET /account", "RouteId": "existing123", **self.aws.upload_security}
        result = self.rollout.deploy_update(self.plan(), self.package)
        self.assertFalse(result["changes_made"])
        self.assertFalse(result["api_code_updated"])
        self.assertFalse(result["account_route_created"])
        self.assertEqual(self.aws.mutations, [])

    def test_wrong_account_or_inactive_weekly_policy_stop_before_mutation(self):
        self.aws.account = "000000000000"
        with self.assertRaises(update.DeploymentError):
            self.plan()
        self.assertEqual(self.aws.mutations, [])
        self.aws.account = update.ACCOUNT
        self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]["FREE_ALLOWANCE_MODE"] = "lifetime"
        with self.assertRaisesRegex(update.DeploymentError, "active weekly allowance"):
            self.plan()
        self.assertEqual(self.aws.mutations, [])

    def test_different_route_authorization_or_integration_is_never_replaced(self):
        for changed in ({"AuthorizationType": "NONE"}, {"AuthorizerId": "other123"},
                        {"Target": "integrations/other123"}, {"AuthorizationScopes": []}):
            with self.subTest(changed=changed):
                self.aws.account_route = {"RouteKey": "GET /account", "RouteId": "existing123",
                                          **self.aws.upload_security, **changed}
                with self.assertRaises(update.DeploymentError):
                    self.plan()
                self.assertEqual(self.aws.mutations, [])

    def test_wrong_jwt_binding_or_manual_api_stage_stops_before_mutation(self):
        for attribute, value in (("issuer", "https://untrusted.example"),
                                 ("audience", ["other-client"]),
                                 ("identity_source", ["$request.header.Other"]), ("auto_deploy", False)):
            original = getattr(self.aws, attribute)
            with self.subTest(attribute=attribute):
                setattr(self.aws, attribute, value)
                with self.assertRaises(update.DeploymentError):
                    self.plan()
                self.assertEqual(self.aws.mutations, [])
                setattr(self.aws, attribute, original)

    def test_api_or_reconciler_changes_after_check_stop_before_writes(self):
        for name in (weekly.API_NAME, weekly.RECONCILE_NAME):
            plan = self.plan()
            original = deepcopy(self.aws.configs[name])
            with self.subTest(name=name):
                self.aws.configs[name]["RevisionId"] = "another-operator"
                with self.assertRaises(update.DeploymentError):
                    self.rollout.deploy_update(plan, self.package)
                self.assertEqual(self.aws.mutations, [])
                self.aws.configs[name] = original

    def test_package_mismatch_and_package_change_after_check_stop_before_writes(self):
        plan = self.plan()
        with zipfile.ZipFile(self.package, "a") as archive:
            archive.writestr("aws_app/stale_application.py", "not reviewed")
        with self.assertRaises(update.DeploymentError):
            self.rollout.deploy_update(plan, self.package)
        self.assertEqual(self.aws.mutations, [])
        self.aws.calls.clear()
        with self.assertRaises(update.DeploymentError):
            self.plan()
        self.assertEqual(self.aws.calls, [])

    def test_api_code_failure_does_not_create_route_or_disable_weekly(self):
        self.aws.fail_code = weekly.API_NAME
        before = deepcopy(self.aws.configs)
        with self.assertRaises(update.DeploymentError):
            self.rollout.deploy_update(self.plan(), self.package)
        self.assertEqual(self.aws.configs, before)
        self.assertEqual(self.aws.mutations, [])
        self.assertIsNone(self.aws.account_route)

    def test_route_failure_retry_reuses_the_exact_successfully_updated_api(self):
        call = self.aws.call
        def interrupted_route(*arguments):
            if arguments[:2] == ("apigatewayv2", "create-route"):
                raise update.DeploymentError("Simulated route creation failure")
            return call(*arguments)
        with patch.object(self.aws, "call", side_effect=interrupted_route):
            with self.assertRaises(update.DeploymentError):
                self.rollout.deploy_update(self.plan(), self.package)
        self.assertEqual(self.aws.mutations, [("code", weekly.API_NAME)])
        self.assertEqual(self.aws.configs[weekly.API_NAME]["CodeSha256"], self.digest)
        result = self.rollout.deploy_update(self.plan(), self.package)
        self.assertEqual(result["status"], "API_UPDATE_VERIFIED")
        self.assertFalse(result["api_code_updated"])
        self.assertTrue(result["account_route_created"])
        self.assertEqual([entry[0] for entry in self.aws.mutations], ["code", "route"])

    def test_different_zip_bytes_after_check_require_a_fresh_check(self):
        plan = self.plan()
        with zipfile.ZipFile(self.package, "a") as archive:
            archive.writestr("artifact-manifest.json", "{}")
        with self.assertRaisesRegex(update.DeploymentError, "changed after Check"):
            self.rollout.deploy_update(plan, self.package)
        self.assertEqual(self.aws.mutations, [])

    def test_configuration_drift_during_code_update_is_not_overwritten(self):
        def other_change(_name):
            self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]["OTHER_OPERATOR"] = "preserve-this"
        self.aws.after_code_hook = other_change
        with self.assertRaises(update.DeploymentError):
            self.rollout.deploy_update(self.plan(), self.package)
        self.assertEqual(self.aws.mutations, [("code", weekly.API_NAME)])
        self.assertEqual(self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]["OTHER_OPERATOR"], "preserve-this")
        self.assertIsNone(self.aws.account_route)

    def test_failed_health_after_update_keeps_new_code_and_active_weekly(self):
        def lose_health(_name):
            self.rollout.health = lambda: {"status": "ok"}
        self.aws.after_code_hook = lose_health
        with self.assertRaises(update.DeploymentError):
            self.rollout.deploy_update(self.plan(), self.package)
        self.assertEqual(self.aws.mutations, [("code", weekly.API_NAME)])
        self.assertEqual(self.aws.configs[weekly.API_NAME]["CodeSha256"], self.digest)
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME])["FREE_ALLOWANCE_MODE"], "weekly")
        self.assertIsNone(self.aws.account_route)

    def test_check_main_uses_read_only_client_and_the_exact_downloaded_zip(self):
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(update, "ApiAwsCli", return_value=self.aws) as make, \
                patch.object(update, "ApiRollout", return_value=self.rollout), \
                redirect_stdout(output), redirect_stderr(errors):
            result = update.main(["--mode", "Check", "--expected-account-id", update.ACCOUNT,
                                  "--profile", "strokesense-admin", "--package", str(self.package)])
        self.assertEqual(result, 0)
        make.assert_called_once_with("strokesense-admin", read_only=True)
        self.assertEqual(json.loads(output.getvalue())["package_code_sha256"], self.digest)
        self.assertEqual(errors.getvalue(), "")
        self.assertEqual(self.aws.mutations, [])


class ApiCliScopeTests(unittest.TestCase):
    def client(self, read_only):
        client = object.__new__(update.ApiAwsCli)
        client.read_only = read_only
        return client

    def test_check_rejects_writes_and_deploy_rejects_unrelated_operations(self):
        operations = (
            ("lambda", "update-function-configuration"), ("iam", "put-role-policy"),
            ("batch", "submit-job"), ("batch", "register-job-definition"),
            ("dynamodb", "update-item"), ("ecr", "get-authorization-token"),
        )
        with patch.object(weekly.AwsCli, "call") as call:
            for read_only in (True, False):
                for operation in operations:
                    with self.subTest(read_only=read_only, operation=operation), self.assertRaises(update.DeploymentError):
                        self.client(read_only).call(*operation)
            for operation in update.WRITE_ACTIONS:
                with self.subTest(operation=operation), self.assertRaises(update.DeploymentError):
                    self.client(True).call(*operation)
            call.assert_not_called()

    def test_code_write_must_target_the_api_with_revision_and_no_publish(self):
        client = self.client(False)
        with patch.object(weekly.AwsCli, "call", return_value={}) as call:
            for arguments in (
                ("--function-name", weekly.RECONCILE_NAME, "--revision-id", "before", "--no-publish"),
                ("--function-name", weekly.API_NAME, "--no-publish"),
                ("--function-name", weekly.API_NAME, "--revision-id", "before", "--publish"),
            ):
                with self.subTest(arguments=arguments), self.assertRaises(update.DeploymentError):
                    client.call("lambda", "update-function-code", *arguments)
            call.assert_not_called()
            client.call("lambda", "update-function-code", "--function-name", weekly.API_NAME,
                        "--revision-id", "before", "--no-publish")
            self.assertEqual(call.call_count, 1)


if __name__ == "__main__":
    unittest.main()
