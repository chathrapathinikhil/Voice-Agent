import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

AUDIT_LOG_FILE = Path(__file__).resolve().parents[1] / "storage" / "audit_log.jsonl"


def log_audit_event(
    event_type: str,
    lead_id: Optional[str] = None,
    actor: str = "system",
    status: str = "ok",
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    event = {
        "timestamp": datetime.utcnow().isoformat(),
        "event_type": event_type,
        "lead_id": lead_id,
        "actor": actor,
        "status": status,
        "metadata": metadata or {},
    }

    AUDIT_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=True) + "\n")

    return event
