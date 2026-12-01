"""Offline policy migration tests; no cloud writes or real elapsed waits."""

from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import deploy_free_upload_policy as update
import deploy_premium_preview as preview
import deploy_weekly_allowance as weekly
from test_deploy_premium_preview import FakeAws, SUBJECT


class FreeUploadPolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.package = Path(temporary.name) / "reviewed-package.zip"
        with zipfile.ZipFile(self.package, "w") as archive:
            for source in (weekly.ROOT / "strokesense/aws_app").glob("*.py"):
                if not source.name.startswith("test_"):
                    archive.writestr("aws_app/" + source.name, source.read_bytes())
            archive.writestr("boto3/__init__.py", "")
            archive.writestr("botocore/config.py", "")
        self.digest = update.verified_package(self.package)
        self.aws = FakeAws(self.digest)
        self.aws.account_route = {"RouteKey": "GET /account", "RouteId": "account123", **self.aws.upload_security}
        self.aws.configs[weekly.API_NAME]["Environment"]["Variables"].update(
            CPU_GLOBAL_DAILY_LIMIT="15", CPU_GLOBAL_MONTHLY_LIMIT="50")
        self.elapsed = 0
        self.output = []
        self.rollout = update.PolicyRollout(self.aws, update.ACCOUNT, health=self.health,
                                           sleep=self.sleep, monotonic=lambda: self.elapsed,
                                           announce=self.output.append)

    def sleep(self, seconds):
        self.elapsed += seconds

    def health(self):
        mode = weekly.environment_of(self.aws.configs[weekly.API_NAME]).get("FREE_ALLOWANCE_MODE")
        free = deepcopy(update.POLICY) if mode == update.MODE else {
            "policy_version": "weekly-v1", "period_seconds": 604800,
            "limit_bytes": 300000000, "max_video_bytes": 100000000,
        }
        return {"status": "ok", "quota_ledger_version": 1, "free_allowance": free,
                "analysis_admission": deepcopy(update.ADMISSION)}

    def plan(self):
        return self.rollout.preflight_policy(self.package)

    def mark_deployed(self):
        for config in self.aws.configs.values():
            config["CodeSha256"] = self.digest
        self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]["FREE_ALLOWANCE_MODE"] = update.MODE

    def test_check_is_read_only_and_does_not_expose_environment_values(self):
        before = deepcopy(self.aws.configs)
        result = self.rollout.summary(self.plan())
        self.assertEqual(result["status"], "READY_TO_UPDATE_FREE_UPLOAD_POLICY")
        self.assertTrue(result["api_code_update_required"])
        self.assertTrue(result["reconciler_code_update_required"])
        self.assertTrue(result["policy_update_required"])
        self.assertEqual(result["desired_free_allowance"], update.POLICY)
        self.assertEqual(self.aws.configs, before)
        self.assertFalse(self.aws.mutations)
        self.assertTrue(all(call[:2] in update.READ_ACTIONS for call in self.aws.calls))
        self.assertNotIn("do-not-print-this-value", json.dumps(result))

    def test_stages_reconciler_then_api_and_drains_before_mode_activation(self):
        before = deepcopy(self.aws.configs)
        set_environment = self.aws.set_environment
        activation_times = []

        def activate(name, revision, variables):
            activation_times.append(self.elapsed)
            self.assertGreaterEqual(self.elapsed, before[weekly.RECONCILE_NAME]["Timeout"] + 5)
            self.assertEqual(name, weekly.API_NAME)
            self.assertTrue(all(config["CodeSha256"] == self.digest for config in self.aws.configs.values()))
            return set_environment(name, revision, variables)

        self.aws.set_environment = activate
        result = self.rollout.deploy_policy(self.plan(), self.package)
        self.assertEqual([item[:2] for item in self.aws.mutations], [
            ("code", weekly.RECONCILE_NAME), ("code", weekly.API_NAME), ("environment", weekly.API_NAME)])
        self.assertEqual(len(activation_times), 1)
        self.assertEqual(result["status"], "FREE_UPLOAD_POLICY_VERIFIED")
        self.assertTrue(result["changes_made"])
        self.assertEqual(result["free_allowance"], update.POLICY)
        self.assertEqual(result["analysis_admission"], update.ADMISSION)
        self.assertEqual(result["environment_keys_changed"], ["FREE_ALLOWANCE_MODE"])
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.RECONCILE_NAME]),
                         weekly.environment_of(before[weekly.RECONCILE_NAME]))
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME]),
                         dict(weekly.environment_of(before[weekly.API_NAME]), FREE_ALLOWANCE_MODE=update.MODE))
        for name in before:
            self.assertEqual(weekly.preserved_configuration(self.aws.configs[name]),
                             weekly.preserved_configuration(before[name]))
        self.assertTrue(all(call[:2] in update.READ_ACTIONS | update.WRITE_ACTIONS for call in self.aws.calls))
        # The async fake returns different accepted and settled revisions. The
        # activation must use the settled API revision, never the upload receipt.
        self.assertEqual(self.aws.mutation_guards[-1],
                         ("environment", weekly.API_NAME, "code-settled-2-" + weekly.API_NAME))

    def test_preview_grant_worker_binding_and_all_routes_are_preserved(self):
        variables = self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]
        variables.update(PREMIUM_CPU_PREVIEW_ENABLED="true", PREMIUM_CPU_PREVIEW_SUBS=SUBJECT,
                         CPU_BATCH_JOB_DEFINITION=preview.DEFINITION_PREFIX + "12")
        initial_routes = self.aws.routes()
        initial_environment = deepcopy(variables)
        result = self.rollout.deploy_policy(self.plan(), self.package)
        self.assertEqual(self.aws.routes(), initial_routes)
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME]),
                         dict(initial_environment, FREE_ALLOWANCE_MODE=update.MODE))
        for field in ("private_preview_settings_changed", "worker_or_gpu_changes", "routes_changed", "user_data_edits"):
            self.assertFalse(result[field])
        self.assertEqual(result["batch_jobs_submitted"], 0)
        self.assertNotIn(SUBJECT, json.dumps(result))
        self.assertIsNone(self.aws.preview_policy)

    def test_already_verified_deploy_and_verify_make_no_writes(self):
        self.mark_deployed()
        before = deepcopy(self.aws.configs)
        result = self.rollout.deploy_policy(self.plan(), self.package)
        self.assertFalse(result["changes_made"])
        self.assertEqual(result["code_updated"], [])
        self.assertEqual(result["environment_keys_changed"], [])
        self.assertEqual(self.rollout.verify_deployed(self.plan())["status"], "FREE_UPLOAD_POLICY_VERIFIED")
        self.assertFalse(self.aws.mutations)
        self.assertEqual(self.aws.configs, before)

    def test_verify_requires_both_exact_packages_and_active_policy(self):
        with self.assertRaisesRegex(update.DeploymentError, "Both Lambda"):
            self.rollout.verify_deployed(self.plan())
        self.assertFalse(self.aws.mutations)
        for config in self.aws.configs.values():
            config["CodeSha256"] = self.digest
        with self.assertRaisesRegex(update.DeploymentError, "not active yet"):
            self.rollout.verify_deployed(self.plan())
        self.assertFalse(self.aws.mutations)

    def test_retry_after_api_failure_reuses_reconciler_and_repeats_full_drain(self):
        self.aws.fail_code = weekly.API_NAME
        with self.assertRaisesRegex(update.DeploymentError, "Simulated code update failure"):
            self.rollout.deploy_policy(self.plan(), self.package)
        self.assertEqual(self.aws.mutations, [("code", weekly.RECONCILE_NAME)])
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME])["FREE_ALLOWANCE_MODE"], "weekly")
        self.aws.fail_code = None
        self.elapsed = 0
        result = self.rollout.deploy_policy(self.plan(), self.package)
        self.assertGreaterEqual(self.elapsed, 125)
        self.assertEqual(result["code_updated"], [weekly.API_NAME])
        self.assertEqual(sum(item[:2] == ("code", weekly.RECONCILE_NAME) for item in self.aws.mutations), 1)

    def test_reconciler_failure_prevents_api_update_and_activation(self):
        self.aws.fail_code = weekly.RECONCILE_NAME
        with self.assertRaisesRegex(update.DeploymentError, "Simulated code update failure"):
            self.rollout.deploy_policy(self.plan(), self.package)
        self.assertFalse(self.aws.mutations)

    def test_changed_source_or_zip_stops_before_writes(self):
        plan = self.plan()
        with zipfile.ZipFile(self.package, "a") as archive:
            archive.writestr("aws_app/not_in_checkout.py", "# Stale deployment source\n")
        with self.assertRaises(update.DeploymentError):
            self.rollout.deploy_policy(plan, self.package)
        self.assertFalse(self.aws.mutations)

    def test_zip_changed_between_lambda_uploads_stops_activation(self):
        def after_code(name):
            if name == weekly.RECONCILE_NAME:
                with self.package.open("ab") as package:
                    package.write(b"changed after preflight")
        self.aws.after_code_hook = after_code
        with self.assertRaisesRegex(update.DeploymentError, "ZIP changed"):
            self.rollout.deploy_policy(self.plan(), self.package)
        self.assertEqual(self.aws.mutations, [("code", weekly.RECONCILE_NAME)])

    def test_wrong_account_limits_or_cap_stop_without_mutation(self):
        self.aws.account = "000000000000"
        with self.assertRaises(update.DeploymentError):
            self.plan()
        self.aws.account = update.ACCOUNT
        variables = self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]
        for key, value in (("CPU_GLOBAL_DAILY_LIMIT", "5"), ("CPU_GLOBAL_MONTHLY_LIMIT", "500"),
                           ("FREE_MAX_VIDEO_BYTES", "100000001"), ("FREE_ALLOWANCE_MODE", "lifetime")):
            with self.subTest(key=key):
                old = variables[key]
                variables[key] = value
                with self.assertRaises(update.DeploymentError):
                    self.plan()
                variables[key] = old
        self.assertFalse(self.aws.mutations)

    def test_missing_account_route_or_changed_cognito_is_not_repaired(self):
        route = self.aws.account_route
        self.aws.account_route = None
        with self.assertRaisesRegex(update.DeploymentError, "GET /account"):
            self.plan()
        self.aws.account_route = route
        self.aws.audience = ["unrelated-client"]
        with self.assertRaisesRegex(update.DeploymentError, "Cognito"):
            self.plan()
        self.assertFalse(self.aws.mutations)

    def test_concurrent_api_change_after_reconciler_upload_stops(self):
        def change_api(name):
            if name == weekly.RECONCILE_NAME:
                config = self.aws.configs[weekly.API_NAME]
                config["RevisionId"] = "another-operator"
                config["Environment"]["Variables"]["KEEP_NEW_VALUE"] = "private"
        self.aws.after_code_hook = change_api
        with self.assertRaisesRegex(update.DeploymentError, "api changed"):
            self.rollout.deploy_policy(self.plan(), self.package)
        self.assertEqual(self.aws.mutations, [("code", weekly.RECONCILE_NAME)])
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME])["KEEP_NEW_VALUE"], "private")

    def test_binding_change_during_drain_prevents_activation(self):
        sleep = self.rollout.sleep

        def interrupt(seconds):
            sleep(seconds)
            if seconds > 2:
                self.aws.account_route["OperationName"] = "Concurrent edit"

        self.rollout.sleep = interrupt
        with self.assertRaisesRegex(update.DeploymentError, "route, sign-in binding"):
            self.rollout.deploy_policy(self.plan(), self.package)
        self.assertEqual([item[0] for item in self.aws.mutations], ["code", "code"])
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME])["FREE_ALLOWANCE_MODE"], "weekly")

    def test_reconciler_target_changed_after_initial_preflight_is_not_adopted(self):
        call = self.aws.call
        target_reads = 0

        def racing_target(*arguments):
            nonlocal target_reads
            response = call(*arguments)
            if arguments[:2] == ("events", "list-targets-by-rule"):
                target_reads += 1
                if target_reads > 1:
                    response = deepcopy(response)
                    response["Targets"][0]["Arn"] += ":old-code"
            return response

        self.aws.call = racing_target
        with self.assertRaisesRegex(update.DeploymentError, "expected unqualified function target"):
            self.rollout.deploy_policy(self.plan(), self.package)
        self.assertGreater(target_reads, 1)
        self.assertFalse(self.aws.mutations)

    def test_report_route_changed_after_initial_preflight_is_not_adopted(self):
        call = self.aws.call
        route_reads = 0

        def racing_route(*arguments):
            nonlocal route_reads
            response = call(*arguments)
            if arguments[:2] == ("apigatewayv2", "get-routes"):
                route_reads += 1
                if route_reads > 1:
                    response = deepcopy(response)
                    next(route for route in response["Items"] if route["RouteKey"] == "GET /reports/{id}")["Target"] = "integrations/old"
            if arguments[:2] == ("apigatewayv2", "get-integration") and arguments[-1] == "old":
                response = dict(response, IntegrationId="old", IntegrationUri=response["IntegrationUri"] + ":old-code")
            return response

        self.aws.call = racing_route
        with self.assertRaisesRegex(update.DeploymentError, "settlement route must invoke the unqualified API"):
            self.rollout.deploy_policy(self.plan(), self.package)
        self.assertGreater(route_reads, 1)
        self.assertFalse(self.aws.mutations)

    def test_report_integration_changed_after_initial_preflight_is_not_adopted(self):
        call = self.aws.call

        def racing_integration(*arguments):
            response = call(*arguments)
            if arguments[:2] == ("apigatewayv2", "get-integrations"):
                response = deepcopy(response)
                response["Items"].append(dict(response["Items"][0], IntegrationId="report"))
            if arguments[:2] == ("apigatewayv2", "get-routes"):
                response = deepcopy(response)
                next(route for route in response["Items"] if route["RouteKey"] == "GET /reports/{id}")["Target"] = "integrations/report"
            if arguments[:2] == ("apigatewayv2", "get-integration") and arguments[-1] == "report":
                response = dict(response, IntegrationId="report", IntegrationUri=response["IntegrationUri"] + ":old-code")
            return response

        self.aws.call = racing_integration
        with self.assertRaisesRegex(update.DeploymentError, "settlement route must invoke the unqualified API"):
            self.rollout.deploy_policy(self.plan(), self.package)
        self.assertFalse(self.aws.mutations)

    def test_all_referenced_integration_definitions_are_preserved(self):
        call = self.aws.call
        timeout = 30000

        def feedback_integration(*arguments):
            response = call(*arguments)
            if arguments[:2] == ("apigatewayv2", "get-routes"):
                response = deepcopy(response)
                response["Items"].append({"RouteKey": "GET /feedback", "RouteId": "feedback",
                                          "Target": "integrations/feedback"})
            if arguments[:2] == ("apigatewayv2", "get-integration") and arguments[-1] == "feedback":
                response = dict(response, IntegrationId="feedback", TimeoutInMillis=timeout)
            return response

        self.aws.call = feedback_integration
        plan = self.plan()
        timeout = 10000
        with self.assertRaisesRegex(update.DeploymentError, "route, sign-in binding"):
            self.rollout.deploy_policy(plan, self.package)
        self.assertFalse(self.aws.mutations)

    def test_health_requires_exact_unlimited_policy_and_account_scoped_counts(self):
        for modified in (
            {"analysis_admission": dict(update.ADMISSION, scope="global")},
            {"analysis_admission": dict(update.ADMISSION, daily_limit=5)},
            {"free_allowance": dict(update.POLICY, limit_bytes=300000000)},
            {"free_allowance": dict(update.POLICY, max_video_bytes=750000000)},
            {"quota_ledger_version": 0},
        ):
            with self.subTest(modified=modified):
                self.mark_deployed()
                self.rollout.health = lambda: dict(self.health(), **modified)
                with self.assertRaises(update.DeploymentError):
                    self.plan()
        self.assertFalse(self.aws.mutations)

    def test_post_activation_health_failure_does_not_rollback_or_retry(self):
        def fail_new_health():
            response = self.health()
            if response["free_allowance"]["policy_version"] == "per-video-v1":
                raise update.DeploymentError("Simulated health endpoint interruption")
            return response

        self.rollout.health = fail_new_health
        with self.assertRaisesRegex(update.DeploymentError, "health endpoint interruption"):
            self.rollout.deploy_policy(self.plan(), self.package)
        self.assertEqual([item[0] for item in self.aws.mutations], ["code", "code", "environment"])
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME])["FREE_ALLOWANCE_MODE"], update.MODE)
        self.rollout.health = self.health
        self.assertEqual(self.rollout.verify_deployed(self.plan())["status"], "FREE_UPLOAD_POLICY_VERIFIED")

    def test_retained_weekly_helpers_reject_new_mode(self):
        self.mark_deployed()
        with self.assertRaisesRegex(update.DeploymentError, "mode is unrecognized"):
            weekly.validate_function(self.aws.configs[weekly.API_NAME], weekly.API_NAME, update.ACCOUNT)
        self.assertEqual(self.rollout.config(weekly.API_NAME)["CodeSha256"], self.digest)


