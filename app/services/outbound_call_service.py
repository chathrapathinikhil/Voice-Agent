from datetime import datetime, timedelta
from typing import Any, Dict, List
from urllib.parse import urlparse

from app.config import OUTBOUND_MAX_ATTEMPTS, OUTBOUND_RETRY_DELAY_MINUTES, PUBLIC_BASE_URL
from app.services.audit_service import log_audit_event
from app.services.twilio_service import start_outbound_voice_call
from app.storage.json_store import (
    get_session,
    get_leads,
    get_potential_lead_phone_numbers,
    get_sessions,
    upsert_session,
)

_ANSWERED_STATUSES = {"answered", "completed", "in-progress"}
_RETRYABLE_STATUSES = {"no-answer", "busy", "failed", "canceled"}


def normalize_phone_number(phone_number: str) -> str:
    raw = str(phone_number or "").strip()
    if raw.lower().startswith("whatsapp:"):
        raw = raw.replace("whatsapp:", "", 1)
    if raw.startswith("+"):
        return raw

    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    return raw


def _phone_key(phone_number: str) -> str:
    normalized = normalize_phone_number(phone_number)
    return "".join(ch for ch in normalized if ch.isdigit())


def _contacted_phone_keys() -> set[str]:
    keys = set()
    for lead in get_leads():
        key = _phone_key(lead.get("phone_number", ""))
        if key:
            keys.add(key)

    for session in get_sessions().values():
        if session.get("direction") != "outbound":
            continue
        if str(session.get("call_status", "")).lower() not in _ANSWERED_STATUSES and not session.get("complete"):
            continue
        key = _phone_key(session.get("phone_number", ""))
        if key:
            keys.add(key)
    return keys


def _origin(base_url: str | None = None) -> str:
    candidate = (base_url or "").strip().rstrip("/")
    parsed = urlparse(candidate)
    hostname = (parsed.hostname or "").lower()
    if not candidate or hostname in {"localhost", "127.0.0.1", "0.0.0.0"}:
        candidate = (PUBLIC_BASE_URL or "").strip().rstrip("/")

    origin = candidate
    if not origin:
        origin = "http://localhost:8000"
    return origin


def list_potential_lead_call_candidates() -> List[Dict[str, Any]]:
    contacted = _contacted_phone_keys()
    candidates = []
    seen = set()
    for raw_phone in get_potential_lead_phone_numbers():
        normalized = normalize_phone_number(raw_phone)
        key = _phone_key(normalized)
        if not key or key in seen:
            continue
        seen.add(key)
        candidates.append({
            "phone_number": normalized,
            "already_contacted": key in contacted,
        })
    return candidates


def start_potential_lead_calls(limit: int = 10, base_url: str | None = None, force: bool = False) -> Dict[str, Any]:
    max_calls = max(1, min(int(limit or 10), 100))
    origin = _origin(base_url)
    webhook_url = f"{origin}/voice/outbound-start"
    status_callback_url = f"{origin}/outbound/call-status"

    started = []
    skipped = []
    for candidate in list_potential_lead_call_candidates():
        phone_number = candidate["phone_number"]
        if candidate["already_contacted"] and not force:
            skipped.append({"phone_number": phone_number, "reason": "already_contacted"})
            continue
        if len(started) >= max_calls:
            skipped.append({"phone_number": phone_number, "reason": "batch_limit_reached"})
            continue

        try:
            call_sid = start_outbound_voice_call(phone_number, webhook_url, status_callback_url)
        except Exception as exc:
            log_audit_event(
                event_type="outbound_intake_call_failed",
                lead_id=None,
                actor="system",
                status="error",
                metadata={"phone_number": phone_number, "error": str(exc)},
            )
            skipped.append({"phone_number": phone_number, "reason": "twilio_error", "error": str(exc)})
            continue

        if not call_sid:
            skipped.append({"phone_number": phone_number, "reason": "twilio_not_configured"})
            continue

        now = datetime.utcnow().isoformat()
        upsert_session(call_sid, {
            "call_sid": call_sid,
            "phone_number": phone_number,
            "direction": "outbound",
            "source": "potential_leads",
            "status": "outbound_call_started",
            "call_status": "initiated",
            "attempt_count": 1,
            "next_retry_at": None,
            "created_at": now,
            "updated_at": now,
        })
        log_audit_event(
            event_type="outbound_intake_call_started",
            lead_id=None,
            actor="system",
            metadata={
                "phone_number": phone_number,
                "call_sid": call_sid,
                "webhook_url": webhook_url,
                "status_callback_url": status_callback_url,
                "attempt_count": 1,
            },
        )
        started.append({"phone_number": phone_number, "call_sid": call_sid})

    return {
            "status": "ok",
        "requested_limit": max_calls,
        "force": force,
        "started_count": len(started),
        "skipped_count": len(skipped),
        "started": started,
        "skipped": skipped,
    }


