"""Authenticated website feedback with an atomic seven-day account cooldown.

Reviews contain only a 1--5 rating and an optional short comment. The account's
one-way cooldown key lives separately from the review; no identity, raw IP,
browser fingerprint, or video data is saved with a review. The cooldown,
daily anti-abuse counters and review are committed in the same transaction.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from .core import ApiError, _is_conditional


MAX_FEEDBACK_BODY_BYTES = 4096
MAX_COMMENT_CHARS = 1000
MAX_DAILY_SUBMISSIONS = 100
# Multiple independent users may share a campus/corporate NAT address.
MAX_PER_SOURCE_DAILY = 10
FEEDBACK_RETENTION_SECONDS = 90 * 24 * 60 * 60
COUNTER_RETENTION_SECONDS = 3 * 24 * 60 * 60
FEEDBACK_COOLDOWN_SECONDS = 7 * 24 * 60 * 60
FEEDBACK_POLICY_VERSION = "weekly-v1"


class FeedbackCooldownError(ApiError):
    """A rejected repeat with the authoritative next eligible time."""

    def __init__(self, eligibility: dict[str, Any]):
        super().__init__(429, "feedback_cooldown", "You can submit feedback once every 7 days")
        self.eligibility = eligibility


def _cooldown_key(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id.strip() or len(user_id) > 256:
        raise ApiError(401, "unauthorized", "Valid Cognito sign-in is required")
    return "cooldown#" + hashlib.sha256(user_id.encode("utf-8")).hexdigest()


def _eligibility(next_allowed_at: int | None, now: int) -> dict[str, Any]:
    remaining = max(0, (next_allowed_at or 0) - now)
    return {
        "feedback_policy_version": FEEDBACK_POLICY_VERSION,
        "cooldown_seconds": FEEDBACK_COOLDOWN_SECONDS,
        "can_submit": remaining == 0,
        "next_allowed_at": next_allowed_at,
        "retry_after_seconds": remaining,
    }


def feedback_status(*, dynamodb: Any, table_name: str, user_id: str, now: int | None = None) -> dict[str, Any]:
    """Read only this authenticated account's cooldown, never its review text."""
    if not table_name:
        raise ApiError(503, "feedback_unavailable", "Website feedback is temporarily unavailable")
    timestamp = int(time.time()) if now is None else int(now)
    response = dynamodb.get_item(
        TableName=table_name,
        Key={"feedback_id": {"S": _cooldown_key(user_id)}},
        ConsistentRead=True,
    )
    marker = response.get("Item")
    if not marker:
        return _eligibility(None, timestamp)
    try:
        value = marker["next_allowed_at"]["N"]
        if not isinstance(value, str) or not value.isdecimal():
            raise ValueError
        next_allowed_at = int(value)
    except (KeyError, TypeError, ValueError):
        raise ApiError(503, "feedback_unavailable", "Your feedback availability could not be checked") from None
    return _eligibility(next_allowed_at, timestamp)


def validate_feedback(payload: dict[str, Any]) -> tuple[int, str]:
    """Reject malformed/unexpected fields rather than storing arbitrary data."""
    if not isinstance(payload, dict) or set(payload) - {"rating", "comment"}:
        raise ApiError(400, "invalid_feedback", "Provide a usability rating and optional comment only")

    rating = payload.get("rating")
    if type(rating) is not int or not 1 <= rating <= 5:
        raise ApiError(400, "invalid_feedback", "Usability rating must be an integer from 1 to 5")

    comment = payload.get("comment", "")
    if not isinstance(comment, str):
        raise ApiError(400, "invalid_feedback", "Comment must be text")
    comment = comment.strip()
    if len(comment) > MAX_COMMENT_CHARS:
        raise ApiError(400, "invalid_feedback", "Comment must be no more than 1000 characters")

    return rating, comment


