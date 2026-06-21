import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from app.config import FOLLOW_UP_ENABLED, FOLLOW_UP_SCHEDULE_DAYS
from app.services.audit_service import log_audit_event
from app.services.secure_links import generate_secure_upload_link
from app.services.twilio_service import send_sms, send_whatsapp
from app.config import TWILIO_WHATSAPP_NUMBER
from app.storage.json_store import get_leads, upsert_lead

_SKIP_STATUSES = {"retainer signed", "closed", "follow-up complete"}
_DOCS_RECEIVED_STATUSES = {"documents received"}


def schedule_follow_ups(lead: Dict[str, Any]) -> Dict[str, Any]:
    """Attach a follow-up schedule to a lead immediately after intake completes."""
    if not FOLLOW_UP_ENABLED:
        return lead

    now = datetime.utcnow()
    follow_ups = []
    for days in FOLLOW_UP_SCHEDULE_DAYS:
        label = f"day{days}"
        follow_ups.append({
            "id": str(uuid.uuid4()),
            "type": label,
            "scheduled_at": (now + timedelta(days=days)).isoformat(),
            "sent_at": None,
            "status": "pending",
            "channel": None,
            "message_sid": None,
        })

    lead["follow_ups"] = follow_ups
    return lead


def get_pending_follow_ups() -> List[Dict[str, Any]]:
    """Return all follow-up items that are past their scheduled time and still pending."""
    now = datetime.utcnow()
    results = []
    for lead in get_leads():
        status = str(lead.get("status", "")).strip().lower()
        if status in _SKIP_STATUSES:
            continue
        for fu in lead.get("follow_ups") or []:
            if fu.get("status") != "pending":
                continue
            try:
                if datetime.fromisoformat(fu["scheduled_at"]) <= now:
                    results.append({"lead": lead, "follow_up": fu})
            except Exception:
                pass
    return results


def process_pending_follow_ups() -> Dict[str, int]:
    """Send all due follow-up messages and update their status on the lead."""
    pending = get_pending_follow_ups()
    counts = {"sent": 0, "failed": 0, "skipped": 0}

    for item in pending:
        lead: Dict[str, Any] = item["lead"]
        fu: Dict[str, Any] = item["follow_up"]
        lead_id = lead.get("id")
        phone = lead.get("phone_number")
        status = str(lead.get("status", "")).strip().lower()

        if not phone:
            _resolve_follow_up(lead, fu, "skipped", skip_reason="no_phone")
            counts["skipped"] += 1
            continue

        if status in _SKIP_STATUSES:
            _resolve_follow_up(lead, fu, "skipped", skip_reason="lead_closed_or_signed")
            counts["skipped"] += 1
            continue

        if status in _DOCS_RECEIVED_STATUSES and fu.get("type") == "day1":
            _resolve_follow_up(lead, fu, "skipped", skip_reason="documents_already_received")
            counts["skipped"] += 1
            continue

        try:
            msg_sid, channel_used = _send_follow_up_message(lead, fu)
            _resolve_follow_up(lead, fu, "sent", channel=channel_used, message_sid=msg_sid)
            counts["sent"] += 1
            log_audit_event(
                event_type="follow_up_sent",
                lead_id=lead_id,
                metadata={"type": fu["type"], "channel": channel_used, "message_sid": msg_sid},
            )
            # Mark lead as follow-up complete on last scheduled follow-up
            max_day = max(FOLLOW_UP_SCHEDULE_DAYS, default=0)
            if fu.get("type") == f"day{max_day}":
                lead["status"] = "Follow-up Complete"
                upsert_lead(lead)

        except Exception as exc:
            _resolve_follow_up(lead, fu, "failed", error=str(exc))
            counts["failed"] += 1
            log_audit_event(
                event_type="follow_up_failed",
                lead_id=lead_id,
                status="error",
                metadata={"type": fu["type"], "error": str(exc)},
            )
            print(f"Follow-up send failed for lead {lead_id} ({fu['type']}): {exc}")

    return counts


