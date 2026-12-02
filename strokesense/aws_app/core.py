"""AWS upload, quota, and analysis state management.

All state and quota transitions use conditional DynamoDB transactions. Free
per-video uploads have no aggregate byte ledger; individual submission counters
are charged atomically before Batch submission. Retained lifetime/weekly jobs
and paid credits still settle the policy reserved at upload creation. Paid
credits remain disabled until billing is explicitly configured.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from . import artifacts
from .compute import FREE_CPU_PROFILE, PAID_CPU_PROFILE, profile_for_analysis


FREE_BYTES = 300_000_000
FREE_WEEK_SECONDS = 7 * 24 * 60 * 60
FREE_WEEKLY_POLICY = "weekly-v1"
FREE_PER_VIDEO_POLICY = "per-video-v1"
FREE_VIDEO_BYTES = FREE_CPU_PROFILE.max_video_bytes
PAID_VIDEO_BYTES = PAID_CPU_PROFILE.max_video_bytes
PART_BYTES = 8 * 1024 * 1024
UPLOAD_TTL_SECONDS = 60 * 60
PRESIGN_TTL_SECONDS = 15 * 60
FREE_REPORT_TTL_SECONDS = 72 * 60 * 60
PAID_REPORT_TTL_SECONDS = 30 * 24 * 60 * 60
CONTENT_TYPES = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm"}
ETAG_RE = re.compile(r'^[^\x00-\x1f\x7f]{1,256}$')
LOGGER = logging.getLogger(__name__)
TERMINAL_RECORD_GRACE_SECONDS = 7 * 24 * 60 * 60
# These counts apply separately to each authenticated account. Keep the legacy
# constant/settings/environment names so an API-only rollout can preserve the
# existing configuration. Every attempted Batch submission consumes one slot,
# including failed/ambiguous submissions, because a network error does not
# prove AWS declined to start the job. Upload-byte allowance is independent.
DEFAULT_CPU_GLOBAL_DAILY_LIMIT = 15
DEFAULT_CPU_GLOBAL_MONTHLY_LIMIT = 50
ANALYSIS_ADMISSION_POLICY = "account-v1"
ANALYSIS_ADMISSION_SCOPE = "account"
DEFAULT_RAW_UPLOAD_TTL_SECONDS = 7 * 24 * 60 * 60
MAX_FILENAME_CHARS = 128


class ApiError(Exception):
    """A safe, structured HTTP error (never contains AWS internals)."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _positive_int(value: Any, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ApiError(400, "invalid_request", f"{label} must be a positive integer")
    return value


def aws_error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", ""))
    return ""


def _is_conditional(exc: Exception) -> bool:
    code = aws_error_code(exc)
    if code == "ConditionalCheckFailedException":
        return True
    if code == "TransactionCanceledException":
        response = getattr(exc, "response", {})
        return any(reason.get("Code") == "ConditionalCheckFailed" for reason in response.get("CancellationReasons", []))
    return False


def _s(value: Any) -> dict[str, str]:
    return {"S": str(value)}


def _n(value: int) -> dict[str, str]:
    return {"N": str(int(value))}


def _item(data: dict[str, Any]) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for key, value in data.items():
        if isinstance(value, bool):
            result[key] = {"BOOL": value}  # type: ignore[assignment]
        elif isinstance(value, int):
            result[key] = _n(value)
        elif value is not None:
            result[key] = _s(value)
    return result


def _decode(data: dict[str, Any]) -> dict[str, Any]:
    decoded: dict[str, Any] = {}
    for key, value in data.items():
        if "S" in value:
            decoded[key] = value["S"]
        elif "N" in value:
            decoded[key] = int(value["N"])
        elif "BOOL" in value:
            decoded[key] = bool(value["BOOL"])
    return decoded


def _user_hash(user_id: str) -> str:
    return hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:24]


def _account_admission_key(user_id: str, period: str) -> str:
    # The ID comes from the verified Gateway subject / owned job record. Never
    # use a filename, email, query parameter or client-supplied account key.
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    return f"__strokesense_cpu_admissions__/account/{digest}/{period}"


def _object_created_epoch(head: Any) -> int | None:
    """S3 LastModified as epoch seconds, or None when it is absent or unusable.

    S3 lifecycle expiration counts from this time (for a multipart object, from
    when the upload was initiated), not from when the API settles a job.
    """
    modified = head.get("LastModified") if isinstance(head, dict) else None
    if not isinstance(modified, datetime) or modified.tzinfo is None:
        return None
    return int(modified.timestamp())


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_filename(value: Any) -> str:
    """Store only a display label, never an untrusted client-side path."""
    if value is None:
        return "Rowing video"
    if not isinstance(value, str):
        raise ApiError(400, "invalid_filename", "File name must be text")
    name = unicodedata.normalize("NFKC", value.replace("\\", "/").split("/")[-1]).strip()
    name = "".join(char for char in name if not unicodedata.category(char).startswith("C"))
    if not name or len(name) > MAX_FILENAME_CHARS or name in (".", ".."):
        raise ApiError(400, "invalid_filename", "Choose a file name of up to 128 visible characters")
    return name


