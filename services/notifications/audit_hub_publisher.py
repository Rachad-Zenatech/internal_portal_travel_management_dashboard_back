"""Publish local audit log records to the CEO Dashboard via the RabbitMQ Message Hub."""

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from uuid import UUID

logger = logging.getLogger(__name__)

SOURCE_SERVICE = "travel"
SOURCE_LABEL = "Travel Management"


async def _publish_audit_log_async(payload: Dict[str, Any]) -> None:
    try:
        from services.notifications.rabbitmq_service import EVENTS_EXCHANGE_NAME, rabbitmq_manager

        if not rabbitmq_manager.is_connected:
            return
        routing_key = f"{getattr(rabbitmq_manager, 'service_key', SOURCE_SERVICE) or SOURCE_SERVICE}.audit.logged"
        await rabbitmq_manager.publish_message(EVENTS_EXCHANGE_NAME, routing_key, payload)
    except Exception as exc:
        logger.debug(f"Audit log Message Hub publish skipped: {exc}")


def publish_audit_log_to_hub(
    *,
    action: str,
    entity_type: str,
    entity_id: Any = None,
    actor_user_id: Any = None,
    actor_name: Optional[str] = None,
    actor_email: Optional[str] = None,
    old_value: Any = None,
    new_value: Any = None,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> None:
    """Fire-and-forget dispatch of an audit log entry to the CEO Dashboard over Message Hub."""
    payload: Dict[str, Any] = {
        "message_type": "audit_log",
        "event_type": "AUDIT_LOG_CREATED",
        "event_id": str(uuid.uuid4()),
        "source_service": SOURCE_SERVICE,
        "source_label": SOURCE_LABEL,
        "action": str(action or "UNKNOWN"),
        "entity_type": str(entity_type or "System"),
        "entity_id": str(entity_id) if entity_id is not None else "",
        "actor_user_id": str(actor_user_id) if actor_user_id is not None else None,
        "actor_name": actor_name,
        "actor_email": actor_email,
        "old_value": old_value,
        "new_value": new_value,
        "ip_address": str(ip_address) if ip_address is not None else None,
        "user_agent": user_agent,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_publish_audit_log_async(payload))
    except RuntimeError:
        pass
    except Exception as exc:
        logger.debug(f"Could not schedule audit log hub publish: {exc}")


async def log_audit(
    conn,
    actor_id: Optional[UUID] = None,
    action: str = "",
    entity_type: str = "",
    entity_id: Any = None,
    old_value: dict = None,
    new_value: dict = None,
    ip: str = None,
    ua: str = None,
):
    sql = """
        INSERT INTO audit_logs (actor_user_id, action, entity_type, entity_id, old_value, new_value, ip_address, user_agent, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, now())
    """
    old_json = json.dumps(old_value, default=str) if old_value else None
    new_json = json.dumps(new_value, default=str) if new_value else None
    await conn.execute(sql, actor_id, action, entity_type, str(entity_id) if entity_id is not None else None, old_json, new_json, ip, ua)

    actor_name, actor_email = None, None
    if actor_id:
        try:
            u = await conn.fetchrow("SELECT full_name, email FROM users WHERE id = $1", actor_id)
            if u:
                actor_name, actor_email = u["full_name"], u["email"]
        except Exception:
            pass
    publish_audit_log_to_hub(
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        actor_user_id=actor_id,
        actor_name=actor_name,
        actor_email=actor_email,
        old_value=old_value,
        new_value=new_value,
        ip_address=ip,
        user_agent=ua,
    )


async def record_flight_audit_log(
    session_id: UUID,
    actor_id: Optional[UUID],
    event_type: str,
    source: str,
    payload: Dict[str, Any],
):
    from postgresql_db.database import execute

    await execute(
        """
        INSERT INTO flight_booking_audit_logs (
            session_id, actor_id, event_type, source, payload
        )
        VALUES ($1, $2, $3, $4, $5)
        """,
        session_id,
        actor_id,
        event_type,
        source,
        json.dumps(payload),
    )
    publish_audit_log_to_hub(
        action=event_type,
        entity_type="FlightBookingSession",
        entity_id=str(session_id),
        actor_user_id=actor_id,
        new_value={"source": source, **(payload if isinstance(payload, dict) else {"payload": payload})},
    )
