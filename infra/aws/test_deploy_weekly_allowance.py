"""Offline rollout tests. All cloud operations and elapsed waits are simulated."""

import base64
from copy import deepcopy
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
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
    def __init__(self, digest, *, async_revisions=False):
        self.digest = digest
        self.async_revisions = async_revisions
        self.configs = {name: config(name) for name in (deploy.API_NAME, deploy.RECONCILE_NAME)}
        self.mutations = []
        self.mutation_guards = []
        self.receipts = []
        self.observations = []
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
                observed = self.pending_old[name].pop(0)
                if not self.pending_old[name]:
                    del self.pending_old[name]
            else:
                observed = deepcopy(self.configs[name])
            self.observations.append(deepcopy(observed))
            return observed
        if args[:2] == ("lambda", "update-function-code"):
            if name == self.fail_code:
                raise deploy.DeploymentError("Simulated code update failure")
            current = self.configs[name]
            guard = args[args.index("--revision-id") + 1]
            self.assert_revision(guard, current)
            self.mutation_guards.append(("code", name, guard))
            previous = deepcopy(current)
            self.mutations.append(("code", name))
            current.update(CodeSha256=self.digest, RevisionId="code-" + name)
            return self.update_response("code", name, previous)
        raise AssertionError("Unexpected cloud operation: " + repr(args[:2]))

    @staticmethod
    def assert_revision(revision, current):
        if revision != current["RevisionId"]:
            raise deploy.DeploymentError("Simulated revision conflict")

    def set_environment(self, name, revision, variables):
        current = self.configs[name]
        self.assert_revision(revision, current)
        self.mutation_guards.append(("environment", name, revision))
        previous = deepcopy(current)
        self.mutations.append(("environment", name, dict(variables)))
        current["Environment"]["Variables"] = dict(variables)
        current["RevisionId"] = "environment-" + str(len(self.mutations))
        return self.update_response("environment", name, previous)

    def update_response(self, kind, name, previous):
        current = self.configs[name]
        if self.async_revisions:
            # The asynchronous receipt identifies acceptance, not necessarily
            # the configuration revision visible after Lambda finishes.
            current["RevisionId"] = f"{kind}-settled-{len(self.mutations)}-{name}"
            receipt = deepcopy(current)
            receipt["RevisionId"] = f"{kind}-accepted-{len(self.mutations)}-{name}"
            receipt["LastUpdateStatus"] = "InProgress"
            old_in_progress = deepcopy(previous)
            old_in_progress["LastUpdateStatus"] = "InProgress"
            self.pending_old[name] = [deepcopy(previous), old_in_progress, deepcopy(receipt)]
        else:
            receipt = deepcopy(current)
            if kind == "code":
                previous["LastUpdateStatus"] = "InProgress"
                self.pending_old[name] = [previous]
        self.receipts.append((kind, name, deepcopy(receipt)))
        return receipt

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


