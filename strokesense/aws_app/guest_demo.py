"""Independent anonymous analyses of one server-owned public sample.

A random 256-bit browser token identifies a job without login. Only derived
identifiers are stored. Atomic global guest budgets bound new job attempts
before S3 or Batch writes; authenticated account quotas remain independent.
"""
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re

from .core import (ApiError, FREE_PER_VIDEO_POLICY, UPLOAD_TTL_SECONDS,
                   _is_conditional, _item, _n, _s, _user_hash, _utc_now)

OWNER_PREFIX = "__strokesense_public_sample__/"
SAMPLE_VERSION = "rowing-20s-v1"
GUEST_MODE = "per-visitor-v1"
TOKEN_HEADER = "x-strokesense-demo-token"
GUEST_DAILY_LIMIT = 50
GUEST_MONTHLY_LIMIT = 250
SAMPLE_BYTES = 7_773_815
SAMPLE_SHA = "05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b"
SAMPLE_PATH = Path(__file__).with_name("public_sample.mp4")
# Longer than the API Lambda timeout (25 s), so retries never race the first copy.
STALLED_UPLOAD_GRACE_SECONDS = 60


def _identity(token):
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
        raise ApiError(400, "invalid_guest_session", "Open the analyzer to start a valid demo session")
    owner = OWNER_PREFIX + GUEST_MODE + "/" + hashlib.sha256(("owner/" + token).encode("ascii")).hexdigest()
    job_id = hashlib.sha256(("job/" + GUEST_MODE + "/" + token).encode("ascii")).hexdigest()[:32]
    return owner, job_id


def _keys(owner, job_id):
    owner_hash = _user_hash(owner)
    return (f"uploads/{owner_hash}/{job_id}/original.mp4",
            f"reports/free/{owner_hash}/{job_id}/report.json")


def _record(service, owner, job_id):
    try:
        record = service._record(job_id, owner)
    except ApiError as exc:
        if exc.status == 404:
            return None
        raise
    source, report = _keys(owner, job_id)
    if (record.get("guest_sample_version") != SAMPLE_VERSION
            or record.get("guest_mode") != GUEST_MODE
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


def _reserve_guest(service, record):
    """Atomic unique-job reservation and two global attempt counters.

    A repeated token cannot charge twice. Changing tokens cannot bypass
    the shared budget. Failed or ambiguous submissions never refund slots.
    """
    utc = datetime.fromtimestamp(service._now(), timezone.utc)
    actions = []
    for period, limit in (("day/" + utc.strftime("%Y-%m-%d"), GUEST_DAILY_LIMIT),
                          ("month/" + utc.strftime("%Y-%m"), GUEST_MONTHLY_LIMIT)):
        actions.append({"Update": {
            "TableName": service.cfg.users_table,
            "Key": {"user_id": _s("__strokesense_guest_demo_admissions__/" + period)},
            "UpdateExpression": "SET #count = if_not_exists(#count, :zero) + :one, updated_at = :updated",
            "ConditionExpression": "attribute_not_exists(#count) OR #count < :limit",
            "ExpressionAttributeNames": {"#count": "guest_job_count"},
            "ExpressionAttributeValues": {":zero": _n(0), ":one": _n(1), ":limit": _n(limit), ":updated": _s(_utc_now())},
        }})
    actions.append({"Put": {
        "TableName": service.cfg.jobs_table, "Item": _item(record),
        "ConditionExpression": "attribute_not_exists(job_id)",
    }})
    service.ddb.transact_write_items(TransactItems=actions)


def _view(service, owner, job_id):
    response = {"sample": SAMPLE_VERSION, "mode": GUEST_MODE, "status": "ready"}
    record = _record(service, owner, job_id)
    if record is None:
        return response
    state = record.get("status")
    if state == "submitted":
        state = service.job_status(owner, job_id)["status"]
    response.update(job_id=job_id, status=state)
    if state == "succeeded":
        try:
            report = service.report_url(owner, job_id)
            media = service.report_artifacts(owner, job_id)
        except ApiError as exc:
            if exc.status == 410:
                response["status"] = "expired"
                return response
            raise
        response["report_url"] = report["download_url"]
        response["video_url"] = media.get("video_url")
    return response


def _stalled_upload(service, record):
    """An "uploading" guest job no in-flight request can still be finishing.

    The API Lambda times out well inside the grace period, so a retry never
    overlaps the request that reserved the job. Expired jobs are left to the
    reconciler, which aborts them.
    """
    expires = record.get("expires_at")
    if record.get("status") != "uploading" or type(expires) is not int:
        return False
    now = service._now()
    return expires - UPLOAD_TTL_SECONDS + STALLED_UPLOAD_GRACE_SECONDS <= now < expires


def _store_sample(service, owner, job_id, data=None):
    """Copy the fixed sample and mark the reserved job uploaded; safe to repeat."""
    data = _sample_bytes() if data is None else data
    source, _report = _keys(owner, job_id)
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
                ":video_expiry": _n(service._now() + service.cfg.raw_upload_ttl_seconds),
                ":uid": _s(owner), ":uploading": _s("uploading"),
            })
    except Exception as exc:
        if _is_conditional(exc):
            return  # A concurrent request for this token already finished it.
        raise ApiError(503, "guest_demo_unavailable", "Your demo is being prepared; check again shortly") from None