class BoundedCliTests(unittest.TestCase):
    def setUp(self):
        binary = patch.object(weekly.shutil, "which", return_value="aws")
        binary.start()
        self.addCleanup(binary.stop)

    def test_check_and_verify_cli_reject_every_write(self):
        cli = update.PolicyAwsCli("strokesense-admin", read_only=True)
        with patch.object(weekly.AwsCli, "call") as call:
            for action in update.WRITE_ACTIONS | {("iam", "put-role-policy"), ("batch", "submit-job")}:
                with self.subTest(action=action), self.assertRaises(update.DeploymentError):
                    cli.call(*action)
            call.assert_not_called()

    def test_code_write_is_exactly_bounded_to_two_functions_with_revision_guard(self):
        cli = update.PolicyAwsCli("strokesense-admin", read_only=False)
        valid = ("lambda", "update-function-code", "--function-name", weekly.API_NAME,
                 "--zip-file", "fileb:///reviewed.zip", "--revision-id", "revision", "--no-publish")
        with patch.object(weekly.AwsCli, "call", return_value={}) as call:
            cli.call(*valid)
            cli.call(*(valid[:3] + (weekly.RECONCILE_NAME,) + valid[4:]))
            self.assertEqual(call.call_count, 2)
            for invalid in (valid + ("--publish",), valid[:-2] + ("", "--no-publish"),
                            valid[:3] + ("other-lambda",) + valid[4:], valid[:-1]):
                with self.subTest(invalid=invalid), self.assertRaises(update.DeploymentError):
                    cli.call(*invalid)
            self.assertEqual(call.call_count, 2)

    def test_environment_write_changes_only_mode_preserving_all_other_values(self):
        cli = update.PolicyAwsCli("strokesense-admin", read_only=False)
        current = {"RevisionId": "current", "Environment": {"Variables": {
            "FREE_ALLOWANCE_MODE": "weekly", "KEEP": "private-value", "CPU_GLOBAL_DAILY_LIMIT": "15"}}}
        request = {"FunctionName": weekly.API_NAME, "RevisionId": "current",
                   "Environment": {"Variables": update.desired_environment(current)}}

        def invoke(value):
            with weekly.private_request(value) as path:
                cli.call("lambda", "update-function-configuration", "--cli-input-json", "file://" + str(path))

        with patch.object(weekly.AwsCli, "call", return_value=current) as call:
            invoke(request)
            self.assertEqual(call.call_count, 2)
            for bad in (
                dict(request, FunctionName=weekly.RECONCILE_NAME),
                dict(request, RevisionId="stale"),
                dict(request, MemorySize=1024),
                dict(request, Environment={"Variables": dict(update.desired_environment(current), KEEP="replaced")}),
                dict(request, Environment={"Variables": dict(update.desired_environment(current), CPU_GLOBAL_DAILY_LIMIT="100")}),
            ):
                with self.subTest(bad=bad), self.assertRaises(update.DeploymentError):
                    invoke(bad)
            writes = [entry for entry in call.call_args_list if entry.args[:2] == ("lambda", "update-function-configuration")]
            self.assertEqual(len(writes), 1)

    def test_main_defaults_to_read_only_check_and_catches_errors_without_secrets(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(update, "PolicyAwsCli") as cli, patch.object(update, "PolicyRollout") as rollout:
            rollout.return_value.preflight_policy.side_effect = update.DeploymentError("safe failure")
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = update.main(["--expected-account-id", update.ACCOUNT])
            self.assertEqual(status, 1)
            cli.assert_called_once_with("strokesense-admin", read_only=True)
            self.assertIn("No automatic rollback or write retry", stderr.getvalue())
            self.assertEqual(stdout.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
