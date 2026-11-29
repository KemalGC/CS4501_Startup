"""Offline bounds, interruption and preservation tests for review deployment."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch
import zipfile

import deploy_review_cooldown as review
import deploy_premium_preview as preview
import deploy_weekly_allowance as weekly
from test_deploy_premium_preview import FakeAws


class ReviewFake(FakeAws):
    def __init__(self, digest):
        super().__init__(digest)
        self.cooldown_policy = None
        self.feedback_post = {"RouteId": "feedbackpost123", "RouteKey": "POST /feedback",
                              "AuthorizationType": "NONE", "Target": "integrations/test"}
        self.feedback_get = None
        self.configs[weekly.API_NAME]["Environment"]["Variables"]["FEEDBACK_TABLE"] = review.TABLE_NAME
        self.configs[weekly.API_NAME]["Environment"]["Variables"].update(CPU_GLOBAL_DAILY_LIMIT="5", CPU_GLOBAL_MONTHLY_LIMIT="50")
        self.account_route = {"RouteKey": "GET /account", "RouteId": "account123", **self.upload_security}
        self.feedback_health = True
        self.admission_health = True

    def routes(self):
        result = super().routes() + [deepcopy(self.feedback_post)]
        if self.feedback_get:
            result.append(deepcopy(self.feedback_get))
        return result

    def call(self, *args):
        action = args[:2]
        if action == ("iam", "list-role-policies"):
            self.calls.append(args)
            return {"PolicyNames": [preview.ORIGINAL_POLICY] +
                    ([preview.POLICY_NAME] if self.preview_policy is not None else []) +
                    ([review.POLICY_NAME] if self.cooldown_policy is not None else [])}
        if action == ("iam", "get-role-policy") and args[-1] == review.POLICY_NAME:
            self.calls.append(args)
            return {"RoleName": weekly.API_NAME, "PolicyName": review.POLICY_NAME,
                    "PolicyDocument": deepcopy(self.cooldown_policy)}
        if action == ("iam", "put-role-policy"):
            self.calls.append(args)
            payload = self.request(args)
            assert payload["RoleName"] == weekly.API_NAME and payload["PolicyName"] == review.POLICY_NAME
            self.cooldown_policy = json.loads(payload["PolicyDocument"])
            self.mutations.append(("review-policy", deepcopy(self.cooldown_policy)))
            return {}
        if action == ("apigatewayv2", "update-route"):
            self.calls.append(args)
            payload = self.request(args)
            assert payload.pop("ApiId") == weekly.API_ID
            assert payload.pop("RouteId") == self.feedback_post["RouteId"]
            self.feedback_post.update(payload)
            self.mutations.append(("review-auth", deepcopy(payload)))
            return deepcopy(self.feedback_post)
        if action == ("apigatewayv2", "create-route"):
            self.calls.append(args)
            payload = self.request(args)
            assert payload.pop("ApiId") == weekly.API_ID
            assert payload["RouteKey"] == "GET /feedback" and self.feedback_get is None
            self.feedback_get = {**payload, "RouteId": "feedbackget123", "ApiGatewayManaged": False}
            self.mutations.append(("review-route", deepcopy(self.feedback_get)))
            return deepcopy(self.feedback_get)
        return super().call(*args)


class ReviewDeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.package = Path(temporary.name) / "reviewed-api.zip"
        with zipfile.ZipFile(self.package, "w") as archive:
            for source in (weekly.ROOT / "strokesense/aws_app").glob("*.py"):
                if not source.name.startswith("test_"):
                    archive.writestr("aws_app/" + source.name, source.read_bytes())
            archive.writestr("boto3/__init__.py", "")
            archive.writestr("botocore/config.py", "")
        self.digest = weekly.package_hash(self.package, weekly.ROOT / "strokesense/aws_app")
        self.aws = ReviewFake(self.digest)
        self.elapsed = 0
        self.rollout = review.ReviewRollout(self.aws, review.ACCOUNT, health=self.health, sleep=self.sleep,
                                           monotonic=lambda: self.elapsed, announce=lambda _: None)

    def sleep(self, seconds):
        self.elapsed += seconds

    def health(self):
        result = {"status": "ok", "quota_ledger_version": 1,
                  "free_allowance": {"policy_version": "weekly-v1", "period_seconds": 604800,
                                     "limit_bytes": 300000000, "max_video_bytes": 100000000}}
        if self.aws.feedback_health and self.aws.configs[weekly.API_NAME]["CodeSha256"] == self.digest:
            result["feedback"] = {"policy_version": "weekly-v1", "cooldown_seconds": 604800, "sign_in_required": True}
        if self.aws.admission_health and self.aws.configs[weekly.API_NAME]["CodeSha256"] == self.digest:
            result["analysis_admission"] = review.admission_policy(self.aws.configs[weekly.API_NAME])
        return result

    def plan(self):
        return self.rollout.preflight_reviews(self.package)

    def deploy(self):
        return self.rollout.deploy_reviews(self.plan(), self.package)

    def test_check_is_read_only_and_does_not_reveal_configuration_values(self):
        before = deepcopy(self.aws.configs)
        result = self.rollout.summary(self.plan())
        self.assertEqual(result["status"], "READY_TO_ENABLE_WEEKLY_REVIEWS")
        self.assertFalse(result["changes_made"])
        self.assertTrue(result["feedback_sign_in_required_update"])
        self.assertTrue(result["cooldown_read_policy_required"])
        self.assertTrue(result["feedback_status_route_required"])
        self.assertEqual(self.aws.configs, before)
        self.assertEqual(self.aws.mutations, [])
        self.assertTrue(all(call[:2] in review.READ_ACTIONS for call in self.aws.calls))
        self.assertNotIn("Environment", json.dumps(result))

    def test_deploy_secures_writes_before_code_and_preserves_settings(self):
        before = deepcopy(self.aws.configs)
        original_policy = deepcopy(self.aws.original_policy)
        result = self.deploy()
        self.assertEqual(result["status"], "WEEKLY_REVIEWS_VERIFIED")
        self.assertEqual([item[0] for item in self.aws.mutations], ["review-policy", "review-auth", "code", "environment", "review-route"])
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME]), review.desired_environment(before[weekly.API_NAME]))
        self.assertEqual(weekly.preserved_configuration(self.aws.configs[weekly.API_NAME]), weekly.preserved_configuration(before[weekly.API_NAME]))
        self.assertEqual(self.aws.configs[weekly.RECONCILE_NAME], before[weekly.RECONCILE_NAME])
        self.assertEqual(self.aws.original_policy, original_policy)
        self.assertEqual(self.aws.cooldown_policy, review.cooldown_policy())
        self.assertEqual(self.aws.feedback_post["AuthorizationType"], "JWT")
        self.assertEqual(self.aws.feedback_get["AuthorizationType"], "JWT")
        self.assertEqual(self.aws.feedback_get["AuthorizerId"], self.aws.upload_security["AuthorizerId"])
        self.assertEqual(result["terraform_reconciliation"]["feedback_status_route_import_id"], weekly.API_ID + "/feedbackget123")
        self.assertTrue(all(call[:2] in review.READ_ACTIONS | review.WRITE_ACTIONS for call in self.aws.calls))
        self.assertFalse(result["worker_changes"])
        self.assertFalse(result["user_data_edits"])
        self.assertEqual(result["reviews_submitted"], 0)
        self.assertEqual(result["analysis_admission"], {
            "policy_version": "account-v1", "scope": "account", "daily_limit": 15, "monthly_limit": 50,
        })
        self.assertTrue(result["individual_submission_limits_verified"])
        self.assertTrue(result["environment_changed"])
        self.assertEqual(result["environment_keys_changed"], ["CPU_GLOBAL_DAILY_LIMIT"])

    def test_private_preview_entitlement_and_worker_binding_survive(self):
        variables = self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]
        variables.update(PREMIUM_CPU_PREVIEW_ENABLED="true", PREMIUM_CPU_PREVIEW_SUBS="verified-sub",
                         CPU_BATCH_JOB_DEFINITION=preview.DEFINITION_PREFIX + "12")
        self.aws.preview_policy = preview.submit_policy(preview.DEFINITION_PREFIX + "12")
        before = deepcopy(variables)
        policy = deepcopy(self.aws.preview_policy)
        self.deploy()
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME]), dict(before, CPU_GLOBAL_DAILY_LIMIT="15"))
        self.assertEqual(self.aws.preview_policy, policy)

    def test_wrong_api_role_stops_before_policy_write(self):
        self.aws.configs[weekly.API_NAME]["Role"] = f"arn:aws:iam::{review.ACCOUNT}:role/unrelated"
        with self.assertRaises(review.DeploymentError):
            self.plan()
        self.assertEqual(self.aws.mutations, [])

    def test_materialized_empty_scopes_are_equivalent(self):
        self.aws.upload_security.pop("AuthorizationScopes")
        self.aws.account_route.pop("AuthorizationScopes")
        original = self.aws.call
        def materialized(*args):
            result = original(*args)
            if args[:2] == ("apigatewayv2", "update-route"):
                self.aws.feedback_post["AuthorizationScopes"] = []
            return result
        with patch.object(self.aws, "call", side_effect=materialized):
            self.assertEqual(self.deploy()["status"], "WEEKLY_REVIEWS_VERIFIED")

    def test_repeated_deploy_of_verified_state_is_read_only(self):
        self.deploy()
        self.aws.mutations.clear()
        result = self.deploy()
        self.assertFalse(result["changes_made"])
        self.assertEqual(self.aws.mutations, [])

    def test_wrong_account_or_feedback_table_stops_before_writes(self):
        self.aws.account = "000000000000"
        with self.assertRaises(review.DeploymentError):
            self.plan()
        self.assertEqual(self.aws.mutations, [])
        self.aws.account = review.ACCOUNT
        self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]["FEEDBACK_TABLE"] = "unrelated-table"
        with self.assertRaises(review.DeploymentError):
            self.plan()
        self.assertEqual(self.aws.mutations, [])

    def test_unexpected_existing_cooldown_policy_is_not_overwritten(self):
        self.aws.cooldown_policy = review.cooldown_policy()
        self.aws.cooldown_policy["Statement"][0]["Resource"] = "*"
        with self.assertRaisesRegex(review.DeploymentError, "unexpected scope"):
            self.plan()
        self.assertEqual(self.aws.mutations, [])

    def test_terraform_policy_format_is_accepted_without_rewrite(self):
        policy = review.cooldown_policy()
        policy["Statement"][0]["Action"] = ["dynamodb:GetItem"]
        policy["Statement"][0]["Resource"] = [review.TABLE_ARN]
        policy["Statement"][0]["Condition"]["ForAllValues:StringLike"]["dynamodb:LeadingKeys"] = "cooldown#*"
        self.aws.cooldown_policy = deepcopy(policy)
        self.deploy()
        self.assertEqual(self.aws.cooldown_policy, policy)
        self.assertNotIn("review-policy", [item[0] for item in self.aws.mutations])

    def test_wrong_feedback_binding_is_not_replaced(self):
        for changes in ({"Target": "integrations/elsewhere"},
                        {"AuthorizationType": "JWT", "AuthorizerId": "other"},
                        {"AuthorizationType": "NONE", "AuthorizationScopes": ["unrelated/scope"]}):
            original = deepcopy(self.aws.feedback_post)
            with self.subTest(changes=changes):
                self.aws.feedback_post.update(changes)
                with self.assertRaises(review.DeploymentError):
                    self.plan()
                self.assertEqual(self.aws.mutations, [])
            self.aws.feedback_post = original

    def test_existing_public_status_route_is_not_adopted(self):
        self.aws.feedback_get = {"RouteKey": "GET /feedback", "RouteId": "get123", "AuthorizationType": "NONE", "Target": "integrations/test"}
        with self.assertRaises(review.DeploymentError):
            self.plan()
        self.assertEqual(self.aws.mutations, [])

    def test_concurrent_api_reconciler_route_or_policy_change_stops_before_mutation(self):
        for field in ("api", "reconcile", "routes", "policy"):
            with self.subTest(field=field):
                aws = deepcopy(self.aws)
                plan = self.plan()
                if field in ("api", "reconcile"):
                    name = weekly.API_NAME if field == "api" else weekly.RECONCILE_NAME
                    self.aws.configs[name]["RevisionId"] = "concurrent-writer"
                elif field == "routes":
                    self.aws.feedback_post["OperationName"] = "concurrent-writer"
                else:
                    self.aws.original_policy["Statement"][0]["Sid"] = "concurrent-writer"
                with self.assertRaises(review.DeploymentError):
                    self.rollout.deploy_reviews(plan, self.package)
                self.assertEqual(self.aws.mutations, [])
                self.aws.__dict__.update(aws.__dict__)

    def test_failed_code_leaves_post_protected_and_manual_retry_resumes(self):
        self.aws.fail_code = weekly.API_NAME
        with self.assertRaises(review.DeploymentError):
            self.deploy()
        self.assertEqual([m[0] for m in self.aws.mutations], ["review-policy", "review-auth"])
        self.assertEqual(self.aws.feedback_post["AuthorizationType"], "JWT")
        self.assertIsNone(self.aws.feedback_get)
        self.aws.fail_code = None
        self.aws.mutations.clear()
        self.deploy()
        self.assertEqual([m[0] for m in self.aws.mutations], ["code", "environment", "review-route"])

    def test_uncertain_route_creation_stops_and_check_recovers_exact_existing_route(self):
        original = self.aws.call
        def interrupted(*args):
            result = original(*args)
            if args[:2] == ("apigatewayv2", "create-route"):
                raise review.DeploymentError("Connection lost after acceptance")
            return result
        with patch.object(self.aws, "call", side_effect=interrupted):
            with self.assertRaises(review.DeploymentError):
                self.deploy()
        self.assertIsNotNone(self.aws.feedback_get)
        self.aws.mutations.clear()
        self.assertFalse(self.deploy()["changes_made"])
        self.assertEqual(self.aws.mutations, [])

    def test_changed_package_stops_before_any_write(self):
        plan = self.plan()
        with zipfile.ZipFile(self.package, "a") as archive:
            archive.writestr("extra-metadata.json", "{}")
        with self.assertRaisesRegex(review.DeploymentError, "ZIP changed"):
            self.rollout.deploy_reviews(plan, self.package)
        self.assertEqual(self.aws.mutations, [])

    def test_health_must_advertise_new_review_contract_before_success(self):
        self.aws.feedback_health = False
        with self.assertRaisesRegex(review.DeploymentError, "public health response"):
            self.deploy()
        self.assertEqual(self.aws.feedback_post["AuthorizationType"], "JWT")

    def test_health_must_advertise_individual_limits_before_success(self):
        self.aws.admission_health = False
        with self.assertRaisesRegex(review.DeploymentError, "individual account submission limits"):
            self.deploy()

    def test_daily_limit_changes_to_fifteen_and_monthly_is_preserved(self):
        variables = self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]
        variables.update(CPU_GLOBAL_DAILY_LIMIT="7", CPU_GLOBAL_MONTHLY_LIMIT="70")
        before = deepcopy(variables)
        result = self.deploy()
        self.assertEqual(result["analysis_admission"], {
            "policy_version": "account-v1", "scope": "account", "daily_limit": 15, "monthly_limit": 70,
        })
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME]), dict(before, CPU_GLOBAL_DAILY_LIMIT="15"))

    def test_daily_configuration_write_is_revision_guarded_and_manually_resumable(self):
        original = self.aws.set_environment
        def interrupted(*args):
            original(*args)
            raise review.DeploymentError("Connection lost after configuration acceptance")
        with patch.object(self.aws, "set_environment", side_effect=interrupted):
            with self.assertRaises(review.DeploymentError):
                self.deploy()
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME])["CPU_GLOBAL_DAILY_LIMIT"], "15")
        self.assertTrue(any(kind == "environment" and name == weekly.API_NAME for kind, name, _ in self.aws.mutation_guards))
        self.aws.mutations.clear()
        with self.assertRaises(review.DeploymentError):
            self.plan()
        self.assertEqual(self.aws.mutations, [])
        # A later manual retry observes Lambda's settled state, not a pending
        # async receipt or a stale pre-update snapshot.
        self.aws.pending_old.clear()
        result = self.deploy()
        self.assertTrue(result["individual_submission_limits_verified"])
        self.assertEqual([item[0] for item in self.aws.mutations], ["review-route"])
        self.assertFalse(result["environment_changed"])

    def test_invalid_existing_admission_limits_stop_before_writes(self):
        for invalid in ("0", "-1", "5.0", "wrong", 5, True):
            with self.subTest(value=invalid):
                self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]["CPU_GLOBAL_DAILY_LIMIT"] = invalid
                with self.assertRaises(review.DeploymentError):
                    self.plan()
                self.assertEqual(self.aws.mutations, [])

    def test_shared_scope_or_changed_limits_cannot_be_reported_as_verified(self):
        expected = self.health
        for field, value in (("scope", "global"), ("daily_limit", 500), ("policy_version", "legacy")):
            with self.subTest(field=field):
                def wrong_policy():
                    result = expected()
                    if "analysis_admission" in result:
                        result["analysis_admission"][field] = value
                    return result
                with patch.object(self.rollout, "health", side_effect=wrong_policy):
                    with self.assertRaisesRegex(review.DeploymentError, "individual account submission limits"):
                        self.deploy()

    def test_cli_bounds_block_other_routes_policies_and_read_only_writes(self):
        with patch.object(weekly.AwsCli, "__init__", return_value=None):
            readonly = review.ReviewAwsCli("profile", read_only=True)
            writer = review.ReviewAwsCli("profile", read_only=False)
        for action in review.WRITE_ACTIONS:
            with self.subTest(action=action), self.assertRaises(review.DeploymentError):
                readonly.call(*action)
        with self.assertRaises(review.DeploymentError):
            writer.call("lambda", "update-function-configuration")
        with self.assertRaises(review.DeploymentError):
            writer.call("batch", "submit-job")
        with weekly.private_request({"ApiId": weekly.API_ID, "RouteKey": "POST /feedback", **self.aws.upload_security}) as request:
            with self.assertRaises(review.DeploymentError):
                writer.call("apigatewayv2", "create-route", "--cli-input-json", "file://" + str(request))
        with weekly.private_request({"RoleName": weekly.API_NAME, "PolicyName": review.POLICY_NAME,
                                     "PolicyDocument": json.dumps({"Statement": [{"Action": "*", "Resource": "*"}]})}) as request:
            with self.assertRaises(review.DeploymentError):
                writer.call("iam", "put-role-policy", "--cli-input-json", "file://" + str(request))

    def test_cli_configuration_write_allows_only_requested_daily_limit(self):
        with patch.object(weekly.AwsCli, "__init__", return_value=None):
            writer = review.ReviewAwsCli("profile", read_only=False)
        current = deepcopy(self.aws.configs[weekly.API_NAME])
        valid = {"FunctionName": weekly.API_NAME, "RevisionId": current["RevisionId"],
                 "Environment": {"Variables": review.desired_environment(current)}}
        attempts = [dict(valid, FunctionName=weekly.RECONCILE_NAME), dict(valid, RevisionId="stale"),
                    dict(valid, MemorySize=2048)]
        for key, value in (("CPU_GLOBAL_DAILY_LIMIT", "16"), ("CPU_GLOBAL_MONTHLY_LIMIT", "500"),
                           ("FREE_ALLOWANCE_MODE", "lifetime"), ("PREMIUM_CPU_PREVIEW_ENABLED", "true")):
            invalid = deepcopy(valid)
            invalid["Environment"]["Variables"][key] = value
            attempts.append(invalid)
        invalid = deepcopy(valid)
        del invalid["Environment"]["Variables"]["PRIVATE_KEEP"]
        attempts.append(invalid)
        for payload in attempts:
            with self.subTest(payload_keys=list(payload)), patch.object(weekly.AwsCli, "call", return_value=current) as call:
                with weekly.private_request(payload) as request, self.assertRaises(review.DeploymentError):
                    writer.call("lambda", "update-function-configuration", "--cli-input-json", "file://" + str(request))
                self.assertTrue(all(item.args[:2] == ("lambda", "get-function-configuration") for item in call.call_args_list))
        with patch.object(weekly.AwsCli, "call", side_effect=[current, {"RevisionId": "accepted"}]) as call:
            with weekly.private_request(valid) as request:
                self.assertEqual(writer.call("lambda", "update-function-configuration", "--cli-input-json", "file://" + str(request)),
                                 {"RevisionId": "accepted"})
            self.assertEqual([item.args[:2] for item in call.call_args_list], [
                ("lambda", "get-function-configuration"), ("lambda", "update-function-configuration"),
            ])
        for overrides in (("--timeout", "900"), ("--environment", "Variables={}"),
                          ("--function-name", weekly.RECONCILE_NAME)):
            with self.subTest(overrides=overrides), patch.object(weekly.AwsCli, "call") as call:
                with weekly.private_request(valid) as request, self.assertRaises(review.DeploymentError):
                    writer.call("lambda", "update-function-configuration", "--cli-input-json", "file://" + str(request), *overrides)
                call.assert_not_called()

    def test_iam_success_with_empty_cli_output_is_supported_without_retry(self):
        with patch.object(weekly.AwsCli, "__init__", return_value=None):
            writer = review.ReviewAwsCli("profile", read_only=False)
        writer.executable, writer.profile = "aws", "profile"
        payload = {"RoleName": weekly.API_NAME, "PolicyName": review.POLICY_NAME,
                   "PolicyDocument": json.dumps(review.cooldown_policy())}
        with weekly.private_request(payload) as request, patch.object(preview.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            self.assertEqual(writer.call("iam", "put-role-policy", "--cli-input-json", "file://" + str(request)), {})
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.kwargs["env"]["AWS_MAX_ATTEMPTS"], "1")


if __name__ == "__main__":
    unittest.main()