def record_outbound_call_status(call_sid: str, call_status: str) -> Dict[str, Any]:
    session = get_session(call_sid) or {"call_sid": call_sid}
    normalized_status = str(call_status or "").strip().lower()
    session["call_status"] = normalized_status
    session["status_updated_at"] = datetime.utcnow().isoformat()

    if normalized_status in _ANSWERED_STATUSES:
        session["status"] = "outbound_call_answered"
        session["next_retry_at"] = None
    elif normalized_status in _RETRYABLE_STATUSES:
        attempt_count = int(session.get("attempt_count", 1))
        session["status"] = "outbound_call_unanswered"
        if attempt_count < max(1, OUTBOUND_MAX_ATTEMPTS):
            session["next_retry_at"] = (
                datetime.utcnow() + timedelta(minutes=max(1, OUTBOUND_RETRY_DELAY_MINUTES))
            ).isoformat()
        else:
            session["next_retry_at"] = None
            session["status"] = "outbound_call_max_attempts_reached"

    upsert_session(call_sid, session)
    log_audit_event(
        event_type="outbound_intake_call_status",
        lead_id=session.get("lead_id"),
        actor="twilio",
        metadata={
            "call_sid": call_sid,
            "phone_number": session.get("phone_number"),
            "call_status": normalized_status,
            "next_retry_at": session.get("next_retry_at"),
            "attempt_count": session.get("attempt_count", 1),
        },
    )
    return session


def process_due_outbound_retries(base_url: str | None = None) -> Dict[str, Any]:
    now = datetime.utcnow()
    origin = _origin(base_url)
    webhook_url = f"{origin}/voice/outbound-start"
    status_callback_url = f"{origin}/outbound/call-status"
    retried = []
    skipped = []

    for old_call_sid, session in list(get_sessions().items()):
        if session.get("direction") != "outbound" or not session.get("next_retry_at"):
            continue
        try:
            retry_at = datetime.fromisoformat(str(session.get("next_retry_at")))
        except Exception:
            skipped.append({"call_sid": old_call_sid, "reason": "invalid_retry_time"})
            continue
        if retry_at > now:
            continue

        phone_number = normalize_phone_number(session.get("phone_number", ""))
        attempt_count = int(session.get("attempt_count", 1))
        if attempt_count >= max(1, OUTBOUND_MAX_ATTEMPTS):
            session["next_retry_at"] = None
            session["status"] = "outbound_call_max_attempts_reached"
            upsert_session(old_call_sid, session)
            skipped.append({"call_sid": old_call_sid, "phone_number": phone_number, "reason": "max_attempts_reached"})
            continue

        try:
            new_call_sid = start_outbound_voice_call(phone_number, webhook_url, status_callback_url)
        except Exception as exc:
            skipped.append({"call_sid": old_call_sid, "phone_number": phone_number, "reason": "twilio_error", "error": str(exc)})
            continue

        if not new_call_sid:
            skipped.append({"call_sid": old_call_sid, "phone_number": phone_number, "reason": "twilio_not_configured"})
            continue

        session["next_retry_at"] = None
        session["status"] = "outbound_call_retry_started"
        upsert_session(old_call_sid, session)

        new_session = dict(session)
        new_session.update({
            "call_sid": new_call_sid,
            "phone_number": phone_number,
            "direction": "outbound",
            "source": "potential_leads",
            "status": "outbound_call_started",
            "call_status": "initiated",
            "attempt_count": attempt_count + 1,
            "retry_of_call_sid": old_call_sid,
            "next_retry_at": None,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        })
        upsert_session(new_call_sid, new_session)
        log_audit_event(
            event_type="outbound_intake_call_retry_started",
            lead_id=session.get("lead_id"),
            actor="system",
            metadata={
                "phone_number": phone_number,
                "old_call_sid": old_call_sid,
                "new_call_sid": new_call_sid,
                "attempt_count": attempt_count + 1,
            },
        )
        retried.append({"phone_number": phone_number, "old_call_sid": old_call_sid, "new_call_sid": new_call_sid})

    return {"status": "ok", "retried_count": len(retried), "skipped_count": len(skipped), "retried": retried, "skipped": skipped}
