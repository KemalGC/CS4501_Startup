"""Offline private-preview deployment tests; AWS, Docker, and waits are mocked."""

import base64
from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import deploy_premium_preview as preview
import deploy_weekly_allowance as weekly
from test_deploy_weekly_allowance import FakeAws as WeeklyFake


EMAIL = "private-preview@example.test"
SUBJECT = "11111111-2222-4333-8444-555555555555"
OTHER_SUBJECT = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
COMMIT = "b" * 40
IMAGE_ID = "sha256:" + "c" * 64
TOKEN = "never-print-this-ecr-password"


def user():
    return {"Username": "private-account-name", "Enabled": True, "UserStatus": "CONFIRMED", "Attributes": [
        {"Name": "email", "Value": EMAIL}, {"Name": "email_verified", "Value": "true"},
        {"Name": "sub", "Value": SUBJECT},
    ]}


def definition(revision=1):
    return {"jobDefinitionArn": preview.DEFINITION_PREFIX + str(revision), "jobDefinitionName": preview.PREFIX + "-cpu",
            "revision": revision, "status": "ACTIVE", "type": "container", "platformCapabilities": ["FARGATE"],
            "containerOrchestrationType": "ECS", "propagateTags": True, "parameters": {"keep": "private-value"},
            "retryStrategy": {"attempts": 1}, "timeout": {"attemptDurationSeconds": 3600}, "tags": {"keep": "tag"},
            "containerProperties": {
                "image": preview.REPOSITORY_URI + ":reviewed-old-image",
                "command": ["python", "-m", "aws_app.worker"],
                "jobRoleArn": f"arn:aws:iam::{preview.ACCOUNT}:role/{preview.PREFIX}-cpu-job",
                "executionRoleArn": f"arn:aws:iam::{preview.ACCOUNT}:role/{preview.PREFIX}-batch-execution",
                "resourceRequirements": [{"type": "VCPU", "value": "2"}, {"type": "MEMORY", "value": "4096"}],
                "environment": [{"name": "S3_BUCKET", "value": f"{preview.PREFIX}-{preview.ACCOUNT}-{weekly.REGION}"},
                                {"name": "JOBS_TABLE", "value": preview.PREFIX + "-jobs"},
                                {"name": "AWS_DEFAULT_REGION", "value": weekly.REGION},
                                {"name": "STROKESENSE_ANALYSIS_TIMEOUT_SECONDS", "value": "3300"}],
                "fargatePlatformConfiguration": {"platformVersion": "LATEST"},
                "networkConfiguration": {"assignPublicIp": "ENABLED"},
                "logConfiguration": {"logDriver": "awslogs", "options": {"awslogs-group": "/aws/batch/test"}},
                "ulimits": [{"name": "nofile", "softLimit": 1024, "hardLimit": 2048}],
            }}


def native_manifest_document():
    return {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                       "digest": "sha256:" + "a" * 64, "size": 123},
            "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                        "digest": "sha256:" + "d" * 64, "size": 456}]}


def native_index_document():
    return {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json", "manifests": [
        {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": "sha256:" + "a" * 64,
         "size": 123, "platform": {"os": "linux", "architecture": "amd64"}},
        {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": "sha256:" + "d" * 64,
         "size": 123, "platform": {"os": "unknown", "architecture": "unknown"}},
    ]}


def native_manifest_response(document):
    raw = json.dumps(document, separators=(",", ":"))
    return raw, "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