@dataclass(frozen=True)
class Settings:
    bucket: str
    users_table: str
    jobs_table: str
    batch_queue: str = ""
    batch_definition: str = ""
    cpu_global_daily_limit: int = DEFAULT_CPU_GLOBAL_DAILY_LIMIT
    cpu_global_monthly_limit: int = DEFAULT_CPU_GLOBAL_MONTHLY_LIMIT
    paid_billing_enabled: bool = False
    free_lifetime_bytes: int = FREE_BYTES
    free_video_bytes: int = FREE_VIDEO_BYTES
    paid_video_bytes: int = PAID_VIDEO_BYTES
    free_report_ttl: int = FREE_REPORT_TTL_SECONDS
    paid_report_ttl: int = PAID_REPORT_TTL_SECONDS
    raw_upload_ttl_seconds: int = DEFAULT_RAW_UPLOAD_TTL_SECONDS
    admin_audit_table: str = ""
    terminal_record_grace_seconds: int = TERMINAL_RECORD_GRACE_SECONDS
    free_allowance_mode: str = "lifetime"
    free_weekly_bytes: int = FREE_BYTES
    paid_cpu_enabled: bool = False
    premium_cpu_preview_enabled: bool = False
    premium_cpu_preview_subs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.free_allowance_mode not in {"lifetime", "weekly", "per_video"}:
            raise ApiError(503, "invalid_allowance_configuration", "The upload allowance is not configured correctly")
        # Retain exact legacy configuration for jobs that already reserved
        # bytes. Selecting per_video removes the aggregate cap explicitly;
        # a mistyped legacy limit must not silently select a different policy.
        if type(self.free_weekly_bytes) is not int or self.free_weekly_bytes != FREE_BYTES:
            raise ApiError(503, "invalid_allowance_configuration", "The weekly upload allowance must be 300000000 bytes")
        if (type(self.free_lifetime_bytes) is not int or self.free_lifetime_bytes <= 0
                or type(self.free_video_bytes) is not int or self.free_video_bytes <= 0):
            raise ApiError(503, "invalid_allowance_configuration", "The upload allowance is not configured correctly")
        if self.free_allowance_mode == "per_video" and self.free_video_bytes != FREE_VIDEO_BYTES:
            raise ApiError(503, "invalid_allowance_configuration", "The free video limit must be 100000000 bytes")
        if (type(self.premium_cpu_preview_enabled) is not bool
                or not isinstance(self.premium_cpu_preview_subs, tuple)
                or len(self.premium_cpu_preview_subs) > 5
                or any(not isinstance(sub, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sub)
                       for sub in self.premium_cpu_preview_subs)):
            raise ApiError(503, "invalid_preview_configuration", "Private CPU preview access is not configured correctly")

    def public_free_allowance(self) -> dict[str, Any]:
        if self.free_allowance_mode == "per_video":
            return {
                "policy_version": FREE_PER_VIDEO_POLICY,
                "period_seconds": None,
                "limit_bytes": None,
                "max_video_bytes": self.free_video_bytes,
            }
        weekly = self.free_allowance_mode == "weekly"
        return {
            "policy_version": FREE_WEEKLY_POLICY if weekly else "lifetime-v1",
            "period_seconds": FREE_WEEK_SECONDS if weekly else None,
            "limit_bytes": self.free_weekly_bytes if weekly else self.free_lifetime_bytes,
            "max_video_bytes": self.free_video_bytes,
        }

    def public_analysis_admission(self) -> dict[str, Any]:
        limits = (self.cpu_global_daily_limit, self.cpu_global_monthly_limit)
        if any(type(limit) is not int or limit <= 0 for limit in limits):
            raise ApiError(503, "compute_not_configured", "Analysis admission limits are not configured")
        return {"policy_version": ANALYSIS_ADMISSION_POLICY, "scope": ANALYSIS_ADMISSION_SCOPE,
                "daily_limit": limits[0], "monthly_limit": limits[1]}

    @classmethod
    def from_env(cls) -> "Settings":
        needed = ("S3_BUCKET", "USERS_TABLE", "JOBS_TABLE")
        missing = [key for key in needed if not os.environ.get(key)]
        if missing:
            raise ApiError(503, "backend_not_configured", "AWS backend is not configured")
        try:
            weekly_bytes = int(os.getenv("FREE_WEEKLY_BYTES", FREE_BYTES))
        except (TypeError, ValueError) as exc:
            raise ApiError(503, "invalid_allowance_configuration", "The weekly upload allowance must be 300000000 bytes") from exc
        return cls(
            bucket=os.environ["S3_BUCKET"],
            users_table=os.environ["USERS_TABLE"],
            jobs_table=os.environ["JOBS_TABLE"],
            batch_queue=os.getenv("CPU_BATCH_JOB_QUEUE", ""),
            batch_definition=os.getenv("CPU_BATCH_JOB_DEFINITION", ""),
            cpu_global_daily_limit=int(os.getenv("CPU_GLOBAL_DAILY_LIMIT", DEFAULT_CPU_GLOBAL_DAILY_LIMIT)),
            cpu_global_monthly_limit=int(os.getenv("CPU_GLOBAL_MONTHLY_LIMIT", DEFAULT_CPU_GLOBAL_MONTHLY_LIMIT)),
            paid_billing_enabled=os.getenv("PAID_BILLING_ENABLED", "false").lower() == "true",
            paid_cpu_enabled=os.getenv("PAID_CPU_ANALYSIS_ENABLED", "false").lower() == "true",
            premium_cpu_preview_enabled=os.getenv("PREMIUM_CPU_PREVIEW_ENABLED", "false").lower() == "true",
            premium_cpu_preview_subs=tuple(part.strip() for part in os.getenv("PREMIUM_CPU_PREVIEW_SUBS", "").split(",") if part.strip()),
            free_lifetime_bytes=int(os.getenv("FREE_LIFETIME_BYTES", FREE_BYTES)),
            free_video_bytes=int(os.getenv("FREE_MAX_VIDEO_BYTES", FREE_VIDEO_BYTES)),
            paid_video_bytes=int(os.getenv("PAID_MAX_VIDEO_BYTES", PAID_VIDEO_BYTES)),
            free_report_ttl=int(os.getenv("FREE_REPORT_TTL_SECONDS", FREE_REPORT_TTL_SECONDS)),
            paid_report_ttl=int(os.getenv("PAID_REPORT_TTL_SECONDS", PAID_REPORT_TTL_SECONDS)),
            raw_upload_ttl_seconds=int(os.getenv("RAW_UPLOAD_TTL_SECONDS", DEFAULT_RAW_UPLOAD_TTL_SECONDS)),
            admin_audit_table=os.getenv("ADMIN_AUDIT_TABLE", ""),
            terminal_record_grace_seconds=int(os.getenv("TERMINAL_RECORD_GRACE_SECONDS", TERMINAL_RECORD_GRACE_SECONDS)),
            free_allowance_mode=os.getenv("FREE_ALLOWANCE_MODE", "lifetime"),
            free_weekly_bytes=weekly_bytes,
        )


