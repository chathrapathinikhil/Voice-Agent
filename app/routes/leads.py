import html
from datetime import datetime

from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from app.config import UPLOAD_ALLOWED_CONTENT_TYPES, UPLOAD_MAX_FILE_SIZE_MB
from app.services.access_control import AccessConfigError, AccessDeniedError, authorize_request
from app.services.audit_service import log_audit_event
from app.services.twilio_service import send_whatsapp
from app.storage.json_store import get_leads, get_lead, upsert_lead, save_uploaded_document
from app.services.secure_links import (
    generate_upload_otp,
    record_upload_token_access,
    record_upload_token_use,
    upload_otp_is_verified,
    validate_upload_token,
    verify_upload_otp,
    verify_secure_upload_link,
)

router = APIRouter(tags=["leads"])


def _enforce_api_role(request: Request, allowed_roles: set[str]) -> None:
    try:
        authorize_request(request, allowed_roles)
    except AccessConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


def _enforce_page_role(request: Request, allowed_roles: set[str]) -> tuple[str, str] | HTMLResponse:
    try:
        authorize_request(request, allowed_roles)
        role = (request.headers.get("X-User-Role") or request.query_params.get("role") or "").strip()
        token = (request.headers.get("X-Access-Token") or request.query_params.get("token") or "").strip()
        return role, token
    except AccessConfigError as exc:
        return HTMLResponse(f"<h2>Access control misconfigured</h2><p>{exc}</p>", status_code=503)
    except AccessDeniedError as exc:
        return HTMLResponse(f"<h2>Access denied</h2><p>{exc}</p>", status_code=403)


def _append_audit_event_to_lead(lead: dict, event: dict) -> None:
    lead.setdefault("audit_events", []).append(event)


def _validate_upload_file(filename: str, content_type: str, content: bytes) -> tuple[bool, str]:
    if not filename or not filename.strip():
        return False, "Missing filename."
    max_bytes = max(1, UPLOAD_MAX_FILE_SIZE_MB) * 1024 * 1024
    if len(content) > max_bytes:
        return False, f"File is too large. Maximum allowed size is {UPLOAD_MAX_FILE_SIZE_MB} MB."
    normalized_type = (content_type or "application/octet-stream").lower()
    if normalized_type not in UPLOAD_ALLOWED_CONTENT_TYPES:
        allowed = ", ".join(UPLOAD_ALLOWED_CONTENT_TYPES)
        return False, f"Unsupported file type: {normalized_type}. Allowed types: {allowed}."
    return True, "ok"


def _safe_filename(filename: str) -> str:
    return filename.replace("/", "_").replace("\\", "_").strip()


def _normalize_phone(phone_number: str) -> str:
    text = str(phone_number or "").strip().lower()
    if text.startswith("whatsapp:"):
        text = text.replace("whatsapp:", "", 1)
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def _phone_matches_lead(input_phone: str, lead: dict) -> bool:
    expected = _normalize_phone(lead.get("phone_number", ""))
    confirmed = _normalize_phone(lead.get("contact_phone_confirmed", ""))
    provided = _normalize_phone(input_phone)
    return bool(provided and provided in {expected, confirmed})


def _sms_destination_phone(input_phone: str, lead: dict) -> str:
    lead_phone = str(lead.get("phone_number") or "").strip()
    if lead_phone.lower().startswith("whatsapp:"):
        lead_phone = lead_phone.replace("whatsapp:", "", 1)
    if lead_phone.startswith("+"):
        return lead_phone

    raw_input = str(input_phone or "").strip()
    if raw_input.startswith("+"):
        return raw_input

    digits = "".join(ch for ch in raw_input if ch.isdigit())
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    return raw_input


def _has_recent_active_otp(token_record: dict, seconds: int = 60) -> bool:
    if token_record.get("otp_verified_at"):
        return False
    try:
        expires_at = datetime.fromisoformat(str(token_record.get("otp_expires_at", "")))
        requested_at = datetime.fromisoformat(str(token_record.get("otp_requested_at", "")))
    except Exception:
        return False
    now = datetime.utcnow()
    return expires_at > now and (now - requested_at).total_seconds() <= seconds


