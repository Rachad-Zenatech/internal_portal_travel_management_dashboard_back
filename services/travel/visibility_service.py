"""Role-aware data visibility for travel endpoints.

The frontend may hide navigation, but the API must enforce the same boundary.
"""
from typing import Any, Dict, Optional
from uuid import UUID

from fastapi import HTTPException, status
from services.shared.core.auth_service import get_my_permissions
from postgresql_db.database import fetch_all


def _role_tokens(perms: Dict[str, Any]) -> set[str]:
    tokens = set()
    for role in perms.get("roles", []) + perms.get("workflow_roles", []):
        value = role.get("code") if isinstance(role, dict) else role
        if value:
            tokens.add(str(value).upper())
    user = perms.get("user") or {}
    tokens.update(str(user.get(key) or "").upper() for key in ("job_title", "department"))
    return {token for token in tokens if token}


async def get_visibility_context(user_id: UUID) -> Dict[str, Any]:
    perms = await get_my_permissions(user_id)
    if not perms:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authenticated user not found")
    tokens = _role_tokens(perms)
    is_admin = bool((perms.get("user") or {}).get("is_super_admin")) or "SUPER_ADMIN" in tokens
    is_manager = is_admin or any(any(word in token for word in ("MANAGER", "COORDINATOR", "EXECUTIVE", "CEO", "ADMIN", "LEAD")) for token in tokens)
    is_ceo = any("CEO" in token or "CHIEF_EXECUTIVE" in token for token in tokens)
    return {"user_id": user_id, "permissions": perms, "tokens": tokens, "is_admin": is_admin, "is_manager": is_manager, "is_ceo": is_ceo}


async def visible_event_ids(ctx: Dict[str, Any]) -> Optional[list[UUID]]:
    """Return None for global viewers, otherwise the user's assigned events."""
    if ctx["is_manager"]:
        return None
    rows = await fetch_all("SELECT DISTINCT event_id FROM event_attendees WHERE user_id = $1 OR attendee_email = (SELECT email FROM users WHERE id = $1)", ctx["user_id"])
    return [row["event_id"] for row in rows if row.get("event_id")]


def redact_for_ceo(payload: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """CEO mode exposes operational summaries while hiding private employee data."""
    if not ctx["is_ceo"]:
        return payload
    hidden = {"recipient_email", "attendee_email", "employee_id", "personal_phone", "private_notes"}
    return {key: value for key, value in payload.items() if key not in hidden}
