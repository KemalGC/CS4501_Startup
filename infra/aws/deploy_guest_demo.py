"""Deploy the fixed guest demo to the existing API only; no Batch jobs submitted.

Check is read-only. Deploy updates Lambda code with a revision guard, then
adds exactly the two public sample routes and their bounded stage throttles.
Every other route, account policy, environment and worker stays unchanged.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import zipfile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import deploy_weekly_allowance as base

ACCOUNT = "851226124502"
ROUTES = ("GET /public/sample", "POST /public/sample")
THROTTLE = {"ThrottlingBurstLimit": 4, "ThrottlingRateLimit": 2.0}
SAMPLE_HASH = "05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b"


def require(condition, message):
    if not condition:
        raise base.DeploymentError(message)


def read_public_sample_status():
    """Verify the deployed route itself, not just API Gateway configuration.

    GET never submits an analysis. Do not print response contents: a completed
    demo can include short-lived signed media links.
    """
    request = Request(base.API_BASE + "/public/sample", method="GET",
                      headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    try:
        with urlopen(request, timeout=15) as response:
            if response.status != 200:
                raise base.DeploymentError(f"Public sample endpoint returned HTTP {response.status}.")
            raw = response.read(32769)
            if len(raw) > 32768:
                raise base.DeploymentError("Public sample endpoint returned an oversized response.")
            payload = json.loads(raw)
    except HTTPError as exc:
        raise base.DeploymentError(f"Public sample endpoint returned HTTP {exc.code}.") from None
    except (URLError, TimeoutError, OSError):
        raise base.DeploymentError("Public sample endpoint could not be reached.") from None
    except (ValueError, TypeError):
        raise base.DeploymentError("Public sample endpoint returned invalid JSON.") from None
    require(isinstance(payload, dict) and payload.get("sample") == "rowing-20s-v1"
            and payload.get("mode") == "per-visitor-v1" and payload.get("status") == "ready"
            and payload.get("daily_limit") == 50 and payload.get("monthly_limit") == 250
            and not any(key in payload for key in ("job_id", "report_url", "video_url")),
            "Public sample endpoint did not return the expected guest response.")
    return payload["status"]


class GuestRollout(base.Rollout):
    def config(self, name, *, ready=True):
        result = self.aws.call("lambda", "get-function-configuration", "--function-name", name)
        base.validate_function(result, name, self.account, ready=ready, allowed_modes=("per_video",))
        return result

    def routes(self):
        routes = self.aws.call("apigatewayv2", "get-routes", "--api-id", base.API_ID)
        require(not routes.get("NextToken"), "Unexpected route pagination; inspect the API before continuing.")
        items = routes.get("Items", [])
        require(len({r.get("RouteKey") for r in items}) == len(items), "Unexpected duplicate routes.")
        return {r["RouteKey"]: r for r in items}

    def preflight(self):
        identity = self.aws.call("sts", "get-caller-identity")
        require(identity.get("Account") == ACCOUNT, "Wrong AWS account.")
        config = self.config(base.API_NAME)
        env = base.environment_of(config)
        require(env.get("CPU_BATCH_JOB_QUEUE") and env.get("CPU_BATCH_JOB_DEFINITION"), "CPU analysis is not configured.")
        require(env.get("CPU_GLOBAL_DAILY_LIMIT", "15") == "15" and env.get("CPU_GLOBAL_MONTHLY_LIMIT", "50") == "50",
                "Account limits are not 15/day and 50/month. No changes were made.")
        routes = self.routes()
        upload = routes.get("POST /uploads/start", {})
        target = upload.get("Target", "")
        require(upload.get("AuthorizationType") == "JWT" and target.startswith("integrations/"), "Personal upload authorization did not match.")
        for key in ("POST /analysis/jobs", "GET /analysis/jobs/{id}", "GET /reports/{id}", "GET /reports/{id}/artifacts"):
            require(routes.get(key, {}).get("AuthorizationType") == "JWT" and routes[key].get("Target") == target, "Personal analysis/report route mismatch.")
        integration = self.aws.call("apigatewayv2", "get-integration", "--api-id", base.API_ID,
                                    "--integration-id", target.split("/", 1)[1])
        arn = config["FunctionArn"]
        uri = integration.get("IntegrationUri")
        require(integration.get("IntegrationType") == "AWS_PROXY" and uri in
                (arn, f"arn:aws:apigateway:{base.REGION}:lambda:path/2015-03-31/functions/{arn}/invocations"),
                "The API integration does not target the expected Lambda.")
        for key in ROUTES:
            if key in routes:
                require(routes[key].get("AuthorizationType") == "NONE" and routes[key].get("Target") == target,
                        "Existing sample route has unexpected settings. No route was overwritten.")
        stage = self.aws.call("apigatewayv2", "get-stage", "--api-id", base.API_ID, "--stage-name", "$default")
        require(stage.get("AutoDeploy") is True, "The existing API stage is not auto-deploying.")
        return config, routes, target, stage

    def verify_public_route(self):
        # Allow auto-deployment to settle. A successful control-plane update
        # is not sufficient evidence that the public data-plane route works.
        last = None
        for attempt in range(5):
            try:
                return read_public_sample_status()
            except base.DeploymentError as exc:
                last = exc
                if attempt < 4:
                    self.sleep(3)
        raise base.DeploymentError(str(last) + " The route configuration was updated, but live GET verification failed. Rerun Check and inspect API Gateway deployment status.")

    def deploy_guest(self, package, digest, before, routes, target, stage):
        # Recheck the function and all routes before making any changes.
        current, current_routes, current_target, current_stage = self.preflight()
        require(base.settled_identity(current) == base.settled_identity(before) and
                current_routes == routes and current_target == target and
                current_stage.get("RouteSettings", {}) == stage.get("RouteSettings", {}),
                "API changed since preflight. Rerun Check.")
        after = self.update_code(before, package, digest)
        require(base.environment_of(after) == base.environment_of(before), "API environment changed; stop.")
        for key in ROUTES:
            if key not in self.routes():
                self.aws.call("apigatewayv2", "create-route", "--api-id", base.API_ID,
                              "--route-key", key, "--target", target, "--authorization-type", "NONE")
        new_routes = self.routes()
        require(all(new_routes.get(k) == v for k, v in routes.items() if k not in ROUTES),
                "An existing route changed concurrently; stop.")
        require(all(new_routes.get(k, {}).get("Target") == target and
                    new_routes[k].get("AuthorizationType") == "NONE" for k in ROUTES), "Guest routes were not verified.")
        existing = self.aws.call("apigatewayv2", "get-stage", "--api-id", base.API_ID, "--stage-name", "$default")
        settings = dict(existing.get("RouteSettings", {}))
        for key in ROUTES:
            settings[key] = {**settings.get(key, {}), **THROTTLE}
        if settings != existing.get("RouteSettings", {}):
            self.aws.call("apigatewayv2", "update-stage", "--api-id", base.API_ID, "--stage-name", "$default",
                          "--route-settings", json.dumps(settings, separators=(",", ":")))
        final = self.aws.call("apigatewayv2", "get-stage", "--api-id", base.API_ID, "--stage-name", "$default")
        require(all(all(final.get("RouteSettings", {}).get(key, {}).get(k) == v for k, v in THROTTLE.items())
                    for key in ROUTES), "Guest throttles were not verified.")
        require(base.settled_identity(self.config(base.API_NAME)) == base.settled_identity(after), "API changed after deployment.")
        live_status = self.verify_public_route()
        return {"status": "GUEST_DEMO_DEPLOYED", "routes": list(ROUTES),
                "public_endpoint_verified": True, "sample_status": live_status,
                "guest_mode": "per-visitor-v1", "max_guest_jobs_per_utc_day": 50,
                "max_guest_jobs_per_utc_month": 250, "batch_jobs_submitted": 0,
                "personal_account_limits_changed": False, "worker_changed": False,
                "terraform_import_ids": {k: base.API_ID + "/" + new_routes[k]["RouteId"] for k in ROUTES}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Check", "Deploy"), default="Check")
    parser.add_argument("--profile", default="strokesense-admin")
    parser.add_argument("--package", type=Path, default=base.ROOT / "infra/aws/dist/strokesense-api-lambda.zip")
    args = parser.parse_args()
    try:
        package = args.package.resolve()
        digest = base.package_hash(package, base.ROOT / "strokesense/aws_app", allow_platform_newlines=True)
        with zipfile.ZipFile(package) as archive:
            require(hashlib.sha256(archive.read("aws_app/public_sample.mp4")).hexdigest() == SAMPLE_HASH,
                    "The packaged public sample does not match the fixed video.")
        rollout = GuestRollout(base.AwsCli(args.profile), ACCOUNT)
        before, routes, target, stage = rollout.preflight()
        if args.mode == "Check":
            result = {"status": "READY_TO_DEPLOY_GUEST_DEMO", "code_update_required": before["CodeSha256"] != digest,
                      "missing_routes": [k for k in ROUTES if k not in routes], "batch_jobs_submitted": 0}
        else:
            result = rollout.deploy_guest(package, digest, before, routes, target, stage)
        print(json.dumps(result, indent=2))
        return 0
    except (base.DeploymentError, OSError, KeyError, ValueError, zipfile.BadZipFile) as error:
        print("Deployment stopped: " + (str(error) if isinstance(error, base.DeploymentError) else "Check the package and API configuration."), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
