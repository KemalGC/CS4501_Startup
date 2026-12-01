"""Bounded deployment of the existing CPU worker and one private preview grant.

Check performs reads only. Deploy builds and benchmarks locally before any
cloud write, preserves the active weekly ledger, and never submits a Batch job.
The requested email is resolved to an immutable Cognito sub in memory only.
"""

from __future__ import annotations

import argparse
import base64
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any
from urllib.parse import unquote

import deploy_weekly_allowance as weekly


ACCOUNT = "851226124502"
POOL = "us-east-1_SACxYjDH5"
WEB_CLIENT = "2tjrv7rsu77hhbk45lrg0ii83p"
PREFIX = "strokesense-aws-dev"
QUEUE = f"arn:aws:batch:{weekly.REGION}:{ACCOUNT}:job-queue/{PREFIX}-cpu"
DEFINITION_PREFIX = f"arn:aws:batch:{weekly.REGION}:{ACCOUNT}:job-definition/{PREFIX}-cpu:"
REPOSITORY = PREFIX + "-cpu-worker"
REGISTRY = f"{ACCOUNT}.dkr.ecr.{weekly.REGION}.amazonaws.com"
REPOSITORY_URI = REGISTRY + "/" + REPOSITORY
POLICY_NAME = PREFIX + "-preview-submit"
POLICY_SID = "SubmitCpuPreviewDefinitionOnly"
ORIGINAL_POLICY = PREFIX + "-api-data"
SAMPLE = weekly.ROOT / "website-aws-dev/sample-media/rowing-20s.mp4"
SAMPLE_SHA256 = "05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b"
SUB_PATTERN = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
REGISTER_FIELDS = frozenset((
    "jobDefinitionName", "type", "parameters", "schedulingPriority",
    "containerProperties", "nodeProperties", "retryStrategy", "propagateTags",
    "timeout", "tags", "platformCapabilities", "eksProperties", "ecsProperties",
    "consumableResourceProperties",
))
DEFINITION_METADATA = frozenset(("jobDefinitionArn", "revision", "status", "containerOrchestrationType"))
DeploymentError = weekly.DeploymentError
DOCKER_DIAGNOSTIC_LIMIT = 16_384
ECR_PUSH_ACTIONS = (
    "BatchCheckLayerAvailability", "InitiateLayerUpload", "UploadLayerPart",
    "CompleteLayerUpload", "PutImage", "BatchGetImage", "GetDownloadUrlForLayer",
    "GetAuthorizationToken",
)
IMAGE_MANIFEST_TYPES = frozenset((
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))
IMAGE_INDEX_TYPES = frozenset((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
))
IMAGE_CONFIG_TYPES = frozenset((
    "application/vnd.oci.image.config.v1+json",
    "application/vnd.docker.container.image.v1+json",
))
IMAGE_LAYER_TYPES = frozenset((
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.docker.image.rootfs.diff.tar",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
))


def native_image_manifest(manifest: dict[str, Any]) -> bool:
    """Validate the document before using containerd's exact target digest.

    This path is used only after local image inspection and benchmarks verified
    Linux amd64 and the reviewed commit. The pinned top-level hash binds every
    descriptor. An index must identify one unambiguous Linux amd64 image; nested
    or underspecified indexes stop for review rather than guessing a platform.
    """
    def descriptor(value: Any, types: frozenset[str], maximum: int) -> bool:
        return (isinstance(value, dict) and value.get("mediaType") in types
                and isinstance(value.get("digest"), str)
                and re.fullmatch(r"sha256:[0-9a-f]{64}", value["digest"]) is not None
                and type(value.get("size")) is int and 0 < value["size"] <= maximum
                and not value.get("urls"))

    media_type = manifest.get("mediaType")
    if type(manifest.get("schemaVersion")) is not int or manifest["schemaVersion"] != 2:
        return False
    if media_type in IMAGE_MANIFEST_TYPES:
        layers = manifest.get("layers")
        return (descriptor(manifest.get("config"), IMAGE_CONFIG_TYPES, 4 * 1024 * 1024)
                and isinstance(layers, list) and len(layers) <= 256
                and all(descriptor(layer, IMAGE_LAYER_TYPES, 64 * 1024 ** 3) for layer in layers))
    if media_type in IMAGE_INDEX_TYPES:
        children = manifest.get("manifests")
        if (not isinstance(children, list) or not 1 <= len(children) <= 256
                or not all(descriptor(child, IMAGE_MANIFEST_TYPES, 4 * 1024 * 1024) for child in children)):
            return False
        platforms = [child.get("platform") for child in children]
        if not all(isinstance(platform, dict) and isinstance(platform.get("os"), str)
                   and isinstance(platform.get("architecture"), str) for platform in platforms):
            return False
        return sum(platform["os"] == "linux" and platform["architecture"] == "amd64"
                   and platform.get("variant") in (None, "") for platform in platforms) == 1
    return False


