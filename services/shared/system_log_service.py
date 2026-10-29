import json
import logging
from typing import Optional, Dict, Any, List, Tuple
from uuid import UUID
from datetime import datetime
from postgresql_db.database import get_pool

logger = logging.getLogger(__name__)

async def log_system_event(
    level: str = "INFO",
    source: str = "SYSTEM",
    message: str = "",
    details: Optional[Dict[str, Any]] = None,
    actor_user_id: Optional[UUID] = None,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None
) -> Optional[str]:
    """
    Records an operational/diagnostic entry into system_logs.
    Fails safely without breaking callers.
    """
    try:
        pool = get_pool()
        async with pool.acquire() as conn:
            details_json = json.dumps(details, default=str) if details is not None else None
            record = await conn.fetchrow(
                """
                INSERT INTO system_logs (level, source, message, details, actor_user_id, ip_address, user_agent)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                RETURNING id
                """,
                level.upper(),
                source.upper(),
                message,
                details_json,
                actor_user_id,
                ip_address,
                user_agent
            )
            return str(record["id"]) if record else None
    except Exception as e:
        logger.error(f"Failed to log system event: {e}", exc_info=True)
        return None

async def get_system_logs(
    limit: int = 50,
    offset: int = 0,
    level: Optional[str] = None,
    source: Optional[str] = None,
    search: Optional[str] = None,
    actor_user_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Retrieves system logs with flexible filtering and pagination.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        query = """
        SELECT sl.id,
               sl.level,
               sl.source,
               sl.message,
               sl.details,
               sl.actor_user_id,
               sl.ip_address,
               sl.user_agent,
               sl.created_at,
               COALESCE(u.full_name, 'System') as actor_name,
               u.email as actor_email
        FROM system_logs sl
        LEFT JOIN users u ON sl.actor_user_id = u.id
        WHERE 1=1
        """
        count_query = """
        SELECT count(*)
        FROM system_logs sl
        LEFT JOIN users u ON sl.actor_user_id = u.id
        WHERE 1=1
        """
        args = []

        if level and level.upper() != "ALL":
            args.append(level.upper())
            clause = f" AND sl.level = ${len(args)}"
            query += clause
            count_query += clause

        if source and source.upper() != "ALL":
            args.append(source.upper())
            clause = f" AND sl.source = ${len(args)}"
            query += clause
            count_query += clause

        if actor_user_id and actor_user_id.upper() != "ALL":
            if actor_user_id.upper() == "SYSTEM":
                clause = " AND sl.actor_user_id IS NULL"
                query += clause
                count_query += clause
            else:
                args.append(actor_user_id)
                clause = f" AND CAST(sl.actor_user_id AS TEXT) = ${len(args)}"
                query += clause
                count_query += clause

        if date_from:
            args.append(date_from)
            clause = f" AND sl.created_at >= ${len(args)}::timestamp"
            query += clause
            count_query += clause

        if date_to:
            args.append(date_to)
            clause = f" AND sl.created_at <= ${len(args)}::timestamp"
            query += clause
            count_query += clause

        if search and search.strip():
            search_param = f"%{search.strip()}%"
            args.append(search_param)
            idx = len(args)
            clause = f""" AND (
                sl.message ILIKE ${idx}
                OR sl.source ILIKE ${idx}
                OR sl.level ILIKE ${idx}
                OR u.full_name ILIKE ${idx}
                OR u.email ILIKE ${idx}
            )"""
            query += clause
            count_query += clause

        query += f" ORDER BY sl.created_at DESC LIMIT {limit} OFFSET {offset}"

        records = await conn.fetch(query, *args)
        total = await conn.fetchval(count_query, *args)

        results = []
        for r in records:
            d = dict(r)
            if isinstance(d.get("details"), str):
                try:
                    d["details"] = json.loads(d["details"])
                except Exception:
                    pass
            results.append(d)

        return results, total or 0

async def get_system_log_stats() -> Dict[str, Any]:
    """
    Returns high-level statistics of system logs.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        stats = await conn.fetchrow("""
            SELECT
                count(*) as total_logs,
                count(*) FILTER (WHERE created_at >= CURRENT_DATE) as today_logs,
                count(*) FILTER (WHERE level = 'ERROR' OR level = 'CRITICAL') as error_count,
                count(*) FILTER (WHERE level = 'WARN') as warn_count,
                count(*) FILTER (WHERE level = 'INFO') as info_count,
                count(DISTINCT source) as unique_sources
            FROM system_logs
        """)
        return dict(stats) if stats else {}