def _secure_upload_shell(title: str, body: str) -> str:
    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>{html.escape(title)}</title>
        <style>
            body {{ font-family: Arial, sans-serif; max-width: 680px; margin: 40px auto; padding: 20px; color: #0f172a; }}
            .card {{ border: 1px solid #ddd; border-radius: 12px; padding: 24px; }}
            button {{ padding: 12px 18px; border: 0; border-radius: 8px; cursor: pointer; background: #2563eb; color: white; font-weight: 700; }}
            input, select {{ display: block; margin: 12px 0; padding: 10px; max-width: 100%; }}
            label {{ font-weight: 700; }}
            .consent {{ display: flex; gap: 10px; align-items: flex-start; margin: 16px 0; font-weight: 400; }}
            .consent input {{ margin-top: 4px; }}
            .hint {{ color: #475569; font-size: 14px; }}
            .error {{ color: #b91c1c; font-weight: 700; }}
        </style>
    </head>
    <body>
        <div class="card">
            {body}
        </div>
    </body>
    </html>
    """


def _render_phone_gate(raw_token: str, message: str = "") -> str:
    escaped_token = html.escape(raw_token, quote=True)
    notice = f"<p class='hint'>{html.escape(message)}</p>" if message else ""
    return _secure_upload_shell(
        "Verify Phone Number",
        f"""
        <h1>Verify your phone number</h1>
        <p>Enter the mobile number associated with this intake. We will send a WhatsApp one-time code before opening the secure upload form.</p>
        {notice}
        <form action="/secure-upload/request-otp" method="post" onsubmit="this.querySelector('button').disabled = true;">
            <input type="hidden" name="t" value="{escaped_token}" />
            <label>Phone number</label>
            <input type="tel" name="phone_number" autocomplete="tel" required />
            <button type="submit">Send Code</button>
        </form>
        """,
    )


def _render_otp_gate(raw_token: str, phone_number: str, message: str = "") -> str:
    escaped_token = html.escape(raw_token, quote=True)
    escaped_phone = html.escape(phone_number, quote=True)
    notice = f"<p class='hint'>{html.escape(message)}</p>" if message else ""
    return _secure_upload_shell(
        "Verify OTP",
        f"""
        <h1>Enter verification code</h1>
        <p>We sent a 6-digit code to {html.escape(phone_number)}.</p>
        {notice}
        <form action="/secure-upload/verify-otp" method="post" onsubmit="this.querySelector('button').disabled = true;">
            <input type="hidden" name="t" value="{escaped_token}" />
            <input type="hidden" name="phone_number" value="{escaped_phone}" />
            <label>Verification code</label>
            <input type="text" name="otp_code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{{6}}" maxlength="6" required />
            <button type="submit">Verify</button>
        </form>
        """,
    )


def _render_secure_upload_form(raw_token: str) -> str:
    escaped_token = html.escape(raw_token, quote=True)
    document_options = [
        "Accident Photos",
        "Police Report",
        "Medical Bills",
        "Insurance Information",
        "Repair Estimate",
        "Other",
    ]
    options_json = html.escape(str(document_options).replace("'", '"'), quote=False)
    return _secure_upload_shell(
        "Secure Upload Documents",
        f"""
        <h1>Secure Document Upload</h1>
        <p>This secure link is time-limited, limited-use, and OTP verified. Please upload your case documents below.</p>
        <p class="hint">Allowed file types: PDF, JPG, PNG, HEIC, HEIF. Maximum file size: {UPLOAD_MAX_FILE_SIZE_MB} MB.</p>
        <form id="secureUploadForm" action="/secure-upload" method="post" enctype="multipart/form-data">
            <input type="hidden" name="t" value="{escaped_token}" />
            <div id="uploadRows"></div>
            <label class="consent">
                <input id="consentBox" type="checkbox" name="consent" value="yes" required disabled />
                <span>I consent to securely submit these documents for intake review. I understand this demo upload is not legal advice and does not create an attorney-client relationship by itself. <strong>*</strong></span>
            </label>
            <button id="uploadButton" type="submit" disabled>Upload Securely</button>
        </form>
        <script>
            const documentOptions = {options_json};
            const rows = document.getElementById("uploadRows");
            const secureUploadForm = document.getElementById("secureUploadForm");
            const consentBox = document.getElementById("consentBox");
            const uploadButton = document.getElementById("uploadButton");

            function selectedTypes(exceptRow) {{
                return Array.from(rows.querySelectorAll(".upload-row"))
                    .filter((row) => row !== exceptRow)
                    .map((row) => row.querySelector("select").value)
                    .filter(Boolean);
            }}

            function availableOptions(row) {{
                const taken = new Set(selectedTypes(row));
                return documentOptions.filter((option) => !taken.has(option));
            }}

            function renderSelectOptions(select, row) {{
                const current = select.value;
                const available = availableOptions(row);
                select.innerHTML = '<option value="">Select document type</option>';
                available.forEach((option) => {{
                    const item = document.createElement("option");
                    item.value = option;
                    item.textContent = option;
                    select.appendChild(item);
                }});
                if (current && available.includes(current)) {{
                    select.value = current;
                }}
            }}

            function completedRows() {{
                return Array.from(rows.querySelectorAll(".upload-row")).filter((row) => {{
                    const select = row.querySelector("select");
                    const file = row.querySelector("input[type='file']");
                    return select.value && file.files.length > 0;
                }});
            }}

            function syncControls() {{
                const hasFile = completedRows().length > 0;
                consentBox.disabled = !hasFile;
                if (!hasFile) {{
                    consentBox.checked = false;
                }}
                uploadButton.disabled = !hasFile || !consentBox.checked;
            }}

            function refreshRows() {{
                const rowList = Array.from(rows.querySelectorAll(".upload-row"));
                rowList.forEach((row) => renderSelectOptions(row.querySelector("select"), row));

                const last = rowList[rowList.length - 1];
                const lastComplete = last && last.querySelector("select").value && last.querySelector("input[type='file']").files.length > 0;
                const hasRemaining = documentOptions.length > selectedTypes(null).length;
                if ((!last || lastComplete) && hasRemaining) {{
                    addRow();
                }}
                syncControls();
            }}

            function addRow() {{
                const row = document.createElement("div");
                row.className = "upload-row";
                row.style.borderTop = "1px solid #e2e8f0";
                row.style.paddingTop = "16px";
                row.style.marginTop = "16px";
                row.innerHTML = `
                    <label>Document type <strong>*</strong></label>
                    <select name="document_type"></select>
                    <label>File <strong>*</strong></label>
                    <input type="file" name="file" />
                    <button type="button" class="delete-row" style="background:#e2e8f0;color:#0f172a;">Delete</button>
                `;
                row.querySelector("select").addEventListener("change", refreshRows);
                row.querySelector("input[type='file']").addEventListener("change", refreshRows);
                row.querySelector(".delete-row").addEventListener("click", () => {{
                    row.remove();
                    if (!rows.querySelector(".upload-row")) {{
                        addRow();
                    }}
                    refreshRows();
                }});
                rows.appendChild(row);
                renderSelectOptions(row.querySelector("select"), row);
                syncControls();
            }}

            consentBox.addEventListener("change", syncControls);
            secureUploadForm.addEventListener("submit", (event) => {{
                if (completedRows().length === 0 || !consentBox.checked) {{
                    event.preventDefault();
                    syncControls();
                    return;
                }}
                Array.from(rows.querySelectorAll(".upload-row")).forEach((row) => {{
                    const select = row.querySelector("select");
                    const file = row.querySelector("input[type='file']");
                    if (!select.value || file.files.length === 0) {{
                        select.disabled = true;
                        file.disabled = true;
                    }}
                }});
            }});
            addRow();
        </script>
        """,
    )


@router.get("/api/leads")
async def list_leads(request: Request):
    _enforce_api_role(request, {"admin", "intake", "viewer"})
    return {"leads": get_leads()}


@router.get("/api/leads/{lead_id}")
async def read_lead(lead_id: str, request: Request):
    _enforce_api_role(request, {"admin", "intake", "viewer"})
    lead = get_lead(lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    return lead


@router.get("/upload/{lead_id}", response_class=HTMLResponse)
async def upload_page(lead_id: str, request: Request):
    auth_result = _enforce_page_role(request, {"admin", "intake", "viewer"})
    if isinstance(auth_result, HTMLResponse):
        return auth_result
    role, token = auth_result

    lead = get_lead(lead_id)
    if not lead:
        return HTMLResponse("<h2>Lead not found</h2>", status_code=404)

    auth_query = f"?role={role}&token={token}" if role and token else ""

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>Upload Documents</title>
        <style>
            body {{ font-family: Arial, sans-serif; max-width: 680px; margin: 40px auto; padding: 20px; }}
            .card {{ border: 1px solid #ddd; border-radius: 12px; padding: 24px; }}
            button {{ padding: 12px 18px; border: 0; border-radius: 8px; cursor: pointer; }}
            input, select {{ display: block; margin: 12px 0; }}
        </style>
    </head>
    <body>
        <div class="card">
            <h1>Upload Case Documents</h1>
            <p>Please upload accident photos, police report, medical bills, insurance info, or repair estimates.</p>
            <form action="/upload/{lead_id}{auth_query}" method="post" enctype="multipart/form-data">
                <label>Document type</label>
                <select name="document_type">
                    <option>Accident Photos</option>
                    <option>Police Report</option>
                    <option>Medical Bills</option>
                    <option>Insurance Information</option>
                    <option>Repair Estimate</option>
                    <option>Other</option>
                </select>
                <input type="file" name="file" required />
                <button type="submit">Upload</button>
            </form>
        </div>
    </body>
    </html>
    """


@router.post("/upload/{lead_id}", response_class=HTMLResponse)
async def upload_document(lead_id: str, request: Request, document_type: str = Form(...), file: UploadFile = File(...)):
    auth_result = _enforce_page_role(request, {"admin", "intake", "viewer"})
    if isinstance(auth_result, HTMLResponse):
        return auth_result

    lead = get_lead(lead_id)
    if not lead:
        return HTMLResponse("<h2>Lead not found</h2>", status_code=404)

    safe_name = _safe_filename(file.filename)
    content = await file.read()
    content_type = file.content_type or "application/octet-stream"
    is_valid, validation_message = _validate_upload_file(safe_name, content_type, content)
    if not is_valid:
        return HTMLResponse(f"<h2>Upload rejected</h2><p>{html.escape(validation_message)}</p>", status_code=400)

    stored_file = save_uploaded_document(
        lead_id=lead_id,
        filename=safe_name,
        content=content,
        content_type=content_type,
    )

    lead.setdefault("documents", []).append({
        "document_type": document_type,
        "filename": stored_file["filename"],
        "path": stored_file["path"],
        "size_bytes": stored_file["size_bytes"],
        "content_type": content_type,
        "transport": "internal_upload_page",
        "uploaded_at": datetime.utcnow().isoformat(),
    })
    upload_event = log_audit_event(
        event_type="document_uploaded",
        lead_id=lead_id,
        actor="staff_upload",
        metadata={
            "transport": "internal_upload_page",
            "document_type": document_type,
            "size_bytes": stored_file["size_bytes"],
        },
    )
    _append_audit_event_to_lead(lead, upload_event)
    lead["status"] = "Documents Received"
    upsert_lead(lead)

    return HTMLResponse("<h2>Upload successful</h2><p>Thank you. Your document was received.</p>")


@router.get("/secure-upload", response_class=HTMLResponse)
async def secure_upload_token_page(t: str):
    is_valid, reason, token_record = validate_upload_token(t)
    lead_id = (token_record or {}).get("lead_id")
    if not is_valid:
        log_audit_event(
            event_type="secure_upload_link_access",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": reason},
        )
        return HTMLResponse("<h2>Secure link invalid or expired</h2>", status_code=403)

    lead = get_lead(lead_id)
    if not lead:
        log_audit_event(
            event_type="secure_upload_link_access",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "lead_not_found"},
        )
        return HTMLResponse("<h2>Lead not found</h2>", status_code=404)

    record_upload_token_access(token_record)
    access_event = log_audit_event(
        event_type="secure_upload_link_access",
        lead_id=lead_id,
        actor="client",
        metadata={
            "status": "validated",
            "token_id": token_record.get("id"),
            "uses": token_record.get("uses", 0),
            "max_uses": token_record.get("max_uses", 1),
        },
    )
    _append_audit_event_to_lead(lead, access_event)
    upsert_lead(lead)

    if upload_otp_is_verified(token_record):
        return _render_secure_upload_form(t)

    return _render_phone_gate(t)


@router.post("/secure-upload/request-otp", response_class=HTMLResponse)
async def secure_upload_request_otp(t: str = Form(...), phone_number: str = Form(...)):
    is_valid, reason, token_record = validate_upload_token(t)
    lead_id = (token_record or {}).get("lead_id")
    if not is_valid:
        log_audit_event(
            event_type="secure_upload_otp_request",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": reason},
        )
        return HTMLResponse("<h2>Secure link invalid or expired</h2>", status_code=403)

    lead = get_lead(lead_id)
    if not lead:
        log_audit_event(
            event_type="secure_upload_otp_request",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "lead_not_found", "token_id": token_record.get("id")},
        )
        return HTMLResponse("<h2>Lead not found</h2>", status_code=404)

    if not _phone_matches_lead(phone_number, lead):
        failed_event = log_audit_event(
            event_type="secure_upload_otp_request",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "phone_mismatch", "token_id": token_record.get("id")},
        )
        _append_audit_event_to_lead(lead, failed_event)
        upsert_lead(lead)
        return HTMLResponse(_render_phone_gate(t, "We could not verify that phone number for this intake."), status_code=400)

    sms_phone = _sms_destination_phone(phone_number, lead)
    if _has_recent_active_otp(token_record):
        return _render_otp_gate(t, sms_phone, "A verification code was already sent. Please use the most recent code.")

    otp_code = generate_upload_otp(token_record, sms_phone)
    message_sid = send_whatsapp(
        sms_phone,
        f"Your secure document upload verification code is {otp_code}. It expires shortly.",
    )
    if not message_sid:
        failed_event = log_audit_event(
            event_type="secure_upload_otp_request",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "otp_delivery_unavailable", "token_id": token_record.get("id")},
        )
        _append_audit_event_to_lead(lead, failed_event)
        upsert_lead(lead)
        return HTMLResponse("<h2>Unable to send verification code</h2><p>Please contact the intake team.</p>", status_code=503)

    otp_event = log_audit_event(
        event_type="secure_upload_otp_sent",
        lead_id=lead_id,
        actor="client",
        metadata={"token_id": token_record.get("id"), "message_sid": message_sid, "channel": "whatsapp"},
    )
    _append_audit_event_to_lead(lead, otp_event)
    upsert_lead(lead)
    return _render_otp_gate(t, sms_phone)


@router.post("/secure-upload/verify-otp", response_class=HTMLResponse)
async def secure_upload_verify_otp(
    t: str = Form(...),
    phone_number: str = Form(...),
    otp_code: str = Form(...),
):
    is_valid, reason, token_record = validate_upload_token(t)
    lead_id = (token_record or {}).get("lead_id")
    if not is_valid:
        log_audit_event(
            event_type="secure_upload_otp_verify",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": reason},
        )
        return HTMLResponse("<h2>Secure link invalid or expired</h2>", status_code=403)

    is_verified, otp_reason, token_record = verify_upload_otp(token_record, otp_code)
    lead = get_lead(lead_id)
    if not is_verified:
        log_audit_event(
            event_type="secure_upload_otp_verify",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": otp_reason, "token_id": token_record.get("id")},
        )
        return HTMLResponse(_render_otp_gate(t, phone_number, "The verification code was invalid or expired."), status_code=400)

    if lead:
        otp_event = log_audit_event(
            event_type="secure_upload_otp_verified",
            lead_id=lead_id,
            actor="client",
            metadata={"token_id": token_record.get("id")},
        )
        _append_audit_event_to_lead(lead, otp_event)
        upsert_lead(lead)
    return _render_secure_upload_form(t)


@router.get("/secure-upload/{lead_id}", response_class=HTMLResponse)
async def secure_upload_page(lead_id: str, exp: str, sig: str):
    lead = get_lead(lead_id)
    if not lead:
        log_audit_event(
            event_type="secure_upload_link_access",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "lead_not_found"},
        )
        return HTMLResponse("<h2>Lead not found</h2>", status_code=404)
    if not verify_secure_upload_link(lead_id, exp, sig):
        failed_event = log_audit_event(
            event_type="secure_upload_link_access",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "invalid_or_expired"},
        )
        _append_audit_event_to_lead(lead, failed_event)
        upsert_lead(lead)
        return HTMLResponse("<h2>Secure link invalid or expired</h2>", status_code=403)

    access_event = log_audit_event(
        event_type="secure_upload_link_access",
        lead_id=lead_id,
        actor="client",
        metadata={"status": "validated"},
    )
    _append_audit_event_to_lead(lead, access_event)
    upsert_lead(lead)

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>Secure Upload Documents</title>
        <style>
            body {{ font-family: Arial, sans-serif; max-width: 680px; margin: 40px auto; padding: 20px; }}
            .card {{ border: 1px solid #ddd; border-radius: 12px; padding: 24px; }}
            button {{ padding: 12px 18px; border: 0; border-radius: 8px; cursor: pointer; }}
            input, select {{ display: block; margin: 12px 0; }}
        </style>
    </head>
    <body>
        <div class="card">
            <h1>Secure Document Upload</h1>
            <p>This secure link is time-limited. Please upload your case documents below.</p>
            <form action="/secure-upload/{lead_id}" method="post" enctype="multipart/form-data">
                <input type="hidden" name="exp" value="{exp}" />
                <input type="hidden" name="sig" value="{sig}" />
                <label>Document type</label>
                <select name="document_type">
                    <option>Accident Photos</option>
                    <option>Police Report</option>
                    <option>Medical Bills</option>
                    <option>Insurance Information</option>
                    <option>Repair Estimate</option>
                    <option>Other</option>
                </select>
                <input type="file" name="file" required />
                <button type="submit">Upload Securely</button>
            </form>
        </div>
    </body>
    </html>
    """


@router.post("/secure-upload/{lead_id}", response_class=HTMLResponse)
async def secure_upload_document(
    lead_id: str,
    exp: str = Form(...),
    sig: str = Form(...),
    document_type: str = Form(...),
    file: UploadFile = File(...),
):
    lead = get_lead(lead_id)
    if not lead:
        log_audit_event(
            event_type="secure_upload_attempt",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "lead_not_found"},
        )
        return HTMLResponse("<h2>Lead not found</h2>", status_code=404)
    if not verify_secure_upload_link(lead_id, exp, sig):
        failed_event = log_audit_event(
            event_type="secure_upload_attempt",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "invalid_or_expired"},
        )
        _append_audit_event_to_lead(lead, failed_event)
        upsert_lead(lead)
        return HTMLResponse("<h2>Secure link invalid or expired</h2>", status_code=403)

    safe_name = _safe_filename(file.filename)
    content = await file.read()
    content_type = file.content_type or "application/octet-stream"
    is_valid, validation_message = _validate_upload_file(safe_name, content_type, content)
    if not is_valid:
        return HTMLResponse(f"<h2>Upload rejected</h2><p>{html.escape(validation_message)}</p>", status_code=400)

    stored_file = save_uploaded_document(
        lead_id=lead_id,
        filename=safe_name,
        content=content,
        content_type=content_type,
    )

    lead.setdefault("documents", []).append({
        "document_type": document_type,
        "filename": stored_file["filename"],
        "path": stored_file["path"],
        "size_bytes": stored_file["size_bytes"],
        "content_type": content_type,
        "transport": "secure_upload_link",
        "uploaded_at": datetime.utcnow().isoformat(),
    })
    upload_event = log_audit_event(
        event_type="document_uploaded",
        lead_id=lead_id,
        actor="client",
        metadata={
            "transport": "secure_upload_link",
            "document_type": document_type,
            "size_bytes": stored_file["size_bytes"],
        },
    )
    _append_audit_event_to_lead(lead, upload_event)
    lead["status"] = "Documents Received"
    upsert_lead(lead)

    return HTMLResponse("<h2>Upload successful</h2><p>Your secure upload was received.</p>")


@router.post("/secure-upload", response_class=HTMLResponse)
async def secure_upload_token_document(
    t: str = Form(...),
    consent: str = Form(...),
    document_type: list[str] = Form(...),
    file: list[UploadFile] = File(...),
):
    is_valid, reason, token_record = validate_upload_token(t)
    lead_id = (token_record or {}).get("lead_id")
    if not is_valid:
        log_audit_event(
            event_type="secure_upload_attempt",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": reason},
        )
        return HTMLResponse("<h2>Secure link invalid or expired</h2>", status_code=403)

    if not upload_otp_is_verified(token_record):
        log_audit_event(
            event_type="secure_upload_attempt",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "otp_not_verified", "token_id": token_record.get("id")},
        )
        return HTMLResponse("<h2>Verification required</h2><p>Please verify your phone number before uploading.</p>", status_code=403)

    if consent != "yes":
        log_audit_event(
            event_type="secure_upload_attempt",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "consent_not_accepted", "token_id": token_record.get("id")},
        )
        return HTMLResponse("<h2>Consent required</h2><p>Please accept the consent checkbox before uploading.</p>", status_code=400)

    lead = get_lead(lead_id)
    if not lead:
        log_audit_event(
            event_type="secure_upload_attempt",
            lead_id=lead_id,
            actor="client",
            status="error",
            metadata={"reason": "lead_not_found", "token_id": token_record.get("id")},
        )
        return HTMLResponse("<h2>Lead not found</h2>", status_code=404)

    if len(document_type) != len(file):
        return HTMLResponse("<h2>Upload rejected</h2><p>Each file must have a document type.</p>", status_code=400)

    pending_uploads = []
    for index, upload_file in enumerate(file):
        current_type = str(document_type[index] or "").strip()
        if not current_type:
            return HTMLResponse("<h2>Upload rejected</h2><p>Each file must have a document type.</p>", status_code=400)

        safe_name = _safe_filename(upload_file.filename)
        content = await upload_file.read()
        content_type = upload_file.content_type or "application/octet-stream"
        is_file_valid, validation_message = _validate_upload_file(safe_name, content_type, content)
        if not is_file_valid:
            failed_event = log_audit_event(
                event_type="secure_upload_attempt",
                lead_id=lead_id,
                actor="client",
                status="error",
                metadata={
                    "reason": "file_validation_failed",
                    "message": validation_message,
                    "token_id": token_record.get("id"),
                    "content_type": content_type,
                    "size_bytes": len(content),
                },
            )
            _append_audit_event_to_lead(lead, failed_event)
            upsert_lead(lead)
            return HTMLResponse(f"<h2>Upload rejected</h2><p>{html.escape(validation_message)}</p>", status_code=400)

        pending_uploads.append({
            "document_type": current_type,
            "safe_name": safe_name,
            "content": content,
            "content_type": content_type,
        })

    if not pending_uploads:
        return HTMLResponse("<h2>Upload rejected</h2><p>Please upload at least one file.</p>", status_code=400)

    record_upload_token_use(token_record, consent_accepted=True)

    for pending in pending_uploads:
        stored_file = save_uploaded_document(
            lead_id=lead_id,
            filename=pending["safe_name"],
            content=pending["content"],
            content_type=pending["content_type"],
        )

        lead.setdefault("documents", []).append({
            "document_type": pending["document_type"],
            "filename": stored_file["filename"],
            "path": stored_file["path"],
            "size_bytes": stored_file["size_bytes"],
            "content_type": pending["content_type"],
            "transport": "secure_upload_token",
            "uploaded_at": datetime.utcnow().isoformat(),
            "upload_token_id": token_record.get("id"),
        })
        upload_event = log_audit_event(
            event_type="document_uploaded",
            lead_id=lead_id,
            actor="client",
            metadata={
                "transport": "secure_upload_token",
                "document_type": pending["document_type"],
                "size_bytes": stored_file["size_bytes"],
                "content_type": pending["content_type"],
                "token_id": token_record.get("id"),
            },
        )
        _append_audit_event_to_lead(lead, upload_event)
    lead["status"] = "Documents Received"
    upsert_lead(lead)

    uploaded_count = len(pending_uploads)
    return HTMLResponse(f"<h2>Upload successful</h2><p>{uploaded_count} file(s) were received securely.</p>")
