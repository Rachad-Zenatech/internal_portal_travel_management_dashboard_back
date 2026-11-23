import json
import logging
from datetime import datetime
from uuid import UUID
from typing import Optional, Dict, Any, List, Tuple
from postgresql_db.database import get_pool

logger = logging.getLogger(__name__)

async def log_audit_event(
    entity_type: str,
    entity_id: str,
    action: str,
    user_id: Optional[UUID] = None,
    changes: Optional[Dict[str, Any]] = None,
    old_value: Optional[Dict[str, Any]] = None,
    new_value: Optional[Dict[str, Any]] = None,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None
):
    """
    Records an event in the audit_logs table.
    If user_id is None, it is tracked as a System-level audit event.
    """
    try:
        pool = get_pool()
        actor_name, actor_email = None, None
        final_new = new_value if new_value is not None else changes
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO audit_logs (entity_type, entity_id, action, actor_user_id, old_value, new_value, ip_address, user_agent, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, NOW())
                """,
                entity_type,
                str(entity_id),
                action,
                user_id,
                json.dumps(old_value, default=str) if old_value is not None else None,
                json.dumps(final_new, default=str) if final_new is not None else None,
                ip_address,
                user_agent
            )
            if user_id:
                try:
                    u = await conn.fetchrow("SELECT full_name, email FROM users WHERE id = $1", user_id)
                    if u:
                        actor_name, actor_email = u["full_name"], u["email"]
                except Exception:
                    pass
        from services.notifications.audit_hub_publisher import publish_audit_log_to_hub
        publish_audit_log_to_hub(
            action=action, entity_type=entity_type, entity_id=str(entity_id),
            actor_user_id=user_id, actor_name=actor_name, actor_email=actor_email,
            old_value=old_value, new_value=final_new, ip_address=ip_address, user_agent=user_agent,
        )
    except Exception as e:
        logger.error(f"Failed to log audit event: {e}", exc_info=True)

async def log_system_audit_event(
    entity_type: str,
    entity_id: str,
    action: str,
    details: Optional[Dict[str, Any]] = None
):
    """
    Convenience method for recording system-driven audit actions.
    """
    await log_audit_event(
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        user_id=None,
        new_value=details
    )

async def get_audit_logs(
    limit: int = 50,
    offset: int = 0,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    action: Optional[str] = None,
    search: Optional[str] = None,
    user_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None
) -> Tuple[List[Dict[str, Any]], int]:
    pool = get_pool()
    async with pool.acquire() as conn:
        query = """
        SELECT al.*,
               COALESCE(u.full_name, 'System') as actor_name,
               u.email as actor_email,
               u.department as actor_department,
               u.job_title as actor_job_title,
               CASE
                   WHEN al.entity_type IN ('TravelEvent', 'Event', 'travel_events') THEN (
                       SELECT title FROM travel_events WHERE CAST(id AS TEXT) = al.entity_id LIMIT 1
                   )
                   WHEN al.entity_type IN ('TravelerStipend', 'Stipend', 'traveler_stipends') THEN (
                       SELECT recipient_name FROM traveler_stipends WHERE CAST(id AS TEXT) = al.entity_id LIMIT 1
                   )
                   WHEN al.entity_type IN ('TravelBudget', 'Budget', 'travel_budgets') THEN (
                       SELECT te.title FROM travel_budgets tb
                       JOIN travel_events te ON te.id = tb.event_id
                       WHERE CAST(tb.id AS TEXT) = al.entity_id LIMIT 1
                   )
                   WHEN al.entity_type IN ('User', 'users') THEN (
                       SELECT full_name FROM users WHERE CAST(id AS TEXT) = al.entity_id LIMIT 1
                   )
                   WHEN al.entity_type IN ('Role', 'roles') THEN (
                       SELECT name FROM roles WHERE CAST(id AS TEXT) = al.entity_id LIMIT 1
                   )
                   WHEN al.entity_type IN ('SpecialCoverage', 'special_coverages') THEN (
                       SELECT policy_title FROM travel_special_coverages WHERE CAST(id AS TEXT) = al.entity_id LIMIT 1
                   )
                   WHEN al.entity_type IN ('SYSTEM', 'System', 'system_config') THEN 'System Automated Engine'
                   ELSE NULL
               END as entity_title
        FROM audit_logs al
        LEFT JOIN users u ON al.actor_user_id = u.id
        WHERE 1=1
        """
        count_query = """
        SELECT count(*)
        FROM audit_logs al
        LEFT JOIN users u ON al.actor_user_id = u.id
        WHERE 1=1
        """
        args = []

        if entity_type and entity_type.upper() != "ALL":
            args.append(entity_type)
            clause = f" AND al.entity_type = ${len(args)}"
            query += clause
            count_query += clause

        if entity_id:
            args.append(str(entity_id))
            clause = f" AND al.entity_id = ${len(args)}"
            query += clause
            count_query += clause

        if action and action.upper() != "ALL":
            args.append(action)
            clause = f" AND al.action = ${len(args)}"
            query += clause
            count_query += clause

        if user_id and user_id.upper() != "ALL":
            if user_id.upper() == "SYSTEM":
                clause = " AND al.actor_user_id IS NULL"
                query += clause
                count_query += clause
            else:
                args.append(user_id)
                clause = f" AND CAST(al.actor_user_id AS TEXT) = ${len(args)}"
                query += clause
                count_query += clause

        if date_from:
            args.append(date_from)
            clause = f" AND al.created_at >= ${len(args)}::timestamp"
            query += clause
            count_query += clause

        if date_to:
            args.append(date_to)
            clause = f" AND al.created_at <= ${len(args)}::timestamp"
            query += clause
            count_query += clause

        if search and search.strip():
            search_param = f"%{search.strip()}%"
            args.append(search_param)
            idx = len(args)
            clause = f""" AND (
                al.action ILIKE ${idx}
                OR al.entity_type ILIKE ${idx}
                OR al.entity_id ILIKE ${idx}
                OR u.full_name ILIKE ${idx}
                OR u.email ILIKE ${idx}
                OR (al.entity_type IN ('TravelEvent', 'Event', 'travel_events') AND EXISTS (
                    SELECT 1 FROM travel_events WHERE CAST(id AS TEXT) = al.entity_id AND title ILIKE ${idx}
                ))
                OR (al.entity_type IN ('TravelerStipend', 'Stipend', 'traveler_stipends') AND EXISTS (
                    SELECT 1 FROM traveler_stipends WHERE CAST(id AS TEXT) = al.entity_id AND (recipient_name ILIKE ${idx} OR recipient_email ILIKE ${idx})
                ))
            )"""
            query += clause
            count_query += clause

        query += f" ORDER BY al.created_at DESC LIMIT {limit} OFFSET {offset}"

        records = await conn.fetch(query, *args)
        total = await conn.fetchval(count_query, *args)

        return [dict(r) for r in records], total or 0
