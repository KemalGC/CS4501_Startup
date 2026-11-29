"""Remove the aggregate Free byte quota on the two existing Lambda functions.

Check and Verify are read-only. Deploy stages the exact source-verified ZIP on
the reconciler and API, drains previous reconciler invocations, then changes
only the API's FREE_ALLOWANCE_MODE. Existing ledger rows and worker bindings
are retained. Individual submission limits must already be 15/day and 50/month.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
from typing import Any
import zipfile

import deploy_premium_preview as preview
import deploy_weekly_allowance as weekly


ACCOUNT = "851226124502"
MODE = "per_video"
POLICY = {
    "policy_version": "per-video-v1", "period_seconds": None,
    "limit_bytes": None, "max_video_bytes": weekly.MAX_VIDEO_BYTES,
}
ADMISSION = {"policy_version": "account-v1", "scope": "account", "daily_limit": 15, "monthly_limit": 50}
DeploymentError = weekly.DeploymentError
READ_ACTIONS = frozenset((
    ("sts", "get-caller-identity"), ("lambda", "get-function-configuration"),
    ("apigatewayv2", "get-integrations"), ("apigatewayv2", "get-routes"),
    ("apigatewayv2", "get-integration"), ("apigatewayv2", "get-authorizer"),
    ("apigatewayv2", "get-stage"), ("events", "list-targets-by-rule"),
))
WRITE_ACTIONS = frozenset((
    ("lambda", "update-function-code"), ("lambda", "update-function-configuration"),
))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise DeploymentError(message)


def verified_package(package: Path) -> str:
    digest = weekly.package_hash(package, weekly.ROOT / "strokesense/aws_app", allow_platform_newlines=True)
    with zipfile.ZipFile(package) as archive:
        core = archive.read("aws_app/core.py")
    require(b"per-video-v1" in core and b"per_video" in core,
            "This ZIP and checkout do not contain the per-video policy. Pull the current aws-dev source and rebuild.")
    return digest


def desired_environment(config: dict[str, Any]) -> dict[str, str]:
    return dict(weekly.environment_of(config), FREE_ALLOWANCE_MODE=MODE)


def validate_submission_limits(config: dict[str, Any]) -> None:
    variables = weekly.environment_of(config)
    require(variables.get("CPU_GLOBAL_DAILY_LIMIT", "15") == "15"
            and variables.get("CPU_GLOBAL_MONTHLY_LIMIT", "50") == "50",
            "The API must already allow exactly 15 submissions per account per day and 50 per month. No count limits were changed.")


class PolicyAwsCli(weekly.AwsCli):
    """Allow two guarded code writes and only the API policy environment edit."""

    def __init__(self, profile: str, *, read_only: bool):
        super().__init__(profile)
        self.read_only = read_only

    def call(self, *arguments: str) -> Any:
        action = arguments[:2]
        require(action in READ_ACTIONS or (not self.read_only and action in WRITE_ACTIONS),
                "This operation is outside the Free upload policy deployment scope.")
        if action == ("lambda", "update-function-code"):
            # Match the complete bounded invocation, so overrides and publishing
            # cannot silently expand the requested code-only update.
            require(len(arguments) == 9 and arguments[2] == "--function-name"
                    and arguments[3] in (weekly.API_NAME, weekly.RECONCILE_NAME)
                    and arguments[4] == "--zip-file" and arguments[5].startswith("fileb://")
                    and arguments[6] == "--revision-id" and bool(arguments[7])
                    and arguments[8] == "--no-publish",
                    "A code update must target an existing Lambda with its revision guard and no published version.")
        elif action == ("lambda", "update-function-configuration"):
            require(len(arguments) == 4 and arguments[2] == "--cli-input-json"
                    and arguments[3].startswith("file://"),
                    "The policy update requires a bounded private JSON request without override flags.")
            request = json.loads(Path(arguments[3][7:]).read_text(encoding="utf-8"))
            require(isinstance(request, dict) and set(request) == {"FunctionName", "RevisionId", "Environment"}
                    and request.get("FunctionName") == weekly.API_NAME
                    and isinstance(request.get("RevisionId"), str) and bool(request["RevisionId"])
                    and isinstance(request.get("Environment"), dict) and set(request["Environment"]) == {"Variables"},
                    "Only the existing API policy may change, with a revision guard.")
            current = self.call("lambda", "get-function-configuration", "--function-name", weekly.API_NAME)
            require(current.get("RevisionId") == request["RevisionId"]
                    and request["Environment"]["Variables"] == desired_environment(current),
                    "The policy update must preserve every other existing environment value.")
        try:
            return super().call(*arguments)
        except DeploymentError as exc:
            raise DeploymentError(str(exc).replace("Use Diagnose", "Rerun Check")) from exc


class PolicyRollout(weekly.Rollout):
    # Read-only checks for the existing Cognito JWT and unqualified integration.
    routing = preview.PreviewRollout.routing

    def config(self, name: str, *, ready: bool = True) -> dict[str, Any]:
        current = self.aws.call("lambda", "get-function-configuration", "--function-name", name)
        weekly.validate_function(current, name, self.account, ready=ready,
                                 allowed_modes=("lifetime", "weekly", MODE))
        if name == weekly.API_NAME:
            validate_submission_limits(current)
        return current

    def bindings(self) -> dict[str, Any]:
        routing = self.routing()
        require(routing["exists"], "The existing authenticated GET /account route is required. No route was created.")
        routes = self.aws.call("apigatewayv2", "get-routes", "--api-id", weekly.API_ID).get("Items")
        require(isinstance(routes, list) and all(isinstance(item, dict) and isinstance(item.get("RouteKey"), str) for item in routes)
                and len({item["RouteKey"] for item in routes}) == len(routes),
                "The existing API routes could not be read unambiguously.")
        by_key = {item["RouteKey"]: item for item in routes}
        require((weekly.REQUIRED_ROUTES | {"GET /account"}).issubset(by_key),
                "All existing health, account, upload, and settlement routes are required.")
        integrations = {}
        for route in routes:
            target = route.get("Target")
            if target is None:
                continue
            require(isinstance(target, str) and re.fullmatch(r"integrations/[A-Za-z0-9]+", target) is not None,
                    "An existing API route has an unrecognized integration target.")
            if target not in integrations:
                integration_id = target.split("/")[1]
                integration = self.aws.call("apigatewayv2", "get-integration", "--api-id", weekly.API_ID,
                                            "--integration-id", integration_id)
                require(isinstance(integration, dict) and integration.get("IntegrationId") == integration_id,
                        "An API integration was returned for an unexpected target.")
                integrations[target] = deepcopy(integration)
        api_arn = f"arn:aws:lambda:{weekly.REGION}:{self.account}:function:{weekly.API_NAME}"
        invoke = f"arn:aws:apigateway:{weekly.REGION}:lambda:path/2015-03-31/functions/{api_arn}/invocations"
        for key, route in by_key.items():
            if key in weekly.REQUIRED_ROUTES | {"GET /account"} or re.match(r"^(?:GET|POST) /(?:uploads/|analysis/jobs|reports/)", key):
                integration = integrations.get(route.get("Target"), {})
                require(integration.get("IntegrationUri") in (api_arn, invoke)
                        and integration.get("IntegrationType") == "AWS_PROXY"
                        and integration.get("IntegrationMethod") == "POST"
                        and integration.get("PayloadFormatVersion") == "2.0",
                        "Every existing health, account, upload, and settlement route must invoke the unqualified API.")
        # Validate the observations being retained, not just the earlier reads
        # in preflight/routing: another writer can change a binding between them.
        for key in ("POST /uploads/start", "GET /account"):
            route = by_key[key]
            observed = {field: deepcopy(route[field]) for field in routing["security"] if field in route}
            require(observed == routing["security"]
                    and route.get("AuthorizationScopes", []) == routing["security"].get("AuthorizationScopes", []),
                    "The account/upload authorization or integration changed while it was being checked.")
        upload_integration = integrations[by_key["POST /uploads/start"]["Target"]]
        require({field: deepcopy(upload_integration.get(field)) for field in routing["integration"]} == routing["integration"],
                "The upload integration changed while it was being checked.")
        targets = self.aws.call("events", "list-targets-by-rule", "--rule", weekly.RECONCILE_RULE).get("Targets")
        expected_reconcile = f"arn:aws:lambda:{weekly.REGION}:{self.account}:function:{weekly.RECONCILE_NAME}"
        require(isinstance(targets, list) and len(targets) == 1 and isinstance(targets[0], dict)
                and targets[0].get("Arn") == expected_reconcile,
                "The reconciliation schedule must retain exactly the expected unqualified function target.")
        return {"routing": routing, "routes": sorted(deepcopy(routes), key=lambda item: item["RouteKey"]),
                "integrations": integrations, "reconciliation_targets": deepcopy(targets)}

    def unchanged(self, plan: dict[str, Any]) -> None:
        for label, name in (("api", weekly.API_NAME), ("reconcile", weekly.RECONCILE_NAME)):
            require(weekly.settled_identity(self.config(name)) == weekly.settled_identity(plan[label]),
                    f"The {label} changed during this update. Keep the ZIP and rerun Check.")
        require(self.bindings() == plan["bindings"],
                "An existing API route, sign-in binding, or reconciliation target changed during this update.")

    def verify_health(self, mode: str) -> dict[str, Any]:
        health = self.health()
        require(isinstance(health, dict) and health.get("status") == "ok" and health.get("quota_ledger_version") == 1,
                "The live API does not expose the required legacy-ledger-compatible policy contract.")
        expected = POLICY if mode == MODE else {
            "policy_version": "weekly-v1", "period_seconds": weekly.PERIOD_SECONDS,
            "limit_bytes": weekly.WEEKLY_BYTES, "max_video_bytes": weekly.MAX_VIDEO_BYTES,
        }
        require(health.get("free_allowance") == expected,
                "The live Free upload policy does not match the verified Lambda configuration.")
        require(health.get("analysis_admission") == ADMISSION,
                "The live API did not verify individual limits of 15 submissions per day and 50 per month.")
        return deepcopy(expected)

    def preflight_policy(self, package: Path) -> dict[str, Any]:
        require(self.account == ACCOUNT, "This helper is restricted to the existing StrokeSense AWS account.")
        digest = verified_package(package)
        api, reconcile = super().preflight()
        mode = weekly.environment_of(api).get("FREE_ALLOWANCE_MODE", "lifetime")
        require(mode in ("weekly", MODE), "The API must already use the verified weekly or per-video policy.")
        policy = self.verify_health(mode)
        plan = {"api": api, "reconcile": reconcile, "bindings": self.bindings(),
                "digest": digest, "free_allowance": policy}
        self.unchanged(plan)
        return plan

    def summary(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": "READY_TO_UPDATE_FREE_UPLOAD_POLICY", "account": self.account, "region": weekly.REGION,
            "changes_made": False, "package_matches_checkout": True, "package_code_sha256": plan["digest"],
            "api_code_update_required": plan["api"]["CodeSha256"] != plan["digest"],
            "reconciler_code_update_required": plan["reconcile"]["CodeSha256"] != plan["digest"],
            "policy_update_required": weekly.environment_of(plan["api"]).get("FREE_ALLOWANCE_MODE") != MODE,
            "current_free_allowance": plan["free_allowance"], "desired_free_allowance": deepcopy(POLICY),
            "analysis_admission": deepcopy(ADMISSION), "legacy_job_settlement_retained": True,
            "worker_or_gpu_changes": False, "user_data_edits": False, "batch_jobs_submitted": 0,
        }

    def verify_deployed(self, plan: dict[str, Any]) -> dict[str, Any]:
        self.unchanged(plan)
        require(all(plan[label]["CodeSha256"] == plan["digest"] for label in ("api", "reconcile")),
                "Both Lambda functions must run the exact verified package before this update is complete.")
        require(weekly.environment_of(plan["api"]).get("FREE_ALLOWANCE_MODE") == MODE,
                "The per-video policy is not active yet. Run Check before Deploy.")
        policy = self.verify_health(MODE)
        self.unchanged(plan)
        return {
            "status": "FREE_UPLOAD_POLICY_VERIFIED", "account": self.account, "region": weekly.REGION,
            "changes_made": False, "package_code_sha256": plan["digest"], "free_allowance": policy,
            "analysis_admission": deepcopy(ADMISSION), "aggregate_free_byte_limit": None,
            "legacy_job_settlement_retained": True, "private_preview_settings_changed": False,
            "worker_or_gpu_changes": False, "routes_changed": False, "user_data_edits": False,
            "batch_jobs_submitted": 0,
        }

    def deploy_policy(self, plan: dict[str, Any], package: Path) -> dict[str, Any]:
        require(verified_package(package) == plan["digest"],
                "The package or checkout changed after Check. Verify the exact ZIP before retrying.")
        self.unchanged(plan)
        original = deepcopy(plan)
        current = deepcopy(plan)
        mode = weekly.environment_of(plan["api"])["FREE_ALLOWANCE_MODE"]
        self.verify_health(mode)
        # Old reconciliation code cannot settle the new immutable job policy.
        # It must finish before the API is allowed to create any new-policy job.
        current["reconcile"] = self.update_code(current["reconcile"], package, plan["digest"])
        drain_until = self.monotonic() + current["reconcile"]["Timeout"] + 5
        self.unchanged(current)
        current["api"] = self.update_code(current["api"], package, plan["digest"])
        self.unchanged(current)
        self.verify_health(mode)
        activation_required = mode != MODE
        if activation_required:
            # A manual retry also drains a full invocation window: a matching
            # code hash alone does not show when the preceding upload finished.
            while self.monotonic() < drain_until:
                remaining = drain_until - self.monotonic()
                self.announce(f"Waiting for earlier reconciliation work to finish ({int(remaining)}s remaining)...")
                self.sleep(min(30, remaining))
            self.unchanged(current)
            self.verify_health(mode)
            self.announce("Both functions are verified. Removing the aggregate Free upload cap; keeping 100 MB per video...")
            desired = desired_environment(current["api"])
            response = self.aws.set_environment(weekly.API_NAME, current["api"]["RevisionId"], desired)
            current["api"] = self.wait_ready(weekly.API_NAME, plan["digest"], response.get("RevisionId"),
                                              current["api"], expected_environment=desired)
        result = self.verify_deployed(current)
        code_changes = [name for label, name in (("api", weekly.API_NAME), ("reconcile", weekly.RECONCILE_NAME))
                        if original[label]["CodeSha256"] != plan["digest"]]
        result.update(changes_made=bool(code_changes or activation_required), code_updated=code_changes,
                      environment_keys_changed=["FREE_ALLOWANCE_MODE"] if activation_required else [])
        return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Check", "Deploy", "Verify"), default="Check")
    parser.add_argument("--expected-account-id", required=True)
    parser.add_argument("--profile", default="strokesense-admin")
    parser.add_argument("--package", type=Path, default=weekly.ROOT / "infra/aws/dist/strokesense-api-lambda.zip")
    args = parser.parse_args(argv)
    try:
        require(args.expected_account_id == ACCOUNT, "This helper is restricted to the existing StrokeSense AWS account.")
        package = args.package.expanduser().resolve()
        rollout = PolicyRollout(PolicyAwsCli(args.profile, read_only=args.mode != "Deploy"), args.expected_account_id)
        plan = rollout.preflight_policy(package)
        if args.mode == "Deploy":
            result = rollout.deploy_policy(plan, package)
        elif args.mode == "Verify":
            result = rollout.verify_deployed(plan)
        else:
            result = rollout.summary(plan)
        print(json.dumps(result, indent=2))
        return 0
    except DeploymentError as exc:
        print("Free upload policy stopped: " + str(exc)
              + " No automatic rollback or write retry was attempted. Keep the exact ZIP and rerun Check.", file=sys.stderr)
    except (OSError, TypeError, ValueError, KeyError, AttributeError, IndexError, zipfile.BadZipFile):
        print("Free upload policy stopped: The package or AWS response could not be verified safely."
              " Keep the exact ZIP and rerun Check. No automatic rollback or write retry was attempted.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