class DiagnosticAws(FakeAws):
    """Diagnostics may read configuration and validate an upload, never write."""

    def __init__(self, digest):
        super().__init__(digest)
        self.configs[deploy.RECONCILE_NAME]["CodeSha256"] = digest
        self.dry_runs = []
        self.dry_run_error = None
        self.after_dry_run = None

    def call(self, *args):
        if args[:2] == ("lambda", "update-function-code"):
            if "--dry-run" not in args or "--no-publish" not in args:
                raise AssertionError("Diagnostics must not upload code or publish a version")
            name = args[args.index("--function-name") + 1]
            if name != deploy.API_NAME:
                raise AssertionError("The diagnostic upload check must target only the API")
            self.assert_revision(args[args.index("--revision-id") + 1], self.configs[name])
            self.dry_runs.append(args)
            if self.after_dry_run:
                self.after_dry_run(self.configs)
            if self.dry_run_error:
                raise deploy.DeploymentError(self.dry_run_error)
            return {}
        if args[:2] not in (("sts", "get-caller-identity"), ("lambda", "get-function-configuration")):
            raise AssertionError("Diagnostics must not inspect unrelated resources")
        return super().call(*args)

    def set_environment(self, *_args, **_kwargs):
        raise AssertionError("Diagnostics must never change the allowance gate or environment")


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

    def test_async_receipts_can_settle_to_new_revisions_through_rollout_and_disable(self):
        self.aws.async_revisions = True
        original_environment = deepcopy(self.aws.configs[deploy.API_NAME]["Environment"]["Variables"])
        policy = self.rollout.deploy(self.package, self.digest, *self.rollout.preflight())
        self.assertEqual(policy["policy_version"], "weekly-v1")
        self.assertEqual([item[:2] for item in self.aws.mutations], [
            ("code", deploy.RECONCILE_NAME), ("code", deploy.API_NAME), ("environment", deploy.API_NAME),
        ])
        self.assertGreaterEqual(self.elapsed, 125)
        for kind, name, receipt in self.aws.receipts:
            self.assertEqual(receipt["LastUpdateStatus"], "InProgress")
            settled_revision = receipt["RevisionId"].replace("-accepted-", "-settled-")
            successful_reads = [item for item in self.aws.observations
                                if item["FunctionName"] == name and item["RevisionId"] == settled_revision
                                and item["LastUpdateStatus"] == "Successful"]
            self.assertGreaterEqual(len(successful_reads), 2)
        # The gate update must use a confirmed configuration token, never the
        # earlier InProgress receipt from the code upload.
        receipt_revisions = {item[2]["RevisionId"] for item in self.aws.receipts}
        self.assertTrue(all(guard not in receipt_revisions for _, _, guard in self.aws.mutation_guards))
        settled_activation = self.aws.configs[deploy.API_NAME]["RevisionId"]
        disabled = self.rollout.disable(*self.rollout.preflight())
        self.assertEqual(disabled["policy_version"], "lifetime-v1")
        self.assertEqual(self.aws.mutation_guards[-1], ("environment", deploy.API_NAME, settled_activation))
        restored = self.aws.configs[deploy.API_NAME]["Environment"]["Variables"]
        self.assertEqual(restored, {**original_environment, "FREE_ALLOWANCE_MODE": "lifetime", "FREE_WEEKLY_BYTES": "300000000"})
        self.assertEqual(sum(item[0] == "code" for item in self.aws.mutations), 2)
        self.assertTrue(all(item["CodeSha256"] == self.digest for item in self.aws.configs.values()))
        self.assertEqual(self.aws.pending_old, {})

    def test_async_activation_health_failure_rolls_back_using_settled_revision(self):
        self.aws.async_revisions = True
        self.aws.activation_failed = True
        original_environment = deepcopy(self.aws.configs[deploy.API_NAME]["Environment"]["Variables"])
        with self.assertRaisesRegex(deploy.DeploymentError, "gate was restored"):
            self.rollout.deploy(self.package, self.digest, *self.rollout.preflight())
        self.assertEqual(self.aws.configs[deploy.API_NAME]["Environment"]["Variables"], original_environment)
        environment_receipts = [receipt for kind, _, receipt in self.aws.receipts if kind == "environment"]
        self.assertEqual(len(environment_receipts), 2)
        activation_receipt = environment_receipts[0]["RevisionId"]
        self.assertEqual(self.aws.mutation_guards[-1][2], activation_receipt.replace("-accepted-", "-settled-"))
        self.assertNotEqual(self.aws.mutation_guards[-1][2], activation_receipt)
        self.assertTrue(all(item["CodeSha256"] == self.digest for item in self.aws.configs.values()))

    def test_retry_reuses_same_zip_and_skips_reconciler_after_interrupted_polling(self):
        self.aws.async_revisions = True
        original = self.aws.call
        awaiting_first_poll = False

        def interrupted(*args):
            nonlocal awaiting_first_poll
            if args[:2] == ("lambda", "get-function-configuration") and awaiting_first_poll:
                awaiting_first_poll = False
                # The accepted update finishes while the caller loses its
                # polling response; the exact ZIP remains installed remotely.
                self.aws.pending_old.clear()
                raise deploy.DeploymentError("Simulated interrupted deployment polling")
            response = original(*args)
            if args[:2] == ("lambda", "update-function-code"):
                awaiting_first_poll = True
            return response

        archive_before = self.package.read_bytes()
        with patch.object(self.aws, "call", side_effect=interrupted), self.assertRaisesRegex(deploy.DeploymentError, "interrupted"):
            self.rollout.deploy(self.package, self.digest, *self.rollout.preflight())
        self.assertEqual(self.aws.mutations, [("code", deploy.RECONCILE_NAME)])
        self.assertEqual(self.aws.configs[deploy.RECONCILE_NAME]["CodeSha256"], self.digest)
        policy = self.rollout.deploy(self.package, self.digest, *self.rollout.preflight())
        self.assertEqual(policy["policy_version"], "weekly-v1")
        self.assertEqual(self.package.read_bytes(), archive_before)
        self.assertEqual([item[:2] for item in self.aws.mutations], [
            ("code", deploy.RECONCILE_NAME), ("code", deploy.API_NAME), ("environment", deploy.API_NAME),
        ])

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

    def test_wait_rejects_foreign_code_and_never_accepts_old_success_as_new_code(self):
        before = deepcopy(self.aws.configs[deploy.API_NAME])
        self.aws.configs[deploy.API_NAME].update(RevisionId="other-operator", CodeSha256="foreign-package")
        with self.assertRaisesRegex(deploy.DeploymentError, "unexpected code hash"):
            self.rollout.wait_ready(deploy.API_NAME, self.digest, "expected-new", before)
        self.aws.configs[deploy.API_NAME] = deepcopy(before)
        with self.assertRaisesRegex(deploy.DeploymentError, "within 3 minutes"):
            self.rollout.wait_ready(deploy.API_NAME, self.digest, "expected-new", before)

    def test_success_with_pre_update_revision_never_counts_as_completed_operation(self):
        self.aws.configs[deploy.API_NAME]["CodeSha256"] = self.digest
        before = deepcopy(self.aws.configs[deploy.API_NAME])
        # Even an unchanged environment and matching code cannot prove that a
        # new asynchronous operation finished while the old revision persists.
        with self.assertRaisesRegex(deploy.DeploymentError, "within 3 minutes"):
            self.rollout.wait_ready(deploy.API_NAME, self.digest, "accepted-revision", before,
                                    expected_environment=deploy.environment_of(before))
        self.assertEqual(self.aws.mutations, [])

    def test_two_successful_reads_confirm_settled_revision_despite_derived_metadata_changes(self):
        before = deepcopy(self.aws.configs[deploy.API_NAME])
        current = self.aws.configs[deploy.API_NAME]
        current.update(CodeSha256=self.digest, RevisionId="settled-revision", CodeSize=12345,
                       LastModified="2026-11-29T03:00:00.000+0000", ConfigSha256="derived-config-hash",
                       RuntimeVersionConfig={"RuntimeVersionArn": "arn:aws:lambda:us-east-1::runtime:updated"})
        result = self.rollout.wait_ready(deploy.API_NAME, self.digest, "accepted-revision", before)
        self.assertEqual(result["RevisionId"], "settled-revision")
        self.assertEqual(len(self.aws.observations), 2)
        self.assertEqual(self.aws.mutations, [])

    def test_readiness_ignores_layer_metadata_and_vpc_order_but_preserves_layer_order(self):
        before = config(deploy.API_NAME)
        before.update(
            Layers=[{"Arn": "layer:first:1", "CodeSize": 100}, {"Arn": "layer:second:1", "CodeSize": 200}],
            VpcConfig={"VpcId": "vpc-same", "SubnetIds": ["subnet-a", "subnet-b"], "SecurityGroupIds": ["sg-a", "sg-b"]},
            SnapStart={"ApplyOn": "PublishedVersions", "OptimizationStatus": "Off"},
        )
        current = deepcopy(before)
        current.update(CodeSha256=self.digest, RevisionId="settled-revision")
        current["Layers"][0]["CodeSize"] = 110
        current["VpcConfig"]["SubnetIds"].reverse()
        current["VpcConfig"]["SecurityGroupIds"].reverse()
        current["SnapStart"]["OptimizationStatus"] = "On"
        self.aws.configs[deploy.API_NAME] = current
        verified = self.rollout.wait_ready(deploy.API_NAME, self.digest, "accepted-revision", before)
        self.assertEqual(verified["RevisionId"], "settled-revision")
        current["Layers"].reverse()
        with self.assertRaises(deploy.DeploymentError):
            self.rollout.wait_ready(deploy.API_NAME, self.digest, "accepted-revision", before)
        self.assertEqual(self.aws.mutations, [])

    def test_code_update_rejects_foreign_environment_and_configurable_settings(self):
        changes = (
            {"Environment": {"Variables": {**deploy.environment_of(self.aws.configs[deploy.API_NAME]), "PRIVATE_KEEP": "outsider-value"}}},
            {"MemorySize": 1024}, {"Timeout": 30}, {"Description": "other deployment"},
            {"Layers": [{"Arn": "arn:aws:lambda:us-east-1:851226124502:layer:foreign:1"}]},
            {"VpcConfig": {"SubnetIds": ["subnet-other"], "SecurityGroupIds": ["sg-other"], "VpcId": "vpc-other"}},
            {"KMSKeyArn": "arn:aws:kms:us-east-1:851226124502:key/foreign"},
            {"LoggingConfig": {"LogFormat": "JSON", "LogGroup": "/aws/lambda/another-project"}},
            {"EphemeralStorage": {"Size": 1024}},
        )
        for changed in changes:
            with self.subTest(fields=list(changed)):
                before = config(deploy.API_NAME)
                current = deepcopy(before)
                current.update(CodeSha256=self.digest, RevisionId="other-operator", **changed)
                self.aws.configs[deploy.API_NAME] = current
                with self.assertRaises(deploy.DeploymentError):
                    self.rollout.wait_ready(deploy.API_NAME, self.digest, "accepted-revision", before)
        self.assertEqual(self.aws.mutations, [])

    def test_any_drift_between_successful_observations_stops_verification(self):
        before = config(deploy.API_NAME)
        candidate = {**deepcopy(before), "CodeSha256": self.digest, "RevisionId": "settled-revision"}
        drift_cases = (
            {**deepcopy(candidate), "RevisionId": "later-identical-deployment"},
            {**deepcopy(candidate), "MemorySize": 1024},
            {**deepcopy(candidate), "LastUpdateStatus": "InProgress"},
            deepcopy(before),
        )
        for drift in drift_cases:
            with self.subTest(drift=drift.get("RevisionId"), status=drift.get("LastUpdateStatus")):
                self.aws.pending_old[deploy.API_NAME] = [deepcopy(candidate), deepcopy(drift)]
                self.aws.configs[deploy.API_NAME] = deepcopy(drift)
                self.aws.observations.clear()
                with self.assertRaises(deploy.DeploymentError):
                    self.rollout.wait_ready(deploy.API_NAME, self.digest, "accepted-revision", before)
                self.assertEqual(len(self.aws.observations), 2)
        self.assertEqual(self.aws.mutations, [])

    def test_configuration_change_during_drain_stops_before_weekly_activation(self):
        for changed_name in (deploy.API_NAME, deploy.RECONCILE_NAME):
            with self.subTest(function=changed_name):
                aws = FakeAws(self.digest, async_revisions=True)
                changed = False

                def drain_sleep(seconds):
                    nonlocal changed
                    self.sleep(seconds)
                    if seconds >= 20 and not changed:
                        changed = True
                        current = aws.configs[changed_name]
                        current["RevisionId"] = "during-drain-operator"
                        current["Environment"]["Variables"]["OTHER_CHANGE"] = "preserve-me"

                rollout = deploy.Rollout(aws, ACCOUNT, health=aws.health, sleep=drain_sleep,
                                         monotonic=lambda: self.elapsed, announce=self.messages.append)
                with self.assertRaises(deploy.DeploymentError):
                    rollout.deploy(self.package, self.digest, *rollout.preflight())
                self.assertTrue(changed)
                self.assertFalse(any(item[0] == "environment" for item in aws.mutations))
                self.assertEqual(aws.configs[changed_name]["Environment"]["Variables"]["OTHER_CHANGE"], "preserve-me")

    def test_unconfirmed_activation_is_never_automatically_rolled_back(self):
        self.aws.async_revisions = True
        original = self.aws.set_environment

        def concurrent_activation(name, revision, variables):
            receipt = original(name, revision, variables)
            candidate = deepcopy(self.aws.configs[name])
            foreign = deepcopy(candidate)
            foreign["RevisionId"] = "after-first-activation-observation"
            foreign["Environment"]["Variables"]["OTHER_CHANGE"] = "preserve-me"
            self.aws.pending_old[name] = [candidate, deepcopy(foreign)]
            self.aws.configs[name] = foreign
            return receipt

        with patch.object(self.aws, "set_environment", side_effect=concurrent_activation), self.assertRaises(deploy.DeploymentError):
            self.rollout.deploy(self.package, self.digest, *self.rollout.preflight())
        self.assertEqual(sum(item[0] == "environment" for item in self.aws.mutations), 1)
        self.assertEqual(self.aws.configs[deploy.API_NAME]["Environment"]["Variables"]["OTHER_CHANGE"], "preserve-me")

    def test_async_activation_later_outsider_change_prevents_rollback(self):
        self.aws.async_revisions = True
        self.aws.activation_failed = True
        self.aws.concurrent_change = True
        with self.assertRaisesRegex(deploy.DeploymentError, "automatic gate rollback was not safe"):
            self.rollout.deploy(self.package, self.digest, *self.rollout.preflight())
        self.assertEqual(sum(item[0] == "environment" for item in self.aws.mutations), 1)
        self.assertEqual(self.aws.configs[deploy.API_NAME]["Environment"]["Variables"]["OTHER_CHANGE"], "keep")

    def test_write_still_rejects_a_revision_changed_after_preflight(self):
        before = deepcopy(self.aws.configs[deploy.RECONCILE_NAME])
        self.aws.configs[deploy.RECONCILE_NAME]["RevisionId"] = "operator-before-upload"
        with self.assertRaisesRegex(deploy.DeploymentError, "revision conflict"):
            self.rollout.update_code(before, self.package, self.digest)
        self.assertEqual(self.aws.mutations, [])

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


