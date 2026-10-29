"""
Duffel webhooks + reconciliation.

Webhooks: verify X-Duffel-Signature -> persist event (dedupe by event id) -> fetch authoritative resource state ->
update booking -> notify. Events may be duplicated, delayed or out of order, so the handler never trusts the event
body for state: it always re-reads the resource from Duffel.

Reconciliation (scheduled, not browser polling): resolves booking attempts with an unknown outcome, refreshes stale
bookings, re-processes failed webhook events and purges expired short-lived/raw data.
"""
import asyncio
import json
import logging
import os
from datetime import timedelta
from typing import Any, Dict, Optional
from uuid import UUID

from postgresql_db.database import fetch_all, fetch_one, fetch_val
from services.duffel import duffel_service as svc
from services.duffel.duffel_client import (
    DuffelAPIError,
    DuffelTimeoutError,
    duffel_client,
    load_config,
    validate_config,
    verify_webhook_signature,
)

logger = logging.getLogger("duffel_webhook")

RECONCILE_INTERVAL = int(os.getenv("DUFFEL_RECONCILE_INTERVAL_SECONDS", "300"))
SYNC_STALE_MINUTES = int(os.getenv("DUFFEL_SYNC_STALE_MINUTES", "60"))
NOT_FOUND_GRACE_MINUTES = 15
NEEDS_REVIEW_AFTER_HOURS = 24
MAX_WEBHOOK_ATTEMPTS = 5


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------
class WebhookError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


async def handle_webhook(raw_body: bytes, signature: Optional[str]) -> Dict[str, Any]:
    cfg = load_config()
    if not cfg.webhook_secret:
        raise WebhookError(503, "Webhook secret is not configured")
    if not verify_webhook_signature(raw_body, signature, cfg.webhook_secret):
        raise WebhookError(401, "Invalid webhook signature")
    try:
        payload = json.loads(raw_body)
        event_id, event_type = payload["id"], payload["type"]
    except (ValueError, KeyError, TypeError):
        raise WebhookError(400, "Malformed webhook payload")

    obj = (payload.get("data") or {}).get("object") or {}
    resource_id = obj.get("id") if isinstance(obj, dict) else None
    # Persist BEFORE processing. ON CONFLICT makes redelivery a no-op.
    inserted = await fetch_one(
        """INSERT INTO duffel_webhook_events (event_id, event_type, live_mode, resource_id, payload)
           VALUES ($1,$2,$3,$4,$5::jsonb) ON CONFLICT (event_id) DO NOTHING RETURNING id""",
        event_id, event_type, payload.get("live_mode"), resource_id, json.dumps(payload),
    )
    if not inserted:
        existing = await fetch_one("SELECT status FROM duffel_webhook_events WHERE event_id=$1", event_id)
        if existing and existing["status"] in ("processed", "ignored"):
            return {"status": "duplicate"}
    try:
        outcome = await process_event(event_id)
    except Exception as exc:
        logger.exception("Webhook %s processing failed", event_id)
        await fetch_val("UPDATE duffel_webhook_events SET status='failed', attempts=attempts+1, error=$2 WHERE event_id=$1 RETURNING 1",
                        event_id, str(exc)[:300])
        raise WebhookError(500, "Processing failed; Duffel will retry")
    return {"status": outcome}


async def process_event(event_id: str) -> str:
    ev = await fetch_one("SELECT * FROM duffel_webhook_events WHERE event_id=$1", event_id)
    payload = ev["payload"] if isinstance(ev["payload"], dict) else json.loads(ev["payload"])
    cfg = load_config()
    if payload.get("live_mode") is not None and bool(payload["live_mode"]) != (cfg.environment == "live"):
        return await _finish(event_id, "ignored", "environment mismatch")
    obj = (payload.get("data") or {}).get("object") or {}
    candidates = [v for k in ("id", "order_id", "booking_id") if isinstance(obj, dict) and isinstance((v := obj.get(k)), str)]
    row = await fetch_one("SELECT * FROM duffel_bookings WHERE duffel_id = ANY($1::text[]) AND environment=$2",
                          candidates, cfg.environment) if candidates else None
    if not row:
        # Not saved yet: either an attempt Duffel accepted-as-pending (outcome arrives by webhook) or a failed local save.
        attempt = await _attempt_for_event(obj, candidates)
        if attempt:
            outcome = await _resolve_attempt_from_event(attempt, obj, ev["event_type"])
            return await _finish(event_id, "processed", outcome)
        return await _finish(event_id, "ignored", "no matching booking")
    view, changed = await svc.sync_booking_row(row, "webhook", None)
    await fetch_val(
        """INSERT INTO duffel_booking_status_history (booking_id, event_type, new_status, source, detail)
           VALUES ($1,$2,$3,'webhook',$4::jsonb) RETURNING 1""",
        row["id"], f"webhook:{ev['event_type']}", view["booking_status"], json.dumps({"event_id": event_id}))
    await _finish(event_id, "processed", None)
    if changed or ev["event_type"].endswith(("airline_initiated_change_detected",)):
        # Notify only after the authoritative state has been saved.
        await svc.notify_booking(view, "Booking updated", f"{view['title']}: supplier update received ({ev['event_type']}).", None)
    return "processed"