def send_manual_follow_up(lead_id: str) -> Dict[str, Any]:
    """Immediately send a follow-up to a specific lead regardless of schedule."""
    from app.storage.json_store import get_lead
    lead = get_lead(lead_id)
    if not lead:
        return {"error": "Lead not found"}

    phone = lead.get("phone_number")
    if not phone:
        return {"error": "No phone number on lead"}

    follow_up_type = "manual"
    message = _follow_up_message("manual", lead, include_upload_link=True)

    try:
        msg_sid, channel_used = _dispatch_message(phone, message)
        fu_entry = {
            "id": str(uuid.uuid4()),
            "type": follow_up_type,
            "scheduled_at": datetime.utcnow().isoformat(),
            "sent_at": datetime.utcnow().isoformat(),
            "status": "sent",
            "channel": channel_used,
            "message_sid": msg_sid,
        }
        lead.setdefault("follow_ups", []).append(fu_entry)
        upsert_lead(lead)
        log_audit_event(
            event_type="follow_up_manual_sent",
            lead_id=lead_id,
            metadata={"channel": channel_used, "message_sid": msg_sid},
        )
        return {"status": "sent", "channel": channel_used, "message_sid": msg_sid}
    except Exception as exc:
        log_audit_event(
            event_type="follow_up_manual_failed",
            lead_id=lead_id,
            status="error",
            metadata={"error": str(exc)},
        )
        return {"error": str(exc)}


# ── internals ──────────────────────────────────────────────────────────────


def _send_follow_up_message(
    lead: Dict[str, Any], fu: Dict[str, Any]
) -> tuple[Optional[str], str]:
    phone = lead.get("phone_number", "")
    fu_type = fu.get("type", "")
    message = _follow_up_message(fu_type, lead, include_upload_link=fu_type in {"day1", "manual"})
    return _dispatch_message(phone, message)


def _dispatch_message(
    phone: str,
    message: str,
) -> tuple[Optional[str], str]:
    """Attempt WhatsApp first, fall back to SMS. Returns (sid, channel)."""
    channel = "sms"
    if TWILIO_WHATSAPP_NUMBER:
        try:
            sid = send_whatsapp(phone, message)
            return sid, "whatsapp"
        except Exception as wa_exc:
            print(f"WhatsApp follow-up failed, trying SMS: {wa_exc}")

    sid = send_sms(phone, message)
    return sid, channel


def _resolve_follow_up(
    lead: Dict[str, Any],
    fu: Dict[str, Any],
    status: str,
    *,
    channel: Optional[str] = None,
    message_sid: Optional[str] = None,
    skip_reason: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    fu["status"] = status
    if status == "sent":
        fu["sent_at"] = datetime.utcnow().isoformat()
        fu["channel"] = channel
        fu["message_sid"] = message_sid
    if skip_reason:
        fu["skip_reason"] = skip_reason
    if error:
        fu["error"] = error

    follow_ups = lead.get("follow_ups") or []
    for i, existing in enumerate(follow_ups):
        if existing.get("id") == fu.get("id"):
            follow_ups[i] = fu
            break
    lead["follow_ups"] = follow_ups
    upsert_lead(lead)


def _follow_up_message(fu_type: str, lead: Dict[str, Any], include_upload_link: bool = False) -> str:
    first = (lead.get("first_name") or "there").split()[0]
    messages = {
        "day1": (
            f"Hi {first}, this is your intake team following up. We have reviewed your case summary. "
            "For this demo, please reply to this message with accident photos, a PDF police report, medical bills, "
            "or insurance images."
        ),
        "day3": (
            f"Hi {first}, we still haven't received your case documents. "
            "You can send them by replying directly to this message with photos, PDFs, bills, or insurance images."
        ),
        "day7": (
            f"Hi {first}, this is our final follow-up. If you'd like to proceed, reply here with your documents or call us back. "
            "We're here to help."
        ),
        "manual": (
            f"Hi {first}, your intake team is reaching out. For this demo, reply to this message with accident photos, "
            "a PDF police report, medical bills, or insurance images so we can add them to your file."
        ),
    }
    message = messages.get(fu_type, f"Hi {first}, this is a follow-up from your intake team.")
    if include_upload_link and lead.get("id"):
        upload_link = generate_secure_upload_link(lead["id"])
        message = f"{message}\n\nYou can also use this upload link: {upload_link}"
    return message