class SafeCliErrorTests(unittest.TestCase):
    SECRET = "private-token-do-not-display"

    def setUp(self):
        with patch.object(deploy.shutil, "which", return_value="aws"):
            self.cli = deploy.AwsCli("strokesense-admin")

    def failure(self, stderr, *, stdout=None):
        response = subprocess.CompletedProcess(
            ["aws"], 255, stdout=self.SECRET if stdout is None else stdout, stderr=stderr,
        )
        with patch.object(deploy.subprocess, "run", return_value=response) as process, self.assertRaises(deploy.DeploymentError) as failed:
            self.cli.call("lambda", "update-function-code", "--function-name", deploy.API_NAME)
        self.assertEqual(process.call_count, 1, "An unclear failure must not trigger another mutation")
        self.assertEqual(process.call_args.kwargs["env"]["AWS_CLI_ERROR_FORMAT"], "json")
        self.assertEqual(process.call_args.kwargs["env"]["AWS_MAX_ATTEMPTS"], "1")
        message = str(failed.exception)
        self.assertNotIn(self.SECRET, message)
        self.assertLess(len(message), 1000)
        return message

    def test_json_and_legacy_service_errors_show_known_code_without_private_details(self):
        for code in ("AccessDeniedException", "PreconditionFailedException", "ResourceConflictException"):
            for stderr in (
                json.dumps({"Code": code, "Message": self.SECRET,
                            "Extra": {"Environment": {"PRIVATE": self.SECRET}}}),
                f"aws: [ERROR]: An error occurred ({code}) when calling the UpdateFunctionCode operation: {self.SECRET}",
            ):
                with self.subTest(code=code, structured=stderr.startswith("{")):
                    self.assertIn(code, self.failure(stderr))

    def test_unknown_code_and_raw_stdout_are_redacted(self):
        unknown = "PrivateUnknownCode98765"
        for stderr in (
            json.dumps({"Code": unknown, "Message": self.SECRET}),
            json.dumps({"Code": [self.SECRET], "Message": self.SECRET}),
            json.dumps({"Code": {"private": self.SECRET}, "Message": self.SECRET}),
            f"An error occurred ({unknown}) when calling the UpdateFunctionCode operation: {self.SECRET}",
            f"unstructured failure: {self.SECRET}",
        ):
            with self.subTest(stderr=stderr[:20]):
                message = self.failure(stderr)
                self.assertNotIn(unknown, message)
                self.assertNotIn("session expired", message.lower())

    def test_transport_diagnostics_do_not_echo_endpoint_or_proxy_credentials(self):
        for stderr, category in (
            (f'Read timeout on endpoint URL: "https://private.example/?token={self.SECRET}"', r"(?i)timeout|timed out"),
            (f'Failed to connect to proxy URL: "http://user:{self.SECRET}@private.example:8080"', r"(?i)proxy"),
            (f'Could not connect to the endpoint URL: "https://private.example/?token={self.SECRET}"', r"(?i)connect|endpoint"),
        ):
            with self.subTest(category=category):
                message = self.failure(stderr)
                self.assertRegex(message, category)
                self.assertNotIn("private.example", message)

    def test_expired_tls_certificate_is_not_misreported_as_expired_login(self):
        stderr = ("SSL validation failed for https://private.example/ "
                  f"[SSL: CERTIFICATE_VERIFY_FAILED] certificate has expired ({self.SECRET})")
        message = self.failure(stderr)
        self.assertRegex(message, r"(?i)TLS|SSL|certificate")
        self.assertNotIn("session expired", message.lower())
        self.assertNotIn("aws login", message.lower())

    def test_only_known_expired_credentials_get_login_guidance(self):
        for code in ("ExpiredToken", "ExpiredTokenException"):
            with self.subTest(code=code):
                message = self.failure(json.dumps({"Code": code, "Message": self.SECRET}))
                self.assertIn("aws login", message)
        unknown = self.failure(f"Unrecognized operation expired while handling {self.SECRET}")
        self.assertNotIn("aws login", unknown.lower())

    def test_empty_success_output_is_allowed_only_for_explicit_upload_dry_run(self):
        response = subprocess.CompletedProcess(["aws"], 0, stdout=" \n", stderr="")
        with patch.object(deploy.subprocess, "run", return_value=response):
            self.assertEqual(self.cli.call("lambda", "update-function-code", "--dry-run", "--no-publish"), {})
            for arguments in (
                ("lambda", "update-function-code", "--no-publish"),
                ("lambda", "get-function-configuration"),
                ("lambda", "update-function-configuration", "--dry-run"),
            ):
                with self.subTest(arguments=arguments), self.assertRaises(deploy.DeploymentError):
                    self.cli.call(*arguments)

    def test_timeout_and_process_errors_keep_captured_details_private(self):
        for exception in (
            subprocess.TimeoutExpired(["aws"], 180, output=self.SECRET, stderr=self.SECRET),
            OSError(f"Could not access private path {self.SECRET}"),
        ):
            with self.subTest(exception=type(exception).__name__):
                with patch.object(deploy.subprocess, "run", side_effect=exception) as process, self.assertRaises(deploy.DeploymentError) as failed:
                    self.cli.call("lambda", "update-function-code", "--function-name", deploy.API_NAME)
                self.assertNotIn(self.SECRET, str(failed.exception))
                self.assertEqual(process.call_count, 1)


class DeploymentDiagnosticTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.package = Path(temporary.name) / "retained-package.zip"
        self.package.write_bytes(b"the exact already built package")
        self.digest = base64.b64encode(hashlib.sha256(self.package.read_bytes()).digest()).decode()
        self.aws = DiagnosticAws(self.digest)
        self.messages = []
        self.rollout = deploy.Rollout(self.aws, ACCOUNT, announce=self.messages.append,
                                     health=lambda: self.fail("Diagnostics must not invoke the public API"))

    def assert_private_read_only_result(self, result):
        self.assertEqual(result["status"], "DIAGNOSTIC")
        self.assertFalse(result["changes_made"])
        serialized = json.dumps(result)
        self.assertNotIn("do-not-print-this-value", serialized)
        self.assertNotIn("PRIVATE_KEEP", serialized)
        self.assertNotIn(str(self.package), serialized)
        self.assertEqual(self.aws.mutations, [])

    def test_ready_api_mismatch_dry_runs_same_zip_with_current_revision_without_writing(self):
        api_revision = self.aws.configs[deploy.API_NAME]["RevisionId"]
        original = deepcopy(self.aws.configs)
        result = self.rollout.diagnose(self.package, self.digest)
        self.assert_private_read_only_result(result)
        self.assertFalse(result["functions"]["api"]["code_matches_package"])
        self.assertTrue(result["functions"]["reconciler"]["code_matches_package"])
        self.assertEqual(result["api_upload_check"]["status"], "dry_run_passed")
        self.assertFalse(result["configuration_changed_during_diagnosis"])
        self.assertEqual(len(self.aws.dry_runs), 1)
        arguments = self.aws.dry_runs[0]
        self.assertEqual(arguments[arguments.index("--zip-file") + 1], "fileb://" + str(self.package))
        self.assertEqual(arguments[arguments.index("--revision-id") + 1], api_revision)
        self.assertIn("--dry-run", arguments)
        self.assertIn("--no-publish", arguments)
        self.assertEqual(self.aws.configs, original)
        for name in (deploy.API_NAME, deploy.RECONCILE_NAME):
            self.assertGreaterEqual(sum(item["FunctionName"] == name for item in self.aws.observations), 2)

    def test_matching_api_package_is_reported_without_any_upload_request(self):
        self.aws.configs[deploy.API_NAME]["CodeSha256"] = self.digest
        result = self.rollout.diagnose(self.package, self.digest)
        self.assert_private_read_only_result(result)
        self.assertTrue(result["functions"]["api"]["code_matches_package"])
        self.assertEqual(result["api_upload_check"]["status"], "already_present")
        self.assertEqual(self.aws.dry_runs, [])

    def test_nonready_or_failed_function_is_readable_and_skips_upload_check(self):
        for state, update_status in (("Active", "InProgress"), ("Failed", "Failed")):
            with self.subTest(state=state, update_status=update_status):
                self.aws.configs[deploy.API_NAME].update(State=state, LastUpdateStatus=update_status,
                                                       LastUpdateStatusReasonCode="InvalidConfiguration")
                self.aws.configs[deploy.API_NAME]["LastUpdateStatusReason"] = "do-not-print-this-value"
                result = self.rollout.diagnose(self.package, self.digest)
                self.assert_private_read_only_result(result)
                self.assertEqual(result["functions"]["api"]["state"], state)
                self.assertEqual(result["functions"]["api"]["last_update_status"], update_status)
                self.assertEqual(result["api_upload_check"]["status"], "not_ready")
                self.assertEqual(self.aws.dry_runs, [])

    def test_matching_code_in_progress_is_not_reported_as_ready(self):
        self.aws.configs[deploy.API_NAME].update(CodeSha256=self.digest, LastUpdateStatus="InProgress")
        result = self.rollout.diagnose(self.package, self.digest)
        self.assert_private_read_only_result(result)
        self.assertTrue(result["functions"]["api"]["code_matches_package"])
        self.assertEqual(result["functions"]["api"]["last_update_status"], "InProgress")
        self.assertEqual(result["api_upload_check"]["status"], "not_ready")
        self.assertEqual(self.aws.dry_runs, [])

    def test_invalid_configuration_is_reported_and_blocks_dry_run(self):
        self.aws.configs[deploy.API_NAME]["Environment"]["Variables"]["PAID_CPU_ANALYSIS_ENABLED"] = "true"
        result = self.rollout.diagnose(self.package, self.digest)
        self.assert_private_read_only_result(result)
        self.assertFalse(result["functions"]["api"]["configuration_valid"])
        self.assertEqual(result["api_upload_check"]["status"], "blocked")
        self.assertEqual(self.aws.dry_runs, [])

    def test_unknown_state_and_reason_metadata_is_never_echoed(self):
        self.aws.configs[deploy.API_NAME].update(
            State="do-not-print-this-value", StateReasonCode="do-not-print-this-value",
            LastUpdateStatusReasonCode={"private": "do-not-print-this-value"},
            StateReason="do-not-print-this-value", LastUpdateStatusReason="do-not-print-this-value",
        )
        result = self.rollout.diagnose(self.package, self.digest)
        self.assert_private_read_only_result(result)
        self.assertEqual(result["functions"]["api"]["state"], "Unknown")
        self.assertIsNone(result["functions"]["api"]["state_reason_code"])
        self.assertIsNone(result["functions"]["api"]["last_update_status_reason_code"])
        self.assertEqual(result["api_upload_check"]["status"], "not_ready")
        self.assertEqual(self.aws.dry_runs, [])

    def test_wrong_account_stops_before_reading_functions_or_dry_running(self):
        wrong = deploy.Rollout(self.aws, "000000000000", announce=self.messages.append)
        with self.assertRaises(deploy.DeploymentError):
            wrong.diagnose(self.package, self.digest)
        self.assertEqual(self.aws.observations, [])
        self.assertEqual(self.aws.dry_runs, [])
        self.assertEqual(self.aws.mutations, [])

    def test_dry_run_failure_keeps_function_summary_and_rereads_both_functions(self):
        self.aws.dry_run_error = "AWS lambda update-function-code failed: AccessDeniedException; request permission denied."
        result = self.rollout.diagnose(self.package, self.digest)
        self.assert_private_read_only_result(result)
        self.assertEqual(result["api_upload_check"]["status"], "dry_run_failed")
        self.assertIn("AccessDeniedException", result["api_upload_check"]["error"])
        self.assertEqual(result["functions"]["api"]["last_update_status"], "Successful")
        self.assertTrue(result["functions"]["reconciler"]["code_matches_package"])
        for name in (deploy.API_NAME, deploy.RECONCILE_NAME):
            self.assertGreaterEqual(sum(item["FunctionName"] == name for item in self.aws.observations), 2)

    def test_failed_dry_run_can_reveal_prior_upload_completed_without_retrying_it(self):
        self.aws.dry_run_error = "AWS lambda update-function-code failed: ReadTimeoutError; result unknown."

        def earlier_upload_finishes(configs):
            configs[deploy.API_NAME].update(CodeSha256=self.digest, RevisionId="earlier-upload-completed")

        self.aws.after_dry_run = earlier_upload_finishes
        result = self.rollout.diagnose(self.package, self.digest)
        self.assert_private_read_only_result(result)
        self.assertEqual(result["api_upload_check"]["status"], "dry_run_failed")
        self.assertIn("ReadTimeoutError", result["api_upload_check"]["error"])
        self.assertTrue(result["functions"]["api"]["code_matches_package"])
        self.assertEqual(result["functions"]["api"]["last_update_status"], "Successful")
        self.assertTrue(result["configuration_changed_during_diagnosis"])
        self.assertEqual(len(self.aws.dry_runs), 1)

    def test_post_read_failure_is_explicit_and_preserves_initial_safe_summary(self):
        original = self.aws.call

        def failed_after_check(*args):
            if (self.aws.dry_runs and args[:2] == ("lambda", "get-function-configuration")
                    and args[args.index("--function-name") + 1] == deploy.API_NAME):
                raise deploy.DeploymentError("AWS lambda get-function-configuration failed: ReadTimeoutError.")
            return original(*args)

        with patch.object(self.aws, "call", side_effect=failed_after_check):
            result = self.rollout.diagnose(self.package, self.digest)
        self.assert_private_read_only_result(result)
        self.assertEqual(result["api_upload_check"]["status"], "dry_run_passed")
        self.assertIn("api", result["post_read_errors"])
        self.assertIsNone(result["configuration_changed_during_diagnosis"])
        self.assertFalse(result["functions"]["api"]["code_matches_package"])
        self.assertEqual(len(self.aws.dry_runs), 1)

    def test_reread_detects_revision_environment_and_state_changes_during_diagnosis(self):
        changes = (
            lambda configs: configs[deploy.API_NAME].update(RevisionId="operator-changed-api"),
            lambda configs: configs[deploy.API_NAME].update(LastUpdateStatus="InProgress"),
            lambda configs: configs[deploy.RECONCILE_NAME]["Environment"]["Variables"].update(OTHER_CHANGE="do-not-print-this-value"),
        )
        for change in changes:
            with self.subTest(change=change):
                self.aws = DiagnosticAws(self.digest)
                self.aws.after_dry_run = change
                rollout = deploy.Rollout(self.aws, ACCOUNT, announce=self.messages.append)
                result = rollout.diagnose(self.package, self.digest)
                self.assert_private_read_only_result(result)
                self.assertTrue(result["configuration_changed_during_diagnosis"])
                self.assertEqual(result["api_upload_check"]["status"], "dry_run_passed")
                self.assertEqual(len(self.aws.dry_runs), 1)

    def test_zip_changed_after_validation_never_reaches_dry_run(self):
        self.package.write_bytes(b"different package must not be checked")
        result = self.rollout.diagnose(self.package, self.digest)
        self.assert_private_read_only_result(result)
        self.assertEqual(result["api_upload_check"]["status"], "blocked")
        self.assertEqual(self.aws.dry_runs, [])
        self.assertEqual(self.aws.mutations, [])

    def test_main_diagnose_routes_before_normal_ready_preflight_and_prints_safe_json(self):
        self.aws.configs[deploy.API_NAME]["LastUpdateStatus"] = "InProgress"
        output = io.StringIO()
        with patch.object(deploy, "AwsCli", return_value=self.aws), \
                patch.object(deploy, "package_hash", return_value=self.digest), \
                patch.object(deploy.Rollout, "preflight", side_effect=AssertionError("Ready preflight must not run")), \
                redirect_stdout(output):
            result_code = deploy.main(["--mode", "Diagnose", "--package", str(self.package)])
        self.assertEqual(result_code, 0)
        result = json.loads(output.getvalue())
        self.assert_private_read_only_result(result)
        self.assertEqual(result["api_upload_check"]["status"], "not_ready")
        self.assertEqual(self.aws.dry_runs, [])


if __name__ == "__main__":
    unittest.main()
