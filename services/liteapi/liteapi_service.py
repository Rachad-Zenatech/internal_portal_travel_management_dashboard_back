"""
LiteAPI hotel booking service.

Hotels:  search (rates) -> prebook (authoritative quote) -> book -> retrieve -> cancel
The price used for booking is always the one returned by prebook and stored server-side; the client's price is only
compared to it as an acceptance check. Every booking attempt is persisted *before* the supplier call, and an
ambiguous outcome (timeout / 5xx) is stored as `unknown` and reconciled via clientReference, never retried blindly.
"""
import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

import asyncpg

from models.liteapi.liteapi_model import BookRequest, HotelSearchCriteria
from postgresql_db.database import fetch_all, fetch_one, fetch_val, get_pool
from services.liteapi.liteapi_client import (
    LiteAPIConfigError,
    LiteAPIError,
    LiteAPITimeoutError,
    liteapi_client,
    load_config,
    validate_config,
)

logger = logging.getLogger("liteapi_service")

SEARCH_TTL_MINUTES = int(os.getenv("LITEAPI_SEARCH_TTL_MINUTES", "30"))
CHECKOUT_TTL_MINUTES = int(os.getenv("LITEAPI_CHECKOUT_TTL_MINUTES", "15"))
ADMIN_PAGE_CODE = "LITEAPI_ADMIN"  # PBAC module: READ=view all, CREATE=book on behalf, UPDATE=manage others' bookings


class LiteAPIServiceError(Exception):
    def __init__(self, status: int, detail: str, code: Optional[str] = None):
        super().__init__(detail)
        self.status, self.detail, self.code = status, detail, code


def _j(value: Any) -> str:
    return json.dumps(value, default=str)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _map_status(raw: Any, default: str = "pending") -> str:
    """LiteAPI statuses include CONFIRMED, CANCELLED, CANCELLED_WITH_CHARGES, FAILED."""
    status = str(raw or "").upper()
    if status.startswith("CANCEL"):
        return "cancelled"
    return {"CONFIRMED": "confirmed", "FAILED": "failed"}.get(status, default)


def _supplier_error(exc: LiteAPIError) -> LiteAPIServiceError:
    status = exc.status if exc.status in (400, 404, 409, 422, 429) else 502
    return LiteAPIServiceError(status, f"Supplier error: {exc.message}", code=exc.code or "supplier_error")


def _config_guard() -> None:
    try:
        validate_config(load_config())
    except LiteAPIConfigError as exc:
        raise LiteAPIServiceError(503, f"LiteAPI integration is not configured: {exc}", code="liteapi_not_configured")


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------
async def has_admin_action(user_id: UUID, action: str) -> bool:
    from services.shared.core.auth_service import user_can_access_page
    return bool(await user_can_access_page(user_id, ADMIN_PAGE_CODE, action))


