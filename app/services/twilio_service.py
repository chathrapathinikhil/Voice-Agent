import json
from typing import Any, Dict, Optional
from twilio.rest import Client
from app.config import (
    TWILIO_ACCOUNT_SID,
    TWILIO_AUTH_TOKEN,
    TWILIO_PHONE_NUMBER,
    TWILIO_WHATSAPP_NUMBER,
    TWILIO_WHATSAPP_CONTENT_SID,
    TWILIO_WHATSAPP_UPLOAD_LINK_VAR,
)


def _twilio_client() -> Optional[Client]:
    if not TWILIO_ACCOUNT_SID or not TWILIO_AUTH_TOKEN:
        return None
    return Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)


def _send_message(from_number: str, to_number: str, message: str, channel_name: str) -> Optional[str]:
    client = _twilio_client()
    if not client or not from_number:
        print(f"Twilio credentials missing. {channel_name} message not sent.")
        return None

    msg = client.messages.create(
        body=message,
        from_=from_number,
        to=to_number,
    )
    return msg.sid


def send_sms(to_number: str, message: str) -> Optional[str]:
    return _send_message(TWILIO_PHONE_NUMBER, to_number, message, "SMS")


def start_outbound_voice_call(
    to_number: str,
    webhook_url: str,
    status_callback_url: str | None = None,
) -> Optional[str]:
    client = _twilio_client()
    if not client or not TWILIO_PHONE_NUMBER:
        print("Twilio credentials missing. Outbound voice call not started.")
        return None

    kwargs = {
        "to": to_number,
        "from_": TWILIO_PHONE_NUMBER,
        "url": webhook_url,
        "method": "POST",
    }
    if status_callback_url:
        kwargs["status_callback"] = status_callback_url
        kwargs["status_callback_method"] = "POST"
        kwargs["status_callback_event"] = ["initiated", "ringing", "answered", "completed"]

    call = client.calls.create(**kwargs)
    return call.sid


def send_whatsapp(
    to_number: str,
    message: str,
    content_sid: Optional[str] = None,
    content_variables: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    if not to_number:
        return None

    client = _twilio_client()
    whatsapp_to = to_number if to_number.lower().startswith("whatsapp:") else f"whatsapp:{to_number}"
    from_number = TWILIO_WHATSAPP_NUMBER or (
        f"whatsapp:{TWILIO_PHONE_NUMBER}" if TWILIO_PHONE_NUMBER else ""
    )
    if not client or not from_number:
        print("Twilio credentials missing. WhatsApp message not sent.")
        return None

    # Use Content API template when content_sid is provided.
    if content_sid:
        kwargs: Dict[str, Any] = {
            "from_": from_number,
            "to": whatsapp_to,
            "content_sid": content_sid,
        }
        if content_variables:
            kwargs["content_variables"] = json.dumps(content_variables)
        msg = client.messages.create(**kwargs)
        return msg.sid

    # Plain-text fallback.
    return _send_message(from_number, whatsapp_to, message, "WhatsApp")


def send_whatsapp_upload_link(to_number: str, upload_link: str) -> Optional[str]:
    """Send the secure upload link via WhatsApp, using a Content template if configured."""
    if TWILIO_WHATSAPP_CONTENT_SID:
        variables = {TWILIO_WHATSAPP_UPLOAD_LINK_VAR: upload_link}
        return send_whatsapp(
            to_number,
            message="",
            content_sid=TWILIO_WHATSAPP_CONTENT_SID,
            content_variables=variables,
        )
    # No template configured — send plain-text message.
    body = (
        "Thank you for contacting our intake team. "
        "For this demo, you can reply to this WhatsApp with accident photos, PDFs, medical bills, or insurance images. "
        "Backup upload link: "
        f"{upload_link} "
        "If you did not request this message, you can ignore it."
    )
    return send_whatsapp(to_number, body)
