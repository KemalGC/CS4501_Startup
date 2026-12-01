"""Bounded, revision-checked rollout of the existing two Lambda functions.

The AWS CLI uses the operator's existing login. Environment values are carried
forward in memory, never printed, and written only to a private temporary
request file that is removed immediately. No Terraform, worker, GPU, user-data,
IAM, or scheduler operation is performed.
"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from copy import deepcopy
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.request import Request, urlopen
import zipfile


REGION = "us-east-1"
API_NAME = "strokesense-aws-dev-api"
RECONCILE_NAME = "strokesense-aws-dev-reconcile"
API_ID = "jzk7fbck01"
API_BASE = f"https://{API_ID}.execute-api.{REGION}.amazonaws.com"
RECONCILE_RULE = "strokesense-aws-dev-reconcile-15m"
WEEKLY_BYTES = 300_000_000
MAX_VIDEO_BYTES = 100_000_000
PERIOD_SECONDS = 604_800
GATE_KEYS = ("FREE_ALLOWANCE_MODE", "FREE_WEEKLY_BYTES")
PRESERVED_CONFIGURATION_FIELDS = (
    "FunctionName", "FunctionArn", "Version", "PackageType", "Role",
    "Runtime", "Handler", "Architectures", "MemorySize", "Timeout",
    "Description", "VpcConfig", "DeadLetterConfig", "KMSKeyArn",
    "FileSystemConfigs", "EphemeralStorage", "TracingConfig", "LoggingConfig",
    "CapacityProviderConfig", "DurableConfig", "TenancyConfig",
    "AcceleratorConfig", "RuntimeConfig",
)
REQUIRED_ROUTES = {
    "GET /health", "POST /uploads/start", "POST /uploads/part",
    "POST /uploads/complete", "POST /uploads/abort", "POST /analysis/jobs",
    "GET /analysis/jobs/{id}", "GET /reports/{id}",
}
ROOT = Path(__file__).resolve().parents[2]
SAFE_CLI_ACTIONS = {
    ("sts", "get-caller-identity"), ("lambda", "get-function-configuration"),
    ("lambda", "update-function-code"), ("lambda", "update-function-configuration"),
    ("apigatewayv2", "get-integrations"), ("apigatewayv2", "get-routes"),
    ("events", "list-targets-by-rule"),
}
ERROR_GUIDANCE = {
    "access_denied": "The current identity lacks permission. Check access for this operation and resource.",
    "credentials_expired": "The AWS session credentials expired. Run aws login for the existing profile before another command.",
    "credentials": "Check the existing AWS CLI profile and credential configuration.",
    "request_expired": "Check the device clock and request expiry before another command.",
    "revision_conflict": "The function changed since it was read. Inspect its current state before another deployment.",
    "resource_conflict": "A function operation may still be in progress. Inspect its current update status before retrying.",
    "resource_not_found": "Check the selected account, region, and expected function resources.",
    "package_invalid": "Check the verified ZIP, Lambda package limits, runtime, and signing requirements.",
    "storage_limit": "The account's Lambda code storage limit was reached. Review storage before another upload.",
    "kms": "Check the function's KMS key availability, state, and access permissions.",
    "throttled": "AWS throttled the request. Inspect the function before a later manual retry.",
    "service_error": "AWS reported an internal service error. Inspect the function before a later manual retry.",
    "tls": "TLS certificate validation failed. Check the device clock and configured certificate or proxy trust.",
    "proxy": "The configured proxy could not be reached. Check the local network and proxy configuration.",
    "endpoint": "The AWS endpoint could not be reached. Check the network, DNS, and proxy configuration.",
    "read_timeout": "The response timed out; an upload may already have been accepted. Use Diagnose to inspect its outcome before retrying.",
    "connect_timeout": "The connection timed out. Check connectivity and inspect the function before retrying an upload.",
    "local_file": "The CLI could not read a local request file. Check that the verified deployment package is still available.",
    "arguments": "The CLI rejected its arguments. Check the installed CLI and deployment command.",
    "cli_timeout": "The CLI did not finish in time; an upload may already have been accepted. Use Diagnose before retrying.",
    "cli_unavailable": "The AWS CLI could not be started. Check its local installation and executable permissions.",
    "unknown_cli_error": "No recognized safe error category was returned. Raw CLI output was withheld; inspect current function status before retrying.",
}
SERVICE_ERROR_CATEGORIES = {
    code: category for category, codes in (
        ("access_denied", ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation")),
        ("credentials_expired", ("ExpiredToken", "ExpiredTokenException", "UnauthorizedSSOTokenError")),
        ("credentials", ("InvalidClientTokenId", "UnrecognizedClientException", "InvalidSignatureException", "SignatureDoesNotMatch", "NoCredentialsError", "PartialCredentialsError", "ProfileNotFound", "CredentialRetrievalError", "TokenRetrievalError")),
        ("request_expired", ("RequestExpired", "RequestTimeTooSkewed")),
        ("revision_conflict", ("PreconditionFailedException",)),
        ("resource_conflict", ("ResourceConflictException",)),
        ("resource_not_found", ("ResourceNotFoundException",)),
        ("package_invalid", ("InvalidParameterValueException", "InvalidRuntimeException", "InvalidZipFileException", "RequestEntityTooLargeException", "CodeVerificationFailedException", "InvalidCodeSignatureException", "ValidationException")),
        ("storage_limit", ("CodeStorageExceededException",)),
        ("kms", ("KMSAccessDeniedException", "KMSDisabledException", "KMSInvalidStateException", "KMSNotFoundException")),
        ("throttled", ("TooManyRequestsException", "Throttling", "ThrottlingException")),
        ("service_error", ("ServiceException", "InternalFailure", "InternalServerError")),
        ("tls", ("SSLError",)), ("proxy", ("ProxyConnectionError",)),
        ("endpoint", ("EndpointConnectionError", "ConnectionClosedError")),
        ("read_timeout", ("ReadTimeoutError",)), ("connect_timeout", ("ConnectTimeoutError",)),
        ("local_file", ("FileNotFoundError",)),
        ("arguments", ("UnknownArgumentError", "ParamValidationError")),
    ) for code in codes
}
FUNCTION_STATES = frozenset(("Pending", "Active", "Inactive", "Failed", "Deactivating", "Deactivated", "ActiveNonInvocable", "Deleting"))
UPDATE_STATUSES = frozenset(("Successful", "Failed", "InProgress"))
FUNCTION_REASON_CODES = frozenset((
    "Idle", "Creating", "Restoring", "EniLimitExceeded", "InsufficientRolePermissions",
    "InvalidConfiguration", "InternalError", "SubnetOutOfIPAddresses", "InvalidSubnet",
    "InvalidSecurityGroup", "ImageDeleted", "ImageAccessDenied", "InvalidImage",
    "KMSKeyAccessDenied", "KMSKeyNotFound", "InvalidStateKMSKey", "DisabledKMSKey",
    "EFSIOError", "EFSMountConnectivityError", "EFSMountFailure", "EFSMountTimeout",
    "InvalidRuntime", "InvalidZipFileException", "FunctionError", "DrainingDurableExecutions",
    "VcpuLimitExceeded", "CapacityProviderScalingLimitExceeded", "InsufficientCapacity",
    "EC2RequestLimitExceeded", "FunctionError.InitTimeout", "FunctionError.RuntimeInitError",
    "FunctionError.ExtensionInitError", "FunctionError.InvalidEntryPoint", "FunctionError.InvalidWorkingDirectory",
    "FunctionError.PermissionDenied", "FunctionError.TooManyExtensions", "FunctionError.InitResourceExhausted",
    "DisallowedByVpcEncryptionControl", "DependencyError",
))


class DeploymentError(RuntimeError):
    """A deliberately bounded error; never include raw CLI output or variables."""


def safe_cli_error(arguments: tuple[str, ...], stderr: str) -> str:
    """Classify CLI failures without ever returning their message or raw text."""
    text = stderr[:65536] if isinstance(stderr, str) else ""
    code = None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("Code"), str):
            code = parsed["Code"]
    except (ValueError, TypeError):
        pass
    if code is None:
        legacy = re.search(r"(?:^|\n)\s*(?:aws:\s*\[ERROR\]:\s*)?An error occurred \(([A-Za-z0-9.]{1,100})\) when calling", text)
        if legacy:
            code = legacy.group(1)
    category = SERVICE_ERROR_CATEGORIES.get(code, "unknown_cli_error")
    if category == "unknown_cli_error":
        lowered = text.lower()
        # TLS expiration is distinct from session expiration. Never classify
        # an arbitrary occurrence of 'expired' as an authentication failure.
        for candidate, markers in (
            ("tls", ("ssl validation failed", "certificate verify failed", "certificate_verify_failed", "certificate has expired", "sslerror", "tls handshake")),
            ("proxy", ("failed to connect to proxy", "proxyconnectionerror")),
            ("read_timeout", ("read timeout", "read timed out", "readtimeouterror")),
            ("connect_timeout", ("connect timeout", "connect timed out", "connection timed out", "connecttimeouterror")),
            ("endpoint", ("could not connect to the endpoint", "endpointconnectionerror", "connection was closed", "connection reset", "name or service not known", "temporary failure in name resolution")),
            ("credentials_expired", ("security token included in the request is expired", "sso session associated with this profile has expired", "token has expired")),
            ("credentials", ("unable to locate credentials", "partial credentials found", "error when retrieving credentials", "error loading sso token", "config profile")),
            ("local_file", ("unable to load paramfile", "no such file or directory", "error parsing parameter '--zip-file'", "error parsing parameter '--cli-input-json'")),
            ("arguments", ("unknown options:", "the following arguments are required:", "usage: aws", "parameter validation failed")),
        ):
            if any(marker in lowered for marker in markers):
                category = candidate
                break
    action = " ".join(arguments[:2]) if arguments[:2] in SAFE_CLI_ACTIONS else "request"
    known_code = f": {code}" if code in SERVICE_ERROR_CATEGORIES else ""
    return f"AWS {action} failed [{category}{known_code}]. {ERROR_GUIDANCE[category]}"


def package_hash(path: Path, source_dir: Path, *, allow_platform_newlines: bool = False) -> str:
    if not path.is_file() or not 0 < path.stat().st_size <= 50 * 1024 * 1024:
        raise DeploymentError("Build a nonempty Lambda ZIP smaller than 50 MiB before deployment.")
    sources = {f"aws_app/{item.name}": item for item in source_dir.glob("*.py") if not item.name.startswith("test_")}
    if not {"aws_app/core.py", "aws_app/handler.py", "aws_app/reconcile.py"}.issubset(sources):
        raise DeploymentError("The current checkout is missing required API source files.")
    if "weekly-v1" not in sources["aws_app/core.py"].read_text("utf-8"):
        raise DeploymentError("This checkout does not contain the weekly ledger implementation.")
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            names = [item.filename for item in entries]
            if len(set(names)) != len(names) or sum(item.file_size for item in entries) > 250 * 1024 * 1024:
                raise DeploymentError("The Lambda ZIP has duplicate entries or exceeds the expanded size limit.")
            for name in names:
                if name.startswith("/") or "\\" in name or ".." in name.split("/"):
                    raise DeploymentError("The Lambda ZIP contains an invalid archive path.")
                if name.startswith("aws_app/") and name.endswith(".py") and name not in sources:
                    raise DeploymentError("The Lambda ZIP contains stale or test application files. Rebuild it.")
            if not {"boto3/__init__.py", "botocore/config.py"}.issubset(names):
                raise DeploymentError("The Lambda ZIP must include boto3 and botocore. Run build_lambda.ps1.")
            for name, source in sources.items():
                expected = source.read_bytes()
                packaged = archive.read(name) if name in names else None
                if allow_platform_newlines and packaged is not None:
                    # Downloaded builds use LF; Git for Windows may check out
                    # CRLF. Python normalizes these source line endings itself.
                    # Compare all other bytes exactly and hash the original ZIP.
                    expected = expected.replace(b"\r\n", b"\n")
                    packaged = packaged.replace(b"\r\n", b"\n")
                if packaged != expected:
                    raise DeploymentError("The Lambda ZIP differs from this checkout. Rebuild it before deployment.")
    except (OSError, zipfile.BadZipFile, KeyError) as exc:
        raise DeploymentError("The Lambda ZIP could not be verified. Rebuild it before deployment.") from exc
    return base64.b64encode(hashlib.sha256(path.read_bytes()).digest()).decode("ascii")


@contextmanager
def private_request(payload: dict[str, Any]):
    with tempfile.TemporaryDirectory(prefix="strokesense-weekly-request-") as temporary:
        directory = Path(temporary)
        if os.name == "nt":
            who = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, errors="replace", check=False)
            try:
                sid = next(csv.reader(io.StringIO(who.stdout)))[1]
            except (StopIteration, IndexError):
                sid = ""
            if who.returncode or not re.fullmatch(r"S-1-(?:\d+-)+\d+", sid):
                raise DeploymentError("Could not establish private permissions for the temporary configuration request.")
            acl = subprocess.run(
                ["icacls", str(directory), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"],
                capture_output=True, check=False,
            )
            if acl.returncode:
                raise DeploymentError("Could not protect the temporary configuration request directory.")
        else:
            directory.chmod(0o700)
        path = directory / "request.json"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, separators=(",", ":"), ensure_ascii=True)
        yield path
        # TemporaryDirectory removes this invocation's request, including on
        # failure. No deployment package or user's existing file is deleted.


class AwsCli:
    def __init__(self, profile: str):
        self.executable = shutil.which("aws")
        if not self.executable:
            raise DeploymentError("AWS CLI was not found. Install it and sign in to strokesense-admin first.")
        self.profile = profile

    def call(self, *arguments: str) -> Any:
        environment = dict(os.environ)
        environment.update(AWS_PAGER="", AWS_CLI_AUTO_PROMPT="off", PYTHONIOENCODING="utf-8",
                           AWS_CLI_ERROR_FORMAT="json", AWS_MAX_ATTEMPTS="1")
        try:
            result = subprocess.run(
                [self.executable, *arguments, "--profile", self.profile, "--region", REGION,
                 "--output", "json", "--no-cli-pager"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=180, check=False, env=environment,
            )
        except subprocess.TimeoutExpired as exc:
            raise DeploymentError(f"AWS CLI failed [cli_timeout]. {ERROR_GUIDANCE['cli_timeout']}") from exc
        except OSError as exc:
            raise DeploymentError(f"AWS CLI failed [cli_unavailable]. {ERROR_GUIDANCE['cli_unavailable']}") from exc
        if result.returncode:
            raise DeploymentError(f"{safe_cli_error(arguments, result.stderr)} (CLI exit {result.returncode}.)")
        if not result.stdout.strip() and arguments[:2] == ("lambda", "update-function-code") and "--dry-run" in arguments:
            return {}  # Lambda may return no body for a successful dry run.
        try:
            return json.loads(result.stdout)
        except (ValueError, TypeError) as exc:
            raise DeploymentError("AWS returned an unreadable response; no raw configuration was printed.") from exc

    def set_environment(self, name: str, revision: str, variables: dict[str, str]) -> dict[str, Any]:
        with private_request({"FunctionName": name, "RevisionId": revision, "Environment": {"Variables": variables}}) as path:
            return self.call("lambda", "update-function-configuration", "--cli-input-json", "file://" + str(path))


def read_health() -> dict[str, Any]:
    try:
        request = Request(API_BASE + "/health", headers={"Accept": "application/json", "Cache-Control": "no-cache"})
        with urlopen(request, timeout=20) as response:
            body = response.read(8193)
            if response.status != 200 or len(body) > 8192:
                raise ValueError()
        result = json.loads(body)
        if not isinstance(result, dict) or result.get("status") != "ok":
            raise ValueError()
        return result
    except Exception as exc:
        raise DeploymentError("The public health endpoint could not be verified.") from exc


def environment_of(config: dict[str, Any]) -> dict[str, str]:
    environment = config.get("Environment")
    if not isinstance(environment, dict) or environment.get("Error") or not isinstance(environment.get("Variables"), dict):
        raise DeploymentError("The existing function environment could not be read safely; no configuration was changed.")
    variables = environment["Variables"]
    if any(not isinstance(key, str) or not isinstance(value, str) for key, value in variables.items()):
        raise DeploymentError("The existing function environment is malformed.")
    return dict(variables)


def preserved_configuration(config: dict[str, Any]) -> dict[str, Any]:
    """Snapshot user-controlled settings, excluding Lambda lifecycle metadata."""
    settings = {field: deepcopy(config.get(field)) for field in PRESERVED_CONFIGURATION_FIELDS}
    layers = config.get("Layers", [])
    if layers is None:
        layers = []
    if not isinstance(layers, list) or any(not isinstance(layer, dict) or not layer.get("Arn") for layer in layers):
        raise DeploymentError("The existing function layer configuration is malformed.")
    # Layer order affects import precedence; computed size/signing fields do not.
    settings["LayerArns"] = [layer["Arn"] for layer in layers]
    vpc = settings["VpcConfig"]
    if isinstance(vpc, dict):
        for key in ("SubnetIds", "SecurityGroupIds"):
            if isinstance(vpc.get(key), list):
                vpc[key] = sorted(vpc[key])
    # OptimizationStatus and RuntimeVersionConfig can change during Lambda's
    # own provisioning. ApplyOn and ImageConfig remain operator-owned inputs.
    snap_start = config.get("SnapStart") or {}
    image_config = config.get("ImageConfigResponse") or {}
    if not isinstance(snap_start, dict) or not isinstance(image_config, dict):
        raise DeploymentError("The existing function configuration is malformed.")
    settings["SnapStart.ApplyOn"] = snap_start.get("ApplyOn")
    settings["ImageConfig"] = deepcopy(image_config.get("ImageConfig"))
    return settings


def settled_identity(config: dict[str, Any]) -> dict[str, Any]:
    """Bound a confirmed result to its revision and exact retained settings."""
    return {
        "RevisionId": config["RevisionId"],
        "CodeSha256": config["CodeSha256"],
        "configuration": preserved_configuration(config),
        "environment": environment_of(config),
    }


def diagnostic_view(name: str, config: dict[str, Any], digest: str) -> dict[str, Any]:
    """Expose only fixed names, enum values, and a package-match Boolean."""
    def enum(value: Any, allowed: frozenset[str], *, missing: Any = "Unknown") -> Any:
        return value if isinstance(value, str) and value in allowed else missing

    environment = config.get("Environment")
    variables = environment.get("Variables") if isinstance(environment, dict) else None
    mode = variables.get("FREE_ALLOWANCE_MODE", "lifetime") if isinstance(variables, dict) else None
    return {
        "name": name,
        "state": enum(config.get("State"), FUNCTION_STATES),
        "last_update_status": enum(config.get("LastUpdateStatus"), UPDATE_STATUSES),
        "state_reason_code": enum(config.get("StateReasonCode"), FUNCTION_REASON_CODES, missing=None),
        "last_update_status_reason_code": enum(config.get("LastUpdateStatusReasonCode"), FUNCTION_REASON_CODES, missing=None),
        "code_matches_package": config.get("CodeSha256") == digest,
        "free_allowance_mode": enum(mode, frozenset(("lifetime", "weekly"))),
        "configuration_valid": False,
        "error": None,
    }


def validate_function(config: dict[str, Any], name: str, account: str, *, ready: bool = True,
                      allowed_modes: tuple[str, ...] = ("lifetime", "weekly")) -> None:
    expected_arn = f"arn:aws:lambda:{REGION}:{account}:function:{name}"
    expected_handler = "aws_app.handler.lambda_handler" if name == API_NAME else "aws_app.reconcile.lambda_handler"
    if (config.get("FunctionName") != name or config.get("FunctionArn") != expected_arn
            or config.get("Role") != f"arn:aws:iam::{account}:role/{name}"
            or config.get("Runtime") != "python3.12" or config.get("PackageType") != "Zip"
            or config.get("Architectures") != ["arm64"] or config.get("Handler") != expected_handler
            or config.get("Version") != "$LATEST" or not config.get("RevisionId")
            or type(config.get("Timeout")) is not int or not 1 <= config["Timeout"] <= 900
            or not isinstance(config.get("CodeSha256"), str) or not config["CodeSha256"]):
        raise DeploymentError(f"{name} does not match the expected account, runtime, handler, or deployment type.")
    if ready and (config.get("State") != "Active" or config.get("LastUpdateStatus") != "Successful"):
        raise DeploymentError(f"{name} is not ready for a new deployment. Wait for the existing operation to finish.")
    variables = environment_of(config)
    for flag in ("PAID_BILLING_ENABLED", "PAID_GPU_ENABLED", "PAID_CPU_ANALYSIS_ENABLED"):
        if variables.get(flag, "false").lower() != "false":
            raise DeploymentError("A paid/GPU gate is enabled. This rollout must not change or expand those capabilities.")
    # Only the new per-video rollout opts into that policy. Retained weekly/API/
    # preview helpers must stop instead of changing an already migrated API.
    if variables.get("FREE_ALLOWANCE_MODE", "lifetime") not in allowed_modes:
        raise DeploymentError("The current free-allowance mode is unrecognized.")
    if variables.get("FREE_MAX_VIDEO_BYTES", str(MAX_VIDEO_BYTES)) != str(MAX_VIDEO_BYTES):
        raise DeploymentError("The configured video-size limit is not the expected 100 MB.")
    if variables.get("FREE_WEEKLY_BYTES", str(WEEKLY_BYTES)) != str(WEEKLY_BYTES):
        raise DeploymentError("The configured weekly allowance must be exactly 300 MB in both functions.")
    expected_bindings = {
        "S3_BUCKET": f"strokesense-aws-dev-{account}-{REGION}",
        "USERS_TABLE": "strokesense-aws-dev-users", "JOBS_TABLE": "strokesense-aws-dev-jobs",
    }
    if any(variables.get(key) != value for key, value in expected_bindings.items()):
        raise DeploymentError("A function is not bound to the expected StrokeSense bucket and account/job tables.")


class Rollout:
    def __init__(self, aws: AwsCli, account: str, *, health=None, sleep=time.sleep,
                 monotonic=time.monotonic, announce=print):
        self.aws, self.account = aws, account
        self.health, self.sleep, self.monotonic, self.announce = health or read_health, sleep, monotonic, announce

    def config(self, name: str, *, ready: bool = True) -> dict[str, Any]:
        result = self.aws.call("lambda", "get-function-configuration", "--function-name", name)
        validate_function(result, name, self.account, ready=ready)
        return result

    def _diagnostic_read(self, name: str, digest: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        current = None
        view = diagnostic_view(name, {}, digest)
        try:
            current = self.aws.call("lambda", "get-function-configuration", "--function-name", name)
            if not isinstance(current, dict):
                current = None
                raise DeploymentError("Function metadata was not a valid object.")
            view = diagnostic_view(name, current, digest)
            validate_function(current, name, self.account, ready=False)
            settled_identity(current)  # Also validate the retained-setting shape.
            view["configuration_valid"] = True
        except DeploymentError as exc:
            view["error"] = str(exc)
        except (TypeError, ValueError, KeyError):
            view["error"] = "Function metadata could not be validated safely."
        return current, view

    def diagnose(self, package: Path, digest: str) -> dict[str, Any]:
        """Read current state and optionally validate an upload without writing it."""
        identity = self.aws.call("sts", "get-caller-identity")
        if not isinstance(identity, dict) or identity.get("Account") != self.account:
            raise DeploymentError("The current AWS login is not the expected account.")
        names = {"api": API_NAME, "reconciler": RECONCILE_NAME}
        initial, views = {}, {}
        for label, name in names.items():
            initial[label], views[label] = self._diagnostic_read(name, digest)
        report = {
            "status": "DIAGNOSTIC", "account": self.account, "region": REGION,
            "changes_made": False, "functions": views,
            "api_upload_check": {"status": "blocked", "error": None},
            "configuration_changed_during_diagnosis": None,
            "post_read_errors": {}, "deployment_preflight_required": True,
        }
        check = report["api_upload_check"]
        if not all(view["configuration_valid"] for view in views.values()):
            check["error"] = "Expected function configuration could not be verified; no upload dry run was attempted."
        else:
            # Re-read immediately before choosing the revision for a dry run.
            # A previously ambiguous upload might have completed since the
            # initial observation; do not upload again just to diagnose it.
            api, api_view = self._diagnostic_read(API_NAME, digest)
            report["functions"]["api"] = api_view
            if not api_view["configuration_valid"]:
                check["error"] = "The API configuration changed or could not be verified; no upload dry run was attempted."
            elif api_view["state"] != "Active" or api_view["last_update_status"] != "Successful":
                check.update(status="not_ready", error="The API update is not in a successful ready state. Inspect the reported state and reason codes before retrying.")
            elif api_view["code_matches_package"]:
                check["status"] = "already_present"
            else:
                try:
                    current_digest = base64.b64encode(hashlib.sha256(package.read_bytes()).digest()).decode("ascii")
                    if current_digest != digest:
                        raise DeploymentError("The deployment ZIP changed after verification; no upload dry run was attempted.")
                except OSError:
                    check["error"] = "The verified deployment ZIP could not be read; no upload dry run was attempted."
                except DeploymentError as exc:
                    check["error"] = str(exc)
                else:
                    try:
                        self.aws.call(
                            "lambda", "update-function-code", "--function-name", API_NAME,
                            "--zip-file", "fileb://" + str(package), "--revision-id", api["RevisionId"],
                            "--dry-run", "--no-publish",
                        )
                        check["status"] = "dry_run_passed"
                    except DeploymentError as exc:
                        check.update(status="dry_run_failed", error=str(exc))
        # Always retain useful observations even if an upload check or a later
        # read fails. This can reveal that the earlier real upload completed;
        # diagnostic results never cause an automatic deployment or retry.
        changed, uncertain = False, False
        for label, name in names.items():
            current, view = self._diagnostic_read(name, digest)
            if current is None:
                report["post_read_errors"][label] = view["error"]
                uncertain = True
                continue
            report["functions"][label] = view
            if view["error"]:
                report["post_read_errors"][label] = view["error"]
            try:
                if initial[label] is None:
                    uncertain = True
                else:
                    def observed(config: dict[str, Any]) -> tuple[Any, ...]:
                        return (settled_identity(config), config.get("State"), config.get("LastUpdateStatus"))
                    changed = changed or observed(current) != observed(initial[label])
            except (DeploymentError, TypeError, ValueError, KeyError):
                uncertain = True
        report["configuration_changed_during_diagnosis"] = True if changed else (None if uncertain else False)
        return report

    def preflight(self) -> tuple[dict[str, Any], dict[str, Any]]:
        identity = self.aws.call("sts", "get-caller-identity")
        if identity.get("Account") != self.account:
            raise DeploymentError("The current AWS login is not the expected account.")
        api, reconcile = self.config(API_NAME), self.config(RECONCILE_NAME)
        api_arn = api["FunctionArn"]
        invoke_arn = f"arn:aws:apigateway:{REGION}:lambda:path/2015-03-31/functions/{api_arn}/invocations"
        integrations = self.aws.call("apigatewayv2", "get-integrations", "--api-id", API_ID).get("Items", [])
        targets = {"integrations/" + item["IntegrationId"] for item in integrations
                   if item.get("IntegrationUri") in (api_arn, invoke_arn) and item.get("IntegrationId")}
        routes = self.aws.call("apigatewayv2", "get-routes", "--api-id", API_ID).get("Items", [])
        found = {item.get("RouteKey") for item in routes if item.get("Target") in targets}
        if not REQUIRED_ROUTES.issubset(found):
            raise DeploymentError("The health, upload, and settlement routes must use the same unqualified API function.")
        # Optional newer routes need not already exist, but if present they
        # must not invoke a qualified old API binary with different quota logic.
        for item in routes:
            key = item.get("RouteKey", "")
            if re.match(r"^(?:GET|POST) /(?:uploads/|analysis/jobs|reports/)", key) and item.get("Target") not in targets:
                raise DeploymentError("An existing quota/report route invokes a different or qualified API function.")
        targets = self.aws.call("events", "list-targets-by-rule", "--rule", RECONCILE_RULE).get("Targets", [])
        if len(targets) != 1 or targets[0].get("Arn") != reconcile["FunctionArn"]:
            raise DeploymentError("The reconciliation schedule must have exactly one target: the expected unqualified function.")
        return api, reconcile

    def wait_ready(
        self, name: str, code_hash: str, revision: str, before: dict[str, Any],
        *, expected_environment: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if not revision:
            raise DeploymentError(f"{name} did not return a revision; the update outcome must be checked.")
        before_environment = environment_of(before)
        desired_environment = (before_environment if expected_environment is None
                               else dict(expected_environment))
        expected_configuration = preserved_configuration(before)
        before_identity = settled_identity(before)
        candidate = None
        deadline = self.monotonic() + 180
        while self.monotonic() < deadline:
            current = self.config(name, ready=False)
            if current.get("State") == "Failed" or current.get("LastUpdateStatus") == "Failed":
                raise DeploymentError(f"{name} reported an unsuccessful deployment.")
            if current.get("CodeSha256") not in (code_hash, before["CodeSha256"]):
                raise DeploymentError(f"{name} has an unexpected code hash; activation was stopped.")
            if preserved_configuration(current) != expected_configuration:
                raise DeploymentError(f"{name} configuration changed during the rollout; activation was stopped.")
            current_environment = environment_of(current)
            if current_environment not in (before_environment, desired_environment):
                raise DeploymentError(f"{name} environment changed during the rollout; activation was stopped.")
            successful = current.get("State") == "Active" and current.get("LastUpdateStatus") == "Successful"
            identity = settled_identity(current)
            if candidate is not None:
                # Once success has been observed, any new transition or edit
                # requires investigation rather than adopting another writer.
                if not successful or identity != candidate:
                    raise DeploymentError(f"{name} changed after its first successful readiness check; activation was stopped.")
                return current
            if successful:
                if current["RevisionId"] == before["RevisionId"]:
                    # A stale successful pre-update snapshot is not evidence
                    # that the newly requested code/configuration is live.
                    if identity != before_identity:
                        raise DeploymentError(f"{name} changed after this rollout's update; its completed state has an inconsistent revision.")
                    self.sleep(2)
                    continue
                if current["CodeSha256"] != code_hash or current_environment != desired_environment:
                    raise DeploymentError(f"{name} changed after this rollout's update; the completed state does not match the requested change.")
                # The receipt revision can differ from the completed revision.
                # Readiness comes from the status and exact desired state, then
                # two matching reads establish the revision for the next CAS.
                candidate = identity
            self.sleep(2)
        raise DeploymentError(f"{name} did not finish updating within 3 minutes. Keep the current code and check its status.")

    def update_code(self, before: dict[str, Any], package: Path, digest: str) -> dict[str, Any]:
        name = before["FunctionName"]
        # Rehash immediately before each code write; the two functions must
        # receive the same ZIP that passed the source/package preflight.
        if base64.b64encode(hashlib.sha256(package.read_bytes()).digest()).decode("ascii") != digest:
            raise DeploymentError("The deployment ZIP changed after verification.")
        if before["CodeSha256"] == digest:
            return before
        self.announce(f"Updating {name} code only...")
        result = self.aws.call(
            "lambda", "update-function-code", "--function-name", name,
            "--zip-file", "fileb://" + str(package), "--revision-id", before["RevisionId"],
            "--no-publish",
        )
        if not result.get("RevisionId"):
            raise DeploymentError(f"{name} did not return a verifiable revision. Check status before retrying.")
        after = self.wait_ready(name, digest, result["RevisionId"], before)
        return after

    def verify_policy(self, weekly: bool) -> dict[str, Any]:
        health = self.health()
        policy = health.get("free_allowance", {})
        if health.get("quota_ledger_version") != 1 or policy.get("policy_version") != ("weekly-v1" if weekly else "lifetime-v1"):
            raise DeploymentError("The public endpoint has not confirmed the expected ledger policy.")
        if weekly and (policy.get("period_seconds") != PERIOD_SECONDS or policy.get("limit_bytes") != WEEKLY_BYTES
                       or policy.get("max_video_bytes") != MAX_VIDEO_BYTES):
            raise DeploymentError("The public weekly policy does not match 300 MB per 7 days and 100 MB per video.")
        return policy

    def deploy(self, package: Path, digest: str, api: dict[str, Any], reconcile: dict[str, Any]) -> dict[str, Any]:
        if environment_of(api).get("FREE_ALLOWANCE_MODE", "lifetime") == "weekly":
            if api["CodeSha256"] == digest and reconcile["CodeSha256"] == digest:
                return self.verify_policy(True)
            raise DeploymentError("Weekly admission is already enabled with a different package. Use DisableWeekly first; keep the ledger-aware code.")
        reconcile = self.update_code(reconcile, package, digest)
        # Existing invocations may finish using the old reconciler. Activation
        # waits its maximum runtime even if a previous attempt uploaded this ZIP.
        drain_until = self.monotonic() + int(reconcile["Timeout"]) + 5
        api = self.update_code(api, package, digest)
        self.verify_policy(False)
        while self.monotonic() < drain_until:
            remaining = max(1, int(drain_until - self.monotonic()))
            self.announce(f"Waiting for earlier reconciliation work to finish ({remaining}s remaining)...")
            self.sleep(min(30, remaining + 1))
        current_api, current_reconcile = self.config(API_NAME), self.config(RECONCILE_NAME)
        if current_api["CodeSha256"] != digest or current_reconcile["CodeSha256"] != digest:
            raise DeploymentError("Both functions must have the verified ZIP before weekly admission is enabled.")
        if (settled_identity(current_api) != settled_identity(api)
                or settled_identity(current_reconcile) != settled_identity(reconcile)):
            raise DeploymentError("A function changed after code verification; weekly activation was stopped.")
        api, reconcile = current_api, current_reconcile
        before = environment_of(api)
        if before.get("FREE_ALLOWANCE_MODE", "lifetime") != "lifetime":
            raise DeploymentError("The API policy changed during deployment; it was not overwritten.")
        desired = dict(before, FREE_ALLOWANCE_MODE="weekly", FREE_WEEKLY_BYTES=str(WEEKLY_BYTES))
        activation_revision = None
        try:
            self.announce("Both functions are verified. Enabling the 300 MB weekly free allowance...")
            activated = self.aws.set_environment(API_NAME, api["RevisionId"], desired)
            receipt_revision = activated.get("RevisionId")
            if not receipt_revision:
                raise DeploymentError("Activation returned no revision; its outcome must be checked manually.")
            ready = self.wait_ready(API_NAME, digest, receipt_revision, api, expected_environment=desired)
            activation_revision = ready["RevisionId"]
            return self.verify_policy(True)
        except DeploymentError as original:
            if not activation_revision:
                raise DeploymentError(f"{original} Activation was not confirmed; no automatic gate rollback was attempted. Check public health and rerun Check. Keep both updated code packages.") from original
            try:
                current = self.config(API_NAME)
                if current["RevisionId"] != activation_revision or settled_identity(current) != settled_identity(ready):
                    raise DeploymentError("Configuration changed after activation; automatic gate rollback was not safe.")
                rolled = self.aws.set_environment(API_NAME, current["RevisionId"], before)
                self.wait_ready(API_NAME, digest, rolled.get("RevisionId"), current, expected_environment=before)
                self.verify_policy(False)
            except DeploymentError as rollback_error:
                raise DeploymentError(f"{original} Weekly activation needs manual verification: {rollback_error} Keep both updated code packages; never restore the old ledger-unaware binaries.") from original
            raise DeploymentError(f"{original} The API gate was restored to lifetime mode. Both updated code packages were retained. Fix the reported problem and retry Deploy.") from original

    def disable(self, api: dict[str, Any], reconcile: dict[str, Any]) -> dict[str, Any]:
        variables = environment_of(api)
        if variables.get("FREE_ALLOWANCE_MODE", "lifetime") == "weekly":
            self.announce("Disabling new weekly admissions while retaining ledger-aware code...")
            variables["FREE_ALLOWANCE_MODE"] = "lifetime"
            updated = self.aws.set_environment(API_NAME, api["RevisionId"], variables)
            self.wait_ready(API_NAME, api["CodeSha256"], updated.get("RevisionId"), api, expected_environment=variables)
        if settled_identity(self.config(RECONCILE_NAME)) != settled_identity(reconcile):
            raise DeploymentError("The reconciler changed during the gate update; check its deployment before proceeding.")
        try:
            return self.verify_policy(False)
        except DeploymentError as exc:
            raise DeploymentError("The API gate is disabled in verified Lambda configuration, but public health is not verified. Both code packages were retained. Rerun Check when the endpoint is reachable.") from exc


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Check", "Deploy", "DisableWeekly", "Diagnose"), default="Check")
    parser.add_argument("--expected-account-id", default="851226124502")
    parser.add_argument("--profile", default="strokesense-admin")
    parser.add_argument("--package", type=Path, default=Path(__file__).parent / "dist/strokesense-api-lambda.zip")
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"\d{12}", args.expected_account_id) or not args.profile.strip():
            raise DeploymentError("Supply the expected 12-digit account ID and a nonempty AWS profile.")
        package = args.package.expanduser().resolve()
        digest = package_hash(package, ROOT / "strokesense/aws_app") if args.mode != "DisableWeekly" else None
        rollout = Rollout(AwsCli(args.profile), args.expected_account_id)
        if args.mode == "Diagnose":
            print(json.dumps(rollout.diagnose(package, digest), indent=2))
            return 0
        api, reconcile = rollout.preflight()
        if args.mode == "Check":
            health = rollout.health()
            disable_first = environment_of(api).get("FREE_ALLOWANCE_MODE", "lifetime") == "weekly" and (
                api["CodeSha256"] != digest or reconcile["CodeSha256"] != digest)
            print(json.dumps({
                "status": "DISABLE_WEEKLY_BEFORE_CODE_UPDATE" if disable_first else "READY_TO_DEPLOY",
                "account": args.expected_account_id, "region": REGION,
                "package_sha256_base64": digest,
                "api_code_matches": api["CodeSha256"] == digest,
                "reconciler_code_matches": reconcile["CodeSha256"] == digest,
                "current_policy": health.get("free_allowance", {}).get("policy_version", "legacy-unadvertised"),
                "changes_made": False,
            }, indent=2))
            return 0
        policy = rollout.disable(api, reconcile) if args.mode == "DisableWeekly" else rollout.deploy(package, digest, api, reconcile)
        print(json.dumps({"status": "VERIFIED", "account": args.expected_account_id, "region": REGION,
                          "free_allowance": policy, "worker_or_gpu_changes": False, "user_data_edits": False}, indent=2))
        return 0
    except DeploymentError as exc:
        prefix = "Diagnostics stopped: " if args.mode == "Diagnose" else "Deployment stopped: "
        print(prefix + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
