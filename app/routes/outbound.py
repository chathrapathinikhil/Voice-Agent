from fastapi import APIRouter, HTTPException, Query, Request

from app.services.access_control import AccessConfigError, AccessDeniedError, authorize_request
from app.services.outbound_call_service import (
    list_potential_lead_call_candidates,
    process_due_outbound_retries,
    record_outbound_call_status,
    start_potential_lead_calls,
)

router = APIRouter(prefix="/outbound", tags=["outbound"])


def _enforce(request: Request, roles: set[str]) -> None:
    try:
        authorize_request(request, roles)
    except AccessConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


@router.get("/potential-leads")
async def list_potential_leads(request: Request):
    _enforce(request, {"admin", "intake"})
    candidates = list_potential_lead_call_candidates()
    return {
        "count": len(candidates),
        "callable_count": sum(1 for item in candidates if not item["already_contacted"]),
        "items": candidates,
    }


@router.post("/potential-leads/call")
async def call_potential_leads(
    request: Request,
    limit: int = Query(default=10, ge=1, le=100),
    force: bool = Query(default=False),
):
    _enforce(request, {"admin", "intake"})
    base_url = str(request.base_url).rstrip("/")
    return start_potential_lead_calls(limit=limit, base_url=base_url, force=force)


@router.post("/call-status")
async def outbound_call_status(request: Request):
    form = await request.form()
    call_sid = str(form.get("CallSid") or "").strip()
    call_status = str(form.get("CallStatus") or "").strip()
    if not call_sid:
        raise HTTPException(status_code=400, detail="Missing CallSid")
    return record_outbound_call_status(call_sid, call_status)


@router.post("/potential-leads/retry-due")
async def retry_due_potential_leads(request: Request):
    _enforce(request, {"admin", "intake"})
    base_url = str(request.base_url).rstrip("/")
    return process_due_outbound_retries(base_url=base_url)