async def _attempt_for_event(obj: Dict[str, Any], candidates: list) -> Optional[Dict[str, Any]]:
    """Match an event to an unresolved attempt by our metadata.attempt_id (preferred) or stored supplier reference."""
    attempt_id = (obj.get("metadata") or {}).get("attempt_id") if isinstance(obj, dict) else None
    states = "state IN ('unknown','in_progress','needs_review')"
    if attempt_id:
        try:
            UUID(str(attempt_id))
        except ValueError:
            attempt_id = None
        if attempt_id:
            found = await fetch_one(f"SELECT * FROM duffel_booking_attempts WHERE id=$1 AND {states}", attempt_id)
            if found:
                return found
    if candidates:
        return await fetch_one(
            f"SELECT * FROM duffel_booking_attempts WHERE provider_ref = ANY($1::text[]) AND {states} LIMIT 1", candidates)
    return None


async def _resolve_attempt_from_event(a: Dict[str, Any], obj: Dict[str, Any], event_type: str) -> str:
    """Complete or fail an unknown attempt using the authoritative resource (never the event body alone)."""
    resource_id = a["provider_ref"] or (obj.get("id") if isinstance(obj, dict) else None)
    failed_hint = any(w in event_type for w in ("fail", "reject", "declin")) or (obj.get("status") in ("failed", "rejected"))
    raw = None
    if resource_id:
        try:
            raw = await svc.fetch_remote(a["product_type"], resource_id)
        except DuffelAPIError as exc:
            if exc.status != 404:
                raise
    if raw and raw.get("id") and raw.get("status") in (None, "confirmed", "cancelled") and not failed_hint:
        return await _complete_attempt(a, raw)
    if failed_hint or (raw and raw.get("status") in ("failed", "rejected")):
        await svc._mark_attempt(a["id"], "failed", "supplier_failed", f"Supplier reported failure ({event_type})")
        return "attempt marked failed"
    return "attempt still pending"


async def _complete_attempt(a: Dict[str, Any], raw: Dict[str, Any]) -> str:
    ctx = a["context"] if isinstance(a["context"], dict) else json.loads(a["context"] or "{}")
    existing = await fetch_one("SELECT id FROM duffel_bookings WHERE environment=$1 AND duffel_id=$2",
                               ctx.get("environment") or load_config().environment, raw.get("id"))
    if existing:
        await fetch_val("UPDATE duffel_booking_attempts SET state='succeeded', booking_id=$2, provider_ref=$3, resolved_at=now() WHERE id=$1 RETURNING 1",
                        a["id"], existing["id"], raw.get("id"))
        return "attempt linked to existing booking"
    norm = svc._normalize(a["product_type"], raw)
    booking = await svc._persist_booking(a["id"], norm, raw, source="webhook", actor=None)
    await svc.notify_booking(booking, "Booking confirmed", f"{booking['title']} is confirmed.", None)
    return "attempt completed"


async def _finish(event_id: str, status: str, note: Optional[str]) -> str:
    await fetch_val("UPDATE duffel_webhook_events SET status=$2, error=$3, processed_at=now() WHERE event_id=$1 RETURNING 1",
                    event_id, status, note)
    return status


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------
async def reconcile_unresolved_attempts() -> Dict[str, int]:
    """Resolve attempts whose outcome is unknown. Never creates a purchase; only looks up what already happened."""
    stats = {"resolved": 0, "failed_confirmed": 0, "needs_review": 0, "pending": 0}
    attempts = await fetch_all(
        """SELECT * FROM duffel_booking_attempts
           WHERE state IN ('unknown','needs_review') OR (state='in_progress' AND created_at < now() - interval '5 minutes')
           ORDER BY created_at LIMIT 50""")
    for a in attempts:
        try:
            outcome = await _reconcile_attempt(a)
        except (DuffelAPIError, DuffelTimeoutError) as exc:
            logger.warning("Reconcile attempt %s deferred: %s", a["id"], type(exc).__name__)
            outcome = "pending"
        except Exception:
            logger.exception("Reconcile attempt %s failed", a["id"])
            outcome = "pending"
        stats[outcome] = stats.get(outcome, 0) + 1
    return stats


