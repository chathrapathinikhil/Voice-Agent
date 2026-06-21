import base64
from datetime import datetime
from urllib.request import Request as UrlRequest, urlopen

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response
from twilio.twiml.messaging_response import MessagingResponse

from app.config import (
    TWILIO_ACCOUNT_SID,
    TWILIO_AUTH_TOKEN,
    UPLOAD_ALLOWED_CONTENT_TYPES,
    UPLOAD_MAX_FILE_SIZE_MB,
)
from app.services.audit_service import log_audit_event
from app.storage.json_store import get_open_lead_by_phone, save_uploaded_document, upsert_lead

router = APIRouter(prefix="/sms", tags=["sms"])


_EXTENSIONS = {
    "application/pdf": "pdf",
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/heic": "heic",
    "image/heif": "heif",
}


def _basic_auth_header() -> str:
    raw = f"{TWILIO_ACCOUNT_SID}:{TWILIO_AUTH_TOKEN}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _download_twilio_media(media_url: str, max_bytes: int) -> bytes:
    req = UrlRequest(media_url, headers={"Authorization": _basic_auth_header()})
    with urlopen(req, timeout=20) as resp:
        content = resp.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ValueError(f"File is too large. Maximum allowed size is {UPLOAD_MAX_FILE_SIZE_MB} MB.")
    return content


def _store_inbound_media(form_items: dict) -> None:
    from_number = str(form_items.get("From", "")).strip()
    message_sid = str(form_items.get("MessageSid") or form_items.get("SmsMessageSid") or "")
    num_media = int(form_items.get("NumMedia") or 0)
    lead = get_open_lead_by_phone(from_number)

    if not lead:
        log_audit_event(
            event_type="inbound_media_unmatched",
            actor="client",
            status="error",
            metadata={"from": from_number, "message_sid": message_sid, "num_media": num_media},
        )
        return

    max_bytes = max(1, UPLOAD_MAX_FILE_SIZE_MB) * 1024 * 1024
    stored_count = 0
    for index in range(num_media):
        media_url = str(form_items.get(f"MediaUrl{index}") or "").strip()
        content_type = str(form_items.get(f"MediaContentType{index}") or "application/octet-stream").lower()
        if not media_url:
            continue
        if content_type not in UPLOAD_ALLOWED_CONTENT_TYPES:
            log_audit_event(
                event_type="inbound_media_rejected",
                lead_id=lead.get("id"),
                actor="client",
                status="error",
                metadata={
                    "reason": "unsupported_content_type",
                    "content_type": content_type,
                    "message_sid": message_sid,
                    "media_index": index,
                },
            )
            continue

        try:
            content = _download_twilio_media(media_url, max_bytes)
            ext = _EXTENSIONS.get(content_type, "bin")
            filename = f"inbound-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{message_sid or 'message'}-{index}.{ext}"
            stored_file = save_uploaded_document(
                lead_id=lead["id"],
                filename=filename,
                content=content,
                content_type=content_type,
            )
            lead.setdefault("documents", []).append({
                "document_type": "Client Message Attachment",
                "filename": stored_file["filename"],
                "path": stored_file["path"],
                "size_bytes": stored_file["size_bytes"],
                "content_type": content_type,
                "transport": "sms_or_whatsapp_media",
                "message_sid": message_sid,
            })
            stored_count += 1
            log_audit_event(
                event_type="document_uploaded",
                lead_id=lead.get("id"),
                actor="client",
                metadata={
                    "transport": "sms_or_whatsapp_media",
                    "content_type": content_type,
                    "size_bytes": stored_file["size_bytes"],
                    "message_sid": message_sid,
                    "media_index": index,
                },
            )
        except Exception as exc:
            log_audit_event(
                event_type="inbound_media_failed",
                lead_id=lead.get("id"),
                actor="client",
                status="error",
                metadata={
                    "error": str(exc),
                    "content_type": content_type,
                    "message_sid": message_sid,
                    "media_index": index,
                },
            )

    if stored_count:
        lead["status"] = "Documents Received"
        upsert_lead(lead)


@router.post("")
async def sms_webhook(request: Request, background_tasks: BackgroundTasks):
    form = await request.form()
    form_items = dict(form)
    from_number = str(form_items.get("From", "")).strip()
    body = str(form_items.get("Body", "")).strip()
    num_media = int(form_items.get("NumMedia") or 0)
    print("Incoming SMS/WhatsApp from", from_number, ":", body, "media:", num_media)

    response = MessagingResponse()
    if num_media > 0:
        background_tasks.add_task(_store_inbound_media, form_items)
        response.message("Thanks. We received your attachment and are adding it to your intake file.")
    else:
        response.message(
            "Thanks. To send documents for this demo, reply to this message with accident photos, a PDF police report, "
            "medical bills, or insurance images."
        )
    return Response(content=str(response), media_type="application/xml")