def safe_docker_diagnostic(stdout: str | bytes | None, stderr: str | bytes | None) -> str:
    """Classify bounded output; never return raw lines, URLs, credentials or paths."""
    excerpts = []
    for stream in (stderr, stdout):
        if isinstance(stream, bytes):
            stream = stream[-DOCKER_DIAGNOSTIC_LIMIT:].decode("utf-8", errors="replace")
        if isinstance(stream, str):
            excerpts.append(stream[-DOCKER_DIAGNOSTIC_LIMIT:])
    output = "\n".join(excerpts)
    output = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output)
    # Do not let credentials or signed URL query strings influence the category.
    output = re.sub(r"https?://[^\s<>\"']+", "[URL withheld]", output, flags=re.I)
    output = re.sub(
        r"(?im)^.*\b(?:Authorization|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_SESSION_TOKEN|"
        r"DOCKER_AUTH_CONFIG|X-Amz-Security-Token|password)\s*[:=].*$", "[credential line withheld]", output)
    rules = (
        (r"authorization token has expired|token (?:is |has )?expired|expiredtoken",
         "authentication_expired", "Refresh the existing AWS profile, then rerun Check; Deploy obtains a new registry login."),
        (r"error (?:getting|saving|storing) credentials|credential helper|docker-credential-",
         "credential_store", "Check Docker Desktop's credential helper. Do not print or share Docker's auth configuration."),
        (r"proxyconnect|proxy authentication required|\b407\b",
         "proxy_connection", "Check Docker Desktop's proxy configuration and registry network access."),
        (r"no basic auth credentials|authentication required|unauthorized|\b401\b",
         "authentication_required", "Docker could not authenticate to the registry. Refresh the existing AWS profile and check Docker's credential store before retrying."),
        (r"not authorized|access.?denied|\bdenied\b|\bforbidden\b|\b403\b",
         "registry_access_denied", "Check the current principal's push permissions on the existing repository; a successful Docker login does not confirm push access."),
        (r"no space left on device|disk (?:is )?full",
         "local_storage_full", "Check free space in Docker Desktop's disk image and on the host. Keep the prepared image and ZIP."),
        (r"cannot connect to the docker daemon|is the docker daemon running|dockerdesktoplinuxengine",
         "docker_unavailable", "Start Docker Desktop in Linux-container mode and confirm docker info works."),
        (r"x509:|certificate (?:signed by unknown authority|has expired|is not valid)|tls: failed to verify certificate",
         "tls_certificate", "Check Docker Desktop's trusted certificates and any inspecting proxy; do not disable TLS verification."),
        (r"no such host|temporary failure in name resolution|name resolution failed",
         "dns_resolution", "Check Docker Desktop's DNS and network access to the registry."),
        (r"tls handshake timeout|i/o timeout|connection timed out|context deadline exceeded|client\.timeout|timeout awaiting",
         "network_timeout", "The registry transfer timed out. Check Docker Desktop's network, VPN, and proxy connection before retrying."),
        (r"unexpected eof|\beof\b|connection reset|connection refused|broken pipe|network is unreachable",
         "transfer_interrupted", "The registry connection was interrupted. Check Docker Desktop's network, VPN, and proxy connection; keep the local image."),
        (r"too many requests|toomanyrequests|\b429\b",
         "registry_rate_limit", "The registry reported throttling. Wait before a manual retry; no retry was started."),
        (r"tag.*(?:immutable|already exists)|imagetagalreadyexistsexception",
         "immutable_tag", "The registry rejected replacing this tag. Do not overwrite it; rerun Check and verify the existing image."),
        (r"manifest (?:invalid|unknown)|unsupported (?:manifest|media type)|invalid manifest|digest (?:invalid|mismatch)",
         "manifest_rejected", "The registry rejected the image manifest or digest. Keep the image for inspection; do not overwrite the commit tag."),
        (r"\b50[0234]\b|internal server error|service unavailable|bad gateway|gateway timeout",
         "registry_unavailable", "The registry or an intermediate service returned a server error. Check service/network status before a manual retry."),
    )
    for pattern, code, guidance in rules:
        if re.search(pattern, output, re.I):
            actions = ["ecr:" + action for action in ECR_PUSH_ACTIONS
                       if re.search(r"\becr:" + action + r"\b", output)] if code == "registry_access_denied" else []
            action_note = " Reported action: " + ", ".join(actions) + "." if actions else ""
            return f"Docker diagnostic [{code}]. {guidance}{action_note}"
    return "Docker diagnostic [unrecognized]. No known error signature was found in the bounded output; raw output was withheld."


def require(condition: bool, message: str) -> None:
    if not condition:
        raise DeploymentError(message)


def sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise DeploymentError("A prepared local artifact could not be read.") from exc


