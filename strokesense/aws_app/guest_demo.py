"""Anonymous access to the one fixed, public sample, never to personal media.

One conditional job creation per UTC day bounds anonymous Batch submissions.
Every visitor shares that day's job and output. No browser-provided video,
owner, identifier, key, compute tier, filename or retry counter is accepted.
"""
from datetime import datetime, timezone
import hashlib
from pathlib import Path

from .core import (ApiError, FREE_PER_VIDEO_POLICY, UPLOAD_TTL_SECONDS,
                   _is_conditional, _n, _s, _user_hash, _utc_now)

OWNER = "__strokesense_public_sample__/rowing-20s-v1"
SAMPLE_VERSION = "rowing-20s-v1"
SAMPLE_BYTES = 7_773_815
SAMPLE_SHA = "05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b"
SAMPLE_PATH = Path(__file__).with_name("public_sample.mp4")


def _day_and_job(service):
    day = datetime.fromtimestamp(service._now(), timezone.utc).strftime("%Y-%m-%d")
    job_id = hashlib.sha256((OWNER + "/" + day).encode("ascii")).hexdigest()[:32]
    return day, job_id


def _keys(job_id):
    owner_hash = _user_hash(OWNER)
    return (f"uploads/{owner_hash}/{job_id}/original.mp4",
            f"reports/free/{owner_hash}/{job_id}/report.json")


def _record(service, day, job_id):
    try:
        record = service._record(job_id, OWNER)
    except ApiError as exc:
        if exc.status == 404:
            return None
        raise
    source, report = _keys(job_id)
    if (record.get("guest_sample_version") != SAMPLE_VERSION
            or record.get("guest_sample_day") != day
            or record.get("guest_sample_sha256") != SAMPLE_SHA
            or record.get("s3_key") != source or record.get("report_key") != report
            or record.get("tier") != "free" or record.get("compute_mode") != "standard"
            or record.get("size_bytes") != SAMPLE_BYTES
            or record.get("allow_admin_review") is not False):
        raise ApiError(503, "guest_demo_unavailable", "The free sample is temporarily unavailable")
    return record


def _enabled(service):
    return (service.cfg.free_allowance_mode == "per_video"
            and bool(service.cfg.batch_queue and service.cfg.batch_definition and service.batch)
            and SAMPLE_BYTES <= service.cfg.free_video_bytes
            and SAMPLE_PATH.is_file() and SAMPLE_PATH.stat().st_size == SAMPLE_BYTES)


def _sample_bytes():
    try:
        data = SAMPLE_PATH.read_bytes()
    except OSError:
        raise ApiError(503, "guest_demo_unavailable", "The free sample is temporarily unavailable") from None
    if len(data) != SAMPLE_BYTES or hashlib.sha256(data).hexdigest() != SAMPLE_SHA:
        raise ApiError(503, "guest_demo_unavailable", "The free sample is temporarily unavailable")
    return data


def _view(service, day, job_id):
    record = _record(service, day, job_id)
    if record is None:
        return {"sample": SAMPLE_VERSION, "status": "ready"}
    state = record.get("status")
    if state == "submitted":
        state = service.job_status(OWNER, job_id)["status"]
    response = {"sample": SAMPLE_VERSION, "job_id": job_id, "status": state}
    if state == "succeeded":
        # Use the existing ownership, expiry and artifact-manifest checks.
        report = service.report_url(OWNER, job_id)
        media = service.report_artifacts(OWNER, job_id)
        response["report_url"] = report["download_url"]
        response["video_url"] = media.get("video_url")
    return response


def sample_demo(service, *, start=False):
    if not _enabled(service):
        raise ApiError(503, "guest_demo_unavailable", "The free sample is temporarily unavailable")
    day, job_id = _day_and_job(service)
    record = _record(service, day, job_id)
    if not start:
        return _view(service, day, job_id)
    if record is None:
        # Validate the server-owned bytes before reserving a job. The unique
        # conditional Put is the shared daily admission lock; only its winner
        # can upload the fixed sample. No client can replace those bytes.
        data = _sample_bytes()
        source, report = _keys(job_id)
        now = service._now()
        stamp = _utc_now()
        record = {
            "job_id": job_id, "user_id": OWNER, "created_at": stamp,
            "updated_at": stamp, "status": "uploading", "tier": "free",
            "compute_mode": "standard", "size_bytes": SAMPLE_BYTES,
            "content_type": "video/mp4", "s3_key": source,
            "expires_at": now + UPLOAD_TTL_SECONDS, "part_count": 1,
            "report_key": report, "filename": "Public rowing sample",
            "allow_admin_review": False, "admin_review_decided_at": stamp,
            "free_quota_policy": FREE_PER_VIDEO_POLICY,
            "guest_sample_version": SAMPLE_VERSION, "guest_sample_day": day,
            "guest_sample_sha256": SAMPLE_SHA,
        }
        try:
            service._quota_transaction(record, "reserve")
        except Exception as exc:
            if not _is_conditional(exc):
                raise
            # A concurrent request won. Never open a second upload.
            return _view(service, day, job_id)
        try:
            service.s3.put_object(Bucket=service.cfg.bucket, Key=source, Body=data,
                                  ContentType="video/mp4", ServerSideEncryption="AES256")
            service.ddb.update_item(
                TableName=service.cfg.jobs_table, Key={"job_id": _s(job_id)},
                UpdateExpression="SET #state = :uploaded, updated_at = :updated, uploaded_at = :updated, video_expires_at = :video_expiry",
                ConditionExpression="user_id = :uid AND #state = :uploading",
                ExpressionAttributeNames={"#state": "status"},
                ExpressionAttributeValues={
                    ":uploaded": _s("uploaded"), ":updated": _s(_utc_now()),
                    ":video_expiry": _n(now + service.cfg.raw_upload_ttl_seconds),
                    ":uid": _s(OWNER), ":uploading": _s("uploading"),
                })
        except Exception:
            # Leave an unconfirmed reservation to the existing reconciler.
            # Never retry a potentially in-flight write or submit a new job.
            raise ApiError(503, "guest_demo_unavailable", "The sample is being prepared; check again shortly") from None
        record = _record(service, day, job_id)
    if record and record["status"] == "uploaded":
        # Existing atomic uploaded -> submitting transition prevents duplicate
        # Batch jobs even if another visitor races this request. Ambiguous
        # submissions remain held for review; no same-day retry is admitted.
        try:
            service.submit_analysis(OWNER, {"video_id": job_id})
        except ApiError as exc:
            if exc.code != "invalid_state":
                raise
    return _view(service, day, job_id)
