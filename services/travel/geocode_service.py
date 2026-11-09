"""
Place-name geocoding backed by the geocode_cache table.
Uses the free OpenStreetMap Nominatim API, which allows at most one request per second,
so uncached lookups run in a single background task, spaced out; callers get cached results immediately.
"""
import asyncio
import logging
from typing import Dict, List, Optional, Tuple

import httpx

from postgresql_db.database import get_pool

logger = logging.getLogger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "zenatech-travel-dashboard/1.0"

GeoPoint = Tuple[float, float, Optional[str]]

_queued: List[str] = []
_worker: Optional[asyncio.Task] = None


async def geocode_places(queries: List[str]) -> Dict[str, Optional[GeoPoint]]:
    """
    Returns cached {query: (lat, lng, display_name) or None}. Queries not cached yet are
    omitted from the result and looked up in the background for a later call.
    """
    global _worker
    unique = list(dict.fromkeys(q.strip() for q in queries if q and q.strip()))
    if not unique:
        return {}

    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT query, latitude, longitude, display_name FROM geocode_cache WHERE query = ANY($1::text[])",
            unique,
        )
    results: Dict[str, Optional[GeoPoint]] = {
        r["query"]: (r["latitude"], r["longitude"], r["display_name"]) if r["latitude"] is not None else None
        for r in rows
    }

    missing = [q for q in unique if q not in results and q not in _queued]
    if missing:
        _queued.extend(missing)
        if _worker is None or _worker.done():
            from services.shared.core.logging_service import log_background_task_result
            _worker = asyncio.create_task(_drain_queue())
            _worker.add_done_callback(lambda t: log_background_task_result(t, "geocode-cache-fill"))
    return results


async def _drain_queue() -> None:
    while _queued:
        batch = _queued[:5]
        try:
            await _lookup_and_cache(batch)
        finally:
            del _queued[:len(batch)]


async def _lookup_and_cache(missing: List[str]) -> None:
    pool = get_pool()
    fetched: Dict[str, Optional[GeoPoint]] = {}
    async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": USER_AGENT}) as client:
        for q in missing:
            await asyncio.sleep(1.1)
            try:
                resp = await client.get(NOMINATIM_URL, params={"q": q, "format": "json", "limit": 1})
                resp.raise_for_status()
                hits = resp.json()
                fetched[q] = (float(hits[0]["lat"]), float(hits[0]["lon"]), hits[0].get("display_name")) if hits else None
            except Exception as e:
                # Leave it uncached so a later call retries
                logger.warning("Geocoding failed for %r: %s", q, e)

    if fetched:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO geocode_cache (query, latitude, longitude, display_name)
                SELECT * FROM unnest($1::text[], $2::float8[], $3::float8[], $4::text[])
                ON CONFLICT (query) DO NOTHING
                """,
                list(fetched.keys()),
                [p[0] if p else None for p in fetched.values()],
                [p[1] if p else None for p in fetched.values()],
                [p[2] if p else None for p in fetched.values()],
            )