def definition_arn(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(re.escape(DEFINITION_PREFIX) + r"[1-9][0-9]*", value) is not None


def policy_document(value: Any) -> dict[str, Any]:
    try:
        document = json.loads(unquote(value)) if isinstance(value, str) else deepcopy(value)
        require(isinstance(document, dict), "An IAM policy could not be read safely.")
        return document
    except (ValueError, TypeError) as exc:
        raise DeploymentError("An IAM policy could not be read safely.") from exc


def submit_policy(arn: str) -> dict[str, Any]:
    require(definition_arn(arn), "The replacement definition is outside the existing CPU family.")
    return {"Version": "2012-10-17", "Statement": [{
        "Sid": POLICY_SID, "Effect": "Allow", "Action": "batch:SubmitJob",
        "Resource": [QUEUE, arn],
    }]}


def managed_policy(document: dict[str, Any] | None) -> dict[str, Any] | None:
    if document is None:
        return None
    require(set(document) == {"Version", "Statement"} and document["Version"] == "2012-10-17",
            "The existing preview policy is not owned by this bounded helper.")
    statements = document["Statement"]
    require(isinstance(statements, list) and len(statements) == 1,
            "The existing preview policy has an unexpected scope.")
    statement = statements[0]
    require(isinstance(statement, dict) and set(statement) == {"Sid", "Effect", "Action", "Resource"},
            "The existing preview policy has an unexpected scope.")
    resources = statement["Resource"]
    require(statement["Sid"] == POLICY_SID and statement["Effect"] == "Allow"
            and statement["Action"] in ("batch:SubmitJob", ["batch:SubmitJob"])
            and isinstance(resources, list) and len(resources) == 2 and QUEUE in resources,
            "The existing preview policy has an unexpected scope.")
    other = [value for value in resources if value != QUEUE]
    require(len(other) == 1 and definition_arn(other[0]),
            "The existing preview policy does not name exactly one existing CPU definition family.")
    return submit_policy(other[0])


class PreviewAwsCli(weekly.AwsCli):
    """Retain safe CLI errors; IAM PutRolePolicy has an explicitly empty body."""

    def call(self, *arguments: str) -> Any:
        if arguments[:2] != ("iam", "put-role-policy"):
            return super().call(*arguments)
        environment = dict(os.environ)
        environment.update(AWS_PAGER="", AWS_CLI_AUTO_PROMPT="off", AWS_CLI_ERROR_FORMAT="json",
                           AWS_MAX_ATTEMPTS="1", PYTHONIOENCODING="utf-8")
        try:
            result = subprocess.run(
                [self.executable, *arguments, "--profile", self.profile, "--region", weekly.REGION,
                 "--output", "json", "--no-cli-pager"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=environment,
                timeout=180, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DeploymentError("The narrow IAM policy request did not return a confirmed result. Rerun Check before retrying.") from exc
        if result.returncode:
            raise DeploymentError(weekly.safe_cli_error(arguments, result.stderr))
        require(not result.stdout.strip() or result.stdout.strip() == "{}",
                "The IAM policy response was not recognized. Rerun Check before retrying.")
        return {}


@dataclass(frozen=True)
class Prepared:
    commit: str
    tag: str
    image_id: str
    package: Path
    package_digest: str
    benchmarks: dict[str, Any]


class LocalBuild:
    """Local operations only; never passes AWS credentials into a container."""

    def __init__(self, powershell: str, *, announce=print):
        self.powershell, self.announce = powershell, announce

    def run(self, arguments: list[str], *, stage: str, input_text: str | None = None,
            timeout: int = 180) -> str:
        guidance = {
            "source check": "Run git status --short and git rev-parse HEAD in the project terminal.",
            "Docker check": "Start Docker Desktop in Linux-container mode, then run docker info.",
            "image lookup": "Run docker image ls and confirm Docker Desktop is running.",
            "image verification": "Run docker image inspect on the preview image shown by docker image ls.",
            "CPU image build": "Run .\\infra\\aws\\benchmark-cpu-worker.ps1 -VideoPath .\\website-aws-dev\\sample-media\\rowing-20s.mp4 to see the local build error.",
            "CPU benchmark": "Run .\\infra\\aws\\benchmark-cpu-worker.ps1 -VideoPath .\\website-aws-dev\\sample-media\\rowing-20s.mp4 -Tier preview to see the local inference error.",
            "Lambda build": "Run .\\infra\\aws\\build_lambda.ps1 to see the local Python/package error.",
            "ECR login": "Check Docker Desktop and the existing AWS login, then rerun Check. Do not paste ECR credentials.",
            "ECR image tagging": "Check docker image ls for the retained preview image.",
            "CPU image push": "Keep the image and ZIP. Address the diagnostic, then rerun Check before a manual Deploy retry.",
        }.get(stage, "Check the named local tool and rerun Check.")
        if stage == "CPU benchmark" and "-ImageTag" in arguments and "-Tier" in arguments:
            image = arguments[arguments.index("-ImageTag") + 1]
            tier = arguments[arguments.index("-Tier") + 1]
            if re.fullmatch(r"sha256:[0-9a-f]{64}", image) and tier in ("free", "preview"):
                guidance = ("Run .\\infra\\aws\\benchmark-cpu-worker.ps1 -VideoPath "
                            ".\\website-aws-dev\\sample-media\\rowing-20s.mp4 -ImageTag " + image
                            + " -Tier " + tier + " -SkipBuild to inspect this exact local image's inference error.")
        try:
            result = subprocess.run(arguments, cwd=weekly.ROOT, input=input_text,
                                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                                    timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            diagnostic = safe_docker_diagnostic(exc.stdout, exc.stderr) + " " if arguments[0] == "docker" else ""
            raise DeploymentError(f"Local {stage} timed out. {diagnostic}{guidance}") from exc
        except OSError as exc:
            raise DeploymentError(f"Local {stage} could not complete. {guidance}") from exc
        if result.returncode:
            diagnostic = safe_docker_diagnostic(result.stdout, result.stderr) + " " if arguments[0] == "docker" else ""
            raise DeploymentError(f"Local {stage} failed (exit {result.returncode}). {diagnostic}{guidance}")
        return result.stdout

    def commit(self) -> str:
        commit = self.run(["git", "rev-parse", "HEAD"], stage="source check").strip()
        require(re.fullmatch(r"[0-9a-f]{40}", commit) is not None, "The reviewed Git commit could not be identified.")
        changes = self.run(["git", "status", "--porcelain", "--untracked-files=no"], stage="source check")
        require(not changes.strip(), "Tracked project files have changes. Keep them and deploy from the reviewed commit.")
        untracked = self.run(["git", "ls-files", "--others", "--exclude-standard", "--",
                              "strokesense/aws_app", "strokesense/strokesense"], stage="source check")
        require(not untracked.strip(), "Untracked application source exists. Keep it outside the reviewed build context.")
        return commit

    def inspect_image(self, reference: str, commit: str) -> str:
        try:
            images = json.loads(self.run(["docker", "image", "inspect", reference], stage="image verification"))
            image = images[0]
            require(len(images) == 1 and image["Os"] == "linux" and image["Architecture"] == "amd64"
                    and image.get("Config", {}).get("Labels", {}).get("org.opencontainers.image.revision") == commit
                    and re.fullmatch(r"sha256:[0-9a-f]{64}", image["Id"]) is not None,
                    "The local CPU image does not match the reviewed Linux amd64 source.")
            return image["Id"]
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            raise DeploymentError("The local CPU image metadata could not be verified.") from exc

    def check_artifacts(self, commit: str) -> dict[str, Any]:
        """Read-only evidence for a retry; never builds, benchmarks, logs in or pushes."""
        require(re.fullmatch(r"[0-9a-f]{40}", commit) is not None, "The reviewed Git commit could not be identified.")
        reference = "strokesense-aws-cpu:preview-" + commit
        image: dict[str, Any] = {"status": "unavailable", "matches_source_commit": False}
        try:
            existing = self.run(["docker", "image", "ls", "--quiet", "--no-trunc", "--filter", "reference=" + reference],
                                stage="image lookup").strip()
        except DeploymentError:
            image["note"] = "Docker's local inventory was unavailable. Start Docker Desktop and rerun Check."
        else:
            if not existing:
                image["status"] = "missing"
            else:
                try:
                    image_id = self.inspect_image(reference, commit)
                except DeploymentError:
                    image["status"] = "not_verified"
                    image["note"] = "The commit-tagged image could not be verified as the reviewed Linux amd64 source."
                else:
                    image.update(status="verified", matches_source_commit=True, image_id=image_id)
        package = Path(__file__).parent / "dist/strokesense-api-lambda.zip"
        try:
            weekly.package_hash(package, weekly.ROOT / "strokesense/aws_app")
        except DeploymentError:
            package_status = "not_verified" if package.is_file() else "missing"
        else:
            package_status = "verified"
        return {"changes_made": False, "docker_image": image,
                "lambda_zip": {"status": package_status, "matches_application_source": package_status == "verified"},
                "benchmarks_required_on_deploy": True}

    def prepare(self, commit: str) -> Prepared:
        require(self.commit() == commit, "The checkout changed after preflight.")
        require(sha256(SAMPLE) == SAMPLE_SHA256, "The real 20-second sample changed or is missing.")
        require(self.run(["docker", "info", "--format", "{{.OSType}}"], stage="Docker check").strip() == "linux",
                "Start Docker Desktop in Linux-container mode before deployment.")
        tag = "preview-" + commit
        local = "strokesense-aws-cpu:" + tag
        existing = self.run(["docker", "image", "ls", "--quiet", "--no-trunc", "--filter", "reference=" + local],
                            stage="image lookup").strip()
        if not existing:
            self.announce("Building the reviewed CPU image for Linux amd64...")
            source = weekly.ROOT / "strokesense"
            self.run(["docker", "build", "--platform", "linux/amd64", "--provenance=false",
                      "--build-context", "sample_media=" + str(SAMPLE.parent),
                      "--label", "org.opencontainers.image.revision=" + commit,
                      "-f", str(source / "Dockerfile.aws-cpu"), "-t", local, str(source)],
                     stage="CPU image build", timeout=3600)
        image_id = self.inspect_image(local, commit)
        if existing:
            self.announce("Reusing the reviewed local CPU image; no image rebuild is needed...")
        benchmarks = {}
        for tier in ("free", "preview"):
            self.announce("Benchmarking the same local image at " + ("2 CPUs..." if tier == "free" else "4 CPUs..."))
            output = self.run([self.powershell, "-NoProfile", "-NonInteractive", "-File",
                               str(Path(__file__).with_name("benchmark-cpu-worker.ps1")),
                               "-VideoPath", str(SAMPLE), "-ImageTag", image_id, "-Tier", tier, "-SkipBuild"],
                              stage="CPU benchmark", timeout=3600)
            elapsed = re.search(r"^Elapsed seconds: ([0-9]+(?:[.,][0-9]+)?)\s*$", output, re.MULTILINE)
            strokes = re.search(r"^Usable strokes: ([0-9]+)\s*$", output, re.MULTILINE)
            require("CPU container benchmark PASSED." in output and elapsed is not None and strokes is not None
                    and int(strokes.group(1)) > 0, "The local CPU benchmark did not confirm a usable real-video report.")
            benchmarks["2_cpu" if tier == "free" else "4_cpu"] = {
                "elapsed_seconds": float(elapsed.group(1).replace(",", ".")), "usable_strokes": int(strokes.group(1)),
            }
        require(self.inspect_image(local, commit) == image_id and self.commit() == commit
                and sha256(SAMPLE) == SAMPLE_SHA256, "The source, image, or sample changed during benchmarking.")
        package = Path(__file__).parent / "dist/strokesense-api-lambda.zip"
        try:
            digest = weekly.package_hash(package, weekly.ROOT / "strokesense/aws_app")
            self.announce("Reusing the Lambda ZIP already verified against this checkout...")
        except DeploymentError:
            self.announce("Building the updated API and reconciler ZIP...")
            self.run([self.powershell, "-NoProfile", "-NonInteractive", "-File",
                      str(Path(__file__).with_name("build_lambda.ps1")), "-PythonCommand", sys.executable],
                     stage="Lambda build", timeout=1800)
            digest = weekly.package_hash(package, weekly.ROOT / "strokesense/aws_app")
        require(self.commit() == commit, "The reviewed source changed during the Lambda build.")
        return Prepared(commit, tag, image_id, package, digest, benchmarks)


class PreviewRollout(weekly.Rollout):
    def config(self, name: str, *, ready: bool = True) -> dict[str, Any]:
        config = super().config(name, ready=ready)
        variables = weekly.environment_of(config)
        require(variables.get("CPU_BATCH_JOB_QUEUE") == QUEUE
                and definition_arn(variables.get("CPU_BATCH_JOB_DEFINITION")),
                "The existing Lambda CPU queue or definition binding is unexpected.")
        if name == weekly.API_NAME:
            require(variables.get("FREE_ALLOWANCE_MODE") == "weekly",
                    "The API must already use the active weekly allowance before this preview rollout.")
        flag = variables.get("PREMIUM_CPU_PREVIEW_ENABLED", "false")
        require(flag in ("false", "true"), "The current private-preview gate is unrecognized.")
        if name == weekly.RECONCILE_NAME:
            require(flag == "false" and not variables.get("PREMIUM_CPU_PREVIEW_SUBS", ""),
                    "The reconciler unexpectedly carries a private-preview grant.")
        return config

    def resolve_principal(self, email: str) -> str:
        require(isinstance(email, str) and re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email) is not None
                and len(email) <= 254, "Supply a valid PreviewEmail without spaces or quotation marks.")
        pool = self.aws.call("cognito-idp", "describe-user-pool", "--user-pool-id", POOL).get("UserPool", {})
        require(pool.get("Id") == POOL and pool.get("Arn") == f"arn:aws:cognito-idp:{weekly.REGION}:{ACCOUNT}:userpool/{POOL}",
                "The Cognito user pool does not match the expected account.")
        with weekly.private_request({"UserPoolId": POOL, "Filter": 'email = "' + email + '"'}) as path:
            found = self.aws.call("cognito-idp", "list-users", "--cli-input-json", "file://" + str(path), "--max-items", "2")
        users = found.get("Users", [])
        require(isinstance(users, list) and len(users) == 1 and not found.get("NextToken")
                and not found.get("PaginationToken"), "Exactly one Cognito account must match PreviewEmail.")

        def principal(user: dict[str, Any], attribute_key: str) -> str:
            entries = user.get(attribute_key, [])
            require(isinstance(entries, list) and all(isinstance(item, dict)
                    and isinstance(item.get("Name"), str) and isinstance(item.get("Value"), str) for item in entries),
                    "The requested account attributes could not be verified.")
            attrs = {item.get("Name"): item.get("Value") for item in entries}
            require(len(attrs) == len(entries) and user.get("Enabled") is True
                    and attrs.get("email", "").casefold() == email.casefold()
                    and attrs.get("email_verified") == "true"
                    and isinstance(attrs.get("sub"), str) and SUB_PATTERN.fullmatch(attrs["sub"]) is not None,
                    "The single requested account must be enabled with a verified email and immutable subject.")
            return attrs["sub"]

        subject = principal(users[0], "Attributes")
        require(isinstance(users[0].get("Username"), str) and users[0]["Username"],
                "The requested account could not be confirmed.")
        with weekly.private_request({"UserPoolId": POOL, "Username": users[0]["Username"]}) as path:
            current = self.aws.call("cognito-idp", "admin-get-user", "--cli-input-json", "file://" + str(path))
        require(principal(current, "UserAttributes") == subject, "The requested account changed during verification.")
        return subject

    def capacity(self) -> dict[str, Any]:
        queues = self.aws.call("batch", "describe-job-queues", "--job-queues", QUEUE).get("jobQueues", [])
        require(len(queues) == 1, "The existing CPU queue could not be identified uniquely.")
        queue = queues[0]
        order = queue.get("computeEnvironmentOrder", [])
        require(queue.get("jobQueueArn") == QUEUE and queue.get("jobQueueName") == PREFIX + "-cpu"
                and queue.get("state") == "ENABLED" and queue.get("status") == "VALID" and len(order) == 1,
                "The existing CPU queue must be enabled, valid, and bound to one Fargate environment.")
        arn = order[0].get("computeEnvironment", "")
        require(isinstance(arn, str) and arn.startswith(f"arn:aws:batch:{weekly.REGION}:{ACCOUNT}:compute-environment/{PREFIX}-cpu-"),
                "The CPU queue references an unexpected compute environment.")
        environments = self.aws.call("batch", "describe-compute-environments", "--compute-environments", arn).get("computeEnvironments", [])
        require(len(environments) == 1, "The existing Fargate environment could not be identified uniquely.")
        environment = environments[0]
        resources = environment.get("computeResources", {})
        require(environment.get("computeEnvironmentArn") == arn and environment.get("type") == "MANAGED"
                and environment.get("state") == "ENABLED" and environment.get("status") == "VALID"
                and resources.get("type") == "FARGATE" and type(resources.get("maxvCpus")) is int
                and 4 <= resources["maxvCpus"] <= 32,
                "The existing Fargate CPU capacity must already allow 4 CPUs. This helper never raises capacity limits.")
        return {"queue": QUEUE, "compute_environment": arn, "max_vcpus": resources["maxvCpus"],
                "queue_settings": {key: deepcopy(queue.get(key)) for key in
                                   ("priority", "computeEnvironmentOrder", "schedulingPolicyArn", "jobStateTimeLimitActions")},
                "subnets": sorted(resources.get("subnets", [])), "security_groups": sorted(resources.get("securityGroupIds", []))}

    def definition(self, arn: str) -> dict[str, Any]:
        require(definition_arn(arn), "The Lambda definition is outside the existing CPU family.")
        definitions = self.aws.call("batch", "describe-job-definitions", "--job-definitions", arn).get("jobDefinitions", [])
        require(len(definitions) == 1 and definitions[0].get("jobDefinitionArn") == arn,
                "The existing CPU definition could not be identified uniquely.")
        definition = definitions[0]
        require(definition.get("status") == "ACTIVE" and definition.get("jobDefinitionName") == PREFIX + "-cpu"
                and definition.get("type") == "container" and definition.get("platformCapabilities") == ["FARGATE"]
                and not any(definition.get(key) for key in ("nodeProperties", "eksProperties", "ecsProperties")),
                "The CPU definition is not the expected single-container Fargate worker.")
        require(not (set(definition) - REGISTER_FIELDS - DEFINITION_METADATA),
                "The existing CPU definition has settings this helper cannot preserve safely.")
        container = definition.get("containerProperties", {})
        image = container.get("image", "")
        require(isinstance(image, str) and re.fullmatch(re.escape(REPOSITORY_URI) + r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}|@sha256:[0-9a-f]{64})", image) is not None,
                "The existing worker image is outside the approved CPU ECR repository.")
        require(container.get("jobRoleArn") == f"arn:aws:iam::{ACCOUNT}:role/{PREFIX}-cpu-job"
                and container.get("executionRoleArn") == f"arn:aws:iam::{ACCOUNT}:role/{PREFIX}-batch-execution"
                and container.get("command") == ["python", "-m", "aws_app.worker"],
                "The existing worker roles or command do not match the CPU worker.")
        requirements = container.get("resourceRequirements", [])
        require(len(requirements) == 2 and {item.get("type"): item.get("value") for item in requirements} == {"VCPU": "2", "MEMORY": "4096"},
                "The worker definition must retain its standard 2-CPU, 4-GiB default.")
        entries = container.get("environment", [])
        environment = {item.get("name"): item.get("value") for item in entries}
        require(len(environment) == len(entries) and environment.get("S3_BUCKET") == f"{PREFIX}-{ACCOUNT}-{weekly.REGION}"
                and environment.get("JOBS_TABLE") == PREFIX + "-jobs"
                and environment.get("AWS_DEFAULT_REGION") == weekly.REGION,
                "The worker bucket, job table, or region binding is unexpected.")
        require(container.get("runtimePlatform", {}).get("cpuArchitecture", "X86_64") == "X86_64"
                and container.get("runtimePlatform", {}).get("operatingSystemFamily", "LINUX") == "LINUX"
                and definition.get("retryStrategy", {}).get("attempts") == 1
                and type(definition.get("timeout", {}).get("attemptDurationSeconds")) is int
                and 1 <= definition["timeout"]["attemptDurationSeconds"] <= 3600,
                "The worker architecture, retry count, or timeout is outside the expected bounded configuration.")
        return definition

    @staticmethod
    def registration(definition: dict[str, Any], image: str) -> dict[str, Any]:
        payload = {key: deepcopy(value) for key, value in definition.items() if key in REGISTER_FIELDS}
        payload["containerProperties"]["image"] = image
        return payload

    def policies(self) -> tuple[dict[str, Any], dict[str, Any] | None]:
        names = self.aws.call("iam", "list-role-policies", "--role-name", weekly.API_NAME).get("PolicyNames", [])
        require(ORIGINAL_POLICY in names, "The original API policy is missing; this helper will not replace it.")
        def read(name):
            result = self.aws.call("iam", "get-role-policy", "--role-name", weekly.API_NAME, "--policy-name", name)
            require(result.get("RoleName") == weekly.API_NAME and result.get("PolicyName") == name,
                    "An API policy was returned for an unexpected role.")
            return policy_document(result.get("PolicyDocument"))
        return read(ORIGINAL_POLICY), managed_policy(read(POLICY_NAME)) if POLICY_NAME in names else None

    def routing(self) -> dict[str, Any]:
        routes = self.aws.call("apigatewayv2", "get-routes", "--api-id", weekly.API_ID).get("Items", [])
        uploads = [route for route in routes if route.get("RouteKey") == "POST /uploads/start"]
        accounts = [route for route in routes if route.get("RouteKey") == "GET /account"]
        require(len(uploads) == 1 and len(accounts) <= 1, "The existing upload/account route is ambiguous.")
        upload = uploads[0]
        require(upload.get("AuthorizationType") == "JWT" and upload.get("AuthorizerId")
                and re.fullmatch(r"integrations/[A-Za-z0-9]+", upload.get("Target", "")) is not None,
                "The existing upload route must use its JWT authorizer and Lambda integration.")
        security = {key: deepcopy(upload[key]) for key in ("AuthorizationType", "AuthorizerId", "Target", "AuthorizationScopes") if key in upload}
        if accounts:
            observed = {key: deepcopy(accounts[0][key]) for key in security if key in accounts[0]}
            require(observed == security and accounts[0].get("AuthorizationScopes", []) == upload.get("AuthorizationScopes", []),
                    "GET /account already exists with different authorization or integration; it was not changed.")
        integration = self.aws.call("apigatewayv2", "get-integration", "--api-id", weekly.API_ID,
                                    "--integration-id", upload["Target"].split("/")[1])
        api_arn = f"arn:aws:lambda:{weekly.REGION}:{ACCOUNT}:function:{weekly.API_NAME}"
        invoke = f"arn:aws:apigateway:{weekly.REGION}:lambda:path/2015-03-31/functions/{api_arn}/invocations"
        require(integration.get("IntegrationUri") in (api_arn, invoke)
                and integration.get("IntegrationType") == "AWS_PROXY"
                and integration.get("IntegrationMethod") == "POST" and integration.get("PayloadFormatVersion") == "2.0",
                "The upload integration does not invoke the expected unqualified API.")
        authorizer = self.aws.call("apigatewayv2", "get-authorizer", "--api-id", weekly.API_ID,
                                   "--authorizer-id", upload["AuthorizerId"])
        require(authorizer.get("AuthorizerType") == "JWT"
                and authorizer.get("JwtConfiguration", {}).get("Issuer") == f"https://cognito-idp.{weekly.REGION}.amazonaws.com/{POOL}"
                and authorizer.get("JwtConfiguration", {}).get("Audience") == [WEB_CLIENT]
                and authorizer.get("IdentitySource") == ["$request.header.Authorization"],
                "The existing JWT authorizer is not bound to the expected Cognito pool.")
        stage = self.aws.call("apigatewayv2", "get-stage", "--api-id", weekly.API_ID, "--stage-name", "$default")
        require(stage.get("AutoDeploy") is True, "The existing API stage must already auto-deploy routes.")
        return {"security": security, "exists": bool(accounts),
                "integration": {key: deepcopy(integration.get(key)) for key in
                                ("IntegrationId", "IntegrationUri", "IntegrationType", "IntegrationMethod", "PayloadFormatVersion", "CredentialsArn", "RequestParameters")},
                "authorizer": {key: deepcopy(authorizer.get(key)) for key in ("AuthorizerType", "JwtConfiguration", "IdentitySource")}}

    def preflight_preview(self, email: str) -> dict[str, Any]:
        require(self.account == ACCOUNT, "This helper is restricted to the existing StrokeSense AWS account.")
        api, reconcile = super().preflight()
        self.verify_policy(True)
        principal = self.resolve_principal(email)
        variables = weekly.environment_of(api)
        require(variables.get("PREMIUM_CPU_PREVIEW_SUBS", "") in ("", principal),
                "The API already contains another preview grant; this helper will not overwrite it.")
        require(variables.get("PREMIUM_CPU_PREVIEW_ENABLED", "false") != "true"
                or variables.get("PREMIUM_CPU_PREVIEW_SUBS") == principal,
                "An enabled preview must already refer to the single requested account.")
        repositories = self.aws.call("ecr", "describe-repositories", "--registry-id", ACCOUNT,
                                     "--repository-names", REPOSITORY).get("repositories", [])
        require(len(repositories) == 1 and repositories[0].get("repositoryUri") == REPOSITORY_URI
                and repositories[0].get("registryId") == ACCOUNT and repositories[0].get("repositoryName") == REPOSITORY,
                "The existing CPU ECR repository does not match the expected account.")
        template = self.definition(variables["CPU_BATCH_JOB_DEFINITION"])
        self.definition(weekly.environment_of(reconcile)["CPU_BATCH_JOB_DEFINITION"])
        original_policy, preview_policy = self.policies()
        return {"api": api, "reconcile": reconcile, "principal": principal, "capacity": self.capacity(),
                "definition": template, "original_policy": original_policy, "preview_policy": preview_policy,
                "routing": self.routing()}

    @staticmethod
    def summary(plan: dict[str, Any], commit: str) -> dict[str, Any]:
        return {"status": "READY_TO_DEPLOY_PREVIEW", "changes_made": False, "account": ACCOUNT,
                "region": weekly.REGION, "source_commit": commit, "image_tag": "preview-" + commit,
                "preview_account_verified": True, "preview_account_count": 1,
                "private_profile": {"vcpus": 4, "memory_mib": 8192, "threads": 4, "quota_tier": "free"},
                "free_allowance": {"policy_version": "weekly-v1", "limit_bytes": weekly.WEEKLY_BYTES,
                                   "period_seconds": weekly.PERIOD_SECONDS, "max_video_bytes": weekly.MAX_VIDEO_BYTES},
                "existing_max_vcpus": plan["capacity"]["max_vcpus"], "cpu_queue": QUEUE,
                "cpu_repository": REPOSITORY_URI, "authenticated_account_route_exists": plan["routing"]["exists"],
                "preview_already_enabled": weekly.environment_of(plan["api"]).get("PREMIUM_CPU_PREVIEW_ENABLED") == "true",
                "paid_billing_enabled": False, "paid_cpu_enabled": False, "gpu_enabled": False,
                "local_build_and_benchmarks_required": True, "batch_jobs_submitted": 0}

    def unchanged(self, plan: dict[str, Any], email: str, *, api=None, reconcile=None,
                  policy=None, route_exists=None) -> dict[str, Any]:
        fresh = self.preflight_preview(email)
        require(weekly.settled_identity(fresh["api"]) == weekly.settled_identity(api or plan["api"])
                and weekly.settled_identity(fresh["reconcile"]) == weekly.settled_identity(reconcile or plan["reconcile"]),
                "A Lambda changed after preflight; no configuration was overwritten.")
        for key in ("principal", "capacity", "definition", "original_policy"):
            require(fresh[key] == plan[key], "An account, capacity, definition, or original policy changed after preflight.")
        expected_policy = plan["preview_policy"] if policy is None else policy
        require(fresh["preview_policy"] == expected_policy, "The narrow preview policy changed after preflight.")
        routing = dict(plan["routing"])
        if route_exists is not None:
            routing["exists"] = route_exists
        require(fresh["routing"] == routing, "The API route or authorizer changed after preflight.")
        return fresh

    def remote_image(self, tag: str, image_id: str) -> str | None:
        result = self.aws.call("ecr", "batch-get-image", "--registry-id", ACCOUNT,
                               "--repository-name", REPOSITORY, "--image-ids", "imageTag=" + tag)
        images, failures = result.get("images", []), result.get("failures", [])
        if not images and len(failures) == 1 and failures[0].get("failureCode") == "ImageNotFound":
            return None
        require(len(images) == 1 and not failures, "The reviewed ECR image could not be identified uniquely.")
        image = images[0]
        try:
            raw = image["imageManifest"]
            require(isinstance(raw, str) and 0 < len(raw.encode("utf-8")) <= 4 * 1024 * 1024,
                    "The ECR manifest could not be read safely.")
            manifest = json.loads(raw)
            digest = "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()
            require(image.get("registryId") == ACCOUNT and image.get("repositoryName") == REPOSITORY
                    and image.get("imageId", {}).get("imageDigest") == digest,
                    "The ECR tag does not contain the exact locally benchmarked image. It was not overwritten.")
            require(isinstance(manifest, dict) and manifest.get("schemaVersion") == 2
                    and manifest.get("mediaType") in IMAGE_MANIFEST_TYPES | IMAGE_INDEX_TYPES,
                    "The ECR image manifest uses an unsupported schema or media type.")
            if digest == image_id:
                # Docker Desktop's containerd image store reports a manifest or
                # index digest in Id, whereas classic Docker reports config.Id.
                require(native_image_manifest(manifest),
                        "The ECR native image manifest is unsupported or its Linux amd64 index is ambiguous. It was not overwritten.")
            else:
                config = manifest.get("config")
                require(manifest.get("mediaType") in IMAGE_MANIFEST_TYPES
                        and isinstance(config, dict) and config.get("digest") == image_id,
                        "The ECR tag does not contain the exact locally benchmarked image. It was not overwritten.")
            return digest
        except (ValueError, TypeError, KeyError) as exc:
            raise DeploymentError("The ECR manifest could not be verified against the benchmarked image.") from exc

    def publish_image(self, prepared: Prepared, local: LocalBuild) -> str:
        require(prepared.tag == "preview-" + prepared.commit
                and re.fullmatch(r"[0-9a-f]{40}", prepared.commit) is not None
                and re.fullmatch(r"sha256:[0-9a-f]{64}", prepared.image_id) is not None,
                "The prepared image must use a unique reviewed commit tag.")
        digest = self.remote_image(prepared.tag, prepared.image_id)
        if digest:
            return REPOSITORY_URI + "@" + digest
        authorization = self.aws.call("ecr", "get-authorization-token", "--registry-ids", ACCOUNT).get("authorizationData", [])
        require(len(authorization) == 1 and authorization[0].get("proxyEndpoint") == "https://" + REGISTRY,
                "ECR returned authorization for an unexpected registry.")
        try:
            username, password = base64.b64decode(authorization[0]["authorizationToken"], validate=True).decode("utf-8").split(":", 1)
            require(username == "AWS" and password and "\n" not in password and "\r" not in password,
                    "ECR authorization could not be used safely.")
        except (ValueError, TypeError, KeyError, UnicodeError) as exc:
            raise DeploymentError("ECR authorization could not be used safely.") from exc
        # Use Docker's normal credential store and context. The credential is
        # supplied only through stdin, never in an argument or emitted output.
        local.run(["docker", "login", "--username", "AWS", "--password-stdin", REGISTRY],
                  stage="ECR login", input_text=password + "\n")
        reference = REPOSITORY_URI + ":" + prepared.tag
        local.run(["docker", "tag", prepared.image_id, reference], stage="ECR image tagging")
        self.announce("Pushing the benchmarked image only to the existing CPU repository...")
        local.run(["docker", "push", reference], stage="CPU image push", timeout=3600)
        digest = self.remote_image(prepared.tag, prepared.image_id)
        require(digest is not None, "The pushed image was not confirmed in ECR. Keep the local image and rerun Check.")
        return REPOSITORY_URI + "@" + digest

    def ensure_definition(self, template: dict[str, Any], image: str) -> str:
        require(re.fullmatch(re.escape(REPOSITORY_URI) + r"@sha256:[0-9a-f]{64}", image) is not None,
                "Only a verified digest from the existing CPU repository may be registered.")
        desired = self.registration(template, image)
        if self.registration(template, template["containerProperties"]["image"]) == desired:
            return template["jobDefinitionArn"]
        active = self.aws.call("batch", "describe-job-definitions", "--job-definition-name", PREFIX + "-cpu",
                               "--status", "ACTIVE").get("jobDefinitions", [])
        matches = [item for item in active if definition_arn(item.get("jobDefinitionArn"))
                   and item.get("status") == "ACTIVE" and not (set(item) - REGISTER_FIELDS - DEFINITION_METADATA)
                   and isinstance(item.get("containerProperties"), dict)
                   and self.registration(item, item.get("containerProperties", {}).get("image")) == desired]
        if matches:
            arn = max(matches, key=lambda item: int(item["jobDefinitionArn"].rsplit(":", 1)[1]))["jobDefinitionArn"]
        else:
            with weekly.private_request(desired) as request:
                result = self.aws.call("batch", "register-job-definition", "--cli-input-json", "file://" + str(request))
            arn = result.get("jobDefinitionArn")
        observed = self.definition(arn)
        require(self.registration(observed, observed["containerProperties"]["image"]) == desired,
                "The registered CPU definition differs from the image-only change.")
        return arn

    def ensure_policy(self, plan: dict[str, Any], arn: str) -> dict[str, Any]:
        original, existing = self.policies()
        require(original == plan["original_policy"] and existing == plan["preview_policy"],
                "An API policy changed before the narrow grant; it was not overwritten.")
        desired = submit_policy(arn)
        if existing != desired:
            current_definition = weekly.environment_of(plan["api"])["CPU_BATCH_JOB_DEFINITION"]
            require(existing is None or current_definition not in existing["Statement"][0]["Resource"],
                    "The API still uses the worker authorized by the existing preview policy. This helper supports the initial rollout and same-image retries; a new worker needs a staged upgrade that retains the current definition until old API invocations drain. The existing policy was not changed.")
            with weekly.private_request({"RoleName": weekly.API_NAME, "PolicyName": POLICY_NAME,
                                         "PolicyDocument": json.dumps(desired, separators=(",", ":"))}) as request:
                self.aws.call("iam", "put-role-policy", "--cli-input-json", "file://" + str(request))
        original_after, after = self.policies()
        require(original_after == original and after == desired, "The narrow preview policy could not be verified.")
        return desired

    def ensure_route(self, plan: dict[str, Any]) -> None:
        require(self.routing() == plan["routing"], "The route template changed before route creation.")
        if not plan["routing"]["exists"]:
            payload = {"ApiId": weekly.API_ID, "RouteKey": "GET /account", **plan["routing"]["security"]}
            with weekly.private_request(payload) as request:
                self.aws.call("apigatewayv2", "create-route", "--cli-input-json", "file://" + str(request))
        expected = dict(plan["routing"], exists=True)
        require(self.routing() == expected, "The authenticated account route could not be verified.")

    def deploy_preview(self, plan: dict[str, Any], email: str, prepared: Prepared, local: LocalBuild) -> dict[str, Any]:
        require(weekly.package_hash(prepared.package, weekly.ROOT / "strokesense/aws_app") == prepared.package_digest,
                "The prepared Lambda package changed before deployment.")
        self.unchanged(plan, email)
        image = self.publish_image(prepared, local)
        self.unchanged(plan, email)
        arn = self.ensure_definition(plan["definition"], image)
        policy = self.ensure_policy(plan, arn)
        self.ensure_route(plan)
        self.unchanged(plan, email, policy=policy, route_exists=True)
        reconcile = self.update_code(plan["reconcile"], prepared.package, prepared.package_digest)
        require(weekly.settled_identity(self.config(weekly.API_NAME)) == weekly.settled_identity(plan["api"]),
                "The API changed while the reconciler was updating.")
        api = self.update_code(plan["api"], prepared.package, prepared.package_digest)
        self.unchanged(plan, email, api=api, reconcile=reconcile, policy=policy, route_exists=True)
        desired_definition = self.registration(plan["definition"], image)
        current_definition = self.definition(arn)
        require(self.registration(current_definition, current_definition["containerProperties"]["image"]) == desired_definition,
                "The replacement CPU definition changed before activation.")
        before = weekly.environment_of(api)
        desired = dict(before, CPU_BATCH_JOB_DEFINITION=arn, PREMIUM_CPU_PREVIEW_ENABLED="true",
                       PREMIUM_CPU_PREVIEW_SUBS=plan["principal"])
        if desired != before:
            self.announce("Enabling the private 4-CPU preview for the verified account; weekly allowance stays active...")
            receipt = self.aws.set_environment(weekly.API_NAME, api["RevisionId"], desired)
            api = self.wait_ready(weekly.API_NAME, prepared.package_digest, receipt.get("RevisionId"), api,
                                  expected_environment=desired)
        require(weekly.settled_identity(self.config(weekly.API_NAME)) == weekly.settled_identity(api)
                and weekly.settled_identity(self.config(weekly.RECONCILE_NAME)) == weekly.settled_identity(reconcile),
                "A Lambda changed after private-preview activation. Inspect current configuration before retrying.")
        require(self.policies() == (plan["original_policy"], policy)
                and self.routing() == dict(plan["routing"], exists=True)
                and self.capacity() == plan["capacity"] and self.resolve_principal(email) == plan["principal"],
                "A preview dependency changed after activation. Rerun Check before another deployment.")
        final_definition = self.definition(arn)
        require(self.registration(final_definition, final_definition["containerProperties"]["image"]) == desired_definition,
                "The replacement CPU definition could not be confirmed after activation.")
        free_policy = self.verify_policy(True)
        account_routes = [route for route in self.aws.call("apigatewayv2", "get-routes", "--api-id", weekly.API_ID).get("Items", [])
                          if route.get("RouteKey") == "GET /account"]
        require(len(account_routes) == 1 and re.fullmatch(r"[A-Za-z0-9]+", account_routes[0].get("RouteId", "")) is not None,
                "The authenticated account route ID could not be verified for Terraform reconciliation.")
        return {"status": "PRIVATE_PREVIEW_VERIFIED", "account": ACCOUNT, "region": weekly.REGION,
                "preview_account_count": 1, "preview_account_verified": True,
                "private_profile": {"vcpus": 4, "memory_mib": 8192, "threads": 4, "quota_tier": "free"},
                "free_allowance": free_policy, "paid_billing_enabled": False, "paid_cpu_enabled": False,
                "gpu_enabled": False, "user_balances_changed": False, "capacity_changed": False,
                "batch_jobs_submitted": 0, "source_commit": prepared.commit, "image": image,
                "job_definition": arn, "authenticated_account_route": "GET /account",
                "local_benchmarks": prepared.benchmarks,
                "terraform_reconciliation": {
                    "account_route_import_id": weekly.API_ID + "/" + account_routes[0]["RouteId"],
                    "preview_policy_import_id": weekly.API_NAME + ":" + POLICY_NAME,
                    "preview_policy_name": POLICY_NAME,
                }}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Check", "Deploy"), default="Check")
    parser.add_argument("--preview-email", required=True)
    parser.add_argument("--expected-account-id", default=ACCOUNT)
    parser.add_argument("--profile", default="strokesense-admin")
    parser.add_argument("--powershell-command", default="powershell.exe")
    args = parser.parse_args(argv)
    try:
        require(args.expected_account_id == ACCOUNT and args.profile.strip(),
                "Use the expected StrokeSense account and an existing nonempty AWS profile.")
        local = LocalBuild(args.powershell_command)
        commit = local.commit()
        rollout = PreviewRollout(PreviewAwsCli(args.profile), args.expected_account_id)
        plan = rollout.preflight_preview(args.preview_email)
        if args.mode == "Check":
            result = rollout.summary(plan, commit)
            result["local_artifacts"] = local.check_artifacts(commit)
        else:
            prepared = local.prepare(commit)
            result = rollout.deploy_preview(plan, args.preview_email, prepared, local)
        print(json.dumps(result, indent=2))
        return 0
    except (DeploymentError, KeyboardInterrupt) as exc:
        message = str(exc) if isinstance(exc, DeploymentError) else "The operator stopped the operation."
        print("Private preview stopped: " + message + " No automatic retry or rollback was attempted; rerun Check to inspect the current state.", file=sys.stderr)
        return 1
    except (KeyError, TypeError, ValueError, AttributeError, OSError) as exc:
        # Unexpected external shapes must not expose email, sub, paths, or an
        # environment dictionary in a traceback.
        print("Private preview stopped: An external response could not be validated safely. Rerun Check before retrying; no raw response was printed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