class AwsBackend:
    """Small synchronous API service; AWS clients are injected for unit tests."""

    def __init__(self, settings: Settings, dynamodb: Any, s3: Any, batch: Any = None, clock: Any = time.time):
        self.cfg = settings
        self.ddb = dynamodb
        self.s3 = s3
        self.batch = batch
        self.clock = clock

    def _now(self) -> int:
        return int(self.clock())

    def _premium_preview_available(self, user_id: str) -> bool:
        # The operator resolves a verified Cognito email to an immutable sub.
        # Only the Gateway-authenticated subject is compared at request time.
        return bool(self.cfg.premium_cpu_preview_enabled
                    and user_id in self.cfg.premium_cpu_preview_subs
                    and self.cfg.batch_queue and self.cfg.batch_definition and self.batch is not None)

    def _require_premium_preview(self, user_id: str) -> None:
        if not self.cfg.premium_cpu_preview_enabled:
            raise ApiError(503, "premium_preview_unavailable", "Private Premium CPU preview is not available")
        if user_id not in self.cfg.premium_cpu_preview_subs:
            raise ApiError(403, "premium_preview_forbidden", "This account does not have private Premium CPU preview access")
        if not self.cfg.batch_queue or not self.cfg.batch_definition or self.batch is None:
            raise ApiError(503, "premium_preview_unavailable", "Private Premium CPU preview is not available")

    def _allowance_record(self, key: str) -> dict[str, Any] | None:
        """Read one exact quota row; malformed values never imply a fresh grant."""
        response = self.ddb.get_item(
            TableName=self.cfg.users_table, Key={"user_id": _s(key)}, ConsistentRead=True,
        )
        try:
            if not isinstance(response, dict):
                raise ValueError()
            if "Item" not in response:
                return None
            item = response["Item"]
            if not isinstance(item, dict) or not item:
                raise ValueError()
            for field in ("free_available_bytes", "free_reserved_bytes", "free_used_bytes",
                          "free_weekly_anchor", "quota_period_start", "quota_period_end", "quota_limit_bytes"):
                if field in item:
                    value = item[field]
                    if (not isinstance(value, dict) or set(value) != {"N"}
                            or not isinstance(value["N"], str)
                            or not re.fullmatch(r"(?:0|[1-9][0-9]*)", value["N"])):
                        raise ValueError()
            record = _decode(item)
            if record.get("user_id") != key:
                raise ValueError()
            return record
        except (ValueError, TypeError, AttributeError):
            raise ApiError(503, "invalid_quota_state", "This account's allowance needs review") from None

    @staticmethod
    def _allowance_balances(record: dict[str, Any], limit: int) -> tuple[int, int, int]:
        values = tuple(record.get(field) for field in (
            "free_available_bytes", "free_reserved_bytes", "free_used_bytes",
        ))
        if any(type(value) is not int or value < 0 or value > limit for value in values) or sum(values) != limit:
            raise ApiError(503, "invalid_quota_state", "This account's allowance needs review")
        return values

    def _admission_status(self, user_id: str) -> dict[str, Any]:
        """Observe this account's UTC submission caps without reserving a slot.

        This is an early admission check, not a substitute for the atomic
        transaction at submit time. Another submission from the same account
        can take its final slot while a video uploads. Other accounts and the
        retained legacy shared counters never affect this account's limits.
        No counter is created or reset by this read.
        """
        policy = self.cfg.public_analysis_admission()
        daily_limit, monthly_limit = policy["daily_limit"], policy["monthly_limit"]
        utc = datetime.fromtimestamp(self._now(), timezone.utc)
        midnight = utc.replace(hour=0, minute=0, second=0, microsecond=0)
        next_month = midnight.replace(
            year=utc.year + utc.month // 12, month=utc.month % 12 + 1, day=1,
        )
        windows = (
            ("daily", f"day/{utc:%Y-%m-%d}", daily_limit, int((midnight + timedelta(days=1)).timestamp())),
            ("monthly", f"month/{utc:%Y-%m}", monthly_limit, int(next_month.timestamp())),
        )
        result: dict[str, Any] = {"policy_version": policy["policy_version"], "scope": policy["scope"], "allowed": True}
        for label, period, limit, resets_at in windows:
            key = _account_admission_key(user_id, period)
            try:
                response = self.ddb.get_item(
                    TableName=self.cfg.users_table, Key={"user_id": _s(key)}, ConsistentRead=True,
                )
                if not isinstance(response, dict):
                    raise ValueError()
                used = 0
                if "Item" in response:
                    item = response["Item"]
                    if not isinstance(item, dict) or item.get("user_id") != _s(key):
                        raise ValueError()
                    count = item.get("cpu_job_count")
                    if (not isinstance(count, dict) or set(count) != {"N"}
                            or not isinstance(count["N"], str)
                            or not re.fullmatch(r"(?:0|[1-9][0-9]*)", count["N"])):
                        raise ValueError()
                    used = int(count["N"])
            except Exception:
                # Never advertise fresh capacity after an unavailable or
                # malformed read, and never expose raw AWS errors to clients.
                raise ApiError(503, "analysis_limit_unavailable", "Analysis availability is temporarily unavailable") from None
            remaining = max(0, limit - used)
            result[label] = {"limit": limit, "used": used, "remaining": remaining, "resets_at": resets_at}
            result["allowed"] = result["allowed"] and remaining > 0
        return result

    def account_status(self, user_id: str) -> dict[str, Any]:
        """Observe this account's byte and submission allowances without writes."""
        if self.cfg.free_allowance_mode == "per_video":
            # Legacy byte ledgers remain intact for their outstanding jobs.
            # Their balance cannot block or become a fictitious allowance for
            # new per-video uploads. Submission reads remain fail-closed.
            return {
                "capabilities": {"premium_cpu_preview": self._premium_preview_available(user_id)},
                "admission": self._admission_status(user_id),
                "allowance": {
                    **self.cfg.public_free_allowance(),
                    "remaining_bytes": None, "reserved_bytes": None, "used_bytes": None,
                    "period_start": None, "period_end": None,
                },
            }
        weekly = self.cfg.free_allowance_mode == "weekly"
        limit = self.cfg.free_weekly_bytes if weekly else self.cfg.free_lifetime_bytes
        remaining, reserved, used = limit, 0, 0
        start = end = None
        account = self._allowance_record(user_id)
        if account is not None:
            lifetime = self._allowance_balances(account, self.cfg.free_lifetime_bytes)
            if not weekly:
                remaining, reserved, used = lifetime
            elif "free_weekly_anchor" in account:
                anchor = account["free_weekly_anchor"]
                now = self._now()
                if type(anchor) is not int or anchor <= 0 or anchor > now:
                    raise ApiError(503, "invalid_quota_state", "This account's allowance needs review")
                start = anchor + ((now - anchor) // FREE_WEEK_SECONDS) * FREE_WEEK_SECONDS
                end = start + FREE_WEEK_SECONDS
                ledger = self._allowance_record(self._weekly_ledger_key(user_id, start))
                if ledger is None and start == anchor:
                    # The first ledger and anchor are committed together.
                    # Losing that ledger is not a normal seven-day renewal.
                    raise ApiError(503, "invalid_quota_state", "This account's allowance needs review")
                if ledger is not None:
                    if (ledger.get("quota_owner_id") != user_id or ledger.get("quota_policy") != FREE_WEEKLY_POLICY
                            or ledger.get("quota_period_start") != start or ledger.get("quota_period_end") != end
                            or ledger.get("quota_limit_bytes") != limit):
                        raise ApiError(503, "invalid_quota_state", "This account's allowance needs review")
                    remaining, reserved, used = self._allowance_balances(ledger, limit)
        return {
            "capabilities": {"premium_cpu_preview": self._premium_preview_available(user_id)},
            "admission": self._admission_status(user_id),
            "allowance": {
                "policy_version": FREE_WEEKLY_POLICY if weekly else "lifetime-v1",
                "limit_bytes": limit, "remaining_bytes": remaining,
                "reserved_bytes": reserved, "used_bytes": used,
                "period_seconds": FREE_WEEK_SECONDS if weekly else None,
                "period_start": start, "period_end": end,
            },
        }

    def _account(self, user_id: str) -> None:
        # Conditional Put makes initialization safe under concurrent first uploads.
        try:
            self.ddb.put_item(
                TableName=self.cfg.users_table,
                Item=_item({
                    "user_id": user_id,
                    "free_available_bytes": self.cfg.free_lifetime_bytes,
                    "free_reserved_bytes": 0,
                    "free_used_bytes": 0,
                    "paid_credits_available": 0,
                    "paid_credits_reserved": 0,
                    "paid_credits_used": 0,
                }),
                ConditionExpression="attribute_not_exists(user_id)",
            )
        except Exception as exc:
            if not _is_conditional(exc):
                raise

    def _record(self, job_id: str, user_id: str) -> dict[str, Any]:
        response = self.ddb.get_item(TableName=self.cfg.jobs_table, Key={"job_id": _s(job_id)}, ConsistentRead=True)
        record = _decode(response["Item"]) if "Item" in response else {}
        # Deliberately hide existence of other users' records.
        if not record or record.get("user_id") != user_id:
            raise ApiError(404, "not_found", "Video or job not found")
        return record

    @staticmethod
    def _per_video_record(record: dict[str, Any]) -> bool:
        """Recognize only the complete immutable policy of a new Free job."""
        if record.get("free_quota_policy") != FREE_PER_VIDEO_POLICY:
            return False
        size = record.get("size_bytes")
        if (record.get("tier") != "free" or "free_quota_period_start" in record
                or type(size) is not int or not 0 < size <= FREE_VIDEO_BYTES):
            raise ApiError(503, "invalid_quota_state", "This upload's allowance needs review")
        return True

    @staticmethod
    def _weekly_period(record: dict[str, Any]) -> int | None:
        """A job's immutable reservation policy controls every later settlement."""
        policy = record.get("free_quota_policy")
        period = record.get("free_quota_period_start")
        if policy is None and period is None:
            return None  # Existing lifetime and paid-credit jobs stay unchanged.
        if record.get("tier") != "free" or policy != FREE_WEEKLY_POLICY or type(period) is not int or period <= 0:
            raise ApiError(503, "invalid_quota_state", "This upload's allowance needs review")
        return period

    @staticmethod
    def _weekly_ledger_key(user_id: str, period_start: int) -> str:
        owner = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
        return f"__strokesense_free_weekly__/{owner}/{period_start}"

    def _weekly_anchor(self, user_id: str) -> int | None:
        result = self.ddb.get_item(
            TableName=self.cfg.users_table, Key={"user_id": _s(user_id)}, ConsistentRead=True,
        )
        account = _decode(result.get("Item", {}))
        if not account:
            raise ApiError(503, "invalid_quota_state", "This account's allowance needs review")
        anchor = account.get("free_weekly_anchor")
        if anchor is not None and (type(anchor) is not int or anchor <= 0):
            raise ApiError(503, "invalid_quota_state", "This account's allowance needs review")
        return anchor

    def _reserve_weekly(self, record: dict[str, Any]) -> None:
        """Reserve in fixed seven-day windows anchored by the first reservation.

        The anchor and first job are committed in the SAME transaction. A
        competing first upload must adopt the winner's anchor before retrying.
        Ledger initialization can leave an unused row after a race, but that
        row has no jobs and cannot become another usable weekly budget.
        """
        for _attempt in range(4):
            anchor = self._weekly_anchor(record["user_id"])
            now = self._now()
            first = anchor is None
            if first:
                anchor = now
            if anchor > now:
                raise ApiError(503, "allowance_clock_unavailable", "The upload allowance is temporarily unavailable")
            period = anchor + ((now - anchor) // FREE_WEEK_SECONDS) * FREE_WEEK_SECONDS
            record["free_quota_policy"] = FREE_WEEKLY_POLICY
            record["free_quota_period_start"] = period
            try:
                self.ddb.put_item(
                    TableName=self.cfg.users_table,
                    Item=_item({
                        "user_id": self._weekly_ledger_key(record["user_id"], period),
                        "quota_owner_id": record["user_id"],
                        "quota_policy": FREE_WEEKLY_POLICY,
                        "quota_period_start": period,
                        "quota_period_end": period + FREE_WEEK_SECONDS,
                        "quota_limit_bytes": self.cfg.free_weekly_bytes,
                        "free_available_bytes": self.cfg.free_weekly_bytes,
                        "free_reserved_bytes": 0,
                        "free_used_bytes": 0,
                    }),
                    ConditionExpression="attribute_not_exists(user_id)",
                )
            except Exception as exc:
                if not _is_conditional(exc):
                    raise
            try:
                self._quota_transaction(record, "reserve", weekly_anchor=anchor if first else None)
                return
            except Exception as exc:
                if first and _is_conditional(exc) and self._weekly_anchor(record["user_id"]) is not None:
                    continue  # The anchor CAS lost. Never reserve a second window.
                raise
        raise ApiError(409, "allowance_changed", "The allowance changed during this request. Please try again")

    def _quota_update(self, record: dict[str, Any], operation: str) -> dict[str, Any]:
        """Atomic quota delta for reserve, consume or refund of one upload."""
        tier = record["tier"]
        if tier == "free":
            amount = int(record["size_bytes"])
            available, reserved, used = "free_available_bytes", "free_reserved_bytes", "free_used_bytes"
        else:
            amount = 1  # One paid credit grants one video, independent of its byte size.
            available, reserved, used = "paid_credits_available", "paid_credits_reserved", "paid_credits_used"
        if operation == "reserve":
            return {
                "UpdateExpression": f"SET {available} = {available} - :amount, {reserved} = {reserved} + :amount",
                "ConditionExpression": f"{available} >= :amount",
                "ExpressionAttributeValues": {":amount": _n(amount)},
            }
        if operation == "consume":
            return {
                "UpdateExpression": f"SET {reserved} = {reserved} - :amount, {used} = {used} + :amount",
                "ConditionExpression": f"{reserved} >= :amount",
                "ExpressionAttributeValues": {":amount": _n(amount)},
            }
        if operation == "refund":
            return {
                "UpdateExpression": f"SET {reserved} = {reserved} - :amount, {available} = {available} + :amount",
                "ConditionExpression": f"{reserved} >= :amount",
                "ExpressionAttributeValues": {":amount": _n(amount)},
            }
        raise ValueError("Unknown quota operation")

    def _quota_transaction(
        self, record: dict[str, Any], operation: str, *, next_state: str = "",
        timings: dict[str, int] | None = None, weekly_anchor: int | None = None,
        report_created_at: int | None = None,
    ) -> None:
        if operation not in {"reserve", "consume", "refund"}:
            raise ValueError("Unknown quota operation")
        per_video = self._per_video_record(record)
        period = None if per_video else self._weekly_period(record)
        changes: list[dict[str, Any]] = []
        if not per_video:
            quota = self._quota_update(record, operation)
            quota_key = record["user_id"] if period is None else self._weekly_ledger_key(record["user_id"], period)
            quota.update({"TableName": self.cfg.users_table, "Key": {"user_id": _s(quota_key)}})
            if period is not None:
                quota["ConditionExpression"] += (
                    " AND quota_owner_id = :quota_owner AND quota_policy = :quota_policy"
                    " AND quota_period_start = :quota_period"
                )
                quota["ExpressionAttributeValues"].update({
                    ":quota_owner": _s(record["user_id"]), ":quota_policy": _s(FREE_WEEKLY_POLICY), ":quota_period": _n(period),
                })
            changes.append({"Update": quota})
        if weekly_anchor is not None:
            if operation != "reserve" or period != weekly_anchor:
                raise ValueError("The weekly anchor belongs only to the first reservation")
            changes.append({"Update": {
                "TableName": self.cfg.users_table,
                "Key": {"user_id": _s(record["user_id"])},
                "UpdateExpression": "SET free_weekly_anchor = :anchor",
                "ConditionExpression": "attribute_exists(user_id) AND attribute_not_exists(free_weekly_anchor)",
                "ExpressionAttributeValues": {":anchor": _n(weekly_anchor)},
            }})
        if operation == "reserve":
            changes.append({"Put": {
                "TableName": self.cfg.jobs_table,
                "Item": _item(record),
                "ConditionExpression": "attribute_not_exists(job_id)",
            }})
        else:
            expected_states = ("uploading", "uploaded") if operation == "refund" and next_state == "aborted" else ("submitted",)
            values = {":uid": _s(record["user_id"]), ":next": _s(next_state), ":updated": _s(_utc_now())}
            clauses = []
            for idx, value in enumerate(expected_states):
                key = f":state{idx}"
                values[key] = _s(value)
                clauses.append(key)
            condition = f"user_id = :uid AND #state IN ({', '.join(clauses)})"
            if per_video:
                condition += " AND free_quota_policy = :quota_policy AND attribute_not_exists(free_quota_period_start)"
                values[":quota_policy"] = _s(FREE_PER_VIDEO_POLICY)
            elif period is None:
                condition += " AND attribute_not_exists(free_quota_policy) AND attribute_not_exists(free_quota_period_start)"
            else:
                condition += " AND free_quota_policy = :quota_policy AND free_quota_period_start = :quota_period"
                values.update({":quota_policy": _s(FREE_WEEKLY_POLICY), ":quota_period": _n(period)})
            # Pending reservations must not have a DynamoDB TTL: automatic
            # deletion without the matching account transaction would leak
            # reserved quota indefinitely. Only terminal records expire.
            terminal_ttl = self._now() + self.cfg.terminal_record_grace_seconds
            if next_state == "succeeded":
                terminal_ttl += self._report_ttl(record)
            values[":ttl"] = _n(terminal_ttl)
            update_expr = "SET #state = :next, updated_at = :updated, ttl_epoch = :ttl"
            if next_state == "succeeded":
                # S3 deletes the report a fixed time after it was written, so
                # never promise access past that, however late we settle.
                base = self._now() if report_created_at is None else min(self._now(), report_created_at)
                values[":report_expires"] = _n(base + self._report_ttl(record))
                update_expr += ", report_expires_at = :report_expires"
            for field, value in (timings or {}).items():
                if (field in {
                    "batch_created_at_ms", "batch_started_at_ms", "batch_stopped_at_ms",
                    "queue_wait_ms", "batch_run_ms", "analysis_wall_ms", "cpu_time_ms",
                    "worker_wall_ms", "video_duration_ms", "frames_processed",
                } and type(value) is int and 0 <= value < 2**53):
                    placeholder = f":timing_{field}"
                    update_expr += f", {field} = {placeholder}"
                    values[placeholder] = _n(value)
            changes.append({"Update": {
                "TableName": self.cfg.jobs_table,
                "Key": {"job_id": _s(record["job_id"])},
                "UpdateExpression": update_expr,
                "ConditionExpression": condition,
                "ExpressionAttributeNames": {"#state": "status"},
                "ExpressionAttributeValues": values,
            }})
        self.ddb.transact_write_items(TransactItems=changes)

    def _report_ttl(self, record: dict[str, Any]) -> int:
        return self.cfg.free_report_ttl if record["tier"] == "free" else self.cfg.paid_report_ttl

    def _require_paid_cpu(self) -> None:
        # Compute readiness never grants payment entitlement. Upload creation
        # must still atomically reserve an existing server-issued paid credit.
        if not self.cfg.paid_billing_enabled:
            raise ApiError(503, "billing_not_configured", "Paid analysis is not yet available")
        if not self.cfg.paid_cpu_enabled:
            raise ApiError(503, "paid_compute_not_configured", "Paid analysis compute is not yet available")

    def _validate_start(self, body: dict[str, Any]) -> tuple[str, str, int]:
        tier = body.get("tier", "free")
        if type(tier) is not str or tier not in {"free", "paid"}:
            raise ApiError(400, "invalid_request", "tier must be free or paid")
        if tier == "paid":
            self._require_paid_cpu()
        size_bytes = _positive_int(body.get("size_bytes"), "size_bytes")
        cap = self.cfg.free_video_bytes if tier == "free" else self.cfg.paid_video_bytes
        if size_bytes > cap:
            raise ApiError(413, "video_too_large", f"The {tier} video limit is {cap} bytes")
        content_type = body.get("content_type", "")
        if content_type not in CONTENT_TYPES:
            raise ApiError(415, "unsupported_media_type", "Only MP4, MOV and WebM video types are supported")
        return tier, content_type, size_bytes

    def _expire_stale(self, user_id: str) -> None:
        """Free abandoned multipart reservations when the owner returns.

        This complements S3's incomplete-multipart lifecycle rule. We never
        depend on DynamoDB TTL deleting reservations without a refund.
        """
        request: dict[str, Any] = {
            "TableName": self.cfg.jobs_table,
            "IndexName": "user_id-created_at-index",
            "KeyConditionExpression": "user_id = :uid",
            "FilterExpression": "#state IN (:uploading, :uploaded) AND expires_at < :now",
            "ExpressionAttributeNames": {"#state": "status"},
            "ExpressionAttributeValues": {
                ":uid": _s(user_id),
                ":uploading": _s("uploading"),
                ":uploaded": _s("uploaded"),
                ":now": _n(self._now()),
            },
        }
        while True:
            page = self.ddb.query(**request)
            for raw in page.get("Items", []):
                record = _decode(raw)
                if record.get("user_id") == user_id and record.get("status") in ("uploading", "uploaded"):
                    self._abort_record(record)
            if not page.get("LastEvaluatedKey"):
                break
            request["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def start_upload(self, user_id: str, body: dict[str, Any]) -> dict[str, Any]:
        tier, content_type, size_bytes = self._validate_start(body)
        compute_mode = body.get("compute_mode", "standard")
        try:
            profile = profile_for_analysis(tier, compute_mode)
        except ValueError as exc:
            raise ApiError(400, "invalid_compute_mode", "Choose a supported analysis mode") from exc
        if compute_mode == "premium_preview":
            self._require_premium_preview(user_id)
            if size_bytes > profile.max_video_bytes:
                raise ApiError(413, "video_too_large", "The private preview video limit is 100000000 bytes")
        filename = _safe_filename(body.get("filename"))
        allow_admin_review = body.get("allow_admin_review", False)
        if type(allow_admin_review) is not bool:
            raise ApiError(400, "invalid_consent", "Administrative video review consent must be true or false")
        if not self._admission_status(user_id)["allowed"]:
            raise ApiError(429, "account_analysis_limit_reached", "Your account has reached its daily or monthly analysis limit. Check your allowance for the reset date")
        per_video = tier == "free" and self.cfg.free_allowance_mode == "per_video"
        if not per_video:
            self._account(user_id)
        self._expire_stale(user_id)
        video_id = uuid.uuid4().hex
        key = f"uploads/{_user_hash(user_id)}/{video_id}/original{CONTENT_TYPES[content_type]}"
        expires_at = self._now() + UPLOAD_TTL_SECONDS
        record = {
            "job_id": video_id,
            "user_id": user_id,
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
            "status": "uploading",
            "tier": tier,
            "compute_mode": compute_mode,
            "size_bytes": size_bytes,
            "content_type": content_type,
            "s3_key": key,
            "expires_at": expires_at,
            "part_count": math.ceil(size_bytes / PART_BYTES),
            "report_key": f"reports/{tier}/{_user_hash(user_id)}/{video_id}/report.json",
            "filename": filename,
            "allow_admin_review": allow_admin_review,
            "admin_review_decided_at": _utc_now(),
        }
        if allow_admin_review:
            record["admin_partition"] = "OPTED_IN"
        if per_video:
            record["free_quota_policy"] = FREE_PER_VIDEO_POLICY
        # Persist the owned job before opening S3. Legacy quotas and paid
        # credits are reserved with it; per-video jobs write no byte ledger.
        # S3 creation failures conditionally abort the job and refund only an
        # actual legacy reservation, according to its immutable policy.
        try:
            if tier == "free" and self.cfg.free_allowance_mode == "weekly":
                self._reserve_weekly(record)
            else:
                self._quota_transaction(record, "reserve")
        except Exception as exc:
            if _is_conditional(exc):
                if per_video:
                    raise ApiError(409, "upload_changed", "The upload changed during this request. Please try again") from exc
                code = "free_quota_exhausted" if tier == "free" else "paid_credits_exhausted"
                raise ApiError(409, code, "Insufficient remaining upload allowance") from exc
            raise
        try:
            result = self.s3.create_multipart_upload(
                Bucket=self.cfg.bucket,
                Key=key,
                ContentType=content_type,
                ServerSideEncryption="AES256",
            )
            upload_id = result["UploadId"]
            self.ddb.update_item(
                TableName=self.cfg.jobs_table,
                Key={"job_id": _s(video_id)},
                UpdateExpression="SET s3_upload_id = :upload_id",
                ConditionExpression="user_id = :uid AND #state = :uploading",
                ExpressionAttributeNames={"#state": "status"},
                ExpressionAttributeValues={":upload_id": _s(upload_id), ":uid": _s(user_id), ":uploading": _s("uploading")},
            )
        except Exception:
            if "upload_id" in locals():
                self._best_effort_s3_abort({**record, "s3_upload_id": upload_id})
            self._abort_record(record)
            raise
        return {
            "video_id": video_id,
            "part_size_bytes": PART_BYTES,
            "part_count": record["part_count"],
            "expires_at": expires_at,
            "tier": tier,
            "compute_mode": compute_mode,
            "filename": filename,
            "allow_admin_review": allow_admin_review,
        }

    def _uploading(self, video_id: str, user_id: str) -> dict[str, Any]:
        record = self._record(video_id, user_id)
        if record.get("status") != "uploading":
            raise ApiError(409, "invalid_state", "Upload is no longer in progress")
        if record.get("expires_at", 0) <= self._now():
            self._abort_record(record)
            raise ApiError(410, "upload_expired", "Upload expired; start a new upload")
        if not record.get("s3_upload_id"):
            raise ApiError(409, "upload_not_ready", "Multipart upload is not ready")
        return record

    def presign_part(self, user_id: str, body: dict[str, Any]) -> dict[str, Any]:
        video_id = body.get("video_id")
        if not isinstance(video_id, str) or not video_id:
            raise ApiError(400, "invalid_request", "video_id is required")
        part = _positive_int(body.get("part_number"), "part_number")
        record = self._uploading(video_id, user_id)
        if part > record["part_count"]:
            raise ApiError(400, "invalid_request", "Part number exceeds this upload's part count")
        # Sign the exact expected Content-Length so clients cannot exceed their
        # reserved quota by uploading arbitrarily huge multipart fragments.
        # fetch(Blob) sets the Content-Length header automatically in browsers.
        part_size = min(PART_BYTES, record["size_bytes"] - (part - 1) * PART_BYTES)
        signed = self.s3.generate_presigned_url(
            "upload_part",
            Params={
                "Bucket": self.cfg.bucket,
                "Key": record["s3_key"],
                "UploadId": record["s3_upload_id"],
                "PartNumber": part,
                "ContentLength": part_size,
            },
            ExpiresIn=min(PRESIGN_TTL_SECONDS, record["expires_at"] - self._now()),
            HttpMethod="PUT",
        )
        return {
            "url": signed,
            "method": "PUT",
            "part_number": part,
            "required_size_bytes": part_size,
            "expires_in": min(PRESIGN_TTL_SECONDS, record["expires_at"] - self._now()),
        }

    def _validate_parts(self, body: dict[str, Any], expected: int) -> list[dict[str, Any]]:
        raw_parts = body.get("parts")
        if not isinstance(raw_parts, list) or len(raw_parts) != expected:
            raise ApiError(400, "invalid_parts", f"Expected exactly {expected} uploaded parts")
        parts = []
        for index, item in enumerate(raw_parts, start=1):
            if not isinstance(item, dict) or type(item.get("part_number")) is not int or item["part_number"] != index:
                raise ApiError(400, "invalid_parts", "Parts must be numbered consecutively from 1")
            etag = item.get("etag")
            if not isinstance(etag, str) or not ETAG_RE.fullmatch(etag):
                raise ApiError(400, "invalid_parts", "Each part requires the ETag returned by S3")
            parts.append({"ETag": etag, "PartNumber": index})
        return parts

    def complete_upload(self, user_id: str, body: dict[str, Any]) -> dict[str, Any]:
        video_id = body.get("video_id")
        if not isinstance(video_id, str) or not video_id:
            raise ApiError(400, "invalid_request", "video_id is required")
        record = self._record(video_id, user_id)
        if record.get("status") == "uploaded":
            return {"video_id": video_id, "status": "uploaded", "size_bytes": record["size_bytes"]}
        record = self._uploading(video_id, user_id)
        parts = self._validate_parts(body, record["part_count"])
        try:
            self.s3.complete_multipart_upload(
                Bucket=self.cfg.bucket,
                Key=record["s3_key"],
                UploadId=record["s3_upload_id"],
                MultipartUpload={"Parts": parts},
            )
        except Exception:
            # Network failure after S3 success is ambiguous. Verify the final
            # object before deciding this is a failed upload.
            try:
                self.s3.head_object(Bucket=self.cfg.bucket, Key=record["s3_key"])
            except Exception:
                raise
        head = self.s3.head_object(Bucket=self.cfg.bucket, Key=record["s3_key"])
        # Lifecycle deletes the raw upload counting from its S3 creation time,
        # which for a multipart object is when the upload began.
        created = _object_created_epoch(head)
        video_base = self._now() if created is None else min(self._now(), created)
        if int(head.get("ContentLength", -1)) != record["size_bytes"]:
            self._best_effort_delete(record["s3_key"])
            self._abort_record(record)
            raise ApiError(400, "upload_size_mismatch", "Uploaded file size differs from the declared size")
        try:
            self.ddb.update_item(
                TableName=self.cfg.jobs_table,
                Key={"job_id": _s(video_id)},
                UpdateExpression="SET #state = :uploaded, updated_at = :updated, uploaded_at = :updated, video_expires_at = :video_expiry",
                ConditionExpression="user_id = :uid AND #state = :uploading",
                ExpressionAttributeNames={"#state": "status"},
                ExpressionAttributeValues={
                    ":uploaded": _s("uploaded"), ":updated": _s(_utc_now()),
                    ":video_expiry": _n(video_base + self.cfg.raw_upload_ttl_seconds),
                    ":uid": _s(user_id), ":uploading": _s("uploading"),
                },
            )
        except Exception as exc:
            if not _is_conditional(exc):
                raise
            latest_state = self._record(video_id, user_id).get("status")
            if latest_state != "uploaded":
                # An abort may have won the race while S3 completed. Never
                # leave a successfully completed object after quota refund.
                if latest_state == "aborted":
                    self._best_effort_delete(record["s3_key"])
                raise ApiError(409, "upload_changed", "Upload state changed") from exc
        return {"video_id": video_id, "status": "uploaded", "size_bytes": record["size_bytes"]}

    def _best_effort_s3_abort(self, record: dict[str, Any]) -> None:
        if record.get("s3_upload_id"):
            try:
                self.s3.abort_multipart_upload(Bucket=self.cfg.bucket, Key=record["s3_key"], UploadId=record["s3_upload_id"])
            except Exception:
                pass  # S3 lifecycle still clears abandoned multipart fragments.

    def _best_effort_delete(self, key: str) -> None:
        try:
            self.s3.delete_object(Bucket=self.cfg.bucket, Key=key)
        except Exception:
            pass  # Bucket lifecycle is the last-resort cleanup.

    def _abort_record(self, record: dict[str, Any]) -> bool:
        try:
            self._quota_transaction(record, "refund", next_state="aborted")
        except Exception as exc:
            if not _is_conditional(exc):
                raise
            return False  # Another request already changed the reservation.
        if record.get("status") == "uploading":
            self._best_effort_s3_abort(record)
        elif record.get("status") == "uploaded":
            self._best_effort_delete(record["s3_key"])
        return True

    def abort_upload(self, user_id: str, body: dict[str, Any]) -> dict[str, Any]:
        video_id = body.get("video_id")
        if not isinstance(video_id, str) or not video_id:
            raise ApiError(400, "invalid_request", "video_id is required")
        record = self._record(video_id, user_id)
        if record.get("status") in ("aborted", "failed"):
            return {"video_id": video_id, "status": record["status"]}
        if record.get("status") not in ("uploading", "uploaded"):
            raise ApiError(409, "invalid_state", "An analysis already owns this upload")
        if not self._abort_record(record):
            latest = self._record(video_id, user_id)
            if latest["status"] == "aborted":
                return {"video_id": video_id, "status": "aborted"}
            raise ApiError(409, "invalid_state", "Upload has already moved to analysis")
        return {"video_id": video_id, "status": "aborted"}

    def _reserve_cpu_admission(self, record: dict[str, Any]) -> None:
        """Atomically admit exactly one Batch attempt against the owner's caps.

        Each verified owner has separate daily/monthly counters in the existing
        users table. Two concurrent submissions by that owner cannot both take
        its final slot. Other users' counters and legacy shared counters are not
        read or written. We do not reset slots after an ambiguous Batch error.
        Already-admitted legacy jobs keep their one-shot state and are not
        charged again; only new uploaded-to-submitting transitions count here.
        """
        policy = self.cfg.public_analysis_admission()

        utc = datetime.fromtimestamp(self._now(), timezone.utc)
        day = utc.strftime("%Y-%m-%d")
        month = utc.strftime("%Y-%m")
        counter_updates = []
        for period, limit in ((f"day/{day}", policy["daily_limit"]),
                              (f"month/{month}", policy["monthly_limit"])):
            counter_updates.append({"Update": {
                "TableName": self.cfg.users_table,
                "Key": {"user_id": _s(_account_admission_key(record["user_id"], period))},
                "UpdateExpression": "SET #count = if_not_exists(#count, :zero) + :one, updated_at = :updated",
                "ConditionExpression": "attribute_not_exists(#count) OR #count < :limit",
                "ExpressionAttributeNames": {"#count": "cpu_job_count"},
                "ExpressionAttributeValues": {
                    ":zero": _n(0), ":one": _n(1), ":limit": _n(limit), ":updated": _s(_utc_now()),
                },
            }})

        counter_updates.append({"Update": {
            "TableName": self.cfg.jobs_table,
            "Key": {"job_id": _s(record["job_id"])},
            "UpdateExpression": "SET #state = :next, updated_at = :updated, admission_day = :day, admission_month = :month, admission_policy = :admission_policy, admission_scope = :admission_scope",
            "ConditionExpression": "user_id = :uid AND #state = :state0",
            "ExpressionAttributeNames": {"#state": "status"},
            "ExpressionAttributeValues": {
                ":uid": _s(record["user_id"]), ":state0": _s("uploaded"),
                ":next": _s("submitting"), ":updated": _s(_utc_now()),
                ":day": _s(day), ":month": _s(month),
                ":admission_policy": _s(ANALYSIS_ADMISSION_POLICY), ":admission_scope": _s(ANALYSIS_ADMISSION_SCOPE),
            },
        }})

        try:
            self.ddb.transact_write_items(TransactItems=counter_updates)
        except Exception as exc:
            if not _is_conditional(exc):
                raise
            latest = self._record(record["job_id"], record["user_id"])
            if latest.get("status") != "uploaded":
                raise ApiError(409, "invalid_state", "This video has already moved to analysis") from exc
            raise ApiError(429, "account_analysis_limit_reached", "Your account has reached its daily or monthly analysis limit. Check your allowance for the reset date") from exc

    def submit_analysis(self, user_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not self.cfg.batch_queue or not self.cfg.batch_definition or self.batch is None:
            raise ApiError(503, "compute_not_configured", "AWS analysis compute is not configured")
        video_id = body.get("video_id")
        if not isinstance(video_id, str) or not video_id:
            raise ApiError(400, "invalid_request", "video_id is required")
        record = self._record(video_id, user_id)
        if record.get("status") != "uploaded":
            raise ApiError(409, "invalid_state", "Complete this upload before starting analysis")
        # The upload record fixes its profile and quota policy. Any legacy
        # bytes/paid credits were already reserved. Request fields cannot
        # upgrade it or select arbitrary CPUs.
        try:
            profile = profile_for_analysis(record.get("tier"), record.get("compute_mode", "standard"))
        except ValueError as exc:
            raise ApiError(409, "invalid_state", "This upload has an invalid analysis profile") from exc
        if profile.compute_mode == "premium_preview":
            self._require_premium_preview(user_id)
        if profile.tier == "paid":
            # Recheck activation after upload: an operator may have disabled
            # Premium before submission. Do not consume account slots then.
            self._require_paid_cpu()
        threads = str(profile.threads)
        # One transaction enforces the job's one-shot state transition and
        # *both* account-wide job-count limits before any paid Batch API call.
        self._reserve_cpu_admission(record)
        try:
            job = self.batch.submit_job(
                jobName=f"stroke-{video_id}",
                jobQueue=self.cfg.batch_queue,
                jobDefinition=self.cfg.batch_definition,
                containerOverrides={
                    "resourceRequirements": [
                        {"type": "VCPU", "value": str(profile.vcpus)},
                        {"type": "MEMORY", "value": str(profile.memory_mib)},
                    ],
                    "environment": [
                        {"name": "STROKESENSE_JOB_ID", "value": video_id},
                        {"name": "STROKESENSE_USER_HASH", "value": _user_hash(user_id)},
                        {"name": "STROKESENSE_S3_BUCKET", "value": self.cfg.bucket},
                        {"name": "STROKESENSE_INPUT_KEY", "value": record["s3_key"]},
                        {"name": "STROKESENSE_REPORT_KEY", "value": record["report_key"]},
                        {"name": "STROKESENSE_ANALYSIS_TIER", "value": profile.tier},
                        {"name": "STROKESENSE_COMPUTE_MODE", "value": profile.compute_mode},
                        {"name": "STROKESENSE_ENABLE_PREMIUM_PREVIEW", "value": "true" if profile.compute_mode == "premium_preview" else "false"},
                        {"name": "STROKESENSE_ENABLE_PAID_CPU", "value": "true" if profile.tier == "paid" else "false"},
                        {"name": "STROKESENSE_CPU_THREADS", "value": threads},
                        {"name": "OMP_NUM_THREADS", "value": threads},
                        {"name": "OPENBLAS_NUM_THREADS", "value": threads},
                        {"name": "MKL_NUM_THREADS", "value": threads},
                    ],
                },
            )
        except Exception as exc:
            # SubmitJob offers no idempotency token. An HTTP timeout may occur
            # AFTER AWS accepted the job; resetting to `uploaded` would allow
            # a duplicate charge. Preserve `submitting` for operator review.
            LOGGER.exception("Batch admission outcome uncertain for job %s", video_id)
            raise ApiError(503, "submission_uncertain", "Submission could not be confirmed. This video is held for review; please do not upload it again yet.") from exc
        # If this update fails after SubmitJob, a retry would not submit a
        # second job (state remains "submitting"); ops can reconcile by name.
        self.ddb.update_item(
            TableName=self.cfg.jobs_table,
            Key={"job_id": _s(video_id)},
            UpdateExpression="SET #state = :submitted, batch_job_id = :batch_id, updated_at = :updated, submitted_at = :updated",
            ConditionExpression="user_id = :uid AND #state = :submitting",
            ExpressionAttributeNames={"#state": "status"},
            ExpressionAttributeValues={":submitted": _s("submitted"), ":batch_id": _s(job["jobId"]), ":updated": _s(_utc_now()), ":uid": _s(user_id), ":submitting": _s("submitting")},
        )
        return {"job_id": video_id, "video_id": video_id, "status": "submitted"}

    def _batch_job(self, record: dict[str, Any]) -> dict[str, Any] | None:
        """AWS Batch's description of this job, or None when Batch has none."""
        if not self.batch or not record.get("batch_job_id"):
            return None
        response = self.batch.describe_jobs(jobs=[record["batch_job_id"]])
        jobs = response.get("jobs", [])
        return jobs[0] if jobs else None

    def _batch_detail(self, record: dict[str, Any]) -> dict[str, Any]:
        return self._batch_job(record) or {"status": "SUBMITTED"}

    def _batch_status(self, record: dict[str, Any]) -> str:
        # Compatibility for the background quota reconciler.
        return str(self._batch_detail(record).get("status", "SUBMITTED"))

    def _report_exists(self, record: dict[str, Any]) -> bool:
        try:
            self.s3.head_object(Bucket=self.cfg.bucket, Key=record["report_key"])
        except Exception as exc:
            # A temporary S3 outage/permission error must never cause us to
            # permanently refund a job that successfully produced a report.
            if aws_error_code(exc) in ("404", "NoSuchKey", "NotFound"):
                return False
            raise
        return True

    def _report_created_at(self, record: dict[str, Any]) -> int | None:
        """Best effort: a missing timestamp must never block settlement."""
        try:
            return _object_created_epoch(self.s3.head_object(Bucket=self.cfg.bucket, Key=record["report_key"]))
        except Exception:
            return None

    def _settle(self, record: dict[str, Any], succeeded: bool, *, batch_detail: dict[str, Any] | None = None) -> None:
        state = "succeeded" if succeeded else "failed"
        operation = "consume" if succeeded else "refund"
        # Backend-owned AWS timestamps are stored atomically with the quota
        # transition. A missing worker timing sidecar must not strand quota.
        from .library import batch_timings, load_worker_timings
        detail = self._batch_detail(record) if batch_detail is None else batch_detail
        timings = batch_timings(detail)
        if succeeded:
            timings.update(load_worker_timings(self, record))
        try:
            self._quota_transaction(record, operation, next_state=state, timings=timings,
                                    report_created_at=self._report_created_at(record) if succeeded else None)
        except Exception as exc:
            if not _is_conditional(exc):
                raise
            # Retries may race, but a failed transaction must not be construed
            # as success unless the record really was settled.
            fresh = self._record(record["job_id"], record["user_id"])
            if fresh.get("status") != state:
                raise ApiError(409, "job_changed", "Job state changed") from exc

    def job_status(self, user_id: str, job_id: str) -> dict[str, Any]:
        record = self._record(job_id, user_id)
        state = record["status"]
        if state == "deleting":
            raise ApiError(404, "not_found", "This analysis has been deleted")
        batch_detail: dict[str, Any] = {}
        if state == "submitted":
            batch_detail = self._batch_detail(record)
            batch_state = str(batch_detail.get("status", "SUBMITTED"))
            if batch_state == "FAILED":
                self._settle(record, succeeded=False, batch_detail=batch_detail)
                state = "failed"
            elif batch_state == "SUCCEEDED":
                if not self._report_exists(record):
                    # A worker reporting success without an actual report is a
                    # failed analysis, not a chargeable success.
                    self._settle(record, succeeded=False, batch_detail=batch_detail)
                    state = "failed"
                else:
                    self._settle(record, succeeded=True, batch_detail=batch_detail)
                    state = "succeeded"
            elif batch_state in ("STARTING", "RUNNING", "RUNNABLE", "PENDING"):
                state = batch_state.lower()
        from .library import batch_timings, public_job_view
        current = self._record(job_id, user_id) if state in ("failed", "succeeded") else record
        response = public_job_view(current, self._now())
        response["status"] = state
        response.update(batch_timings(batch_detail))
        return response

    def report_url(self, user_id: str, job_id: str) -> dict[str, Any]:
        current = self.job_status(user_id, job_id)
        if current["status"] != "succeeded":
            raise ApiError(409, "report_unavailable", "Analysis has not produced a report")
        record = self._record(job_id, user_id)
        if int(record.get("report_expires_at", 0)) <= self._now():
            raise ApiError(410, "report_expired", "This temporary report has expired")
        ttl = min(PRESIGN_TTL_SECONDS, int(record["report_expires_at"]) - self._now())
        url = self.s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.cfg.bucket, "Key": record["report_key"]},
            ExpiresIn=ttl,
            HttpMethod="GET",
        )
        return {"job_id": job_id, "download_url": url, "expires_in": ttl, "report_expires_at": record["report_expires_at"]}

    def report_artifacts(self, user_id: str, job_id: str) -> dict[str, Any]:
        """Presign only verified media belonging to this authenticated report.

        The caller cannot supply object keys, and the manifest contains only
        tightly constrained basenames. Legacy reports without media return an
        empty gallery rather than leaking other jobs or failing the report.
        """
        current = self.job_status(user_id, job_id)
        if current["status"] != "succeeded":
            raise ApiError(409, "report_unavailable", "Analysis has not produced a report")
        record = self._record(job_id, user_id)
        remaining = int(record.get("report_expires_at", 0)) - self._now()
        if remaining <= 0:
            raise ApiError(410, "report_expired", "This temporary report has expired")
        ttl = min(PRESIGN_TTL_SECONDS, remaining)
        response: dict[str, Any] = {
            "job_id": job_id, "video_url": None, "rowers": {},
            "expires_in": ttl, "report_expires_at": record["report_expires_at"],
        }
        # Never trust a manifest or request to change the object's owner/job.
        tier = record.get("tier")
        if tier not in ("free", "paid") or record.get("report_key") != (
            f"reports/{tier}/{_user_hash(user_id)}/{job_id}/report.json"
        ):
            return response
        prefix = record["report_key"].removesuffix("report.json")
        try:
            obj = self.s3.get_object(Bucket=self.cfg.bucket, Key=prefix + artifacts.MANIFEST_NAME)
        except Exception as exc:
            if aws_error_code(exc) in {"NoSuchKey", "404", "NotFound"}:
                return response
            raise
        stream = obj.get("Body")
        if stream is None or not callable(getattr(stream, "read", None)):
            raise ApiError(503, "media_unavailable", "The report media are temporarily unavailable")
        try:
            if int(obj.get("ContentLength", artifacts.MAX_MANIFEST_BYTES + 1)) > artifacts.MAX_MANIFEST_BYTES:
                raise artifacts.InvalidArtifactManifest("oversized_manifest")
            data = stream.read(artifacts.MAX_MANIFEST_BYTES + 1)
            if not isinstance(data, bytes) or len(data) > artifacts.MAX_MANIFEST_BYTES:
                raise artifacts.InvalidArtifactManifest("oversized_manifest")
            published = artifacts.validate_published(json.loads(data))
        except (ValueError, TypeError, UnicodeError) as exc:
            raise ApiError(503, "media_unavailable", "The report media are temporarily unavailable") from exc
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                close()

        def sign(relative: str) -> str:
            return self.s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.cfg.bucket, "Key": prefix + relative},
                ExpiresIn=ttl, HttpMethod="GET",
            )

        if published["video_available"]:
            response["video_url"] = sign(artifacts.VIDEO_NAME)
        signed_frames: dict[str, str] = {}

        def public_frame(frame: dict[str, Any]) -> dict[str, Any]:
            name = frame["filename"]
            if name not in signed_frames:
                signed_frames[name] = sign("frames/" + name)
            return {"label": frame["label"], "time_seconds": frame["time_seconds"], "url": signed_frames[name]}

        for seat, gallery in published["rowers"].items():
            response["rowers"][seat] = {
                "snapshots": [public_frame(frame) for frame in gallery["snapshots"]],
                "mistake_sequences": [{
                    "code": item["code"], "stroke": item["stroke"],
                    "frames": [public_frame(frame) for frame in item["frames"]],
                } for item in gallery["mistake_sequences"]],
            }
        return response
