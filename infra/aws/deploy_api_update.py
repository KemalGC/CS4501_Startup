"""Update only the existing API ZIP and its authenticated account route.

Check is read-only. Deploy preserves the active weekly allowance, every API
environment value, and all existing worker/preview bindings. It never builds
or pushes a worker, changes the reconciler, or submits an analysis.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

import deploy_premium_preview as preview
import deploy_weekly_allowance as weekly


ACCOUNT = "851226124502"
DeploymentError = weekly.DeploymentError
READ_ACTIONS = frozenset((
    ("sts", "get-caller-identity"),
    ("lambda", "get-function-configuration"),
    ("apigatewayv2", "get-integrations"), ("apigatewayv2", "get-routes"),
    ("apigatewayv2", "get-integration"), ("apigatewayv2", "get-authorizer"),
    ("apigatewayv2", "get-stage"), ("events", "list-targets-by-rule"),
))
WRITE_ACTIONS = frozenset((
    ("lambda", "update-function-code"), ("apigatewayv2", "create-route"),
))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise DeploymentError(message)


class ApiAwsCli(weekly.AwsCli):
    """Limit this helper's writes to API code and a missing account route."""

    def __init__(self, profile: str, *, read_only: bool):
        super().__init__(profile)
        self.read_only = read_only

    def call(self, *arguments: str) -> Any:
        action = arguments[:2]
        require(action in READ_ACTIONS or (not self.read_only and action in WRITE_ACTIONS),
                "This operation is outside the API-only update scope.")
        if action == ("lambda", "update-function-code"):
            name_index = arguments.index("--function-name") if "--function-name" in arguments else -1
            require(0 <= name_index < len(arguments) - 1 and "--revision-id" in arguments
                    and "--no-publish" in arguments and "--publish" not in arguments
                    and arguments[name_index + 1] == weekly.API_NAME,
                    "An API-only code update must target the existing API with a revision guard.")
        try:
            return super().call(*arguments)
        except DeploymentError as exc:
            raise DeploymentError(str(exc).replace("Use Diagnose", "Rerun Check")) from exc


class ApiRollout(weekly.Rollout):
    # Reuse the reviewed route checks, including exact Cognito issuer/audience,
    # JWT scopes, unqualified Lambda integration, and auto-deploying stage.
    # No worker, preview-activation, or IAM deployment method is inherited.
    routing = preview.PreviewRollout.routing
    ensure_route = preview.PreviewRollout.ensure_route

    def unchanged(self, plan: dict[str, Any], *, api=None, routing=None) -> None:
        expected_api = plan["api"] if api is None else api
        expected_routing = plan["routing"] if routing is None else routing
        require(weekly.settled_identity(self.config(weekly.API_NAME)) == weekly.settled_identity(expected_api),
                "The API changed during this update. Rerun Check before another deployment.")
        require(weekly.settled_identity(self.config(weekly.RECONCILE_NAME)) == weekly.settled_identity(plan["reconcile"]),
                "The reconciler changed during this update. It was not changed by this helper.")
        require(self.routing() == expected_routing,
                "The authenticated account-route configuration changed during this update.")

    def preflight_update(self, package: Path) -> dict[str, Any]:
        require(self.account == ACCOUNT, "This helper is restricted to the existing StrokeSense AWS account.")
        digest = weekly.package_hash(package, weekly.ROOT / "strokesense/aws_app", allow_platform_newlines=True)
        api, reconcile = super().preflight()
        require(weekly.environment_of(api).get("FREE_ALLOWANCE_MODE") == "weekly",
                "The API must already use the active weekly allowance. This helper does not change allowance policy.")
        policy = self.verify_policy(True)
        plan = {"api": api, "reconcile": reconcile, "routing": self.routing(),
                "digest": digest, "free_allowance": policy}
        self.unchanged(plan)
        return plan

    def summary(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": "READY_TO_UPDATE_API", "account": self.account, "region": weekly.REGION,
            "changes_made": False,
            "api_code_update_required": plan["api"]["CodeSha256"] != plan["digest"],
            "account_route_create_required": not plan["routing"]["exists"],
            "package_code_sha256": plan["digest"], "package_matches_checkout": True,
            "free_allowance": plan["free_allowance"],
            "environment_will_be_preserved": True, "worker_or_gpu_changes": False,
            "reconciler_changes": False, "batch_jobs_submitted": 0,
        }

    def deploy_update(self, plan: dict[str, Any], package: Path) -> dict[str, Any]:
        digest = weekly.package_hash(package, weekly.ROOT / "strokesense/aws_app", allow_platform_newlines=True)
        require(digest == plan["digest"], "The package or checkout changed after Check. Verify the exact ZIP before retrying.")
        self.unchanged(plan)
        self.verify_policy(True)
        # update_code retains all environment/configuration values, guards the
        # write with RevisionId, and requires two matching ready observations.
        api = self.update_code(plan["api"], package, digest)
        self.unchanged(plan, api=api)
        self.verify_policy(True)
        self.ensure_route(plan)
        routing = dict(plan["routing"], exists=True)
        self.unchanged(plan, api=api, routing=routing)
        policy = self.verify_policy(True)
        routes = [route for route in self.aws.call("apigatewayv2", "get-routes", "--api-id", weekly.API_ID).get("Items", [])
                  if route.get("RouteKey") == "GET /account"]
        require(len(routes) == 1 and re.fullmatch(r"[A-Za-z0-9]+", routes[0].get("RouteId", "")) is not None,
                "The authenticated account route ID could not be verified for Terraform reconciliation.")
        self.unchanged(plan, api=api, routing=routing)
        code_updated = plan["api"]["CodeSha256"] != digest
        route_created = not plan["routing"]["exists"]
        return {
            "status": "API_UPDATE_VERIFIED", "account": self.account, "region": weekly.REGION,
            "changes_made": code_updated or route_created,
            "api_code_updated": code_updated, "api_code_sha256": digest,
            "account_route_created": route_created, "authenticated_account_route": "GET /account",
            "free_allowance": policy, "environment_changed": False,
            "private_preview_settings_changed": False, "worker_or_gpu_changes": False,
            "reconciler_changes": False, "user_data_edits": False, "batch_jobs_submitted": 0,
            "terraform_reconciliation": {"account_route_import_id": weekly.API_ID + "/" + routes[0]["RouteId"]},
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Check", "Deploy"), default="Check")
    parser.add_argument("--expected-account-id", required=True)
    parser.add_argument("--profile", default="strokesense-admin")
    parser.add_argument("--package", type=Path, default=weekly.ROOT / "infra/aws/dist/strokesense-api-lambda.zip")
    args = parser.parse_args(argv)
    try:
        require(args.expected_account_id == ACCOUNT, "This helper is restricted to the existing StrokeSense AWS account.")
        package = args.package.expanduser().resolve()
        rollout = ApiRollout(ApiAwsCli(args.profile, read_only=args.mode == "Check"), args.expected_account_id)
        plan = rollout.preflight_update(package)
        result = rollout.summary(plan) if args.mode == "Check" else rollout.deploy_update(plan, package)
        print(json.dumps(result, indent=2))
        return 0
    except DeploymentError as exc:
        print("Deployment stopped: " + str(exc), file=sys.stderr)
    except (OSError, TypeError, ValueError, KeyError, AttributeError, IndexError):
        print("Deployment stopped: The package or AWS response could not be verified safely. Rerun Check before retrying.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
