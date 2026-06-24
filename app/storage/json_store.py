import json
from pathlib import Path
from typing import Dict, Any, List, Optional
from datetime import datetime
from uuid import uuid4

from app.config import (
    STORAGE_BACKEND,
    SUPABASE_URL,
    SUPABASE_SERVICE_ROLE_KEY,
    SUPABASE_LEADS_TABLE,
    SUPABASE_POTENTIAL_LEADS_TABLE,
    SUPABASE_SESSIONS_TABLE,
    SUPABASE_STORAGE_BUCKET,
)

BASE_DIR = Path(__file__).resolve().parent
LEADS_FILE = BASE_DIR / "leads.json"
SESSIONS_FILE = BASE_DIR / "sessions.json"
UPLOAD_TOKENS_FILE = BASE_DIR / "upload_tokens.json"
POTENTIAL_LEADS_FILE = BASE_DIR / "potential_lead_phone_numbers.json"
UPLOAD_DIR = BASE_DIR / "uploads"

_supabase_client = None


def using_supabase() -> bool:
    return STORAGE_BACKEND == "supabase"


def _get_supabase_client():
    global _supabase_client
    if _supabase_client is not None:
        return _supabase_client

    if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
        raise RuntimeError(
            "STORAGE_BACKEND is set to supabase but SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY is missing."
        )

    from supabase import create_client  # Lazy import keeps local mode lightweight.

    _supabase_client = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)
    return _supabase_client


def _read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default


def _write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def get_sessions() -> Dict[str, Any]:
    if using_supabase():
        client = _get_supabase_client()
        rows = client.table(SUPABASE_SESSIONS_TABLE).select("*").execute().data or []
        return {row["call_sid"]: row.get("session", {}) for row in rows if row.get("call_sid")}
    return _read_json(SESSIONS_FILE, {})


def save_sessions(sessions: Dict[str, Any]) -> None:
    if using_supabase():
        client = _get_supabase_client()
        payload = []
        for call_sid, session in sessions.items():
            payload.append({
                "call_sid": call_sid,
                "session": session,
                "updated_at": datetime.utcnow().isoformat(),
            })
        if payload:
            client.table(SUPABASE_SESSIONS_TABLE).upsert(payload, on_conflict="call_sid").execute()
        return
    _write_json(SESSIONS_FILE, sessions)


def get_session(call_sid: str) -> Optional[Dict[str, Any]]:
    if using_supabase():
        client = _get_supabase_client()
        row = (
            client.table(SUPABASE_SESSIONS_TABLE)
            .select("session")
            .eq("call_sid", call_sid)
            .limit(1)
            .execute()
            .data
        )
        if not row:
            return None
        return row[0].get("session")
    return get_sessions().get(call_sid)


def upsert_session(call_sid: str, session: Dict[str, Any]) -> None:
    if using_supabase():
        client = _get_supabase_client()
        session["updated_at"] = datetime.utcnow().isoformat()
        client.table(SUPABASE_SESSIONS_TABLE).upsert(
            {
                "call_sid": call_sid,
                "session": session,
                "updated_at": session["updated_at"],
            },
            on_conflict="call_sid",
        ).execute()
        return

    sessions = get_sessions()
    session["updated_at"] = datetime.utcnow().isoformat()
    sessions[call_sid] = session
    save_sessions(sessions)


def get_leads() -> List[Dict[str, Any]]:
    if using_supabase():
        try:
            client = _get_supabase_client()
            rows = client.table(SUPABASE_LEADS_TABLE).select("lead").execute().data or []
            return [row.get("lead", {}) for row in rows if row.get("lead")]
        except Exception as exc:
            print(f"[WARN] Supabase get_leads failed: {exc}. Falling back to local storage.")
    return _read_json(LEADS_FILE, [])


def save_leads(leads: List[Dict[str, Any]]) -> None:
    if using_supabase():
        client = _get_supabase_client()
        payload = []
        for lead in leads:
            if not lead.get("id"):
                continue
            payload.append({
                "id": lead["id"],
                "lead": lead,
                "updated_at": datetime.utcnow().isoformat(),
            })
        if payload:
            client.table(SUPABASE_LEADS_TABLE).upsert(payload, on_conflict="id").execute()
        return
    _write_json(LEADS_FILE, leads)


def upsert_lead(lead: Dict[str, Any]) -> None:
    if using_supabase():
        if not lead.get("id"):
            raise ValueError("Lead id is required for Supabase upsert")
        lead["updated_at"] = datetime.utcnow().isoformat()
        try:
            client = _get_supabase_client()
            client.table(SUPABASE_LEADS_TABLE).upsert(
                {
                    "id": lead["id"],
                    "lead": lead,
                    "updated_at": lead["updated_at"],
                },
                on_conflict="id",
            ).execute()
            return
        except Exception as exc:
            print(f"[WARN] Supabase upsert_lead failed: {exc}. Falling back to local storage.")

    leads = get_leads()
    for index, existing in enumerate(leads):
        if existing.get("id") == lead.get("id"):
            lead["updated_at"] = datetime.utcnow().isoformat()
            leads[index] = lead
            save_leads(leads)
            return
    leads.append(lead)
    save_leads(leads)


def get_lead(lead_id: str) -> Optional[Dict[str, Any]]:
    if using_supabase():
        try:
            client = _get_supabase_client()
            row = (
                client.table(SUPABASE_LEADS_TABLE)
                .select("lead")
                .eq("id", lead_id)
                .limit(1)
                .execute()
                .data
            )
            if row:
                return row[0].get("lead")
        except Exception as exc:
            print(f"[WARN] Supabase get_lead failed: {exc}. Falling back to local storage.")

    for lead in get_leads():
        if lead.get("id") == lead_id:
            return lead
    return None