class FakeAws(WeeklyFake):
    def __init__(self, digest):
        super().__init__(digest, async_revisions=True)
        self.calls = []
        self.account = preview.ACCOUNT
        self.users = [user()]
        self.admin_user = None
        self.pool_arn = f"arn:aws:cognito-idp:{weekly.REGION}:{preview.ACCOUNT}:userpool/{preview.POOL}"
        self.repository_uri = preview.REPOSITORY_URI
        self.queue_state, self.max_vcpus, self.compute_type = "ENABLED", 8, "FARGATE"
        self.compute_arn = f"arn:aws:batch:{weekly.REGION}:{preview.ACCOUNT}:compute-environment/{preview.PREFIX}-cpu-test"
        self.definitions = {preview.DEFINITION_PREFIX + "1": definition()}
        self.original_policy = {"Version": "2012-10-17", "Statement": [{"Sid": "OriginalPolicy", "Effect": "Allow",
                                 "Action": ["batch:SubmitJob"], "Resource": [preview.QUEUE, preview.DEFINITION_PREFIX + "1"]}]}
        self.preview_policy = None
        self.upload_security = {"AuthorizationType": "JWT", "AuthorizerId": "jwt123", "Target": "integrations/test",
                                "AuthorizationScopes": ["test/read"]}
        self.account_route = None
        self.issuer = f"https://cognito-idp.{weekly.REGION}.amazonaws.com/{preview.POOL}"
        self.audience = [preview.WEB_CLIENT]
        self.identity_source = ["$request.header.Authorization"]
        self.auto_deploy = True
        self.manifest_image_id = IMAGE_ID
        self.remote_present = False
        self.registry_endpoint = "https://" + preview.REGISTRY
        self.after_code_hook = None
        for name, config in self.configs.items():
            env = config["Environment"]["Variables"]
            env.update(CPU_BATCH_JOB_QUEUE=preview.QUEUE, CPU_BATCH_JOB_DEFINITION=preview.DEFINITION_PREFIX + "1",
                       FREE_ALLOWANCE_MODE="weekly" if name == weekly.API_NAME else "lifetime",
                       FREE_WEEKLY_BYTES="300000000", PAID_CPU_ANALYSIS_ENABLED="false")

    def manifest(self):
        text = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
                           "config": {"digest": self.manifest_image_id}, "layers": []}, separators=(",", ":"))
        return text, "sha256:" + hashlib.sha256(text.encode()).hexdigest()

    @staticmethod
    def request(args):
        return json.loads(Path(args[args.index("--cli-input-json") + 1].removeprefix("file://")).read_text())

    def routes(self):
        routes = [{"RouteKey": key, "RouteId": "r" + str(index), "Target": "integrations/test"}
                  for index, key in enumerate(sorted(weekly.REQUIRED_ROUTES))]
        next(route for route in routes if route["RouteKey"] == "POST /uploads/start").update(deepcopy(self.upload_security))
        if self.account_route is not None:
            routes.append(deepcopy(self.account_route))
        return routes

    def call(self, *args):
        self.calls.append(args)
        action = args[:2]
        if action == ("sts", "get-caller-identity"):
            return {"Account": self.account}
        if action == ("cognito-idp", "describe-user-pool"):
            return {"UserPool": {"Id": preview.POOL, "Arn": self.pool_arn}}
        if action == ("cognito-idp", "list-users"):
            assert self.request(args) == {"UserPoolId": preview.POOL, "Filter": 'email = "' + EMAIL + '"'}
            return {"Users": deepcopy(self.users)}
        if action == ("cognito-idp", "admin-get-user"):
            assert self.request(args) == {"UserPoolId": preview.POOL, "Username": "private-account-name"}
            if self.admin_user is not None:
                return deepcopy(self.admin_user)
            result = deepcopy(self.users[0])
            result["UserAttributes"] = result.pop("Attributes")
            return result
        if action == ("ecr", "describe-repositories"):
            return {"repositories": [{"repositoryUri": self.repository_uri, "registryId": preview.ACCOUNT,
                                      "repositoryName": preview.REPOSITORY}]}
        if action == ("ecr", "batch-get-image"):
            assert args[args.index("--repository-name") + 1] == preview.REPOSITORY
            assert args[args.index("--image-ids") + 1] == "imageTag=preview-" + COMMIT
            if not self.remote_present:
                return {"images": [], "failures": [{"failureCode": "ImageNotFound"}]}
            manifest, digest = self.manifest()
            return {"images": [{"registryId": preview.ACCOUNT, "repositoryName": preview.REPOSITORY,
                                "imageManifest": manifest, "imageId": {"imageDigest": digest}}], "failures": []}
        if action == ("ecr", "get-authorization-token"):
            return {"authorizationData": [{"proxyEndpoint": self.registry_endpoint,
                                           "authorizationToken": base64.b64encode(("AWS:" + TOKEN).encode()).decode()}]}
        if action == ("batch", "describe-job-queues"):
            return {"jobQueues": [{"jobQueueArn": preview.QUEUE, "jobQueueName": preview.PREFIX + "-cpu",
                                   "state": self.queue_state, "status": "VALID", "priority": 10,
                                   "computeEnvironmentOrder": [{"order": 1, "computeEnvironment": self.compute_arn}]}]}
        if action == ("batch", "describe-compute-environments"):
            return {"computeEnvironments": [{"computeEnvironmentArn": self.compute_arn, "type": "MANAGED",
                                             "state": "ENABLED", "status": "VALID", "computeResources": {
                                                 "type": self.compute_type, "maxvCpus": self.max_vcpus,
                                                 "subnets": ["subnet-test"], "securityGroupIds": ["sg-test"]}}]}
        if action == ("batch", "describe-job-definitions"):
            if "--job-definitions" in args:
                arn = args[args.index("--job-definitions") + 1]
                return {"jobDefinitions": [deepcopy(self.definitions[arn])] if arn in self.definitions else []}
            return {"jobDefinitions": deepcopy(list(self.definitions.values()))}
        if action == ("batch", "register-job-definition"):
            request = self.request(args)
            revision = max(item["revision"] for item in self.definitions.values()) + 1
            arn = preview.DEFINITION_PREFIX + str(revision)
            self.definitions[arn] = dict(request, jobDefinitionArn=arn, revision=revision, status="ACTIVE",
                                         containerOrchestrationType="ECS")
            self.mutations.append(("definition", deepcopy(request)))
            return {"jobDefinitionArn": arn, "revision": revision, "jobDefinitionName": preview.PREFIX + "-cpu"}
        if action == ("iam", "list-role-policies"):
            return {"PolicyNames": [preview.ORIGINAL_POLICY] + ([preview.POLICY_NAME] if self.preview_policy is not None else [])}
        if action == ("iam", "get-role-policy"):
            name = args[args.index("--policy-name") + 1]
            return {"RoleName": weekly.API_NAME, "PolicyName": name,
                    "PolicyDocument": deepcopy(self.original_policy if name == preview.ORIGINAL_POLICY else self.preview_policy)}
        if action == ("iam", "put-role-policy"):
            request = self.request(args)
            assert request["RoleName"] == weekly.API_NAME and request["PolicyName"] == preview.POLICY_NAME
            self.preview_policy = json.loads(request["PolicyDocument"])
            self.mutations.append(("policy", deepcopy(self.preview_policy)))
            return {}
        if action == ("apigatewayv2", "get-routes"):
            return {"Items": self.routes()}
        if action == ("apigatewayv2", "get-integration"):
            return {"IntegrationId": "test", "IntegrationType": "AWS_PROXY", "IntegrationMethod": "POST",
                    "PayloadFormatVersion": "2.0", "IntegrationUri": self.configs[weekly.API_NAME]["FunctionArn"]}
        if action == ("apigatewayv2", "get-authorizer"):
            return {"AuthorizerType": "JWT", "JwtConfiguration": {"Issuer": self.issuer, "Audience": self.audience},
                    "IdentitySource": self.identity_source}
        if action == ("apigatewayv2", "get-stage"):
            return {"StageName": "$default", "AutoDeploy": self.auto_deploy}
        if action == ("apigatewayv2", "create-route"):
            request = self.request(args)
            assert request.pop("ApiId") == weekly.API_ID and self.account_route is None
            self.account_route = dict(request, RouteId="account123")
            self.mutations.append(("route", deepcopy(self.account_route)))
            return deepcopy(self.account_route)
        result = super().call(*args)
        if action == ("lambda", "update-function-code") and self.after_code_hook:
            self.after_code_hook(args[args.index("--function-name") + 1])
        return result