def sample_demo(service, *, token=None, start=False):
    if not _enabled(service):
        raise ApiError(503, "guest_demo_unavailable", "The free sample is temporarily unavailable")
    if token is None and not start:
        # Capability/health check only. Never return a prior visitor's result.
        return {"sample": SAMPLE_VERSION, "mode": GUEST_MODE, "status": "ready",
                "daily_limit": GUEST_DAILY_LIMIT, "monthly_limit": GUEST_MONTHLY_LIMIT}
    owner, job_id = _identity(token)
    record = _record(service, owner, job_id)
    if not start:
        return _view(service, owner, job_id)
    data = None
    if record is None:
        # Verify the bundled sample before spending a shared guest slot.
        data = _sample_bytes()
        source, report = _keys(owner, job_id)
        now = service._now()
        stamp = _utc_now()
        record = {
            "job_id": job_id, "user_id": owner, "created_at": stamp,
            "updated_at": stamp, "status": "uploading", "tier": "free",
            "compute_mode": "standard", "size_bytes": SAMPLE_BYTES,
            "content_type": "video/mp4", "s3_key": source,
            "expires_at": now + UPLOAD_TTL_SECONDS, "part_count": 1,
            "report_key": report, "filename": "Public rowing sample",
            "allow_admin_review": False, "admin_review_decided_at": stamp,
            "free_quota_policy": FREE_PER_VIDEO_POLICY,
            "guest_sample_version": SAMPLE_VERSION, "guest_mode": GUEST_MODE,
            "guest_sample_sha256": SAMPLE_SHA,
        }
        try:
            _reserve_guest(service, record)
        except Exception as exc:
            if not _is_conditional(exc):
                raise
            if _record(service, owner, job_id) is not None:
                return _view(service, owner, job_id)
            raise ApiError(429, "guest_demo_limit_reached",
                           "The free demo has reached its daily or monthly limit. Please try again later.") from None
    if data is not None or _stalled_upload(service, record):
        # Also resumes a run whose earlier copy or state update failed after
        # its slot was reserved. Without this the visitor would poll an
        # "uploading" job until the reconciler aborted it about an hour later.
        _store_sample(service, owner, job_id, data)
        record = _record(service, owner, job_id)
    if record and record["status"] == "uploaded":
        # Existing atomic uploaded -> submitting transition prevents duplicate
        # Batch submissions. Never resubmit a failed/ambiguous attempt.
        try:
            service.submit_analysis(owner, {"video_id": job_id})
        except ApiError as exc:
            if exc.code != "invalid_state":
                raise
    return _view(service, owner, job_id)