def get_open_lead_by_phone(phone_number: str) -> Optional[Dict[str, Any]]:
    if not phone_number:
        return None

    def normalize_phone(value: str) -> str:
        text = str(value or "").strip().lower()
        if text.startswith("whatsapp:"):
            text = text.replace("whatsapp:", "", 1)
        return text

    normalized_phone = normalize_phone(phone_number)
    closed_statuses = {"retainer signed", "closed"}
    candidates = [
        lead
        for lead in get_leads()
        if normalize_phone(lead.get("phone_number", "")) == normalized_phone
    ]

    for lead in reversed(candidates):
        status = str(lead.get("status", "")).strip().lower()
        if status not in closed_statuses:
            return lead
    return None


def get_potential_lead_phone_numbers() -> List[str]:
    if using_supabase():
        try:
            client = _get_supabase_client()
            rows = client.table(SUPABASE_POTENTIAL_LEADS_TABLE).select("phone_number").execute().data or []
            return [str(row.get("phone_number", "")).strip() for row in rows if row.get("phone_number")]
        except Exception as exc:
            print(f"[WARN] Supabase get_potential_lead_phone_numbers failed: {exc}. Falling back to local storage.")
    return _read_json(POTENTIAL_LEADS_FILE, [])


def upsert_potential_lead_phone_number(phone_number: str) -> None:
    normalized = str(phone_number or "").strip()
    if not normalized:
        raise ValueError("Phone number is required")

    if using_supabase():
        try:
            client = _get_supabase_client()
            client.table(SUPABASE_POTENTIAL_LEADS_TABLE).upsert(
                {"phone_number": normalized},
                on_conflict="phone_number",
            ).execute()
            return
        except Exception as exc:
            print(f"[WARN] Supabase upsert_potential_lead_phone_number failed: {exc}. Falling back to local storage.")

    numbers = get_potential_lead_phone_numbers()
    if normalized not in numbers:
        numbers.append(normalized)
        _write_json(POTENTIAL_LEADS_FILE, numbers)


def get_upload_tokens() -> List[Dict[str, Any]]:
    if using_supabase():
        try:
            client = _get_supabase_client()
            rows = client.table("upload_tokens").select("token").execute().data or []
            return [row.get("token", {}) for row in rows if row.get("token")]
        except Exception as exc:
            print(f"[WARN] Supabase get_upload_tokens failed: {exc}. Falling back to local storage.")
    return _read_json(UPLOAD_TOKENS_FILE, [])


def get_upload_token_by_hash(token_hash: str) -> Optional[Dict[str, Any]]:
    if using_supabase():
        try:
            client = _get_supabase_client()
            row = (
                client.table("upload_tokens")
                .select("token")
                .eq("token_hash", token_hash)
                .limit(1)
                .execute()
                .data
            )
            if row:
                return row[0].get("token")
        except Exception as exc:
            print(f"[WARN] Supabase get_upload_token_by_hash failed: {exc}. Falling back to local storage.")

    for token in get_upload_tokens():
        if token.get("token_hash") == token_hash:
            return token
    return None


def upsert_upload_token(token_record: Dict[str, Any]) -> None:
    if not token_record.get("id") or not token_record.get("token_hash"):
        raise ValueError("Upload token id and token_hash are required")

    token_record["updated_at"] = datetime.utcnow().isoformat()
    if using_supabase():
        try:
            client = _get_supabase_client()
            client.table("upload_tokens").upsert(
                {
                    "id": token_record["id"],
                    "token_hash": token_record["token_hash"],
                    "lead_id": token_record.get("lead_id"),
                    "token": token_record,
                    "updated_at": token_record["updated_at"],
                },
                on_conflict="id",
            ).execute()
            return
        except Exception as exc:
            print(f"[WARN] Supabase upsert_upload_token failed: {exc}. Falling back to local storage.")

    tokens = get_upload_tokens()
    for index, existing in enumerate(tokens):
        if existing.get("id") == token_record.get("id"):
            tokens[index] = token_record
            _write_json(UPLOAD_TOKENS_FILE, tokens)
            return
    tokens.append(token_record)
    _write_json(UPLOAD_TOKENS_FILE, tokens)


def save_uploaded_document(lead_id: str, filename: str, content: bytes, content_type: str = "application/octet-stream") -> Dict[str, Any]:
    safe_name = filename.replace("/", "_").replace("\\", "_")

    if using_supabase():
        try:
            client = _get_supabase_client()
            object_name = f"{lead_id}/{uuid4().hex}_{safe_name}"
            client.storage.from_(SUPABASE_STORAGE_BUCKET).upload(
                path=object_name,
                file=content,
                file_options={
                    "content-type": content_type,
                    "upsert": "false",
                },
            )
            return {
                "filename": safe_name,
                "path": f"supabase://{SUPABASE_STORAGE_BUCKET}/{object_name}",
                "size_bytes": len(content),
            }
        except Exception as exc:
            print(f"[WARN] Supabase file upload failed: {exc}. Falling back to local storage.")

    lead_dir = UPLOAD_DIR / lead_id
    lead_dir.mkdir(parents=True, exist_ok=True)
    file_path = lead_dir / safe_name
    file_path.write_bytes(content)
    return {
        "filename": safe_name,
        "path": str(file_path),
        "size_bytes": len(content),
    }


def read_stored_document(path: str) -> bytes:
    if path.startswith("supabase://"):
        _, storage_path = path.split("supabase://", 1)
        bucket, object_name = storage_path.split("/", 1)
        client = _get_supabase_client()
        return client.storage.from_(bucket).download(object_name)

    return Path(path).read_bytes()
