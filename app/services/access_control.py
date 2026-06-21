from typing import Dict, Set

from fastapi import Request

from app.config import ACCESS_CONTROL_ENABLED, ACCESS_CONTROL_TOKENS


def _parse_role_tokens(raw: str) -> Dict[str, str]:
    tokens: Dict[str, str] = {}
    for part in (raw or "").split(","):
        item = part.strip()
        if not item or ":" not in item:
            continue
        role, token = item.split(":", 1)
        role_value = role.strip().lower()
        token_value = token.strip()
        if role_value and token_value:
            tokens[role_value] = token_value
    return tokens


ROLE_TOKENS = _parse_role_tokens(ACCESS_CONTROL_TOKENS)


class AccessDeniedError(Exception):
    pass


class AccessConfigError(Exception):
    pass


def authorize_request(request: Request, allowed_roles: Set[str]) -> str:
    if not ACCESS_CONTROL_ENABLED:
        return "disabled"

    if not ROLE_TOKENS:
        raise AccessConfigError("Access control enabled but ACCESS_CONTROL_TOKENS is not configured.")

    role = (request.headers.get("X-User-Role") or request.query_params.get("role") or "").strip().lower()
    token = (request.headers.get("X-Access-Token") or request.query_params.get("token") or "").strip()

    if not role or not token:
        raise AccessDeniedError("Missing access credentials.")

    if role not in allowed_roles:
        raise AccessDeniedError("Role not authorized for this resource.")

    expected_token = ROLE_TOKENS.get(role)
    if not expected_token or token != expected_token:
        raise AccessDeniedError("Invalid access token.")

    return role
