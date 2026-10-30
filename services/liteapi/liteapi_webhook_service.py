"""
LiteAPI webhook handling and reconciliation.

* Auth: LiteAPI sends an optional shared secret in the `authorization` header (not an HMAC signature).
* Events are persisted and de-duplicated before processing; the authoritative booking state is re-fetched from the
  supplier rather than trusted from the (possibly out-of-order) payload.
* reconcile_once resolves `unknown` booking attempts by looking up the clientReference we sent.
"""
import asyncio
import hashlib
import json
import logging
import os
from typing import Any, Dict, Optional
from uuid import UUID

from postgresql_db.database import fetch_all, fetch_one
from services.liteapi import liteapi_service as svc
from services.liteapi.liteapi_client import (
    LiteAPIError,
    LiteAPITimeoutError,
    liteapi_client,
    load_config,
    verify_webhook_secret,
)

logger = logging.getLogger("liteapi_webhooks")

RECONCILE_INTERVAL_SECONDS = int(os.getenv("LITEAPI_RECONCILE_INTERVAL_SECONDS", "300"))
UNKNOWN_GIVE_UP_MINUTES = int(os.getenv("LITEAPI_UNKNOWN_GIVE_UP_MINUTES", "60"))


class WebhookError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def _decode(value: Any) -> Any:
    """LiteAPI webhook envelopes carry `request` / `response` as JSON strings."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _booking_id(payload: Dict[str, Any]) -> Optional[str]:
    for part in (_decode(payload.get("response")), _decode(payload.get("request")), payload):
        if isinstance(part, dict):
            data = part.get("data") if isinstance(part.get("data"), dict) else part
            for key in ("bookingId", "booking_id"):
                if data.get(key):
                    return str(data[key])
    return None


async def handle_webhook(raw: bytes, auth_header: Optional[str]) -> Dict[str, Any]:
    cfg = load_config()
    if not cfg.webhook_secret:
        raise WebhookError(503, "Webhook secret is not configured")
    if not verify_webhook_secret(auth_header, cfg.webhook_secret):
        raise WebhookError(401, "Invalid webhook credentials")
    try:
        payload = json.loads(raw)
    except ValueError:
        raise WebhookError(400, "Invalid JSON")
    if not isinstance(payload, dict):
        raise WebhookError(400, "Invalid payload")

    event_key = str(payload.get("id") or hashlib.sha256(raw).hexdigest())
    event_type = str(payload.get("event") or payload.get("type") or payload.get("endpoint") or "unknown")[:100]
    resource_id = _booking_id(payload)
    inserted = await fetch_one(
        """INSERT INTO liteapi_webhook_events (event_key, event_type, resource_id, payload)
           VALUES ($1,$2,$3,$4::jsonb) ON CONFLICT (event_key) DO NOTHING RETURNING id""",
        event_key, event_type, resource_id, json.dumps(payload))
    if not inserted:
        return {"status": "duplicate"}

    status, error = "ignored", None
    if resource_id:
        booking = await fetch_one(
            "SELECT id FROM liteapi_bookings WHERE environment=$1 AND liteapi_booking_id=$2",
            cfg.environment, resource_id)
        if booking:
            try:
                await svc.sync_booking_state(booking["id"], "webhook")
                status = "processed"
            except svc.LiteAPIServiceError as exc:
                status, error = "failed", exc.detail
    await fetch_one(
        "UPDATE liteapi_webhook_events SET status=$2, error=$3, processed_at=NOW() WHERE id=$1",
        inserted["id"], status, error)
    return {"status": status}


async def reconcile_once() -> Dict[str, int]:
    """Resolve unknown booking attempts via clientReference; give up (needs_review) after a grace period."""
    stats = {"resolved": 0, "needs_review": 0, "still_unknown": 0}
    attempts = await fetch_all(
        """SELECT a.id, a.client_reference, a.owner_user_id, a.user_id, a.checkout_id,
                  a.created_at < NOW() - make_interval(mins => $1) AS stale
           FROM liteapi_booking_attempts a WHERE a.state = 'unknown' ORDER BY a.created_at LIMIT 50""",
        UNKNOWN_GIVE_UP_MINUTES)
    for att in attempts:
        try:
            resp = await liteapi_client.get("bookings", {"clientReference": att["client_reference"]}, booking=True)
        except (LiteAPIError, LiteAPITimeoutError):
            stats["still_unknown"] += 1
            continue
        found = (resp.get("data") or [])
        found = found[0] if isinstance(found, list) and found else None
        checkout = await fetch_one("SELECT * FROM liteapi_checkouts WHERE id=$1", att["checkout_id"])
        if found and found.get("bookingId") and checkout:
            await svc._persist_booking(att["id"], checkout, found, att["owner_user_id"] or att["user_id"],
                                       att["user_id"], [], "reconcile")
            stats["resolved"] += 1
        elif att["stale"]:
            await svc._mark_attempt(att["id"], "needs_review", "unresolved", "No supplier booking found for reference")
            stats["needs_review"] += 1
        else:
            stats["still_unknown"] += 1
    return stats


async def reconcile_loop() -> None:
    while True:
        try:
            await asyncio.sleep(RECONCILE_INTERVAL_SECONDS)
            if load_config().token_configured:
                await reconcile_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("LiteAPI reconcile iteration failed")