def save_feedback(
    payload: dict[str, Any],
    *,
    dynamodb: Any,
    table_name: str,
    source_ip: str,
    user_id: str,
    now: int | None = None,
) -> dict[str, Any]:
    """Record a review only if the account cooldown and daily limits permit it.

    The source key is a rotating per-day hash derived from API Gateway's
    requestContext.http.sourceIp, never a forwarded header supplied by a
    browser. The key is only kept for a few days, independently of the review.
    """
    if not table_name:
        raise ApiError(503, "feedback_unavailable", "Website feedback is temporarily unavailable")

    rating, comment = validate_feedback(payload)
    timestamp = int(time.time()) if now is None else int(now)
    cooldown_key = _cooldown_key(user_id)
    eligibility = feedback_status(dynamodb=dynamodb, table_name=table_name, user_id=user_id, now=timestamp)
    if not eligibility["can_submit"]:
        raise FeedbackCooldownError(eligibility)
    next_allowed_at = timestamp + FEEDBACK_COOLDOWN_SECONDS
    day = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d")
    created_at = datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")

    # Do not persist source addresses. Missing gateway source addresses share
    # one low-volume bucket, rather than trusting spoofable X-Forwarded-For.
    source = source_ip if isinstance(source_ip, str) and source_ip else "unknown"
    source_digest = hashlib.sha256(f"{day}:{source}".encode("utf-8")).hexdigest()
    source_key = f"limit#source#{day}#{source_digest}"
    daily_key = f"limit#global#{day}"
    counter_expires = timestamp + COUNTER_RETENTION_SECONDS

    def counter_update(key: str, limit: int) -> dict[str, Any]:
        return {
            "Update": {
                "TableName": table_name,
                "Key": {"feedback_id": {"S": key}},
                "UpdateExpression": "SET #count = if_not_exists(#count, :zero) + :one, #ttl = :ttl",
                "ConditionExpression": "attribute_not_exists(#count) OR #count < :limit",
                "ExpressionAttributeNames": {"#count": "submissions", "#ttl": "ttl_epoch"},
                "ExpressionAttributeValues": {
                    ":zero": {"N": "0"},
                    ":one": {"N": "1"},
                    ":limit": {"N": str(limit)},
                    ":ttl": {"N": str(counter_expires)},
                },
            }
        }

    item: dict[str, dict[str, str]] = {
        "feedback_id": {"S": f"feedback#{uuid.uuid4().hex}"},
        "rating": {"N": str(rating)},
        "created_at": {"S": created_at},
        "ttl_epoch": {"N": str(timestamp + FEEDBACK_RETENTION_SECONDS)},
    }
    if comment:
        item["comment"] = {"S": comment}

    try:
        dynamodb.transact_write_items(
            TransactItems=[
                {"Put": {
                    "TableName": table_name,
                    "Item": {
                        "feedback_id": {"S": cooldown_key},
                        "next_allowed_at": {"N": str(next_allowed_at)},
                        # Delayed TTL deletion cannot extend the cooldown: the
                        # condition compares time, not the marker's existence.
                        "ttl_epoch": {"N": str(next_allowed_at + COUNTER_RETENTION_SECONDS)},
                    },
                    "ConditionExpression": "attribute_not_exists(feedback_id) OR #next <= :now",
                    "ExpressionAttributeNames": {"#next": "next_allowed_at"},
                    "ExpressionAttributeValues": {":now": {"N": str(timestamp)}},
                }},
                counter_update(daily_key, MAX_DAILY_SUBMISSIONS),
                counter_update(source_key, MAX_PER_SOURCE_DAILY),
                {"Put": {"TableName": table_name, "Item": item, "ConditionExpression": "attribute_not_exists(feedback_id)"}},
            ]
        )
    except Exception as exc:
        if _is_conditional(exc):
            # A concurrent submission may have consumed the cooldown after our
            # first read. Read it strongly consistently for an accurate date.
            eligibility = feedback_status(dynamodb=dynamodb, table_name=table_name, user_id=user_id, now=timestamp)
            if not eligibility["can_submit"]:
                raise FeedbackCooldownError(eligibility) from None
            raise ApiError(429, "feedback_limit_reached", "Feedback limit reached. Please try again another day") from None
        raise

    return {"submitted": True, **_eligibility(next_allowed_at, timestamp)}