async def _reconcile_attempt(a: Dict[str, Any]) -> str:
    now = svc._now()
    age = now - a["created_at"]
    product = a["product_type"]

    if a["kind"] == "pay_hold":
        row = await fetch_one("SELECT * FROM duffel_bookings WHERE id=$1", a["booking_id"])
        if not row:
            return "pending"
        view, _ = await svc.sync_booking_row(row, "reconcile", None)
        if view["payment_status"] == "paid":
            await svc._mark_attempt(a["id"], "succeeded")
            return "resolved"
        if age > timedelta(minutes=NOT_FOUND_GRACE_MINUTES):
            await svc._mark_attempt(a["id"], "failed", "not_paid", "Order still awaiting payment after reconciliation")
            return "failed_confirmed"
        return "pending"

    raw: Optional[Dict[str, Any]] = None
    if a["provider_ref"]:
        raw = await svc.fetch_remote(product, a["provider_ref"])
    else:
        raw = await _find_by_attempt_metadata(product, str(a["id"]), a["created_at"])
        if raw == "NOT_FOUND":
            if age > timedelta(minutes=NOT_FOUND_GRACE_MINUTES):
                await svc._mark_attempt(a["id"], "failed", "not_found_at_supplier",
                                        "No booking exists at the supplier for this attempt")
                return "failed_confirmed"
            return "pending"
        if raw is None:  # product without a documented list endpoint (cars): wait for webhook / manual review
            if age > timedelta(hours=NEEDS_REVIEW_AFTER_HOURS):
                await svc._mark_attempt(a["id"], "needs_review", "unverifiable",
                                        "Outcome could not be verified automatically; check with the supplier")
                return "needs_review"
            return "pending"
    await _complete_attempt(a, raw)
    return "resolved"


async def _find_by_attempt_metadata(product: str, attempt_id: str, created_at) -> Any:
    """Return the supplier booking whose metadata.attempt_id matches, "NOT_FOUND" when listing is conclusive, else None."""
    path = {"flight": "/air/orders", "stay": "/stays/bookings"}.get(product)
    if not path:
        return None
    resp = await duffel_client.get(path, {"limit": 200})
    items = resp.get("data") or []
    for it in items:
        if (it.get("metadata") or {}).get("attempt_id") == attempt_id:
            return it
    oldest = min((svc.dm.parse_dt(i.get("created_at")) for i in items if i.get("created_at")), default=None)
    conclusive = len(items) < 200 or (oldest is not None and oldest < created_at)
    return "NOT_FOUND" if conclusive else None


async def refresh_stale_bookings(limit: int = 25) -> int:
    rows = await fetch_all(
        """SELECT * FROM duffel_bookings WHERE booking_status <> 'cancelled' AND environment=$1
             AND (ends_at IS NULL OR ends_at > now() - interval '1 day')
             AND (last_synced_at IS NULL OR last_synced_at < now() - make_interval(mins => $2)
                  OR payment_status = 'awaiting_payment')
           ORDER BY last_synced_at NULLS FIRST LIMIT $3""", load_config().environment, SYNC_STALE_MINUTES, limit)
    n = 0
    for r in rows:
        try:
            view, changed = await svc.sync_booking_row(r, "reconcile", None)
            if changed:
                await svc.notify_booking(view, "Booking updated", f"{view['title']} status changed to {view['booking_status']}.", None)
            n += 1
        except Exception as exc:
            logger.warning("Stale refresh of booking %s failed: %s", r["id"], type(exc).__name__)
    return n


async def reprocess_failed_events(limit: int = 20) -> int:
    rows = await fetch_all(
        "SELECT event_id FROM duffel_webhook_events WHERE status IN ('received','failed') AND attempts < $1 "
        "AND received_at < now() - interval '1 minute' ORDER BY received_at LIMIT $2", MAX_WEBHOOK_ATTEMPTS, limit)
    n = 0
    for r in rows:
        try:
            await process_event(r["event_id"])
            n += 1
        except Exception:
            await fetch_val("UPDATE duffel_webhook_events SET status='failed', attempts=attempts+1 WHERE event_id=$1 RETURNING 1", r["event_id"])
    return n


async def purge_expired() -> None:
    """Retention: drop expired search sessions/checkouts and raw supplier payloads past their purge date."""
    await fetch_val("WITH d AS (DELETE FROM duffel_search_sessions WHERE expires_at < now() - interval '1 day' RETURNING 1) SELECT count(*) FROM d")
    await fetch_val("WITH d AS (DELETE FROM duffel_checkouts WHERE created_at < now() - interval '7 days' AND status <> 'ready' RETURNING 1) SELECT count(*) FROM d")
    await fetch_val("WITH u AS (UPDATE duffel_bookings SET provider_payload=NULL WHERE provider_payload IS NOT NULL AND payload_purge_after < now() RETURNING 1) SELECT count(*) FROM u")
    await fetch_val("WITH d AS (DELETE FROM duffel_webhook_events WHERE received_at < now() - interval '180 days' RETURNING 1) SELECT count(*) FROM d")


async def reconcile_once() -> Dict[str, Any]:
    try:
        validate_config(load_config())
    except Exception:
        return {"skipped": "not configured"}
    result = {
        "attempts": await reconcile_unresolved_attempts(),
        "events_reprocessed": await reprocess_failed_events(),
        "bookings_refreshed": await refresh_stale_bookings(),
    }
    await purge_expired()
    return result


async def reconcile_loop() -> None:
    """Scheduled job (timer-based; it is not an SSE stream). Runs only when Duffel is configured."""
    await asyncio.sleep(30)
    while True:
        try:
            result = await reconcile_once()
            if result.get("attempts", {}).get("resolved") or result.get("bookings_refreshed"):
                logger.info("Duffel reconcile: %s", result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Duffel reconcile cycle failed")
        await asyncio.sleep(RECONCILE_INTERVAL)
