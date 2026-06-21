from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from app.services.access_control import AccessConfigError, AccessDeniedError, authorize_request
from app.storage.json_store import get_lead, upsert_lead

router = APIRouter(prefix="/retainer", tags=["retainer"])


def _enforce_retainer_access(request: Request):
    try:
        authorize_request(request, {"admin", "intake"})
    except AccessConfigError as exc:
        return HTMLResponse(f"<h2>Access control misconfigured</h2><p>{exc}</p>", status_code=503)
    except AccessDeniedError as exc:
        return HTMLResponse(f"<h2>Access denied</h2><p>{exc}</p>", status_code=403)
    return None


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
    upsert_lead(lead)
    return HTMLResponse("<h2>Demo retainer signed</h2><p>The lead status was updated.</p>")
