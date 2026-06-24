import html
from datetime import datetime
from io import BytesIO

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from app.services.access_control import AccessConfigError, AccessDeniedError, authorize_request
from app.storage.json_store import get_lead, read_stored_document, save_uploaded_document, upsert_lead

router = APIRouter(prefix="/retainer", tags=["retainer"])


def _enforce_retainer_access(request: Request):
    try:
        authorize_request(request, {"viewer"})
    except AccessConfigError as exc:
        return HTMLResponse(f"<h2>Access control misconfigured</h2><p>{exc}</p>", status_code=503)
    except AccessDeniedError as exc:
        return HTMLResponse(f"<h2>Access denied</h2><p>{exc}</p>", status_code=403)
    return None


def _enforce_retainer_download_access(request: Request):
    try:
        authorize_request(request, {"admin", "intake", "viewer"})
    except AccessConfigError as exc:
        return HTMLResponse(f"<h2>Access control misconfigured</h2><p>{exc}</p>", status_code=503)
    except AccessDeniedError as exc:
        return HTMLResponse(f"<h2>Access denied</h2><p>{exc}</p>", status_code=403)
    return None


def _build_signed_lor_pdf(lead: dict, signed_at: str) -> bytes:
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=54,
        leftMargin=54,
        topMargin=54,
        bottomMargin=54,
        title="Signed Letter of Representation",
    )
    styles = getSampleStyleSheet()
    normal = styles["BodyText"]
    heading = styles["Heading1"]
    subheading = styles["Heading2"]
    analysis = lead.get("analysis") or {}
    client_name = " ".join(
        part for part in [str(lead.get("first_name") or "").strip(), str(lead.get("last_name") or "").strip()] if part
    ) or "Name not captured"

    story = [
        Paragraph("Signed Letter of Representation", heading),
        Spacer(1, 12),
        Paragraph(f"<b>Client:</b> {html.escape(client_name)}", normal),
        Paragraph(f"<b>Phone:</b> {html.escape(str(lead.get('phone_number') or 'Unknown'))}", normal),
        Paragraph(f"<b>Lead ID:</b> {html.escape(str(lead.get('id') or 'Unknown'))}", normal),
        Paragraph(f"<b>Signed at:</b> {html.escape(signed_at)} UTC", normal),
        Spacer(1, 16),
        Paragraph("Representation Acknowledgement", subheading),
        Paragraph(
            "This demo Letter of Representation records that the client accepted the demo retainer workflow "
            "for intake review of the potential personal injury matter described below.",
            normal,
        ),
        Spacer(1, 12),
        Paragraph("Case Summary", subheading),
        Paragraph(html.escape(str(analysis.get("case_summary") or "No case summary available.")), normal),
        Spacer(1, 12),
        Paragraph("Important Disclaimer", subheading),
        Paragraph(
            "This is a hackathon demo document and is not legal advice. A real retainer or Letter of "
            "Representation must be reviewed and approved by a licensed attorney before production use.",
            normal,
        ),
    ]
    doc.build(story)
    return buffer.getvalue()


@router.get("/{lead_id}", response_class=HTMLResponse)
async def retainer_preview(lead_id: str, request: Request):
    denied = _enforce_retainer_access(request)
    if denied:
        return denied

    lead = get_lead(lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    role = (request.headers.get("X-User-Role") or request.query_params.get("role") or "").strip()
    token = (request.headers.get("X-Access-Token") or request.query_params.get("token") or "").strip()
    auth_query = f"?role={role}&token={token}" if role and token else ""

    analysis = lead.get("analysis") or {}
    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>Letter of Representation</title>
        <style>
            body {{ font-family: Arial, sans-serif; max-width: 800px; margin: 40px auto; line-height: 1.5; }}
            .box {{ border: 1px solid #ddd; border-radius: 12px; padding: 24px; }}
            button {{ padding: 12px 18px; border: 0; border-radius: 8px; cursor: pointer; }}
        </style>
    </head>
    <body>
        <div class="box">
            <h1>Sample Letter of Representation</h1>
            <p><strong>Client phone:</strong> {lead.get('phone_number') or 'Unknown'}</p>
            <p>This sample document confirms that the law firm may review and evaluate the potential personal injury claim described below.</p>
            <h3>Case Summary</h3>
            <p>{analysis.get('case_summary', 'No summary available.')}</p>
            <h3>Important Disclaimer</h3>
            <p>This is a hackathon demo document and not legal advice. A real retainer must be reviewed by a licensed attorney.</p>
            <form action="/retainer/{lead_id}/sign{auth_query}" method="post">
                <button type="submit">Accept and Sign Demo Retainer</button>
            </form>
        </div>
    </body>
    </html>
    """


@router.post("/{lead_id}/sign", response_class=HTMLResponse)
async def sign_retainer(lead_id: str, request: Request):
    denied = _enforce_retainer_access(request)
    if denied:
        return denied

    lead = get_lead(lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    lead["status"] = "Retainer Signed"
    lead["retainer_signed"] = True
    signed_at = datetime.utcnow().isoformat()
    lead["retainer_signed_at"] = signed_at
    pdf_bytes = _build_signed_lor_pdf(lead, signed_at)
    filename = f"signed-lor-{lead_id}.pdf"
    stored_pdf = save_uploaded_document(
        lead_id=lead_id,
        filename=filename,
        content=pdf_bytes,
        content_type="application/pdf",
    )
    lead["retainer_pdf"] = {
        "filename": filename,
        "path": stored_pdf["path"],
        "size_bytes": stored_pdf["size_bytes"],
        "content_type": "application/pdf",
        "generated_at": signed_at,
    }
    upsert_lead(lead)
    role = (request.headers.get("X-User-Role") or request.query_params.get("role") or "").strip()
    token = (request.headers.get("X-Access-Token") or request.query_params.get("token") or "").strip()
    auth_query = f"?role={html.escape(role, quote=True)}&token={html.escape(token, quote=True)}" if role and token else ""
    return HTMLResponse(
        f"<h2>Demo retainer signed</h2>"
        f"<p>The lead status was updated and a signed LOR PDF was generated.</p>"
        f"<p><a href='/retainer/{lead_id}/download{auth_query}'>Download signed LOR PDF</a></p>"
        f"<p><a href='/{auth_query}'>Return to dashboard</a></p>"
    )


@router.get("/{lead_id}/download")
async def download_signed_lor(lead_id: str, request: Request):
    denied = _enforce_retainer_download_access(request)
    if denied:
        return denied

    lead = get_lead(lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    retainer_pdf = lead.get("retainer_pdf") or {}
    path = retainer_pdf.get("path")
    if not path and lead.get("retainer_signed"):
        signed_at = str(lead.get("retainer_signed_at") or datetime.utcnow().isoformat())
        filename = f"signed-lor-{lead_id}.pdf"
        stored_pdf = save_uploaded_document(
            lead_id=lead_id,
            filename=filename,
            content=_build_signed_lor_pdf(lead, signed_at),
            content_type="application/pdf",
        )
        retainer_pdf = {
            "filename": filename,
            "path": stored_pdf["path"],
            "size_bytes": stored_pdf["size_bytes"],
            "content_type": "application/pdf",
            "generated_at": signed_at,
        }
        lead["retainer_pdf"] = retainer_pdf
        upsert_lead(lead)
        path = retainer_pdf["path"]
    if not path:
        raise HTTPException(status_code=404, detail="Signed LOR PDF not found")

    filename = str(retainer_pdf.get("filename") or f"signed-lor-{lead_id}.pdf").replace('"', "")
    return Response(
        content=read_stored_document(path),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
