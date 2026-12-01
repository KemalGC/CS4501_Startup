"""AWS HTTP API v2 Lambda handler for StrokeSense.

GET /health and the fixed public sample are public. Feedback, personal upload, analysis, job and report routes
require a Cognito JWT verified by API Gateway; this code trusts
only claims in requestContext. Never expose a public Lambda Function URL.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from typing import Any

from .core import ApiError, AwsBackend, Settings
from .feedback import (FEEDBACK_COOLDOWN_SECONDS, FEEDBACK_POLICY_VERSION, FeedbackCooldownError,
                       MAX_FEEDBACK_BODY_BYTES, feedback_status, save_feedback, validate_feedback)
from .deletion import delete_owned_analysis
from .guest_demo import OWNER_PREFIX as PUBLIC_SAMPLE_OWNER_PREFIX, TOKEN_HEADER, sample_demo
from .library import admin_video_url, change_review_consent, list_owner_jobs, list_review_jobs, require_admin


LOGGER = logging.getLogger(__name__)
MAX_JSON_BODY_BYTES = 256 * 1024
JOB_ROUTE = re.compile(r"^/analysis/jobs/([a-f0-9]{32})$")
REVIEW_ROUTE = re.compile(r"^/analysis/jobs/([a-f0-9]{32})/review$")
DELETE_ROUTE = re.compile(r"^/analysis/jobs/([a-f0-9]{32})/delete$")
ADMIN_VIDEO_ROUTE = re.compile(r"^/admin/videos/([a-f0-9]{32})$")
REPORT_ROUTE = re.compile(r"^/reports/([a-f0-9]{32})$")
REPORT_ARTIFACTS_ROUTE = re.compile(r"^/reports/([a-f0-9]{32})/artifacts$")


def _response(status: int, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "cache-control": "no-store"},
        "body": json.dumps(payload, separators=(",", ":")),
        "isBase64Encoded": False,
    }


def _user_id(event: dict[str, Any]) -> str:
    auth = event.get("requestContext", {}).get("authorizer", {})
    claims = auth.get("jwt", {}).get("claims", {}) if isinstance(auth, dict) else {}
    user_id = claims.get("sub") if isinstance(claims, dict) else None
    if not isinstance(user_id, str) or not user_id.strip() or len(user_id) > 256 or user_id.startswith(PUBLIC_SAMPLE_OWNER_PREFIX):
        raise ApiError(401, "unauthorized", "Valid Cognito sign-in is required")
    return user_id


def _body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body", "")
    if raw is None or raw == "":
        return {}
    if not isinstance(raw, str):
        raise ApiError(400, "invalid_json", "A JSON object is required")
    try:
        data = base64.b64decode(raw, validate=True) if event.get("isBase64Encoded") else raw.encode("utf-8")
        if len(data) > MAX_JSON_BODY_BYTES:
            raise ApiError(413, "request_too_large", "Request metadata is too large")
        decoded = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "invalid_json", "Request body must be valid JSON") from None
    if not isinstance(decoded, dict):
        raise ApiError(400, "invalid_json", "A JSON object is required")
    return decoded


def _build_service() -> AwsBackend:
    # Lambda execution roles supply credentials implicitly; no access keys are
    # accepted from requests or loaded from application configuration.
    import boto3
    from botocore.config import Config

    settings = Settings.from_env()
    return AwsBackend(
        settings,
        dynamodb=boto3.client("dynamodb"),
        # S3 can otherwise default presigned URLs to the legacy signer in
        # us-east-1, while browser media uses Signature Version 4 URLs.
        s3=boto3.client("s3", config=Config(
            signature_version="s3v4", s3={"addressing_style": "virtual"},
        )),
        batch=boto3.client("batch") if settings.batch_queue and settings.batch_definition else None,
    )


def _submit_feedback(event: dict[str, Any], user_id: str) -> dict[str, Any]:
    # Account identity and source come from API Gateway's verified request
    # context, never from request JSON, decoded browser JWTs or forwarded IPs.
    raw = event.get("body", "")
    if isinstance(raw, str):
        max_encoded_bytes = (
            4 * ((MAX_FEEDBACK_BODY_BYTES + 2) // 3)
            if event.get("isBase64Encoded") else MAX_FEEDBACK_BODY_BYTES
        )
        if len(raw.encode("utf-8")) > max_encoded_bytes:
            raise ApiError(413, "request_too_large", "Feedback request is too large")
    table_name = os.getenv("FEEDBACK_TABLE", "")
    if not table_name:
        raise ApiError(503, "feedback_unavailable", "Website feedback is temporarily unavailable")

    payload = _body(event)
    validate_feedback(payload)
    import boto3

    http = event.get("requestContext", {}).get("http", {})
    return save_feedback(
        payload,
        dynamodb=boto3.client("dynamodb"),
        table_name=table_name,
        source_ip=str(http.get("sourceIp") or "unknown"),
        user_id=user_id,
    )


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    try:
        http = event.get("requestContext", {}).get("http", {})
        method = str(http.get("method", event.get("httpMethod", ""))).upper()
        path = str(event.get("rawPath") or event.get("path") or "")

        if method == "GET" and path == "/health":
            # Advertise only the allowance this deployed API actually enforces.
            # Reading configuration does not create AWS clients or touch data.
            settings = Settings.from_env()
            return _response(200, {
                "status": "ok",
                "quota_ledger_version": 1,
                "free_allowance": settings.public_free_allowance(),
                "analysis_admission": settings.public_analysis_admission(),
                "feedback": {"policy_version": FEEDBACK_POLICY_VERSION,
                             "cooldown_seconds": FEEDBACK_COOLDOWN_SECONDS, "sign_in_required": True},
            })

        if path == "/public/sample" and method in ("GET", "POST"):
            if event.get("body") not in (None, "") or event.get("queryStringParameters") or event.get("rawQueryString"):
                raise ApiError(400, "invalid_request", "The public sample accepts no parameters")
            headers = event.get("headers") or {}
            if not isinstance(headers, dict):
                raise ApiError(400, "invalid_guest_session", "Invalid demo session")
            tokens = [value for key, value in headers.items()
                      if isinstance(key, str) and key.lower() == TOKEN_HEADER]
            if len(tokens) > 1:
                raise ApiError(400, "invalid_guest_session", "Invalid demo session")
            return _response(200, sample_demo(_build_service(),
                                             token=tokens[0] if tokens else None,
                                             start=method == "POST"))

        user_id = _user_id(event)
        if method == "POST" and path == "/feedback":
            return _response(201, _submit_feedback(event, user_id))
        if method == "GET" and path == "/feedback":
            import boto3
            return _response(200, feedback_status(
                dynamodb=boto3.client("dynamodb"), table_name=os.getenv("FEEDBACK_TABLE", ""), user_id=user_id,
            ))
        service = _build_service()

        if method == "GET" and path == "/account":
            return _response(200, service.account_status(user_id))
        if method == "POST" and path == "/uploads/start":
            return _response(201, service.start_upload(user_id, _body(event)))
        if method == "POST" and path == "/uploads/part":
            return _response(200, service.presign_part(user_id, _body(event)))
        if method == "POST" and path == "/uploads/complete":
            return _response(200, service.complete_upload(user_id, _body(event)))
        if method == "POST" and path == "/uploads/abort":
            return _response(200, service.abort_upload(user_id, _body(event)))
        if method == "POST" and path == "/analysis/jobs":
            return _response(202, service.submit_analysis(user_id, _body(event)))
        if method == "GET" and path == "/analysis/jobs":
            return _response(200, list_owner_jobs(service, user_id, event.get("queryStringParameters") or {}))
        match = DELETE_ROUTE.fullmatch(path)
        if method == "POST" and match:
            outcome = delete_owned_analysis(service, user_id, match.group(1))
            return _response(200 if outcome["status"] == "deleted" else 202, outcome)
        match = REVIEW_ROUTE.fullmatch(path)
        if method == "POST" and match:
            return _response(200, change_review_consent(service, user_id, match.group(1), _body(event)))
        if method == "GET" and path == "/admin/jobs":
            claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
            require_admin(claims)
            return _response(200, list_review_jobs(service, event.get("queryStringParameters") or {}))
        match = ADMIN_VIDEO_ROUTE.fullmatch(path)
        if method == "GET" and match:
            claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
            admin_sub = require_admin(claims)
            return _response(200, admin_video_url(service, admin_sub, match.group(1), http))
        match = JOB_ROUTE.fullmatch(path)
        if method == "GET" and match:
            return _response(200, service.job_status(user_id, match.group(1)))
        match = REPORT_ROUTE.fullmatch(path)
        if method == "GET" and match:
            return _response(200, service.report_url(user_id, match.group(1)))
        match = REPORT_ARTIFACTS_ROUTE.fullmatch(path)
        if method == "GET" and match:
            return _response(200, service.report_artifacts(user_id, match.group(1)))
        raise ApiError(404, "not_found", "Route not found")
    except ApiError as exc:
        if isinstance(exc, FeedbackCooldownError):
            response = _response(exc.status, {
                "error": {"code": exc.code, "message": exc.message},
                "feedback": exc.eligibility,
            })
            response["headers"]["retry-after"] = str(exc.eligibility["retry_after_seconds"])
            return response
        return _response(exc.status, {"error": {"code": exc.code, "message": exc.message}})
    except Exception:
        LOGGER.exception("AWS backend request failed")
        return _response(503, {"error": {"code": "service_unavailable", "message": "The service is temporarily unavailable"}})
