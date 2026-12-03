"""Build, verify and activate the current CPU worker without changing API code.

The existing public demo retains independent jobs and bounded guest budgets. This
operator helper only upgrades the worker used by future jobs. It never submits
Batch work, changes account limits, or activates billing/preview/GPU features.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import sys

import deploy_guest_demo as guest
import deploy_premium_preview as preview
import deploy_weekly_allowance as base

POLICY_NAME = preview.PREFIX + "-sample-worker-submit"
POLICY_SID = "SubmitVerifiedSampleWorkerOnly"
# A bounded transition allowance, not a wildcard. Do not revoke old exact
# grants automatically: older API invocations may still be submitting jobs.
MAX_RETAINED_WORKER_REVISIONS = 8
REUSE_SAFE_PATHS = frozenset((
    "infra/aws/deploy_sample_worker.py",
    "infra/aws/test_deploy_sample_worker.py",
    # These static site files and tests are outside the worker Docker context.
    # Do not allow sample-media or build/deployment configuration changes here.
    "website-aws-dev/index.html",
    "website-aws-dev/demos/index.html",
    "website-aws-dev/assets/report-frame.js",
    "website-aws-dev/assets/guest-demo.js",
    "website-aws-dev/assets/aws-client.js",
    "website-aws-dev/tests/coaching-attribution.test.mjs",
))
REGISTRATION_METHODS = preview.PreviewRollout
require = guest.require


def scoped_policy(current_arn, new_arn, existing=None):
    """Retain exact previous permissions during the API revision transition."""
    require(preview.definition_arn(current_arn) and preview.definition_arn(new_arn),
            "Worker grants must reference exact revisions of the existing CPU family.")
    resources = {preview.QUEUE, current_arn, new_arn}
    if existing is not None:
        require(isinstance(existing, dict) and existing.get("Version") == "2012-10-17"
                and set(existing) == {"Version", "Statement"}
                and isinstance(existing.get("Statement"), list) and len(existing["Statement"]) == 1,
                "The existing sample-worker policy is not owned by this helper.")
        statement = existing["Statement"][0]
        require(isinstance(statement, dict) and set(statement) == {"Sid", "Effect", "Action", "Resource"}
                and statement["Sid"] == POLICY_SID and statement["Effect"] == "Allow"
                and statement["Action"] in ("batch:SubmitJob", ["batch:SubmitJob"])
                and isinstance(statement["Resource"], list) and preview.QUEUE in statement["Resource"]
                and all(r == preview.QUEUE or preview.definition_arn(r) for r in statement["Resource"]),
                "The existing sample-worker policy has unexpected permissions.")
        resources.update(statement["Resource"])
    require(len(resources) <= 1 + MAX_RETAINED_WORKER_REVISIONS,
            "Too many retained worker revisions; review the narrow grant before further upgrades.")
    return {"Version": "2012-10-17", "Statement": [
        {"Sid": POLICY_SID, "Effect": "Allow", "Action": "batch:SubmitJob",
         "Resource": sorted(resources)}]}


def verify_worker_source(local, requested=None):
    """Allow reuse of an ancestor image only after allowlisted helper/site changes.

    The original commit label, exact local image ID, benchmark, and ECR
    manifest verification still apply. Never relabel or rebuild an ancestor
    image from a newer checkout.
    """
    checkout = local.commit()
    if requested is None or requested == checkout:
        return checkout
    require(isinstance(requested, str) and re.fullmatch(r"[0-9a-f]{40}", requested),
            "Specify the full previously prepared worker source commit.")
    local.run(["git", "merge-base", "--is-ancestor", requested, checkout], stage="source check")
    changed = set(local.run(["git", "diff", "--no-renames", "--name-only", requested, checkout, "--"],
                            stage="source check").splitlines())
    require(changed <= REUSE_SAFE_PATHS,
            "Worker source or other rollout inputs changed; prepare a new image from HEAD.")
    return requested


def worker_environment(before, new_arn):
    require(preview.definition_arn(new_arn), "The replacement definition is outside the existing CPU family.")
    return {**before, "CPU_BATCH_JOB_DEFINITION": new_arn}


class WorkerRollout(guest.GuestRollout):
    definition = REGISTRATION_METHODS.definition
    registration = staticmethod(REGISTRATION_METHODS.registration)
    remote_image = REGISTRATION_METHODS.remote_image
    publish_image = REGISTRATION_METHODS.publish_image
    ensure_definition = REGISTRATION_METHODS.ensure_definition

    def current_policy(self):
        names = self.aws.call("iam", "list-role-policies", "--role-name", base.API_NAME).get("PolicyNames", [])
        if POLICY_NAME not in names:
            return None
        result = self.aws.call("iam", "get-role-policy", "--role-name", base.API_NAME, "--policy-name", POLICY_NAME)
        require(result.get("RoleName") == base.API_NAME and result.get("PolicyName") == POLICY_NAME,
                "The sample-worker grant was returned for an unexpected role.")
        return preview.policy_document(result.get("PolicyDocument"))

    def snapshot(self):
        config, routes, target, stage = self.preflight()
        env = base.environment_of(config)
        require(env.get("CPU_BATCH_JOB_QUEUE") == preview.QUEUE
                and preview.definition_arn(env.get("CPU_BATCH_JOB_DEFINITION")),
                "The existing API worker binding is outside the approved CPU family.")
        require(all(k in routes for k in guest.ROUTES), "Deploy the public guest API before changing its worker.")
        queue = self.aws.call("batch", "describe-job-queues", "--job-queues", preview.QUEUE).get("jobQueues", [])
        require(len(queue) == 1 and queue[0].get("jobQueueArn") == preview.QUEUE
                and queue[0].get("state") == "ENABLED" and queue[0].get("status") == "VALID",
                "The existing CPU queue is not ready; this helper will not change it.")
        definition = self.definition(env["CPU_BATCH_JOB_DEFINITION"])
        policy = self.current_policy()
        scoped_policy(definition["jobDefinitionArn"], definition["jobDefinitionArn"], policy)
        health = self.health()
        allowance = health.get("free_allowance", {})
        admission = health.get("analysis_admission", {})
        require(allowance.get("policy_version") == "per-video-v1"
                and allowance.get("max_video_bytes") == 100_000_000
                and admission.get("daily_limit") == 15 and admission.get("monthly_limit") == 50,
                "Public health does not confirm the existing per-video and account limits.")
        return {"api": config, "routes": routes, "target": target,
                "stage": stage, "definition": definition, "policy": policy}

    def activate(self, before, prepared, local):
        # No cloud writes until the locally prepared image has passed actual
        # Qwen inference, full report validation, and full-sample reuse checks.
        current = self.snapshot()
        require(base.settled_identity(current["api"]) == base.settled_identity(before["api"])
                and all(current[k] == before[k] for k in ("routes", "target", "definition", "policy")),
                "The API, worker or route changed during the local benchmark. Rerun Check.")
        require(verify_worker_source(local, prepared.commit) == prepared.commit,
                "The checkout changed during local preparation.")
        image = self.publish_image(prepared, local)
        old_arn = before["definition"]["jobDefinitionArn"]
        new_arn = self.ensure_definition(before["definition"], image)
        require(base.settled_identity(self.config(base.API_NAME)) == base.settled_identity(before["api"]),
                "The API changed during the image push. Rerun Check.")
        require(self.current_policy() == before["policy"], "The worker grant changed concurrently; stop.")
        desired_policy = scoped_policy(old_arn, new_arn, before["policy"])
        if desired_policy != before["policy"]:
            with base.private_request({"RoleName": base.API_NAME, "PolicyName": POLICY_NAME,
                                       "PolicyDocument": json.dumps(desired_policy, separators=(",", ":"))}) as request:
                self.aws.call("iam", "put-role-policy", "--cli-input-json", "file://" + str(request))
        require(self.current_policy() == desired_policy, "The narrow worker grant could not be verified.")
        # Retain previous exact revisions so in-flight old API invocations
        # do not lose permission. No existing policy is removed or replaced.
        api = self.config(base.API_NAME)
        require(base.settled_identity(api) == base.settled_identity(before["api"]),
                "The API changed before activation. Rerun Check.")
        desired = worker_environment(base.environment_of(api), new_arn)
        if desired != base.environment_of(api):
            receipt = self.aws.set_environment(base.API_NAME, api["RevisionId"], desired)
            api = self.wait_ready(base.API_NAME, api["CodeSha256"], receipt.get("RevisionId"),
                                  api, expected_environment=desired)
        require(base.environment_of(api) == desired and api["CodeSha256"] == before["api"]["CodeSha256"],
                "The new binding did not preserve the existing API.")
        verified = self.snapshot()
        require(verified["definition"]["jobDefinitionArn"] == new_arn
                and verified["routes"] == before["routes"]
                and base.settled_identity(verified["api"]) == base.settled_identity(api),
                "The live worker binding or protected routes could not be verified.")
        return {"status": "SAMPLE_WORKER_DEPLOYED", "source_commit": prepared.commit,
                "worker_image": image, "job_definition": new_arn,
                "local_verification": prepared.benchmarks,
                "prepared_sample_seconds": 20, "live_pose_frames": 0,
                "guest_status": self.verify_public_route(),
                "batch_jobs_submitted": 0, "account_limits_changed": False,
                "existing_results_unchanged": True,
                "api_code_changed": False, "worker_submit_policy": POLICY_NAME}


def prepare_worker(local, commit):
    require(verify_worker_source(local, commit) == commit
            and preview.sha256(preview.SAMPLE) == preview.SAMPLE_SHA256,
            "The reviewed source or fixed sample changed.")
    require(local.run(["docker", "info", "--format", "{{.OSType}}"], stage="Docker check").strip() == "linux",
            "Start Docker Desktop in Linux-container mode.")
    # Reuse the reviewed commit-specific worker tag and manifest verification
    # from the existing deployment helper. No preview entitlement is changed.
    tag = "preview-" + commit
    name = "strokesense-aws-cpu:" + tag
    exists = local.run(["docker", "image", "ls", "--quiet", "--no-trunc", "--filter", "reference=" + name],
                       stage="image lookup").strip()
    if not exists:
        require(local.commit() == commit,
                "Previously prepared local image is missing. Omit --reuse-worker-commit to build a new image.")
        print("Building CPU worker and precomputing the complete 20-second demo locally...", flush=True)
        src = base.ROOT / "strokesense"
        local.run(["docker", "build", "--platform", "linux/amd64", "--provenance=false",
                   "--build-context", "sample_media=" + str(preview.SAMPLE.parent),
                   "--label", "org.opencontainers.image.revision=" + commit,
                   "-f", str(src / "Dockerfile.aws-cpu"), "-t", name, str(src)],
                  stage="CPU image build", timeout=3600)
    image = local.inspect_image(name, commit)
    print("Verifying the real 20-second sample locally (2 CPUs, no AWS)...", flush=True)
    output = local.run([local.powershell, "-NoProfile", "-NonInteractive", "-File",
                        str(Path(__file__).with_name("benchmark-cpu-worker.ps1")),
                        "-VideoPath", str(preview.SAMPLE), "-ImageTag", image, "-Tier", "free", "-SkipBuild"],
                       stage="CPU benchmark", timeout=3600)
    elapsed = re.search(r"^Elapsed seconds: ([0-9]+(?:[.,][0-9]+)?)\s*$", output, re.MULTILINE)
    strokes = re.search(r"^Usable strokes: ([0-9]+)\s*$", output, re.MULTILINE)
    require("CPU container benchmark PASSED." in output
            and "Full 20-second prepared demo verified; zero live pose frames." in output
            and "Qwen coaching verified." in output
            and "Prepared Qwen coaching verified: six cached rowers, two live rowers and live crew summary." in output
            and elapsed and strokes and int(strokes.group(1)) > 0,
            "The local sample did not verify the full 20-second prepared demo and real Qwen coaching. No image was published.")
    require(verify_worker_source(local, commit) == commit
            and local.inspect_image(name, commit) == image,
            "The image or source changed after verification.")
    return preview.Prepared(commit, tag, image, Path("."), "",
                            {"elapsed_seconds": float(elapsed.group(1).replace(",", ".")),
                             "usable_strokes": int(strokes.group(1)),
                             "prepared_sampled_frames": 200, "live_pose_frames": 0,
                             "verified_presentation_assets_reused": True,
                             "verified_qwen_coaching": True,
                             "prepared_coaching_rowers": 6, "live_coaching_rowers": 2,
                             "live_crew_summary": True,
                             "local_processing_target_seconds": 25,
                             "local_target_met": float(elapsed.group(1).replace(",", ".")) <= 25,
                             "verified_full_clip_report": True})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Check", "Prepare", "Deploy"), default="Check")
    parser.add_argument("--profile", default="strokesense-admin")
    parser.add_argument("--powershell-command", default="powershell.exe")
    parser.add_argument("--reuse-worker-commit",
                        help="Reuse a locally prepared ancestor image after allowlisted helper/site edits; requires the full original commit")
    args = parser.parse_args(argv)
    try:
        local = preview.LocalBuild(args.powershell_command)
        commit = verify_worker_source(local, args.reuse_worker_commit)
        if args.mode == "Prepare":
            prepared = prepare_worker(local, commit)
            print(json.dumps({"status": "SAMPLE_WORKER_PREPARED", "source_commit": commit,
                              "local_image": prepared.image_id, "local_verification": prepared.benchmarks,
                              "prepared_sample_seconds": 20, "live_pose_frames": 0,
                              "aws_changes_made": False, "batch_jobs_submitted": 0}, indent=2))
            return 0
        rollout = WorkerRollout(preview.PreviewAwsCli(args.profile), guest.ACCOUNT)
        before = rollout.snapshot()
        if args.mode == "Check":
            result = {"status": "READY_TO_DEPLOY_SAMPLE_WORKER", "source_commit": commit,
                      "current_job_definition": before["definition"]["jobDefinitionArn"],
                      "batch_jobs_submitted": 0}
        else:
            result = rollout.activate(before, prepare_worker(local, commit), local)
        print(json.dumps(result, indent=2))
        return 0
    except (base.DeploymentError, OSError, ValueError, KeyError, TypeError) as exc:
        print("Deployment stopped: " + (str(exc) if isinstance(exc, base.DeploymentError)
              else "Verify the existing account, checkout, Docker image and worker settings."), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
