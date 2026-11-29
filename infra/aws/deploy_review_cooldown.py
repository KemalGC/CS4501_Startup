"""Enable weekly reviews and individual analysis limits on the existing API.

Check reads configuration only. Deploy adds the dedicated cooldown-read policy,
secures the existing feedback write route, updates the API ZIP and adds its
protected status route. It sets the API daily submission limit to 15 while
preserving every other environment value, worker and user-data record.
It also verifies that admission limits belong to individual accounts. Run after
any retained older Premium rollout, which also replaces API code.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
from typing import Any

import deploy_premium_preview as preview
import deploy_weekly_allowance as weekly

ACCOUNT = "851226124502"
TABLE_NAME = "strokesense-aws-dev-feedback"
TABLE_ARN = f"arn:aws:dynamodb:{weekly.REGION}:{ACCOUNT}:table/{TABLE_NAME}"
POLICY_NAME = "strokesense-aws-dev-feedback-cooldown"
POLICY_SID = "ReadWebsiteFeedbackCooldownOnly"
POLICY_VERSION = "weekly-v1"
COOLDOWN_SECONDS = 604800
ADMISSION_POLICY_VERSION = "account-v1"
ADMISSION_DAILY_LIMIT = 15
DeploymentError = weekly.DeploymentError
READ_ACTIONS = frozenset((
    ("sts", "get-caller-identity"), ("lambda", "get-function-configuration"),
    ("apigatewayv2", "get-integrations"), ("apigatewayv2", "get-routes"),
    ("apigatewayv2", "get-integration"), ("apigatewayv2", "get-authorizer"),
    ("apigatewayv2", "get-stage"), ("events", "list-targets-by-rule"),
    ("iam", "list-role-policies"), ("iam", "get-role-policy"),
))
WRITE_ACTIONS = frozenset((
    ("lambda", "update-function-code"), ("lambda", "update-function-configuration"), ("iam", "put-role-policy"),
    ("apigatewayv2", "update-route"), ("apigatewayv2", "create-route"),
))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise DeploymentError(message)


def admission_policy(configuration: dict[str, Any]) -> dict[str, Any]:
    """Read the retained numeric settings without changing Lambda configuration.

    The legacy variable names remain compatible with the retained rollout. The
    new API interprets both values as per-account limits, never shared capacity.
    """
    variables = weekly.environment_of(configuration)
    values = {}
    for period, default in (("daily", ADMISSION_DAILY_LIMIT), ("monthly", 50)):
        value = variables.get("CPU_GLOBAL_" + period.upper() + "_LIMIT", str(default))
        require(isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value) is not None,
                "The existing submission limit configuration must contain positive integers.")
        values[period + "_limit"] = int(value)
    return {"policy_version": ADMISSION_POLICY_VERSION, "scope": "account", **values}


def desired_environment(configuration: dict[str, Any]) -> dict[str, str]:
    return dict(weekly.environment_of(configuration), CPU_GLOBAL_DAILY_LIMIT=str(ADMISSION_DAILY_LIMIT))


def cooldown_policy() -> dict[str, Any]:
    return {"Version": "2012-10-17", "Statement": [{
        "Sid": POLICY_SID, "Effect": "Allow", "Action": "dynamodb:GetItem",
        "Resource": TABLE_ARN,
        "Condition": {"ForAllValues:StringLike": {"dynamodb:LeadingKeys": ["cooldown#*"]}},
    }]}


def validate_cooldown_policy(document: Any) -> dict[str, Any]:
    value = preview.policy_document(document)
    normalized = deepcopy(value)
    statements = normalized.get("Statement")
    if isinstance(statements, list) and len(statements) == 1 and isinstance(statements[0], dict):
        item = statements[0]
        for name in ("Action", "Resource"):
            if isinstance(item.get(name), list) and len(item[name]) == 1:
                item[name] = item[name][0]
        condition = item.get("Condition", {}).get("ForAllValues:StringLike", {})
        if condition.get("dynamodb:LeadingKeys") == "cooldown#*":
            condition["dynamodb:LeadingKeys"] = ["cooldown#*"]
    require(normalized == cooldown_policy(), "The existing feedback policy has an unexpected scope; it was not replaced.")
    return value


def _request(arguments: tuple[str, ...]) -> dict[str, Any]:
    require(len(arguments) == 4 and arguments[2] == "--cli-input-json",
            "This write requires only a bounded JSON request, with no overriding CLI flags.")
    value = arguments[3]
    require(value.startswith("file://"), "This write requires a bounded JSON request file.")
    request = json.loads(Path(value.removeprefix("file://")).read_text(encoding="utf-8"))
    require(isinstance(request, dict), "The request must be a JSON object.")
    return request


class ReviewAwsCli(preview.PreviewAwsCli):
    def __init__(self, profile: str, *, read_only: bool):
        super().__init__(profile)
        self.read_only = read_only

    def call(self, *arguments: str) -> Any:
        action = arguments[:2]
        require(action in READ_ACTIONS or (not self.read_only and action in WRITE_ACTIONS),
                "This operation is outside the review-only deployment scope.")
        if action == ("lambda", "update-function-code"):
            require("--function-name" in arguments and arguments[arguments.index("--function-name") + 1] == weekly.API_NAME
                    and "--revision-id" in arguments and "--no-publish" in arguments and "--publish" not in arguments,
                    "The API code update must preserve configuration and use a revision guard.")
        elif action == ("lambda", "update-function-configuration"):
            request = _request(arguments)
            require(set(request) == {"FunctionName", "RevisionId", "Environment"}
                    and request.get("FunctionName") == weekly.API_NAME
                    and isinstance(request.get("RevisionId"), str) and request["RevisionId"]
                    and isinstance(request.get("Environment"), dict)
                    and set(request["Environment"]) == {"Variables"},
                    "Only the API daily submission limit may change with a revision guard.")
            current = self.call("lambda", "get-function-configuration", "--function-name", weekly.API_NAME)
            require(current.get("RevisionId") == request["RevisionId"]
                    and request["Environment"]["Variables"] == desired_environment(current),
                    "The daily limit update must preserve every other environment value.")
        elif action == ("iam", "put-role-policy"):
            request = _request(arguments)
            require(set(request) == {"RoleName", "PolicyName", "PolicyDocument"}
                    and request["RoleName"] == weekly.API_NAME and request["PolicyName"] == POLICY_NAME,
                    "Only the dedicated cooldown read policy may be added.")
            validate_cooldown_policy(request["PolicyDocument"])
        elif action in (("apigatewayv2", "update-route"), ("apigatewayv2", "create-route")):
            request = _request(arguments)
            required = {"ApiId", "AuthorizationType", "AuthorizerId"}
            allowed = required | {"AuthorizationScopes"}
            if action[1] == "create-route":
                required |= {"RouteKey", "Target"}
                allowed |= {"RouteKey", "Target"}
                require(request.get("RouteKey") == "GET /feedback", "Only the feedback status route may be created.")
                require(re.fullmatch(r"integrations/[A-Za-z0-9]+", request.get("Target", "")) is not None,
                        "The status route needs the existing integration.")
            else:
                required |= {"RouteId"}
                allowed |= {"RouteId"}
                require(re.fullmatch(r"[A-Za-z0-9]+", request.get("RouteId", "")) is not None,
                        "The existing feedback route ID is required.")
            require(required <= set(request) <= allowed and request.get("ApiId") == weekly.API_ID
                    and request.get("AuthorizationType") == "JWT"
                    and re.fullmatch(r"[A-Za-z0-9]+", request.get("AuthorizerId", "")) is not None,
                    "Feedback routes must use the existing API and verified JWT binding.")
        try:
            return super().call(*arguments)
        except DeploymentError as exc:
            raise DeploymentError(str(exc).replace("Use Diagnose", "Rerun Check")) from exc


class ReviewRollout(weekly.Rollout):
    routing = preview.PreviewRollout.routing

    def policies(self) -> dict[str, Any]:
        names = self.aws.call("iam", "list-role-policies", "--role-name", weekly.API_NAME).get("PolicyNames", [])
        require(isinstance(names, list) and all(isinstance(name, str) for name in names)
                and len(names) == len(set(names)) and preview.ORIGINAL_POLICY in names,
                "The original API policy must be present and unambiguous.")
        result = {}
        for name in sorted(names):
            response = self.aws.call("iam", "get-role-policy", "--role-name", weekly.API_NAME, "--policy-name", name)
            require(response.get("RoleName") == weekly.API_NAME and response.get("PolicyName") == name,
                    "An API policy was returned for an unexpected role.")
            value = preview.policy_document(response.get("PolicyDocument"))
            if name == POLICY_NAME:
                validate_cooldown_policy(value)
            result[name] = value
        return result

    def routes(self) -> list[dict[str, Any]]:
        items = self.aws.call("apigatewayv2", "get-routes", "--api-id", weekly.API_ID).get("Items", [])
        require(isinstance(items, list) and all(isinstance(route, dict) and isinstance(route.get("RouteKey"), str)
                and re.fullmatch(r"[A-Za-z0-9]+", route.get("RouteId", "")) for route in items),
                "Existing API routes could not be identified safely.")
        require(len({r["RouteKey"] for r in items}) == len(items), "The API has ambiguous route keys.")
        normalized = deepcopy(items)
        for route in normalized:
            # API Gateway may materialize the documented empty default after
            # an update. Omission and [] both mean no additional JWT scopes.
            route.setdefault("AuthorizationScopes", [])
        return sorted(normalized, key=lambda route: route["RouteKey"])

    @staticmethod
    def feedback_routes(routes: list[dict[str, Any]], security: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        posts = [r for r in routes if r["RouteKey"] == "POST /feedback"]
        gets = [r for r in routes if r["RouteKey"] == "GET /feedback"]
        require(len(posts) == 1 and len(gets) <= 1, "The existing feedback write route must be present and unambiguous.")
        post, get = posts[0], gets[0] if gets else None
        for route in [post] + ([get] if get else []):
            require(route.get("Target") == security["Target"], "A feedback route invokes a different API; it was not changed.")
            expected = {key: security.get(key, []) if key == "AuthorizationScopes" else security[key]
                        for key in ("AuthorizationType", "AuthorizerId", "AuthorizationScopes")}
            observed = {key: route.get(key, []) if key == "AuthorizationScopes" else route.get(key)
                        for key in expected}
            if route is post and route.get("AuthorizationType", "NONE") == "NONE":
                require(not route.get("AuthorizerId") and not route.get("AuthorizationScopes"),
                        "The existing public feedback route has unexpected authorization settings.")
            else:
                require(observed == expected, "A feedback route has a different JWT binding; it was not changed.")
        return post, get

    def unchanged(self, plan: dict[str, Any]) -> None:
        require(weekly.settled_identity(self.config(weekly.API_NAME)) == weekly.settled_identity(plan["api"]),
                "The API changed during this rollout. Rerun Check before retrying.")
        require(weekly.settled_identity(self.config(weekly.RECONCILE_NAME)) == weekly.settled_identity(plan["reconcile"]),
                "The reconciler changed during this rollout. It was not changed by this helper.")
        require(self.routing() == plan["routing"] and self.routes() == plan["routes"],
                "API routing changed during this rollout. Rerun Check before retrying.")
        require(self.policies() == plan["policies"],
                "An API role policy changed during this rollout. Rerun Check before retrying.")

    def preflight_reviews(self, package: Path) -> dict[str, Any]:
        require(self.account == ACCOUNT, "This helper only targets the existing StrokeSense account.")
        digest = weekly.package_hash(package, weekly.ROOT / "strokesense/aws_app", allow_platform_newlines=True)
        api, reconcile = self.preflight()
        variables = weekly.environment_of(api)
        require(variables.get("FREE_ALLOWANCE_MODE") == "weekly" and variables.get("FEEDBACK_TABLE") == TABLE_NAME,
                "The API must retain its active weekly allowance and existing feedback table.")
        plan = {"api": api, "reconcile": reconcile, "digest": digest, "routing": self.routing(),
                "routes": self.routes(), "policies": self.policies(), "free_allowance": self.verify_policy(True),
                "analysis_admission": dict(admission_policy(api), daily_limit=ADMISSION_DAILY_LIMIT)}
        self.feedback_routes(plan["routes"], plan["routing"]["security"])
        self.unchanged(plan)
        return plan

    def summary(self, plan: dict[str, Any]) -> dict[str, Any]:
        post, get = self.feedback_routes(plan["routes"], plan["routing"]["security"])
        return {"status": "READY_TO_ENABLE_WEEKLY_REVIEWS", "account": ACCOUNT, "region": weekly.REGION,
                "changes_made": False, "api_code_update_required": plan["api"]["CodeSha256"] != plan["digest"],
                "feedback_status_route_required": get is None,
                "feedback_sign_in_required_update": post.get("AuthorizationType") != "JWT",
                "cooldown_read_policy_required": POLICY_NAME not in plan["policies"],
                "review_cooldown_seconds": COOLDOWN_SECONDS, "package_matches_source": True,
                "analysis_admission": plan["analysis_admission"],
                "daily_limit_update_required": weekly.environment_of(plan["api"]) != desired_environment(plan["api"]),
                "free_allowance": plan["free_allowance"], "worker_changes": False, "user_data_edits": False,
                "note": "Run this deployment after an older retained Premium rollout, which also updates API code."}

    def deploy_reviews(self, plan: dict[str, Any], package: Path) -> dict[str, Any]:
        digest = weekly.package_hash(package, weekly.ROOT / "strokesense/aws_app", allow_platform_newlines=True)
        require(digest == plan["digest"], "The ZIP changed after Check. Keep the reviewed ZIP and rerun Check.")
        current = deepcopy(plan)
        self.unchanged(current)
        self.verify_policy(True)
        policy_created = POLICY_NAME not in current["policies"]
        if policy_created:
            self.announce("Adding the narrow feedback cooldown read permission...")
            document = cooldown_policy()
            with weekly.private_request({"RoleName": weekly.API_NAME, "PolicyName": POLICY_NAME,
                                         "PolicyDocument": json.dumps(document, separators=(",", ":"))}) as request:
                self.aws.call("iam", "put-role-policy", "--cli-input-json", "file://" + str(request))
            current["policies"][POLICY_NAME] = document
            self.unchanged(current)

        post, get = self.feedback_routes(current["routes"], current["routing"]["security"])
        security = current["routing"]["security"]
        post_changed = post.get("AuthorizationType") != "JWT"
        if post_changed:
            self.announce("Requiring sign-in on the existing feedback submission route...")
            auth = {key: deepcopy(value) for key, value in security.items() if key != "Target"}
            with weekly.private_request({"ApiId": weekly.API_ID, "RouteId": post["RouteId"], **auth}) as request:
                self.aws.call("apigatewayv2", "update-route", "--cli-input-json", "file://" + str(request))
            post.update(auth)
            self.unchanged(current)

        # Securing POST before code changes closes anonymous writes even if the
        # code update is interrupted. The new frontend already fails closed.
        current["api"] = self.update_code(current["api"], package, digest)
        self.unchanged(current)
        desired = desired_environment(current["api"])
        daily_limit_updated = desired != weekly.environment_of(current["api"])
        if daily_limit_updated:
            self.announce("Setting the individual daily submission limit to 15...")
            receipt = self.aws.set_environment(weekly.API_NAME, current["api"]["RevisionId"], desired)
            current["api"] = self.wait_ready(weekly.API_NAME, digest, receipt.get("RevisionId"), current["api"],
                                              expected_environment=desired)
            self.unchanged(current)
        route_created = get is None
        if route_created:
            self.announce("Adding the protected feedback availability route...")
            payload = {"ApiId": weekly.API_ID, "RouteKey": "GET /feedback", **security}
            with weekly.private_request(payload) as request:
                response = self.aws.call("apigatewayv2", "create-route", "--cli-input-json", "file://" + str(request))
            route_id = response.get("RouteId")
            require(isinstance(route_id, str) and re.fullmatch(r"[A-Za-z0-9]+", route_id) is not None,
                    "The new feedback status route ID was not verified. Rerun Check.")
            expected = {"RouteId": route_id, "RouteKey": "GET /feedback", **security}
            observed = self.routes()
            candidates = [r for r in observed if r["RouteKey"] == "GET /feedback"]
            require(len(candidates) == 1 and all(candidates[0].get(key) == value for key, value in expected.items()),
                    "The created feedback status route did not match the verified request.")
            # Service-generated route metadata is accepted only on this newly
            # created route; every previously existing route stays identical.
            require([r for r in observed if r["RouteKey"] != "GET /feedback"] == current["routes"],
                    "Another API route changed during feedback status creation.")
            current["routes"] = observed
            self.unchanged(current)

        free_policy = self.verify_policy(True)
        health = self.health()
        require(health.get("feedback") == {"policy_version": POLICY_VERSION,
                "cooldown_seconds": COOLDOWN_SECONDS, "sign_in_required": True},
                "The public health response has not verified the deployed weekly review policy. Rerun Check.")
        require(health.get("analysis_admission") == plan["analysis_admission"],
                "The public health response has not verified individual account submission limits. Rerun Check.")
        self.unchanged(current)
        post, get = self.feedback_routes(current["routes"], security)
        code_updated = plan["api"]["CodeSha256"] != digest
        return {"status": "WEEKLY_REVIEWS_VERIFIED", "account": ACCOUNT, "region": weekly.REGION,
                "changes_made": policy_created or post_changed or route_created or code_updated or daily_limit_updated,
                "api_code_updated": code_updated, "api_code_sha256": digest,
                "feedback": {"policy_version": POLICY_VERSION, "cooldown_seconds": COOLDOWN_SECONDS,
                             "sign_in_required": True},
                "analysis_admission": plan["analysis_admission"],
                "individual_submission_limits_verified": True,
                "free_allowance": free_policy, "environment_changed": daily_limit_updated,
                "environment_keys_changed": ["CPU_GLOBAL_DAILY_LIMIT"] if daily_limit_updated else [],
                "private_preview_settings_changed": False, "worker_changes": False,
                "reconciler_changes": False, "user_data_edits": False, "reviews_submitted": 0,
                "terraform_reconciliation": {
                    "feedback_status_route_import_id": weekly.API_ID + "/" + get["RouteId"],
                    "feedback_post_route_import_id": weekly.API_ID + "/" + post["RouteId"],
                    "cooldown_policy_import_id": weekly.API_NAME + ":" + POLICY_NAME,
                }}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Check", "Deploy"), default="Check")
    parser.add_argument("--expected-account-id", required=True)
    parser.add_argument("--profile", default="strokesense-admin")
    parser.add_argument("--package", type=Path, default=weekly.ROOT / "infra/aws/dist/strokesense-api-lambda.zip")
    args = parser.parse_args(argv)
    try:
        require(args.expected_account_id == ACCOUNT, "This helper only targets the existing StrokeSense account.")
        package = args.package.expanduser().resolve()
        rollout = ReviewRollout(ReviewAwsCli(args.profile, read_only=args.mode == "Check"), args.expected_account_id)
        plan = rollout.preflight_reviews(package)
        result = rollout.summary(plan) if args.mode == "Check" else rollout.deploy_reviews(plan, package)
        print(json.dumps(result, indent=2))
        return 0
    except DeploymentError as exc:
        print("Weekly reviews stopped: " + str(exc) + " No rollback or automatic write retry was attempted; rerun Check.", file=sys.stderr)
    except (OSError, TypeError, ValueError, KeyError, AttributeError, IndexError):
        print("Weekly reviews stopped: The package or AWS response could not be verified safely. Rerun Check.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