class FakeLocal:
    def __init__(self, aws):
        self.aws, self.calls, self.after_push = aws, [], None

    def run(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if args[:2] == ["docker", "push"]:
            self.aws.remote_present = True
            if self.after_push:
                self.after_push()
        return ""


class PreviewDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        package = Path(self.temporary.name) / "package.zip"
        with zipfile.ZipFile(package, "w") as archive:
            for source in (weekly.ROOT / "strokesense/aws_app").glob("*.py"):
                if not source.name.startswith("test_"):
                    archive.writestr("aws_app/" + source.name, source.read_bytes())
            archive.writestr("boto3/__init__.py", "")
            archive.writestr("botocore/config.py", "")
        digest = weekly.package_hash(package, weekly.ROOT / "strokesense/aws_app")
        self.prepared = preview.Prepared(COMMIT, "preview-" + COMMIT, IMAGE_ID, package, digest,
                                         {"2_cpu": {"elapsed_seconds": 10, "usable_strokes": 7},
                                          "4_cpu": {"elapsed_seconds": 8, "usable_strokes": 7}})
        self.aws = FakeAws(digest)
        self.local = FakeLocal(self.aws)
        self.now = 0
        self.output = []
        self.rollout = preview.PreviewRollout(self.aws, preview.ACCOUNT, health=self.health, sleep=self.sleep,
                                              monotonic=lambda: self.now, announce=self.output.append)

    def sleep(self, duration):
        self.now += duration

    @staticmethod
    def health():
        return {"status": "ok", "quota_ledger_version": 1, "free_allowance": {"policy_version": "weekly-v1",
                "limit_bytes": 300000000, "period_seconds": 604800, "max_video_bytes": 100000000}}

    def preflight(self):
        return self.rollout.preflight_preview(EMAIL)

    def deploy(self, plan=None):
        return self.rollout.deploy_preview(plan or self.preflight(), EMAIL, self.prepared, self.local)

    def test_check_is_read_only_and_redacted(self):
        summary = self.rollout.summary(self.preflight(), COMMIT)
        self.assertEqual(summary["status"], "READY_TO_DEPLOY_PREVIEW")
        self.assertFalse(summary["changes_made"])
        self.assertEqual(self.aws.mutations, [])
        self.assertEqual(self.local.calls, [])
        serialized = json.dumps(summary)
        for private in (EMAIL, SUBJECT, TOKEN, "do-not-print-this-value", "private-account-name"):
            self.assertNotIn(private, serialized)
            self.assertNotIn(private, repr(self.aws.calls))

    def test_wrong_account_stops_before_identity_lookup_or_writes(self):
        self.aws.account = "000000000000"
        with self.assertRaisesRegex(preview.DeploymentError, "expected account"):
            self.preflight()
        self.assertFalse(any(call[0] == "cognito-idp" for call in self.aws.calls))
        self.assertEqual(self.aws.mutations, [])

    def test_duplicate_matching_email_stops(self):
        self.aws.users.append(user())
        with self.assertRaisesRegex(preview.DeploymentError, "Exactly one"):
            self.preflight()

    def test_disabled_and_unverified_accounts_stop(self):
        for change in ("disabled", "unverified"):
            with self.subTest(change=change):
                self.aws.users = [user()]
                if change == "disabled":
                    self.aws.users[0]["Enabled"] = False
                else:
                    self.aws.users[0]["Attributes"][1]["Value"] = "false"
                with self.assertRaisesRegex(preview.DeploymentError, "enabled with a verified"):
                    self.preflight()

    def test_admin_confirmation_detects_changed_subject(self):
        current = user()
        current["UserAttributes"] = current.pop("Attributes")
        current["UserAttributes"][2]["Value"] = OTHER_SUBJECT
        self.aws.admin_user = current
        with self.assertRaisesRegex(preview.DeploymentError, "changed during verification"):
            self.preflight()

    def test_wrong_pool_and_repository_stop(self):
        self.aws.pool_arn = "arn:aws:cognito-idp:us-east-1:000000000000:userpool/other"
        with self.assertRaises(preview.DeploymentError):
            self.preflight()
        self.aws.pool_arn = f"arn:aws:cognito-idp:{weekly.REGION}:{preview.ACCOUNT}:userpool/{preview.POOL}"
        self.aws.repository_uri = "another.registry/private"
        with self.assertRaisesRegex(preview.DeploymentError, "CPU ECR repository"):
            self.preflight()

    def test_existing_other_preview_grant_is_not_overwritten(self):
        self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]["PREMIUM_CPU_PREVIEW_SUBS"] = OTHER_SUBJECT
        with self.assertRaisesRegex(preview.DeploymentError, "another preview grant"):
            self.preflight()

    def test_paid_gate_and_nonweekly_api_stop(self):
        variables = self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]
        variables["PAID_CPU_ANALYSIS_ENABLED"] = "true"
        with self.assertRaisesRegex(preview.DeploymentError, "paid/GPU gate"):
            self.preflight()
        variables["PAID_CPU_ANALYSIS_ENABLED"] = "false"
        variables["FREE_ALLOWANCE_MODE"] = "lifetime"
        with self.assertRaisesRegex(preview.DeploymentError, "already use the active weekly"):
            self.preflight()

    def test_capacity_never_raises_queue_or_cpu_caps(self):
        for field, invalid in (("max_vcpus", 2), ("queue_state", "DISABLED"), ("compute_type", "EC2")):
            with self.subTest(field=field):
                old = getattr(self.aws, field)
                setattr(self.aws, field, invalid)
                with self.assertRaises(preview.DeploymentError):
                    self.preflight()
                setattr(self.aws, field, old)
        self.assertEqual(self.aws.mutations, [])

    def test_definition_wrong_repo_role_bucket_and_defaults_stop(self):
        arn = preview.DEFINITION_PREFIX + "1"
        for field, value in (("image", "other.repo/image:tag"), ("jobRoleArn", "arn:aws:iam::000000000000:role/other"),
                             ("resourceRequirements", [{"type": "VCPU", "value": "4"}, {"type": "MEMORY", "value": "8192"}]),
                             ("environment", [{"name": "S3_BUCKET", "value": "other-bucket"}])):
            with self.subTest(field=field):
                self.aws.definitions[arn] = definition()
                self.aws.definitions[arn]["containerProperties"][field] = value
                with self.assertRaises(preview.DeploymentError):
                    self.preflight()
        self.assertEqual(self.aws.mutations, [])

    def test_unknown_definition_setting_is_not_silently_dropped(self):
        self.aws.definitions[preview.DEFINITION_PREFIX + "1"]["futureUserSetting"] = "must-preserve"
        with self.assertRaisesRegex(preview.DeploymentError, "cannot preserve"):
            self.preflight()

    def test_account_route_must_reuse_exact_jwt_authorization(self):
        self.aws.account_route = {"RouteKey": "GET /account", "RouteId": "bad", "Target": "integrations/test",
                                  "AuthorizationType": "NONE"}
        with self.assertRaisesRegex(preview.DeploymentError, "different authorization"):
            self.preflight()
        self.assertEqual(self.aws.mutations, [])

    def test_public_upload_route_wrong_issuer_and_manual_stage_stop(self):
        self.aws.upload_security["AuthorizationType"] = "NONE"
        with self.assertRaises(preview.DeploymentError):
            self.preflight()
        self.aws.upload_security["AuthorizationType"] = "JWT"
        self.aws.issuer = "https://other.invalid/pool"
        with self.assertRaises(preview.DeploymentError):
            self.preflight()
        self.aws.issuer = f"https://cognito-idp.{weekly.REGION}.amazonaws.com/{preview.POOL}"
        self.aws.auto_deploy = False
        with self.assertRaisesRegex(preview.DeploymentError, "auto-deploy"):
            self.preflight()

    def test_broad_existing_preview_policy_is_refused(self):
        self.aws.preview_policy = preview.submit_policy(preview.DEFINITION_PREFIX + "1")
        self.aws.preview_policy["Statement"][0]["Resource"] = ["*"]
        with self.assertRaisesRegex(preview.DeploymentError, "unexpected scope"):
            self.preflight()
        self.assertEqual(self.aws.mutations, [])

    def test_changed_jwt_audience_or_identity_source_stops(self):
        self.aws.audience = ["another-client"]
        with self.assertRaisesRegex(preview.DeploymentError, "JWT authorizer"):
            self.preflight()
        self.aws.audience = [preview.WEB_CLIENT]
        self.aws.identity_source = ["$request.querystring.token"]
        with self.assertRaisesRegex(preview.DeploymentError, "JWT authorizer"):
            self.preflight()

    def test_full_deploy_preserves_weekly_environment_and_original_policy(self):
        initial = deepcopy(self.aws.configs)
        original_policy = deepcopy(self.aws.original_policy)
        result = self.deploy()
        self.assertEqual(result["status"], "PRIVATE_PREVIEW_VERIFIED")
        self.assertEqual(result["private_profile"], {"vcpus": 4, "memory_mib": 8192, "threads": 4, "quota_tier": "free"})
        self.assertEqual(result["free_allowance"], self.health()["free_allowance"])
        self.assertEqual(self.aws.original_policy, original_policy)
        expected = dict(weekly.environment_of(initial[weekly.API_NAME]), CPU_BATCH_JOB_DEFINITION=result["job_definition"],
                        PREMIUM_CPU_PREVIEW_ENABLED="true", PREMIUM_CPU_PREVIEW_SUBS=SUBJECT)
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME]), expected)
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.RECONCILE_NAME]),
                         weekly.environment_of(initial[weekly.RECONCILE_NAME]))
        self.assertEqual(self.aws.preview_policy, preview.submit_policy(result["job_definition"]))
        self.assertEqual({key: self.aws.account_route[key] for key in self.aws.upload_security}, self.aws.upload_security)
        self.assertEqual(result["terraform_reconciliation"]["account_route_import_id"], weekly.API_ID + "/account123")
        self.assertEqual(result["terraform_reconciliation"]["preview_policy_import_id"], weekly.API_NAME + ":" + preview.POLICY_NAME)
        self.assertFalse(any(call[:2] == ("batch", "submit-job") for call in self.aws.calls))
        self.assertEqual(result["batch_jobs_submitted"], 0)
        for private in (EMAIL, SUBJECT, TOKEN, "do-not-print-this-value"):
            self.assertNotIn(private, json.dumps(result) + repr(self.output))

    def test_every_lambda_write_has_cas_guard_and_settled_revisions(self):
        self.deploy()
        self.assertEqual(len(self.aws.mutation_guards), 3)
        self.assertTrue(all(item[2] for item in self.aws.mutation_guards))
        activation = self.aws.mutation_guards[-1]
        self.assertEqual(activation[0], "environment")
        self.assertIn("settled", activation[2])

    def test_definition_preserves_every_existing_setting_except_image(self):
        original = deepcopy(self.aws.definitions[preview.DEFINITION_PREFIX + "1"])
        result = self.deploy()
        after = self.aws.definitions[result["job_definition"]]
        expected = preview.PreviewRollout.registration(original, result["image"])
        self.assertEqual(preview.PreviewRollout.registration(after, after["containerProperties"]["image"]), expected)

    def test_successful_retry_performs_no_cloud_writes(self):
        result = self.deploy()
        self.aws.mutations.clear()
        self.local.calls.clear()
        repeated = self.deploy()
        self.assertEqual(repeated["job_definition"], result["job_definition"])
        self.assertEqual(self.aws.mutations, [])
        self.assertEqual(self.local.calls, [])

    def test_new_image_upgrade_cannot_remove_still_active_definition_permission(self):
        first = self.deploy()
        plan = self.preflight()
        policy = deepcopy(self.aws.preview_policy)
        self.aws.mutations.clear()
        with self.assertRaisesRegex(preview.DeploymentError, "staged upgrade"):
            self.rollout.ensure_policy(plan, preview.DEFINITION_PREFIX + "99")
        self.assertEqual(self.aws.preview_policy, policy)
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME])["CPU_BATCH_JOB_DEFINITION"], first["job_definition"])
        self.assertEqual(self.aws.mutations, [])

    def test_retry_after_api_upload_failure_reuses_definition_policy_and_image(self):
        self.aws.fail_code = weekly.API_NAME
        with self.assertRaisesRegex(preview.DeploymentError, "code update failure"):
            self.deploy()
        self.assertNotEqual(self.aws.configs[weekly.API_NAME]["CodeSha256"], self.prepared.package_digest)
        self.assertEqual(weekly.environment_of(self.aws.configs[weekly.API_NAME])["FREE_ALLOWANCE_MODE"], "weekly")
        self.aws.fail_code = None
        self.aws.mutations.clear()
        self.local.calls.clear()
        result = self.deploy()
        self.assertEqual(result["status"], "PRIVATE_PREVIEW_VERIFIED")
        self.assertFalse(any(item[0] in ("definition", "policy", "route") for item in self.aws.mutations))
        self.assertEqual(self.local.calls, [])

    def test_concurrent_lambda_change_after_push_prevents_code_and_grant_writes(self):
        self.local.after_push = lambda: self.aws.configs[weekly.API_NAME]["Environment"]["Variables"].update(PRIVATE_KEEP="changed")
        with self.assertRaisesRegex(preview.DeploymentError, "Lambda changed"):
            self.deploy()
        self.assertEqual(self.aws.mutations, [])

    def test_paid_gate_changed_mid_rollout_prevents_preview_activation(self):
        def change(name):
            if name == weekly.RECONCILE_NAME:
                self.aws.configs[weekly.API_NAME]["Environment"]["Variables"]["PAID_CPU_ANALYSIS_ENABLED"] = "true"
        self.aws.after_code_hook = change
        with self.assertRaisesRegex(preview.DeploymentError, "paid/GPU gate"):
            self.deploy()
        self.assertFalse(any(item[0] == "environment" for item in self.aws.mutations))

    def test_principal_disabled_after_code_prevents_activation(self):
        def change(name):
            if name == weekly.API_NAME:
                self.aws.users[0]["Enabled"] = False
        self.aws.after_code_hook = change
        with self.assertRaisesRegex(preview.DeploymentError, "enabled with a verified"):
            self.deploy()
        self.assertFalse(any(item[0] == "environment" for item in self.aws.mutations))

    def test_new_definition_deregistered_during_code_update_prevents_activation(self):
        def change(name):
            if name == weekly.API_NAME:
                for arn, item in self.aws.definitions.items():
                    if arn != preview.DEFINITION_PREFIX + "1":
                        item["status"] = "INACTIVE"
        self.aws.after_code_hook = change
        with self.assertRaisesRegex(preview.DeploymentError, "expected single-container"):
            self.deploy()
        self.assertFalse(any(item[0] == "environment" for item in self.aws.mutations))

    def test_existing_tag_with_other_image_is_never_overwritten(self):
        self.aws.remote_present = True
        self.aws.manifest_image_id = "sha256:" + "f" * 64
        with self.assertRaisesRegex(preview.DeploymentError, "exact locally benchmarked image"):
            self.deploy()
        self.assertEqual(self.local.calls, [])
        self.assertEqual(self.aws.mutations, [])

    def test_native_manifest_id_deploys_without_a_second_config_id_failure_or_push(self):
        document = native_manifest_document()
        raw, image_id = native_manifest_response(document)
        self.aws.remote_present = True
        self.aws.manifest = lambda: (raw, image_id)
        self.prepared = preview.Prepared(COMMIT, "preview-" + COMMIT, image_id,
                                         self.prepared.package, self.prepared.package_digest, self.prepared.benchmarks)
        result = self.deploy()
        self.assertEqual(result["status"], "PRIVATE_PREVIEW_VERIFIED")
        self.assertEqual(result["image"], preview.REPOSITORY_URI + "@" + image_id)
        self.assertEqual(self.local.calls, [])
        self.assertNotEqual(document["config"]["digest"], image_id)

    def test_native_index_id_deploys_the_exact_verified_linux_amd64_index_without_push(self):
        raw, image_id = native_manifest_response(native_index_document())
        self.aws.remote_present = True
        self.aws.manifest = lambda: (raw, image_id)
        self.prepared = preview.Prepared(COMMIT, "preview-" + COMMIT, image_id,
                                         self.prepared.package, self.prepared.package_digest, self.prepared.benchmarks)
        result = self.deploy()
        self.assertEqual(result["status"], "PRIVATE_PREVIEW_VERIFIED")
        self.assertEqual(result["image"], preview.REPOSITORY_URI + "@" + image_id)
        self.assertEqual(self.local.calls, [])

    def test_native_identity_requires_valid_config_layer_and_platform_descriptors(self):
        documents = []
        for mutation in (
            lambda item: item.update(schemaVersion=1),
            lambda item: item.update(mediaType="application/json"),
            lambda item: item["config"].update(digest="matching-label-is-not-an-image"),
            lambda item: item["config"].update(size=True),
            lambda item: item["config"].update(mediaType="application/json"),
            lambda item: item["layers"][0].update(digest="sha256:" + "z" * 64),
            lambda item: item["layers"][0].update(size=-1),
            lambda item: item["layers"][0].update(urls=["https://unexpected.invalid/layer"]),
        ):
            document = native_manifest_document()
            mutation(document)
            documents.append(document)
        for mutation in (
            lambda item: item["manifests"][0].update(size=0),
            lambda item: item["manifests"][0].update(platform={"os": "linux", "architecture": "arm64"}),
            lambda item: item["manifests"][0].pop("platform"),
            lambda item: item["manifests"][0].update(mediaType="application/vnd.oci.image.index.v1+json"),
            lambda item: item["manifests"].append(deepcopy(item["manifests"][0])),
        ):
            document = native_index_document()
            mutation(document)
            documents.append(document)
        for document in documents:
            with self.subTest(document=document):
                raw, image_id = native_manifest_response(document)
                self.aws.remote_present = True
                self.aws.manifest = lambda: (raw, image_id)
                with self.assertRaises(preview.DeploymentError):
                    self.rollout.remote_image("preview-" + COMMIT, image_id)
                self.assertEqual(self.aws.mutations, [])
                self.assertEqual(self.local.calls, [])

    def test_native_identity_still_rejects_a_wrong_reported_registry_hash(self):
        raw, image_id = native_manifest_response(native_manifest_document())
        self.aws.remote_present = True
        self.aws.manifest = lambda: (raw, "sha256:" + "f" * 64)
        with self.assertRaisesRegex(preview.DeploymentError, "exact locally benchmarked image"):
            self.rollout.remote_image("preview-" + COMMIT, image_id)
        self.assertEqual(self.aws.mutations, [])

    def test_native_identity_cannot_accept_an_unrelated_manifest_with_same_revision_text(self):
        document = native_manifest_document()
        document["annotations"] = {"org.opencontainers.image.revision": COMMIT}
        raw, image_id = native_manifest_response(document)
        self.aws.remote_present = True
        self.aws.manifest = lambda: (raw, image_id)
        with self.assertRaisesRegex(preview.DeploymentError, "exact locally benchmarked image"):
            self.rollout.remote_image("preview-" + COMMIT, IMAGE_ID)
        self.assertEqual(self.aws.mutations, [])

    def test_native_identity_accepts_docker_schema_two_and_manifest_list_types(self):
        single = native_manifest_document()
        single["mediaType"] = "application/vnd.docker.distribution.manifest.v2+json"
        single["config"]["mediaType"] = "application/vnd.docker.container.image.v1+json"
        single["layers"][0]["mediaType"] = "application/vnd.docker.image.rootfs.diff.tar.gzip"
        index = native_index_document()
        index["mediaType"] = "application/vnd.docker.distribution.manifest.list.v2+json"
        for child in index["manifests"]:
            child["mediaType"] = "application/vnd.docker.distribution.manifest.v2+json"
        for document in (single, index):
            raw, image_id = native_manifest_response(document)
            self.aws.remote_present = True
            self.aws.manifest = lambda: (raw, image_id)
            self.assertEqual(self.rollout.remote_image("preview-" + COMMIT, image_id), image_id)
        self.assertEqual(self.aws.mutations, [])

    def test_wrong_ecr_authorization_registry_never_receives_password(self):
        self.aws.registry_endpoint = "https://unexpected.registry"
        with self.assertRaisesRegex(preview.DeploymentError, "unexpected registry"):
            self.deploy()
        self.assertEqual(self.local.calls, [])

    def test_ecr_password_only_uses_stdin_and_push_only_existing_repository(self):
        result = self.deploy()
        login = next(call for call in self.local.calls if call[0][:2] == ["docker", "login"])
        self.assertIn("--password-stdin", login[0])
        self.assertNotIn(TOKEN, repr(login[0]))
        self.assertEqual(login[1]["input_text"], TOKEN + "\n")
        push = next(call for call in self.local.calls if call[0][:2] == ["docker", "push"])
        self.assertEqual(push[0][2], preview.REPOSITORY_URI + ":preview-" + COMMIT)
        self.assertEqual(result["image"], preview.REPOSITORY_URI + "@" + self.aws.manifest()[1])

    def test_matching_existing_definition_is_reused(self):
        existing = definition(7)
        existing["containerProperties"]["image"] = preview.REPOSITORY_URI + "@" + self.aws.manifest()[1]
        self.aws.definitions[existing["jobDefinitionArn"]] = existing
        result = self.deploy()
        self.assertEqual(result["job_definition"], existing["jobDefinitionArn"])
        self.assertFalse(any(item[0] == "definition" for item in self.aws.mutations))

    def test_modified_zip_is_rejected_before_cloud_writes(self):
        plan = self.preflight()
        self.prepared.package.write_bytes(b"invalid-changed-package")
        with self.assertRaises(preview.DeploymentError):
            self.deploy(plan)
        self.assertEqual(self.aws.mutations, [])
        self.assertEqual(self.local.calls, [])

    def test_docker_push_failure_stops_before_definition_policy_route_or_lambda_changes(self):
        original_run = self.local.run
        def fail_push(args, **kwargs):
            if args[:2] == ["docker", "push"]:
                raise preview.DeploymentError("Docker diagnostic [transfer_interrupted].")
            return original_run(args, **kwargs)
        with patch.object(self.local, "run", side_effect=fail_push):
            with self.assertRaisesRegex(preview.DeploymentError, "transfer_interrupted"):
                self.deploy()
        self.assertEqual(self.aws.mutations, [])
        self.assertNotEqual(self.aws.configs[weekly.API_NAME]["CodeSha256"], self.prepared.package_digest)


