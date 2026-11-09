import json
from typing import Optional, Any, Dict
from uuid import UUID
from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from services.shared.core.auth_service import get_current_user_id_dependency
from services.shared.core.audit_service import get_audit_logs, log_audit_event
from services.shared.core.system_log_service import get_system_logs, log_system_event, get_system_log_stats

router = APIRouter()

def _safe_parse_json(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return val
    return val

class CreateSystemLogRequest(BaseModel):
    level: str = Field("INFO", description="DEBUG, INFO, WARN, ERROR, CRITICAL")
    source: str = Field("SYSTEM", description="Originating service or component")
    message: str = Field(..., description="Log message")
    details: Optional[Dict[str, Any]] = Field(None, description="Detailed JSON metadata or stack trace")

@router.get("/logs", dependencies=[Depends(get_current_user_id_dependency)])
async def list_audit_logs(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    action: Optional[str] = None,
    search: Optional[str] = None,
    user_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None
):
    """
    List audit logs (mutations, administrative changes, system-level audit actions).
    """
    try:
        logs, total = await get_audit_logs(
            limit=limit,
            offset=offset,
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            search=search,
            user_id=user_id,
            date_from=date_from,
            date_to=date_to
        )
        return {
            "items": [
                {
                    "id": str(log["id"]),
                    "entity_type": log["entity_type"],
                    "entity_id": str(log["entity_id"]),
                    "entity_title": log.get("entity_title"),
                    "action": log["action"],
                    "user_id": str(log.get("actor_user_id") or "") if log.get("actor_user_id") else None,
                    "actor_name": log.get("actor_name") or "System",
                    "actor_email": log.get("actor_email"),
                    "actor_department": log.get("actor_department"),
                    "actor_job_title": log.get("actor_job_title"),
                    "old_value": _safe_parse_json(log.get("old_value")),
                    "new_value": _safe_parse_json(log.get("new_value")),
                    "changes": _safe_parse_json(log.get("new_value")),
                    "ip_address": str(log["ip_address"]) if log.get("ip_address") else None,
                    "user_agent": log.get("user_agent"),
                    "created_at": log["created_at"].isoformat() if log.get("created_at") else None
                }
                for log in logs
            ],
            "total": total,
            "limit": limit,
            "offset": offset
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/system-logs", dependencies=[Depends(get_current_user_id_dependency)])
async def list_system_logs(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    level: Optional[str] = Query(None, description="ALL, DEBUG, INFO, WARN, ERROR, CRITICAL"),
    source: Optional[str] = Query(None, description="ALL, SYSTEM, API, STIPEND_SERVICE, TRAVEL_SERVICE, DATABASE, AUTH, SYNC_JOB"),
    search: Optional[str] = None,
    actor_user_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None
):
    """
    List diagnostic and operational system logs from the system_logs table.
    """
    try:
        items, total = await get_system_logs(
            limit=limit,
            offset=offset,
            level=level,
            source=source,
            search=search,
            actor_user_id=actor_user_id,
            date_from=date_from,
            date_to=date_to
        )
        return {
            "items": [
                {
                    "id": str(item["id"]),
                    "level": item["level"],
                    "source": item["source"],
                    "message": item["message"],
                    "details": item.get("details"),
                    "actor_user_id": str(item["actor_user_id"]) if item.get("actor_user_id") else None,
                    "actor_name": item.get("actor_name") or "System",
                    "actor_email": item.get("actor_email"),
                    "ip_address": str(item["ip_address"]) if item.get("ip_address") else None,
                    "user_agent": item.get("user_agent"),
                    "created_at": item["created_at"].isoformat() if item.get("created_at") else None
                }
                for item in items
            ],
            "total": total,
            "limit": limit,
            "offset": offset
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/system-logs/stats", dependencies=[Depends(get_current_user_id_dependency)])
async def system_logs_stats():
    """
    Returns aggregated metrics for system logs.
    """
    try:
        return await get_system_log_stats()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/system-logs", dependencies=[Depends(get_current_user_id_dependency)])
async def create_system_log(
    payload: CreateSystemLogRequest,
    request: Request,
    user_id: Optional[UUID] = Depends(get_current_user_id_dependency)
):
    """
    Record a system log entry (e.g. from frontend telemetry, background tasks, or client diagnostics).
    """
    try:
        ip = request.client.host if request.client else None
        ua = request.headers.get("user-agent")
        log_id = await log_system_event(
            level=payload.level,
            source=payload.source,
            message=payload.message,
            details=payload.details,
            actor_user_id=user_id,
            ip_address=ip,
            user_agent=ua
        )
        return {"success": True, "log_id": log_id}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
