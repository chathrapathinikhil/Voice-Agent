import hashlib
import hmac
import os
import secrets
import time
from datetime import datetime, timedelta
from urllib.parse import quote, urlparse, urlunparse
from uuid import uuid4

from app.config import (
    PUBLIC_BASE_URL,
    UPLOAD_LINK_MAX_USES,
    UPLOAD_LINK_SECRET,
    UPLOAD_LINK_TTL_MINUTES,
    UPLOAD_OTP_MAX_ATTEMPTS,
    UPLOAD_OTP_TTL_MINUTES,
)
from app.storage.json_store import get_upload_token_by_hash, upsert_upload_token

_PROCESS_FALLBACK_SECRET = os.urandom(32)


def _secret_key() -> bytes:
    if UPLOAD_LINK_SECRET:
        return UPLOAD_LINK_SECRET.encode("utf-8")
    # Falls back to a process-local secret if not configured.
    # For production, set UPLOAD_LINK_SECRET in .env.
    return _PROCESS_FALLBACK_SECRET


def _sign(payload: str) -> str:
    return hmac.new(_secret_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _hash_otp(token_record: dict, otp_code: str) -> str:
    payload = f"{token_record.get('token_hash', '')}:{token_record.get('lead_id', '')}:{otp_code}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _canonical_public_base_url(base_url: str | None = None) -> str:
    candidate = (base_url or PUBLIC_BASE_URL or "").strip().rstrip("/")
    if not candidate:
        return "http://localhost:8000"

    parsed = urlparse(candidate)
    hostname = (parsed.hostname or "").lower()
    if hostname in {"localhost", "127.0.0.1", "0.0.0.0"}:
        fallback = urlparse(PUBLIC_BASE_URL.rstrip("/"))
        if fallback.scheme and fallback.hostname and fallback.hostname.lower() not in {"localhost", "127.0.0.1", "0.0.0.0"}:
            parsed = fallback

    return urlunparse(parsed).rstrip("/")


def generate_secure_upload_link(lead_id: str, base_url: str | None = None) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.utcnow()
    expires_at = now + timedelta(minutes=max(1, UPLOAD_LINK_TTL_MINUTES))
    token_record = {
        "id": str(uuid4()),
        "lead_id": lead_id,
        "token_hash": _hash_token(token),
        "expires_at": expires_at.isoformat(),
        "max_uses": max(1, UPLOAD_LINK_MAX_USES),
        "uses": 0,
        "revoked": False,
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
        "last_accessed_at": None,
        "last_used_at": None,
        "consent_accepted_at": None,
    }
    upsert_upload_token(token_record)
    origin = _canonical_public_base_url(base_url)
    return f"{origin}/secure-upload?t={quote(token)}"


def validate_upload_token(raw_token: str) -> tuple[bool, str, dict | None]:
    token = (raw_token or "").strip()
    if not token:
        return False, "missing_token", None

    token_record = get_upload_token_by_hash(_hash_token(token))
    if not token_record:
        return False, "token_not_found", None

    if token_record.get("revoked"):
        return False, "token_revoked", token_record

    try:
        expires_at = datetime.fromisoformat(str(token_record.get("expires_at", "")))
    except Exception:
        return False, "invalid_expiration", token_record

    if expires_at < datetime.utcnow():
        return False, "token_expired", token_record

    if int(token_record.get("uses", 0)) >= int(token_record.get("max_uses", 1)):
        return False, "use_limit_reached", token_record

    return True, "ok", token_record


def record_upload_token_access(token_record: dict) -> dict:
    token_record["last_accessed_at"] = datetime.utcnow().isoformat()
    token_record["access_count"] = int(token_record.get("access_count", 0)) + 1
    upsert_upload_token(token_record)
    return token_record


def record_upload_token_use(token_record: dict, *, consent_accepted: bool = False) -> dict:
    now = datetime.utcnow().isoformat()
    token_record["uses"] = int(token_record.get("uses", 0)) + 1
    token_record["last_used_at"] = now
    if consent_accepted and not token_record.get("consent_accepted_at"):
        token_record["consent_accepted_at"] = now
    upsert_upload_token(token_record)
    return token_record


def generate_upload_otp(token_record: dict, phone_number: str) -> str:
    now = datetime.utcnow()
    otp_code = f"{secrets.randbelow(1000000):06d}"
    token_record["otp_phone_number"] = phone_number
    token_record["otp_hash"] = _hash_otp(token_record, otp_code)
    token_record["otp_expires_at"] = (now + timedelta(minutes=max(1, UPLOAD_OTP_TTL_MINUTES))).isoformat()
    token_record["otp_attempts"] = 0
    token_record["otp_verified_at"] = None
    token_record["otp_requested_at"] = now.isoformat()
    upsert_upload_token(token_record)
    return otp_code


def verify_upload_otp(token_record: dict, otp_code: str) -> tuple[bool, str, dict]:
    code = "".join(ch for ch in str(otp_code or "") if ch.isdigit())
    if len(code) != 6:
        return False, "invalid_otp_format", token_record

    if int(token_record.get("otp_attempts", 0)) >= max(1, UPLOAD_OTP_MAX_ATTEMPTS):
        return False, "otp_attempt_limit_reached", token_record

    try:
        expires_at = datetime.fromisoformat(str(token_record.get("otp_expires_at", "")))
    except Exception:
        return False, "otp_not_requested", token_record

    if expires_at < datetime.utcnow():
        return False, "otp_expired", token_record

    token_record["otp_attempts"] = int(token_record.get("otp_attempts", 0)) + 1
    expected = str(token_record.get("otp_hash") or "")
    if not expected or not hmac.compare_digest(expected, _hash_otp(token_record, code)):
        upsert_upload_token(token_record)
        return False, "otp_incorrect", token_record

    token_record["otp_verified_at"] = datetime.utcnow().isoformat()
    upsert_upload_token(token_record)
    return True, "ok", token_record


def upload_otp_is_verified(token_record: dict) -> bool:
    return bool(token_record.get("otp_verified_at"))


def verify_secure_upload_link(lead_id: str, exp: str, sig: str) -> bool:
    try:
        expires_at = int(exp)
    except Exception:
        return False
    if expires_at < int(time.time()):
        return False
    payload = f"{lead_id}:{expires_at}"
    expected = _sign(payload)
    return hmac.compare_digest(expected, sig)