class LocalBuildTests(unittest.TestCase):
    def test_same_immutable_image_benchmarked_at_two_and_four_cpus_and_zip_reused(self):
        local = preview.LocalBuild("powershell.exe", announce=lambda _: None)
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            if args[:3] == ["git", "rev-parse", "HEAD"]:
                return COMMIT
            if args[0] == "git":
                return ""
            if args[:2] == ["docker", "info"]:
                return "linux\n"
            if args[:3] == ["docker", "image", "ls"]:
                return ""
            if args[:3] == ["docker", "image", "inspect"]:
                return json.dumps([{"Os": "linux", "Architecture": "amd64", "Id": IMAGE_ID,
                                    "Config": {"Labels": {"org.opencontainers.image.revision": COMMIT}}}])
            if args[0] == "powershell.exe":
                return "CPU container benchmark PASSED.\nElapsed seconds: 12.5\nUsable strokes: 9\n"
            return ""
        with patch.object(local, "run", side_effect=run), patch.object(preview, "sha256", return_value=preview.SAMPLE_SHA256), \
                patch.object(weekly, "package_hash", return_value="valid-zip"):
            result = local.prepare(COMMIT)
        build = next(args for args in calls if args[:2] == ["docker", "build"])
        self.assertIn("linux/amd64", build)
        self.assertIn("org.opencontainers.image.revision=" + COMMIT, build)
        benchmarks = [args for args in calls if args[0] == "powershell.exe"]
        self.assertEqual(len(benchmarks), 2)
        self.assertEqual([args[args.index("-Tier") + 1] for args in benchmarks], ["free", "preview"])
        self.assertTrue(all(args[args.index("-ImageTag") + 1] == IMAGE_ID and "-SkipBuild" in args for args in benchmarks))
        self.assertEqual(result.image_id, IMAGE_ID)
        self.assertEqual(result.package_digest, "valid-zip")
        self.assertFalse(any("build_lambda.ps1" in " ".join(args) for args in calls))

    def test_dirty_tracked_source_stops_before_docker(self):
        local = preview.LocalBuild("powershell.exe")
        with patch.object(local, "run", side_effect=[COMMIT, " M strokesense/aws_app/core.py\n"]) as run:
            with self.assertRaisesRegex(preview.DeploymentError, "Tracked project files"):
                local.commit()
        self.assertFalse(any(call.args[0][0] == "docker" for call in run.call_args_list))

    def test_safe_local_errors_do_not_echo_raw_secrets(self):
        local = preview.LocalBuild("powershell.exe")
        result = subprocess.CompletedProcess(["docker"], 1, stdout="private path " + EMAIL, stderr=TOKEN)
        with patch.object(subprocess, "run", return_value=result):
            with self.assertRaises(preview.DeploymentError) as error:
                local.run(["docker", "info"], stage="Docker check")
        self.assertNotIn(EMAIL, str(error.exception))
        self.assertNotIn(TOKEN, str(error.exception))
        self.assertIn("docker info", str(error.exception))

    def test_matching_local_image_and_zip_are_reused_without_rebuilding(self):
        local = preview.LocalBuild("powershell.exe", announce=lambda _: None)
        def run(args, **kwargs):
            if args[:2] == ["docker", "info"]:
                return "linux\n"
            if args[:3] == ["docker", "image", "ls"]:
                return IMAGE_ID
            if args[0] == "powershell.exe" and "-Tier" in args and "-SkipBuild" in args:
                return "CPU container benchmark PASSED.\nElapsed seconds: 12.5\nUsable strokes: 9\n"
            self.fail("Unexpected local mutation: " + repr(args))
        with patch.object(local, "run", side_effect=run) as commands, \
                patch.object(local, "commit", return_value=COMMIT), \
                patch.object(local, "inspect_image", return_value=IMAGE_ID), \
                patch.object(preview, "sha256", return_value=preview.SAMPLE_SHA256), \
                patch.object(weekly, "package_hash", return_value="valid-zip"):
            prepared = local.prepare(COMMIT)
        self.assertEqual(prepared.image_id, IMAGE_ID)
        self.assertEqual(prepared.package_digest, "valid-zip")
        self.assertEqual(sum(call.args[0][0] == "powershell.exe" for call in commands.call_args_list), 2)

    def test_check_reports_matching_artifacts_without_build_benchmark_login_or_push(self):
        local = preview.LocalBuild("powershell.exe")
        image = [{"Os": "linux", "Architecture": "amd64", "Id": IMAGE_ID,
                  "Config": {"Labels": {"org.opencontainers.image.revision": COMMIT},
                             "Env": ["PRIVATE_VALUE=" + TOKEN, EMAIL, SUBJECT]}}]
        with patch.object(local, "run", side_effect=[IMAGE_ID, json.dumps(image)]) as commands, \
                patch.object(weekly, "package_hash", return_value="valid-zip"):
            result = local.check_artifacts(COMMIT)
        self.assertEqual(result["docker_image"]["status"], "verified")
        self.assertEqual(result["docker_image"]["image_id"], IMAGE_ID)
        self.assertEqual(result["lambda_zip"], {"status": "verified", "matches_application_source": True})
        self.assertTrue(result["benchmarks_required_on_deploy"])
        self.assertFalse(result["changes_made"])
        self.assertEqual([call.args[0][:3] for call in commands.call_args_list],
                         [["docker", "image", "ls"], ["docker", "image", "inspect"]])
        for private in (TOKEN, EMAIL, SUBJECT):
            self.assertNotIn(private, json.dumps(result))

    def test_check_reports_missing_or_unverified_artifacts_without_rebuilding(self):
        local = preview.LocalBuild("powershell.exe")
        for exists, status in ((False, "missing"), (True, "not_verified")):
            with self.subTest(package_exists=exists), patch.object(local, "run", return_value="") as commands, \
                    patch.object(weekly, "package_hash", side_effect=preview.DeploymentError(TOKEN)), \
                    patch.object(Path, "is_file", return_value=exists):
                result = local.check_artifacts(COMMIT)
            self.assertEqual(result["docker_image"]["status"], "missing")
            self.assertEqual(result["lambda_zip"]["status"], status)
            self.assertEqual(commands.call_count, 1)
            self.assertNotIn(TOKEN, json.dumps(result))

    def test_check_with_unavailable_docker_or_mismatched_image_keeps_details_private(self):
        local = preview.LocalBuild("powershell.exe")
        for outputs, status in (([preview.DeploymentError(TOKEN)], "unavailable"),
                                ([IMAGE_ID, json.dumps([{"Config": {"Env": [EMAIL, TOKEN]}}])], "not_verified")):
            with self.subTest(status=status), patch.object(local, "run", side_effect=outputs), \
                    patch.object(weekly, "package_hash", return_value="valid-zip"):
                result = local.check_artifacts(COMMIT)
            self.assertEqual(result["docker_image"]["status"], status)
            self.assertEqual(result["lambda_zip"]["status"], "verified")
            self.assertNotIn(TOKEN, json.dumps(result))
            self.assertNotIn(EMAIL, json.dumps(result))