async def _assert_can_access(user_id: UUID, row: Dict[str, Any], action: str = "READ") -> None:
    """Owner / booker always can; others need LITEAPI_ADMIN. 404 hides existence."""
    uid = str(user_id)
    if uid in (str(row.get("owner_user_id")), str(row.get("booked_by_user_id"))):
        return
    if await has_admin_action(user_id, action):
        return
    raise LiteAPIServiceError(404, "Booking not found")


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------
async def get_status(user_id: UUID) -> Dict[str, Any]:
    cfg = load_config()
    out: Dict[str, Any] = {
        "environment": cfg.environment,
        "sandbox": cfg.is_sandbox,
        "banner": "Sandbox — no real reservations" if cfg.is_sandbox else None,
        "token_configured": cfg.token_configured,
        "webhook_secret_configured": bool(cfg.webhook_secret),
        "configured": False,
        "config_error": None,
        "products": {"hotel": {"state": "unknown"}, "flight": {"state": "not_implemented"},
                     "car": {"state": "not_implemented"}},
        "permissions": {
            "admin_read": await has_admin_action(user_id, "READ"),
            "book_on_behalf": await has_admin_action(user_id, "CREATE"),
        },
    }
    try:
        validate_config(cfg)
        out["configured"] = True
        out["products"]["hotel"] = {"state": "available"}
    except LiteAPIConfigError as exc:
        out["config_error"] = str(exc)
        out["products"]["hotel"] = {"state": "unconfigured", "message": str(exc)}
    return out


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
def _map_offers(rates_data: List[Dict[str, Any]], names: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    hotels: List[Dict[str, Any]] = []
    for entry in rates_data or []:
        hotel_id = entry.get("hotelId")
        offers = []
        for room in entry.get("roomTypes") or []:
            offer_id = room.get("offerId")
            for rate in room.get("rates") or []:
                total = ((rate.get("retailRate") or {}).get("total") or [{}])[0]
                if not offer_id or total.get("amount") is None:
                    continue
                policy = rate.get("cancellationPolicies") or {}
                offers.append({
                    "offer_id": offer_id,
                    "room_name": rate.get("name"),
                    "board": rate.get("boardName"),
                    "total_amount": str(_money(total.get("amount"))),
                    "currency": total.get("currency"),
                    "refundable": policy.get("refundableTag") == "RFN",
                    "cancel_deadline": next(
                        (p.get("cancelTime") for p in policy.get("cancelPolicyInfos") or []), None),
                })
        if not offers:
            continue
        offers.sort(key=lambda o: Decimal(o["total_amount"]))
        meta = names.get(hotel_id, {})
        hotels.append({
            "hotel_id": hotel_id,
            "name": meta.get("name") or hotel_id,
            "address": meta.get("address"),
            "stars": meta.get("stars"),
            "image": meta.get("main_photo"),
            "from_amount": offers[0]["total_amount"],
            "currency": offers[0]["currency"],
            "offers": offers,
        })
    hotels.sort(key=lambda h: Decimal(h["from_amount"]))
    return hotels


async def search_hotels(user_id: UUID, c: HotelSearchCriteria) -> Dict[str, Any]:
    _config_guard()
    try:
        listing = await liteapi_client.get(
            "data/hotels", {"countryCode": c.country_code, "cityName": c.city_name, "limit": c.max_hotels})
        hotels_meta = {
            h["id"]: {"name": h.get("name"), "address": h.get("address"), "stars": h.get("stars"),
                      "main_photo": h.get("main_photo")}
            for h in (listing.get("data") or []) if h.get("id")
        }
        if not hotels_meta:
            return {"session_id": None, "hotels": [], "criteria": c.model_dump(mode="json")}
        occupancy = {"adults": c.adults, "children": c.child_ages}
        rates = await liteapi_client.post("hotels/rates", {
            "hotelIds": list(hotels_meta),
            "occupancies": [occupancy] + [{"adults": 1, "children": []} for _ in range(c.rooms - 1)],
            "currency": c.currency,
            "guestNationality": c.guest_nationality,
            "checkin": c.check_in.isoformat(),
            "checkout": c.check_out.isoformat(),
        }, retry_safe=True)
    except LiteAPIError as exc:
        raise _supplier_error(exc)
    except LiteAPITimeoutError:
        raise LiteAPIServiceError(504, "Supplier did not respond in time", code="supplier_timeout")

    results = _map_offers(rates.get("data") or [], hotels_meta)
    session_id = await fetch_val(
        """INSERT INTO liteapi_search_sessions (user_id, criteria, results, environment, expires_at)
           VALUES ($1, $2::jsonb, $3::jsonb, $4, $5) RETURNING id""",
        user_id, _j(c.model_dump(mode="json")), _j(results), load_config().environment,
        _now() + timedelta(minutes=SEARCH_TTL_MINUTES))
    return {"session_id": str(session_id), "hotels": results, "criteria": c.model_dump(mode="json")}


async def _load_session(user_id: UUID, session_id: UUID) -> Dict[str, Any]:
    row = await fetch_one(
        "SELECT * FROM liteapi_search_sessions WHERE id = $1 AND user_id = $2", session_id, user_id)
    if not row:
        raise LiteAPIServiceError(404, "Search session not found")
    if row["expires_at"] < _now():
        raise LiteAPIServiceError(410, "Search expired — please search again", code="search_expired")
    for key in ("criteria", "results"):
        if isinstance(row[key], str):
            row[key] = json.loads(row[key])
    return row


# ---------------------------------------------------------------------------
# Prebook (checkout)
# ---------------------------------------------------------------------------
async def prebook(user_id: UUID, session_id: UUID, offer_id: str) -> Dict[str, Any]:
    _config_guard()
    session = await _load_session(user_id, session_id)
    selected = None
    for hotel in session["results"]:
        for offer in hotel["offers"]:
            if offer["offer_id"] == offer_id:
                selected = (hotel, offer)
    if not selected:
        raise LiteAPIServiceError(400, "Offer not found in this search", code="unknown_offer")
    hotel, offer = selected
    try:
        resp = await liteapi_client.post("rates/prebook", {"offerId": offer_id, "usePaymentSdk": False},
                                         booking=True, retry_safe=True)
    except LiteAPIError as exc:
        raise _supplier_error(exc)
    except LiteAPITimeoutError:
        raise LiteAPIServiceError(504, "Supplier did not respond in time", code="supplier_timeout")

    data = resp.get("data") or {}
    prebook_id = data.get("prebookId")
    if not prebook_id or data.get("price") is None:
        raise LiteAPIServiceError(502, "Supplier returned an incomplete quote", code="bad_quote")
    total = _money(data.get("price"))
    currency = data.get("currency") or offer["currency"]
    changed = total != Decimal(offer["total_amount"]) or currency != offer["currency"]
    summary = {
        "hotel_id": hotel["hotel_id"], "hotel_name": hotel["name"], "address": hotel.get("address"),
        "room_name": offer["room_name"], "board": offer["board"],
        "check_in": session["criteria"]["check_in"], "check_out": session["criteria"]["check_out"],
        "adults": session["criteria"]["adults"], "child_ages": session["criteria"]["child_ages"],
    }
    conditions = {
        "refundable": offer["refundable"], "cancel_deadline": offer["cancel_deadline"],
        "cancellation_policies": data.get("cancellationPolicies"),
    }
    checkout_id = await fetch_val(
        """INSERT INTO liteapi_checkouts (user_id, session_id, offer_id, prebook_id, hotel_id, total_amount, currency,
                                          price_changed, summary, conditions, environment, expires_at)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,$10::jsonb,$11,$12) RETURNING id""",
        user_id, session_id, offer_id, prebook_id, hotel["hotel_id"], total, currency, changed,
        _j(summary), _j(conditions), load_config().environment, _now() + timedelta(minutes=CHECKOUT_TTL_MINUTES))
    return {
        "checkout_id": str(checkout_id), "total_amount": str(total), "currency": currency,
        "price_changed": changed, "previous_amount": offer["total_amount"],
        "requires_acceptance": changed, "summary": summary, "conditions": conditions,
    }


# ---------------------------------------------------------------------------
# Booking
# ---------------------------------------------------------------------------
def _booking_row_from_supplier(data: Dict[str, Any], checkout: Dict[str, Any]) -> Dict[str, Any]:
    booking_status = _map_status(data.get("status"))
    summary = checkout["summary"] if isinstance(checkout["summary"], dict) else json.loads(checkout["summary"])
    conditions = checkout["conditions"] if isinstance(checkout["conditions"], dict) else json.loads(checkout["conditions"])
    return {
        "liteapi_booking_id": str(data.get("bookingId")),
        "supplier_reference": data.get("supplierBookingId") or data.get("hotelConfirmationCode"),
        "booking_status": booking_status,
        "cancellation_status": "completed" if booking_status == "cancelled" else "none",
        "total_amount": _money(data.get("price") or checkout["total_amount"]),
        "currency": data.get("currency") or checkout["currency"],
        "summary": summary,
        "conditions": conditions,
    }


async def _persist_booking(
    attempt_id: UUID, checkout: Dict[str, Any], data: Dict[str, Any], owner_id: UUID, booked_by: UUID,
    travelers: List[Dict[str, Any]], source: str,
) -> Dict[str, Any]:
    b = _booking_row_from_supplier(data, checkout)
    s = b["summary"]
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            booking_id = await conn.fetchval(
                """INSERT INTO liteapi_bookings
                     (owner_user_id, booked_by_user_id, environment, liteapi_booking_id, supplier_reference, title,
                      booking_status, payment_status, cancellation_status, total_amount, currency, starts_at, ends_at,
                      summary, conditions, travelers, provider_payload, last_synced_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,'paid',$8,$9,$10,$11,$12,$13::jsonb,$14::jsonb,$15::jsonb,$16::jsonb,NOW())
                   ON CONFLICT (environment, liteapi_booking_id) DO UPDATE SET updated_at = NOW()
                   RETURNING id""",
                owner_id, booked_by, load_config().environment, b["liteapi_booking_id"], b["supplier_reference"],
                f"{s.get('hotel_name', 'Hotel')} · {s.get('check_in')} → {s.get('check_out')}",
                b["booking_status"], b["cancellation_status"], b["total_amount"], b["currency"],
                datetime.fromisoformat(s["check_in"]).replace(tzinfo=timezone.utc) if s.get("check_in") else None,
                datetime.fromisoformat(s["check_out"]).replace(tzinfo=timezone.utc) if s.get("check_out") else None,
                _j(s), _j(b["conditions"]), _j(travelers), _j(data))
            await conn.execute(
                """INSERT INTO liteapi_booking_status_history (booking_id, event_type, new_status, source, actor_user_id)
                   VALUES ($1,'created',$2,$3,$4)""", booking_id, b["booking_status"], source, booked_by)
            await conn.execute(
                """UPDATE liteapi_booking_attempts SET state='succeeded', booking_id=$2, provider_ref=$3,
                       resolved_at=NOW(), updated_at=NOW() WHERE id=$1""",
                attempt_id, booking_id, b["liteapi_booking_id"])
            await conn.execute("UPDATE liteapi_checkouts SET status='used' WHERE id=$1", checkout["id"])
    return await get_booking(booked_by, booking_id)


async def book(user_id: UUID, req: BookRequest) -> Dict[str, Any]:
    _config_guard()
    checkout = await fetch_one(
        "SELECT * FROM liteapi_checkouts WHERE id = $1 AND user_id = $2", req.checkout_id, user_id)
    if not checkout:
        raise LiteAPIServiceError(404, "Checkout not found")
    if checkout["status"] != "ready":
        raise LiteAPIServiceError(409, "This checkout has already been used or expired", code="checkout_used")
    if checkout["expires_at"] and checkout["expires_at"] < _now():
        raise LiteAPIServiceError(410, "Quote expired — please prebook again", code="checkout_expired")
    if checkout["price_changed"] and (req.accepted_total is None or _money(req.accepted_total) != checkout["total_amount"]):
        raise LiteAPIServiceError(409, "The price changed. Accept the new total to continue.", code="price_acceptance_required")

    owner_id = user_id
    if req.owner_user_id and str(req.owner_user_id) != str(user_id):
        if not await has_admin_action(user_id, "CREATE"):
            raise LiteAPIServiceError(403, "Not permitted to book on behalf of another user")
        owner_id = req.owner_user_id

    client_reference = f"liteapi-{uuid4().hex}"
    try:
        attempt_id = await fetch_val(
            """INSERT INTO liteapi_booking_attempts (user_id, checkout_id, client_reference, owner_user_id, amount, currency)
               VALUES ($1,$2,$3,$4,$5,$6) RETURNING id""",
            user_id, checkout["id"], client_reference, owner_id, checkout["total_amount"], checkout["currency"])
    except asyncpg.UniqueViolationError:
        raise LiteAPIServiceError(409, "A booking for this checkout is already in progress or complete",
                                  code="duplicate_attempt")

    guests = req.guests or [req.holder]
    payload = {
        "prebookId": checkout["prebook_id"],
        "clientReference": client_reference,
        "holder": {"firstName": req.holder.first_name, "lastName": req.holder.last_name,
                   "email": req.holder.email},
        "guests": [{"occupancyNumber": 1, "firstName": g.first_name, "lastName": g.last_name, "email": g.email}
                   for g in guests],
        "payment": {"method": "ACC_CREDIT_CARD"},
    }
    travelers = [{"name": f"{g.first_name} {g.last_name}", "email": g.email} for g in guests]
    try:
        try:
            resp = await liteapi_client.post("rates/book", payload, booking=True)
        except (LiteAPITimeoutError, LiteAPIError):
            raise
        except Exception as exc:  # never leave an attempt stuck in_progress: the supplier outcome is unknown
            logger.exception("Unexpected error during LiteAPI booking")
            await _mark_attempt(attempt_id, "unknown", "internal_error", type(exc).__name__)
            raise LiteAPIServiceError(500, "Booking could not be completed. Check Bookings before trying again.",
                                      code="internal_error")
    except LiteAPITimeoutError:
        await _mark_attempt(attempt_id, "unknown", "timeout", "Supplier did not respond; outcome unknown")
        raise LiteAPIServiceError(
            202, "Booking outcome is unknown and is being verified. Do not retry; check My Trips shortly.",
            code="outcome_unknown")
    except LiteAPIError as exc:
        if exc.outcome_unknown:
            await _mark_attempt(attempt_id, "unknown", exc.code, exc.message)
            raise LiteAPIServiceError(
                202, "Booking outcome is unknown and is being verified. Do not retry; check My Trips shortly.",
                code="outcome_unknown")
        await _mark_attempt(attempt_id, "failed", exc.code, exc.message)
        raise _supplier_error(exc)

    data = resp.get("data") or {}
    if not data.get("bookingId"):
        await _mark_attempt(attempt_id, "needs_review", "no_booking_id", "Supplier response had no bookingId")
        raise LiteAPIServiceError(202, "Booking needs review by support.", code="needs_review")
    return await _persist_booking(attempt_id, checkout, data, owner_id, user_id, travelers, "app")


async def _mark_attempt(attempt_id: UUID, state: str, code: Optional[str], message: Optional[str]) -> None:
    await fetch_one(
        """UPDATE liteapi_booking_attempts SET state=$2::varchar, error_code=$3, error_message=$4, updated_at=NOW(),
               resolved_at = CASE WHEN $2::varchar IN ('failed','succeeded') THEN NOW() ELSE NULL END WHERE id=$1""",
        attempt_id, state, code, (message or "")[:500])


# ---------------------------------------------------------------------------
# Bookings
# ---------------------------------------------------------------------------
_PUBLIC_COLS = ("id, owner_user_id, booked_by_user_id, product_type, environment, liteapi_booking_id, supplier_reference, "
                "title, booking_status, payment_status, cancellation_status, total_amount, currency, starts_at, ends_at, "
                "cancellable_until, summary, conditions, travelers, cancelled_at, last_synced_at, created_at")


async def list_bookings(user_id: UUID, scope: str = "mine", page: int = 1, page_size: int = 20) -> Dict[str, Any]:
    if scope == "all" and not await has_admin_action(user_id, "READ"):
        raise LiteAPIServiceError(403, "Administrative permission required")
    where, args = ("", []) if scope == "all" else ("WHERE owner_user_id = $1 OR booked_by_user_id = $1", [user_id])
    total = await fetch_val(f"SELECT COUNT(*) FROM liteapi_bookings {where}", *args)
    rows = await fetch_all(
        f"SELECT {_PUBLIC_COLS} FROM liteapi_bookings {where} ORDER BY starts_at DESC NULLS LAST "
        f"LIMIT {int(page_size)} OFFSET {int((page - 1) * page_size)}", *args)
    return {"total": total, "page": page, "page_size": page_size, "items": rows}


async def get_booking(user_id: UUID, booking_id: UUID) -> Dict[str, Any]:
    row = await fetch_one(f"SELECT {_PUBLIC_COLS} FROM liteapi_bookings WHERE id = $1", booking_id)
    if not row:
        raise LiteAPIServiceError(404, "Booking not found")
    await _assert_can_access(user_id, row)
    row["history"] = await fetch_all(
        "SELECT event_type, old_status, new_status, source, created_at FROM liteapi_booking_status_history "
        "WHERE booking_id = $1 ORDER BY created_at", booking_id)
    return row


async def sync_booking_state(booking_id: UUID, source: str, actor: Optional[UUID] = None) -> Dict[str, Any]:
    """Fetch the authoritative supplier state and update the stored row (never reopens a cancelled booking)."""
    row = await fetch_one("SELECT * FROM liteapi_bookings WHERE id = $1", booking_id)
    if not row:
        raise LiteAPIServiceError(404, "Booking not found")
    try:
        resp = await liteapi_client.get(f"bookings/{row['liteapi_booking_id']}", booking=True)
    except LiteAPIError as exc:
        raise _supplier_error(exc)
    except LiteAPITimeoutError:
        raise LiteAPIServiceError(504, "Supplier did not respond in time", code="supplier_timeout")
    data = resp.get("data") or {}
    new = _map_status(data.get("status"), row["booking_status"])
    if row["booking_status"] == "cancelled":
        new = "cancelled"
    if new != row["booking_status"]:
        await fetch_one(
            """UPDATE liteapi_bookings SET booking_status=$2::varchar,
                   cancellation_status = CASE WHEN $2::varchar='cancelled' THEN 'completed' ELSE cancellation_status END,
                   cancelled_at = CASE WHEN $2::varchar='cancelled' THEN NOW() ELSE cancelled_at END,
                   provider_payload=$3::jsonb, last_synced_at=NOW(), updated_at=NOW() WHERE id=$1""",
            booking_id, new, _j(data))
        await fetch_one(
            """INSERT INTO liteapi_booking_status_history (booking_id, event_type, old_status, new_status, source, actor_user_id)
               VALUES ($1,'status_change',$2,$3,$4,$5)""", booking_id, row["booking_status"], new, source, actor)
    else:
        await fetch_one("UPDATE liteapi_bookings SET last_synced_at=NOW() WHERE id=$1", booking_id)
    return {"id": str(booking_id), "booking_status": new}


async def refresh_booking(user_id: UUID, booking_id: UUID) -> Dict[str, Any]:
    await get_booking(user_id, booking_id)  # authorization
    await sync_booking_state(booking_id, "sync", user_id)
    return await get_booking(user_id, booking_id)


async def cancel_booking(user_id: UUID, booking_id: UUID, confirm: bool) -> Dict[str, Any]:
    row = await get_booking(user_id, booking_id)
    if row["booking_status"] == "cancelled":
        return row
    if row["owner_user_id"] != user_id and row["booked_by_user_id"] != user_id and not await has_admin_action(user_id, "UPDATE"):
        raise LiteAPIServiceError(403, "Not permitted to cancel this booking")
    if not confirm:
        return {"booking": row, "requires_confirmation": True,
                "message": "Cancellation is final. Resend with confirm=true to proceed."}
    await fetch_one("UPDATE liteapi_bookings SET cancellation_status='requested', updated_at=NOW() WHERE id=$1", booking_id)
    try:
        await liteapi_client.put(f"bookings/{row['liteapi_booking_id']}", booking=True)
    except LiteAPIError as exc:
        await fetch_one("UPDATE liteapi_bookings SET cancellation_status='failed', updated_at=NOW() WHERE id=$1", booking_id)
        raise _supplier_error(exc)
    except LiteAPITimeoutError:
        raise LiteAPIServiceError(202, "Cancellation outcome unknown; refresh the booking shortly.", code="outcome_unknown")
    await sync_booking_state(booking_id, "app", user_id)
    return await get_booking(user_id, booking_id)


# ---------------------------------------------------------------------------
# Guest directory (autocomplete for the booking form)
# ---------------------------------------------------------------------------
def _split_name(full: str) -> tuple:
    parts = (full or "").strip().split(None, 1)
    return (parts[0] if parts else None, parts[1] if len(parts) > 1 else None)


async def search_directory(q: str, graph_lookup: Optional[Any] = None) -> Dict[str, Any]:
    """
    Name / email suggestions from portal users merged with Microsoft Graph. Only name and email are returned, at least
    two typed characters are required and results are capped, so this cannot be used to dump the directory.
    `graph_lookup` is an async callable (q) -> (graph users, note) supplied by the router so this feature never imports
    the Microsoft Graph feature.
    """
    q = (q or "").strip()[:80]
    if len(q) < 2:
        return {"users": [], "graph_note": None}
    rows = await fetch_all(
        """SELECT email, full_name FROM users
           WHERE is_active = true AND deleted_at IS NULL AND email IS NOT NULL
             AND (email ILIKE '%' || $1 || '%' OR full_name ILIKE '%' || $1 || '%')
           ORDER BY full_name NULLS LAST LIMIT 15""", q)
    merged: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        email = r["email"].strip().lower()
        given, surname = _split_name(r.get("full_name") or "")
        merged[email] = {"email": email, "display_name": r.get("full_name"), "given_name": given, "surname": surname}
    note = None
    if graph_lookup is not None:
        graph_users, note = await graph_lookup(q)
        for g in graph_users:
            if g.get("accountEnabled") is False:
                continue
            email = (g.get("mail") or g.get("userPrincipalName") or "").strip().lower()
            if not email:
                continue
            cur = merged.setdefault(email, {"email": email, "display_name": None, "given_name": None, "surname": None})
            cur["display_name"] = g.get("displayName") or cur["display_name"]
            cur["given_name"] = g.get("givenName") or cur["given_name"]
            cur["surname"] = g.get("surname") or cur["surname"]
    users = sorted(merged.values(), key=lambda u: (u["display_name"] or u["email"]).lower())[:15]
    return {"users": users, "graph_note": note}
