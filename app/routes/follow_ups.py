from fastapi import APIRouter, HTTPException, Request
from app.services.access_control import AccessDeniedError, AccessConfigError, authorize_request
from app.services.follow_up_service import (
    get_pending_follow_ups,
    process_pending_follow_ups,
    send_manual_follow_up,
)

router = APIRouter(prefix="/follow-ups", tags=["follow-ups"])


def _enforce(request: Request, roles: set):
    try:
        authorize_request(request, roles)
    except (AccessDeniedError, AccessConfigError) as exc:
        raise HTTPException(status_code=403, detail=str(exc))


@router.get("/pending")
async def list_pending(request: Request):
    """List all follow-up items that are due and still pending."""
    _enforce(request, {"admin", "intake"})
    items = get_pending_follow_ups()
    return {
        "count": len(items),
        "items": [
            {
                "lead_id": item["lead"]["id"],
                "phone": item["lead"].get("phone_number"),
                "name": f"{item['lead'].get('first_name', '')} {item['lead'].get('last_name', '')}".strip(),
                "type": item["follow_up"]["type"],
                "scheduled_at": item["follow_up"]["scheduled_at"],
                "lead_status": item["lead"].get("status"),
            }
            for item in items
        ],
    }


@router.post("/process")
async def process_follow_ups(request: Request):
    """Process all pending due follow-ups immediately (manual trigger or cron hook)."""
    _enforce(request, {"admin", "intake"})
    counts = process_pending_follow_ups()
    return {"status": "ok", **counts}


@router.post("/leads/{lead_id}/follow-up")
async def manual_follow_up(lead_id: str, request: Request):
    """Send an immediate manual follow-up message to a specific lead."""
    _enforce(request, {"admin", "intake"})
    result = send_manual_follow_up(lead_id)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    return result