class DockerDiagnosticTests(unittest.TestCase):
    def test_known_push_failures_produce_fixed_safe_guidance(self):
        cases = (
            ("denied: Your authorization token has expired.", "authentication_expired"),
            ("error saving credentials: docker-credential-desktop failed", "credential_store"),
            ("no basic auth credentials", "authentication_required"),
            ("not authorized to perform: ecr:PutImage on resource: private", "registry_access_denied"),
            ("no space left on device", "local_storage_full"),
            ("Cannot connect to the Docker daemon", "docker_unavailable"),
            ("proxyconnect tcp: proxy authentication required", "proxy_connection"),
            ("x509: certificate signed by unknown authority", "tls_certificate"),
            ("dial tcp: lookup registry: no such host", "dns_resolution"),
            ("net/http: TLS handshake timeout", "network_timeout"),
            ("unexpected EOF", "transfer_interrupted"),
            ("429 Too Many Requests", "registry_rate_limit"),
            ("image tag already exists and cannot be overwritten because it is immutable", "immutable_tag"),
            ("manifest invalid", "manifest_rejected"),
            ("503 Service Unavailable", "registry_unavailable"),
        )
        signed_url = "https://user:" + TOKEN + "@registry.invalid/private?X-Amz-Signature=" + TOKEN
        for raw, code in cases:
            for stream in ("stdout", "stderr"):
                with self.subTest(code=code, stream=stream):
                    result = subprocess.CompletedProcess([], 1, stdout="", stderr="")
                    setattr(result, stream, "Private: " + EMAIL + " " + SUBJECT + "\n" + signed_url + "\n" + raw)
                    with patch.object(subprocess, "run", return_value=result) as command:
                        with self.assertRaises(preview.DeploymentError) as error:
                            preview.LocalBuild("powershell.exe").run(["docker", "push", "private-reference"], stage="CPU image push")
                    message = str(error.exception)
                    self.assertIn("[" + code + "]", message)
                    self.assertEqual(command.call_count, 1, "failed pushes must not retry automatically")
                    for secret in (EMAIL, SUBJECT, TOKEN, "registry.invalid", "private-reference", "X-Amz-Signature"):
                        self.assertNotIn(secret, message)

    def test_only_allowlisted_action_names_are_reported(self):
        message = preview.safe_docker_diagnostic("", "AccessDenied ecr:PutImage ecr:UploadLayerPart ecr:" + TOKEN)
        self.assertIn("ecr:PutImage", message)
        self.assertIn("ecr:UploadLayerPart", message)
        self.assertNotIn(TOKEN, message)

    def test_credentials_urls_unknown_output_and_old_output_are_withheld(self):
        raw = ("https://registry.invalid/path?message=AccessDenied&X-Amz-Security-Token=" + TOKEN
               + "\nAuthorization: Bearer " + TOKEN + " denied\nAWS_SECRET_ACCESS_KEY=" + TOKEN
               + "\n" + EMAIL + " " + SUBJECT)
        for value in (raw, raw.encode(), "AccessDenied\n" + "x" * (preview.DOCKER_DIAGNOSTIC_LIMIT + 10)):
            with self.subTest(value_type=type(value).__name__):
                message = preview.safe_docker_diagnostic(value, None)
                self.assertIn("[unrecognized]", message)
                self.assertLess(len(message), 250)
                for secret in (EMAIL, SUBJECT, TOKEN, "registry.invalid"):
                    self.assertNotIn(secret, message)

    def test_login_and_timeout_never_echo_stdin_or_partial_output(self):
        local = preview.LocalBuild("powershell.exe")
        failure = subprocess.CompletedProcess([], 1, stdout=TOKEN, stderr="no basic auth credentials " + TOKEN)
        with patch.object(subprocess, "run", return_value=failure) as command:
            with self.assertRaises(preview.DeploymentError) as error:
                local.run(["docker", "login", "--password-stdin"], stage="ECR login", input_text=TOKEN + "\n")
        self.assertEqual(command.call_args.kwargs["input"], TOKEN + "\n")
        self.assertNotIn(TOKEN, str(error.exception))
        failure = subprocess.TimeoutExpired(["docker"], 60, output=(EMAIL + TOKEN).encode(), stderr=b"TLS handshake timeout")
        with patch.object(subprocess, "run", side_effect=failure) as command:
            with self.assertRaises(preview.DeploymentError) as error:
                local.run(["docker", "push", "private"], stage="CPU image push")
        self.assertEqual(command.call_count, 1)
        self.assertIn("[network_timeout]", str(error.exception))
        self.assertNotIn(EMAIL, str(error.exception))
        self.assertNotIn(TOKEN, str(error.exception))


class CliBoundaryTests(unittest.TestCase):
    def test_iam_empty_response_is_accepted_without_weakening_lambda(self):
        with patch.object(preview.shutil, "which", return_value="aws"):
            cli = preview.PreviewAwsCli("private-profile")
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")) as run:
            self.assertEqual(cli.call("iam", "put-role-policy", "--cli-input-json", "file://private"), {})
            self.assertEqual(run.call_args.kwargs["env"]["AWS_MAX_ATTEMPTS"], "1")
            with self.assertRaisesRegex(preview.DeploymentError, "unreadable"):
                cli.call("lambda", "update-function-code", "--function-name", weekly.API_NAME)

    def test_iam_errors_are_redacted(self):
        with patch.object(preview.shutil, "which", return_value="aws"):
            cli = preview.PreviewAwsCli("private-profile")
        result = subprocess.CompletedProcess([], 255, stdout=SUBJECT,
                                              stderr=json.dumps({"Code": "AccessDeniedException", "Message": EMAIL + TOKEN}))
        with patch.object(subprocess, "run", return_value=result):
            with self.assertRaises(preview.DeploymentError) as error:
                cli.call("iam", "put-role-policy", "--cli-input-json", "file://private")
        self.assertIn("AccessDeniedException", str(error.exception))
        for value in (EMAIL, SUBJECT, TOKEN):
            self.assertNotIn(value, str(error.exception))

    def test_main_check_never_prepares_or_deploys(self):
        with patch.object(preview, "LocalBuild") as local_type, patch.object(preview, "PreviewRollout") as rollout_type, \
                patch.object(preview, "PreviewAwsCli"), redirect_stdout(io.StringIO()) as output:
            local_type.return_value.commit.return_value = COMMIT
            local_type.return_value.check_artifacts.return_value = {"changes_made": False}
            rollout_type.return_value.summary.return_value = {"status": "READY_TO_DEPLOY_PREVIEW", "changes_made": False}
            self.assertEqual(preview.main(["--mode", "Check", "--preview-email", EMAIL]), 0)
        local_type.return_value.prepare.assert_not_called()
        local_type.return_value.check_artifacts.assert_called_once_with(COMMIT)
        rollout_type.return_value.deploy_preview.assert_not_called()
        self.assertNotIn(EMAIL, output.getvalue())

    def test_unexpected_external_shape_has_no_private_traceback(self):
        with patch.object(preview, "LocalBuild") as local_type, patch.object(preview, "PreviewRollout") as rollout_type, \
                patch.object(preview, "PreviewAwsCli"), redirect_stderr(io.StringIO()) as output:
            local_type.return_value.commit.return_value = COMMIT
            rollout_type.return_value.preflight_preview.side_effect = KeyError(EMAIL + SUBJECT)
            self.assertEqual(preview.main(["--preview-email", EMAIL]), 1)
        self.assertNotIn(EMAIL, output.getvalue())
        self.assertNotIn(SUBJECT, output.getvalue())
        self.assertNotIn("Traceback", output.getvalue())


if __name__ == "__main__":
    unittest.main()
