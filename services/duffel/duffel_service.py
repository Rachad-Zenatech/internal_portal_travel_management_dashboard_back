"""
Duffel travel booking service: flights, stays (hotels) and cars.

Flights:  offer request -> offer (re-validated) -> order -> order cancellation (quote, then confirm)
Stays:    search -> fetch all rates -> quote -> booking -> cancel
Cars:     search -> quote -> booking -> cancel

The three products use different structures and payment flows and are deliberately NOT forced into one shape:
flights support `instant` or `hold` orders, stays/cars follow the rate's own payment type (prepaid / pay at supplier /
guarantee). Reservation, payment and fulfilment statuses are stored in separate columns.
"""
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

import asyncpg

from models.duffel_model import (
    BookRequest,
    CancelConfirmRequest,
    CarSearchCriteria,
    FlightSearchCriteria,
    PayHoldRequest,
    StaySearchCriteria,
    Traveler,
    TripCreate,
)
from postgresql_db.database import fetch_all, fetch_one, fetch_val, get_pool
from services import duffel_mapping as dm
from services.duffel_client import (
    DuffelAPIError,
    DuffelConfigError,
    DuffelTimeoutError,
    duffel_client,
    load_config,
    validate_config,
)

logger = logging.getLogger("duffel_service")

PRODUCTS = ("flight", "stay", "car")
SEARCH_TTL_MINUTES = int(os.getenv("DUFFEL_SEARCH_TTL_MINUTES", "30"))
PAYLOAD_RETENTION_DAYS = int(os.getenv("DUFFEL_PAYLOAD_RETENTION_DAYS", "90"))
MAX_FLIGHT_RESULTS = int(os.getenv("DUFFEL_MAX_FLIGHT_RESULTS", "150"))
ADMIN_PAGE_CODE = "DUFFEL_ADMIN"  # PBAC module: READ=view all, CREATE=book on behalf, UPDATE=manage others' bookings

# Test inventory is only returned for these exact documented coordinates (Duffel Test Hotels / Test Drive).
SANDBOX_COORDS = {"latitude": -24.38, "longitude": -128.32}


class DuffelServiceError(Exception):
    def __init__(self, status: int, detail: str, code: Optional[str] = None, extra: Optional[Dict[str, Any]] = None):
        super().__init__(detail)
        self.status, self.detail, self.code, self.extra = status, detail, code, extra or {}


class DuffelAccessRequired(DuffelServiceError):
    def __init__(self, product: str, message: Optional[str] = None):
        super().__init__(
            403,
            message or f"Duffel access required: {product} is not enabled for this Duffel account.",
            code="duffel_access_required",
            extra={"product": product},
        )


def _j(value: Any) -> str:
    return json.dumps(value, default=str)


def _now() -> datetime:
    return datetime.now(timezone.utc)


FRIENDLY_SUPPLIER_ERRORS = {
    "born_on_does_not_match": "A date of birth doesn't match the passenger type or age used in the search "
                              "(adults must be 18+, and a child's date of birth must give the age you searched with).",
    "invalid_phone_number": "The phone number was rejected. Check the country code and the number.",
    "payment_required": "This rate needs a card payment, which isn't supported in this release.",
}


def _supplier_error(exc: DuffelAPIError, default_status: int = 502) -> DuffelServiceError:
    status = exc.status if exc.status in (400, 404, 409, 410, 422, 429) else default_status
    friendly = FRIENDLY_SUPPLIER_ERRORS.get(exc.code or "")
    return DuffelServiceError(
        status, friendly or f"Supplier error: {exc.message}", code=exc.code or "supplier_error",
        extra={"supplier": exc.safe_dict()},
    )


def _config_guard() -> None:
    try:
        validate_config(load_config())
    except DuffelConfigError as exc:
        raise DuffelServiceError(503, f"Duffel integration is not configured: {exc}", code="duffel_not_configured")


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------
async def has_admin_action(user_id: UUID, action: str) -> bool:
    from services.auth_service import user_can_access_page
    return bool(await user_can_access_page(user_id, ADMIN_PAGE_CODE, action))


async def _assert_can_access(user_id: UUID, row: Dict[str, Any], action: str = "READ") -> None:
    """Owners and the authorised booker always can; everyone else needs the DUFFEL_ADMIN permission. 404 hides existence."""
    uid = str(user_id)
    if uid in (str(row.get("owner_user_id")), str(row.get("booked_by_user_id"))):
        return
    if await has_admin_action(user_id, action):
        return
    raise DuffelServiceError(404, "Booking not found")


# ---------------------------------------------------------------------------
# Status / access
# ---------------------------------------------------------------------------
_access_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_ACCESS_TTL = 900.0


def _set_access(product: str, state: str, message: Optional[str] = None) -> Dict[str, Any]:
    info = {"state": state, "message": message}
    _access_cache[product] = (datetime.now().timestamp(), info)
    return info


def _get_access(product: str) -> Optional[Dict[str, Any]]:
    hit = _access_cache.get(product)
    if hit and datetime.now().timestamp() - hit[0] < _ACCESS_TTL:
        return hit[1]
    return None


ACCESS_HELP = {
    "stay": "Duffel Stays is not enabled for this account. Request access via https://duffel.com/contact-us "
            "(Stays requires separate approval), then retry.",
    "car": "Duffel Cars is not enabled for this account. Request access via https://duffel.com/contact-us "
           "(Cars is limited to approved access), then retry.",
}


async def _probe(product: str) -> Dict[str, Any]:
    d0 = (_now() + timedelta(days=30)).date()
    try:
        if product == "stay":
            await duffel_client.post("/stays/search", {
                "rooms": 1, "check_in_date": d0.isoformat(), "check_out_date": (d0 + timedelta(days=1)).isoformat(),
                "guests": [{"type": "adult"}],
                "location": {"radius": 1, "geographic_coordinates": SANDBOX_COORDS},
            }, retry_safe=True)
        elif product == "car":
            loc = {"radius": 1, "geographic_coordinates": SANDBOX_COORDS}
            await duffel_client.post("/cars/search", {
                "pickup_date": d0.isoformat(), "pickup_time": "10:00", "pickup_location": loc,
                "dropoff_date": (d0 + timedelta(days=1)).isoformat(), "dropoff_time": "10:00", "dropoff_location": loc,
                "driver": {"age": 30, "residence_country_code": "GB"},
            }, retry_safe=True)
        else:
            await duffel_client.get("/places/suggestions", {"query": "lon"})
        return _set_access(product, "available")
    except DuffelAPIError as exc:
        if exc.access_required:
            return _set_access(product, "access_required", ACCESS_HELP.get(product))
        return _set_access(product, "error", exc.message)
    except DuffelTimeoutError:
        return _set_access(product, "error", "Supplier did not respond")


async def get_status(refresh: bool = False) -> Dict[str, Any]:
    cfg = load_config()
    out: Dict[str, Any] = {
        "environment": cfg.environment,
        "sandbox": cfg.is_sandbox,
        "banner": "Sandbox — no real reservations" if cfg.is_sandbox else None,
        "api_version": cfg.api_version,
        "token_configured": cfg.token_configured,
        "webhook_secret_configured": bool(cfg.webhook_secret),
        "configured": False,
        "config_error": None,
        "products": {},
    }
    try:
        validate_config(cfg)
        out["configured"] = True
    except DuffelConfigError as exc:
        out["config_error"] = str(exc)
        out["products"] = {p: {"state": "unconfigured", "message": str(exc)} for p in PRODUCTS}
        return out
    import asyncio
    todo = [p for p in PRODUCTS if refresh or _get_access(p) is None]
    if todo:
        await asyncio.gather(*[_probe(p) for p in todo])
    out["products"] = {p: (_get_access(p) or {"state": "unknown", "message": None}) for p in PRODUCTS}
    return out


def get_sandbox_preset() -> Dict[str, Any]:
    """Explicit, clearly labelled test preset. Dates are computed relative to today (never copied from stale samples)."""
    base = (_now() + timedelta(days=30)).date()
    cfg = load_config()
    return {
        "enabled": cfg.is_sandbox,
        "label": "Sandbox demonstration inventory (Duffel Airways / Duffel Test Hotels / Duffel Test Drive)",
        "flights": {
            "note": "Duffel Airways offers appear alongside other sandbox content on most routes.",
            "origin": "LHR", "destination": "JFK",
            "departure_date": base.isoformat(), "return_date": (base + timedelta(days=4)).isoformat(),
        },
        "stays": {
            "note": "Test hotels are only returned for these exact coordinates, in test mode.",
            "location": {**SANDBOX_COORDS, "label": "Duffel Test Hotels (sandbox only)"}, "radius_km": 2,
            "check_in_date": base.isoformat(), "check_out_date": (base + timedelta(days=2)).isoformat(),
            "rooms": 1, "adults": 2,
        },
        "cars": {
            "note": "Duffel Test Drive rates appear only for these exact coordinates, in test mode. "
                    "The car name describes the scenario (e.g. 'Rate Unavailable').",
            "pickup_location": {**SANDBOX_COORDS, "label": "Duffel Test Drive (sandbox only)"}, "radius_km": 1,
            "pickup_date": base.isoformat(), "pickup_time": "10:00",
            "dropoff_date": (base + timedelta(days=2)).isoformat(), "dropoff_time": "15:00",
            "driver_age": 31, "residence_country_code": "GB",
        },
    }


# ---------------------------------------------------------------------------
# Location lookup
# ---------------------------------------------------------------------------
async def suggest_places(query: str) -> List[Dict[str, Any]]:
    """Airport / city autocomplete via Duffel's Places API (documented source of valid flight codes)."""
    q = (query or "").strip()
    if len(q) < 2:
        return []
    _config_guard()
    try:
        data = (await duffel_client.get("/places/suggestions", {"query": q})).get("data") or []
    except DuffelAPIError as exc:
        raise _supplier_error(exc)
    except DuffelTimeoutError:
        raise DuffelServiceError(504, "Place lookup timed out")
    out, seen = [], set()

    def add(p: Dict[str, Any]):
        key = (p.get("type"), p.get("iata_code"))
        if not p.get("iata_code") or key in seen:
            return
        seen.add(key)
        out.append({
            "type": p.get("type"), "iata_code": p.get("iata_code"), "name": p.get("name"),
            "city_name": p.get("city_name"), "country_code": p.get("iata_country_code"),
            "latitude": p.get("latitude"), "longitude": p.get("longitude"),
        })

    for p in data:
        add(p)
        for a in p.get("airports") or []:
            add(a)
    return out[:30]


async def search_locations(query: str) -> List[Dict[str, Any]]:
    """
    Coordinates lookup for hotels/cars. Duffel has no geocoding endpoint, so this uses (1) the application's existing
    airport service (airportsdata coordinates) and (2) an optional Nominatim-compatible geocoder configured with
    DUFFEL_GEOCODER_URL (+ DUFFEL_GEOCODER_USER_AGENT). Manual latitude/longitude entry is always possible in the UI.
    """
    q = (query or "").strip()
    if len(q) < 2:
        return []
    results: List[Dict[str, Any]] = []
    geocoder = os.getenv("DUFFEL_GEOCODER_URL", "").strip()
    if geocoder:
        import httpx
        try:
            async with httpx.AsyncClient(timeout=8.0) as http:
                resp = await http.get(
                    geocoder, params={"q": q, "format": "jsonv2", "limit": 6, "addressdetails": 1},
                    headers={"User-Agent": os.getenv("DUFFEL_GEOCODER_USER_AGENT", "internal-portal-travel/1.0")},
                )
                for item in resp.json() if resp.status_code == 200 else []:
                    results.append({
                        "label": item.get("display_name"), "latitude": float(item["lat"]),
                        "longitude": float(item["lon"]), "source": "geocoder",
                        "country_code": ((item.get("address") or {}).get("country_code") or "").upper() or None,
                    })
        except Exception as exc:  # geocoder is optional; fall through to airports
            logger.warning("Geocoder lookup failed: %s", type(exc).__name__)
    from services.airport_service import _RAW_AIRPORTS, search_airports
    for a in search_airports(q, limit=8):
        raw = _RAW_AIRPORTS.get(a["iata"]) or {}
        if raw.get("lat") is not None and raw.get("lon") is not None:
            results.append({
                "label": f"{a['city']} – {a['name']} ({a['iata']})", "latitude": float(raw["lat"]),
                "longitude": float(raw["lon"]), "source": "airport",
                "country_code": (raw.get("country") or "").upper() or None,
            })
    return results


# ---------------------------------------------------------------------------
# Search sessions (short-lived, separate from durable bookings)
# ---------------------------------------------------------------------------
async def _store_session(user_id: UUID, product: str, criteria: Dict[str, Any], results: List[Dict[str, Any]],
                         refs: List[str], expires_at: Optional[datetime] = None) -> Dict[str, Any]:
    env = load_config().environment
    expires = expires_at or (_now() + timedelta(minutes=SEARCH_TTL_MINUTES))
    row = await fetch_one(
        """
        INSERT INTO duffel_search_sessions (user_id, product_type, criteria, results, provider_refs, environment, expires_at)
        VALUES ($1, $2, $3::jsonb, $4::jsonb, $5::text[], $6, $7)
        RETURNING id, created_at, expires_at
        """,
        user_id, product, _j(criteria), _j(results), refs, env, expires,
    )
    return {"session_id": str(row["id"]), "expires_at": row["expires_at"].isoformat()}


async def get_search_session(user_id: UUID, session_id: UUID) -> Dict[str, Any]:
    """Restore results (e.g. when returning from a details view) without calling the supplier again."""
    row = await fetch_one("SELECT * FROM duffel_search_sessions WHERE id = $1 AND user_id = $2", session_id, user_id)
    if not row:
        raise DuffelServiceError(404, "Search session not found")
    expired = row["expires_at"] <= _now()
    return {
        "session_id": str(row["id"]), "product_type": row["product_type"], "criteria": _load(row["criteria"]),
        "results": [] if expired else _load(row["results"]), "expired": expired,
        "expires_at": row["expires_at"].isoformat(), "environment": row["environment"],
    }


def _load(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


async def _owned_session(user_id: UUID, session_id: UUID, product: str, ref: str) -> Dict[str, Any]:
    row = await fetch_one("SELECT * FROM duffel_search_sessions WHERE id = $1", session_id)
    if not row or str(row["user_id"]) != str(user_id) or row["product_type"] != product:
        raise DuffelServiceError(404, "Search session not found")
    if ref not in (row["provider_refs"] or []):
        raise DuffelServiceError(403, "Selected item does not belong to this search session", code="not_in_session")
    if row["expires_at"] <= _now():
        raise DuffelServiceError(410, "This search has expired. Please search again.", code="search_expired")
    return row


# ---------------------------------------------------------------------------
# Searches
# ---------------------------------------------------------------------------
async def search_flights(user_id: UUID, c: FlightSearchCriteria) -> Dict[str, Any]:
    _config_guard()
    slices = [{"origin": c.origin, "destination": c.destination, "departure_date": c.departure_date.isoformat()}]
    if c.trip_type == "round_trip":
        slices.append({"origin": c.destination, "destination": c.origin, "departure_date": c.return_date.isoformat()})
    body: Dict[str, Any] = {
        "slices": slices,
        "passengers": [{"type": "adult"}] * c.adults + [{"age": a} for a in c.child_ages],
        "cabin_class": c.cabin_class,
    }
    if c.max_connections is not None:
        body["max_connections"] = c.max_connections
    try:
        resp = await duffel_client.post(
            "/air/offer_requests", body, params={"return_offers": "true", "supplier_timeout": 15000}, retry_safe=True
        )
    except DuffelAPIError as exc:
        raise _supplier_error(exc)
    except DuffelTimeoutError:
        raise DuffelServiceError(504, "Flight search timed out. Please try again.", code="supplier_timeout")
    offers = [dm.map_flight_offer(o) for o in (resp.get("data") or {}).get("offers") or []]
    offers.sort(key=lambda o: dm.to_decimal(o["total"]["amount"]) if o["total"] else Decimal("Infinity"))
    offers = offers[:MAX_FLIGHT_RESULTS]
    expiries = [dm.parse_dt(o["expires_at"]) for o in offers if o.get("expires_at")]
    session = await _store_session(
        user_id, "flight", json.loads(c.model_dump_json()), offers, [o["provider_ref"] for o in offers],
        min(expiries) if expiries else None,
    )
    return {"status": "ok", **session, "criteria": json.loads(c.model_dump_json()), "results": offers}


async def search_stays(user_id: UUID, c: StaySearchCriteria) -> Dict[str, Any]:
    _config_guard()
    body = {
        "rooms": c.rooms,
        "check_in_date": c.check_in_date.isoformat(), "check_out_date": c.check_out_date.isoformat(),
        "guests": [{"type": "adult"}] * c.adults + [{"type": "child", "age": a} for a in c.child_ages],
        "location": {"radius": c.radius_km, "geographic_coordinates": {
            "latitude": c.location.latitude, "longitude": c.location.longitude}},
    }
    try:
        resp = await duffel_client.post("/stays/search", body, retry_safe=True)
        _set_access("stay", "available")
    except DuffelAPIError as exc:
        if exc.access_required:
            _set_access("stay", "access_required", ACCESS_HELP["stay"])
            return {"status": "access_required", "product": "stay", "message": ACCESS_HELP["stay"], "results": []}
        raise _supplier_error(exc)
    except DuffelTimeoutError:
        raise DuffelServiceError(504, "Hotel search timed out. Please try again.", code="supplier_timeout")
    results = [dm.map_stay_search_result(r) for r in (resp.get("data") or {}).get("results") or []]
    session = await _store_session(
        user_id, "stay", json.loads(c.model_dump_json()), results, [r["provider_ref"] for r in results],
    )
    return {"status": "ok", **session, "criteria": json.loads(c.model_dump_json()), "results": results}


async def get_stay_rates(user_id: UUID, session_id: UUID, search_result_id: str) -> Dict[str, Any]:
    _config_guard()
    await _owned_session(user_id, session_id, "stay", search_result_id)
    try:
        resp = await duffel_client.post(
            f"/stays/search_results/{search_result_id}/actions/fetch_all_rates", {}, retry_safe=True
        )
    except DuffelAPIError as exc:
        if exc.status in (404, 410, 422):
            raise DuffelServiceError(410, "These rates are no longer available. Please search again.", code="rates_expired")
        raise _supplier_error(exc)
    except DuffelTimeoutError:
        raise DuffelServiceError(504, "Rate lookup timed out", code="supplier_timeout")
    mapped = dm.map_stay_rates((resp.get("data") or {}))
    rate_ids = [r["rate_id"] for room in mapped["accommodation"].get("rooms", []) for r in room["rates"] if r["rate_id"]]
    if rate_ids:  # rate ids become selectable within this same search session
        await fetch_val(
            "UPDATE duffel_search_sessions SET provider_refs = provider_refs || $2::text[] WHERE id = $1 RETURNING 1",
            session_id, rate_ids,
        )
    return {"status": "ok", "session_id": str(session_id), "result": mapped}


async def search_cars(user_id: UUID, c: CarSearchCriteria) -> Dict[str, Any]:
    _config_guard()

    def loc(p):
        return {"radius": c.radius_km, "geographic_coordinates": {"latitude": p.latitude, "longitude": p.longitude}}

    drop = c.dropoff_location or c.pickup_location
    body = {
        "pickup_date": c.pickup_date.isoformat(), "pickup_time": c.pickup_time, "pickup_location": loc(c.pickup_location),
        "dropoff_date": c.dropoff_date.isoformat(), "dropoff_time": c.dropoff_time, "dropoff_location": loc(drop),
        "driver": {"age": c.driver_age, "residence_country_code": c.residence_country_code},
    }
    try:
        resp = await duffel_client.post("/cars/search", body, retry_safe=True)
        _set_access("car", "available")
    except DuffelAPIError as exc:
        if exc.access_required:
            _set_access("car", "access_required", ACCESS_HELP["car"])
            return {"status": "access_required", "product": "car", "message": ACCESS_HELP["car"], "results": []}
        raise _supplier_error(exc)
    except DuffelTimeoutError:
        raise DuffelServiceError(504, "Car search timed out. Please try again.", code="supplier_timeout")
    results = [dm.map_car_rate(r) for r in (resp.get("data") or {}).get("rates") or []]
    session = await _store_session(
        user_id, "car", json.loads(c.model_dump_json()), results, [r["provider_ref"] for r in results],
    )
    return {"status": "ok", **session, "criteria": json.loads(c.model_dump_json()), "results": results}


# ---------------------------------------------------------------------------
# Checkout: authoritative, server-side re-validation of the selected item
# ---------------------------------------------------------------------------
async def _revalidate(product: str, provider_ref: str, session_row: Optional[Dict[str, Any]] = None,
                      stored_summary: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Ask the supplier for the CURRENT price/conditions. Returns total, currency, summary, conditions, quote_ref..."""
    try:
        if product == "flight":
            offer = (await duffel_client.get(f"/air/offers/{provider_ref}")).get("data") or {}
            mapped = dm.map_flight_offer(offer)
            exp = dm.parse_dt(offer.get("expires_at"))
            if exp and exp <= _now():
                raise DuffelServiceError(410, "This fare has expired. Please search again.", code="offer_expired")
            return {
                "total": dm.to_decimal(offer.get("total_amount")), "currency": offer.get("total_currency"),
                "summary": mapped, "conditions": mapped["conditions"], "quote_ref": provider_ref,
                "expires_at": exp, "payment_type": None,
                "requirements": {
                    "passengers": mapped["passengers"], "payment_requirements": mapped["payment_requirements"],
                    "identity_documents_required": mapped["identity_documents_required"],
                },
            }
        if product == "stay":
            q = (await duffel_client.post("/stays/quotes", {"rate_id": provider_ref}, retry_safe=True)).get("data") or {}
            mapped = dm.map_stay_quote(q)
            rate = mapped.get("rate") or {}
            exp = dm.parse_dt(mapped.get("expires_at"))
            if exp and exp <= _now():
                raise DuffelServiceError(410, "This rate has expired. Please search again.", code="quote_expired")
            return {
                "total": dm.to_decimal(q.get("total_amount")), "currency": q.get("total_currency"),
                "summary": mapped, "quote_ref": q.get("id"), "expires_at": exp, "payment_type": rate.get("payment_type"),
                "conditions": {
                    "cancellation_timeline": rate.get("cancellation_timeline", []), "items": rate.get("conditions", []),
                    "due_at_accommodation": mapped.get("due_at_accommodation"), "deposit": mapped.get("deposit"),
                    "tax": mapped.get("tax"), "fee": mapped.get("fee"),
                },
                "requirements": {"guest_count": None},
            }
        q = (await duffel_client.post("/cars/quotes", {"rate_id": provider_ref}, retry_safe=True)).get("data") or {}
        mapped = dm.map_car_quote(q)
        exp = dm.parse_dt(mapped.get("expires_at"))
        if exp and exp <= _now():
            raise DuffelServiceError(410, "This quote has expired. Please search again.", code="quote_expired")
        rate_summary = stored_summary or {}
        return {
            "total": dm.to_decimal(q.get("total_amount")), "currency": q.get("total_currency"),
            "summary": {**rate_summary, "quote": mapped}, "quote_ref": q.get("id"), "expires_at": exp,
            "payment_type": q.get("payment_type") or rate_summary.get("payment_type"),
            "conditions": {"items": mapped["conditions"], "charges": mapped["charges"],
                           "privacy_policies": mapped["privacy_policies"], "deposit": mapped.get("deposit")},
            "requirements": {"driver_count": 1},
        }
    except DuffelAPIError as exc:
        if exc.access_required:
            raise DuffelAccessRequired("stay" if product == "stay" else "car", ACCESS_HELP.get(product))
        if exc.status in (404, 410) or exc.code in {"offer_no_longer_available", "rate_unavailable", "offer_expired"}:
            raise DuffelServiceError(410, "This offer is no longer available. Please search again.", code=exc.code or "offer_expired",
                                     extra={"supplier": exc.safe_dict()})
        raise _supplier_error(exc)
    except DuffelTimeoutError:
        raise DuffelServiceError(504, "Supplier did not respond while verifying the price", code="supplier_timeout")


def _payment_supported(product: str, fresh: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """
    Only flows that need no card are supported in this release (cards would require Duffel's card components / 3DS,
    and card data must never touch this app). Flights: balance. Cars: postpaid only (prepaid/guarantee need card_id
    or a 3DS session - verified against the sandbox). Stays: rates payable by balance or at the property.
    """
    ptype = fresh.get("payment_type")
    if product == "car" and ptype != "postpaid":
        return False, (f"This rate is {ptype}: Duffel requires a card (card_id or 3-D Secure session) for it. "
                       "Card payments are not supported in this release; choose a postpaid (pay at pick-up) rate.")
    if product == "stay":
        rate = (fresh.get("summary") or {}).get("rate") or {}
        methods = rate.get("available_payment_methods") or []
        if ptype != "pay_at_accommodation" and methods and "balance" not in methods:
            return False, "This rate requires card payment, which is not supported in this release."
    return True, None


def _checkout_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "checkout_id": str(row["id"]), "product_type": row["product_type"], "provider_ref": row["provider_ref"],
        "total": dm.money(row["total_amount"], row["currency"]), "payment_type": row["payment_type"],
        "summary": _load(row["summary"]), "conditions": _load(row["conditions"]),
        "requirements": _load(row["requirements"]),
        "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
        "environment": row["environment"], "status": row["status"],
    }


async def prepare_checkout(user_id: UUID, session_id: UUID, product: str, provider_ref: str) -> Dict[str, Any]:
    _config_guard()
    sess = await _owned_session(user_id, session_id, product, provider_ref)
    stored = None
    if product == "car":
        stored = next((r for r in _load(sess["results"]) if r.get("provider_ref") == provider_ref), None)
    fresh = await _revalidate(product, provider_ref, sess, stored)
    criteria = _load(sess["criteria"])
    req = fresh["requirements"]
    if product == "stay":
        req["guest_count"] = int(criteria.get("adults", 1)) + len(criteria.get("child_ages", []))
        req["rooms"] = criteria.get("rooms", 1)
    if product == "car":
        req["driver_age"] = criteria.get("driver_age")
    req["payment_supported"], req["payment_note"] = _payment_supported(product, fresh)
    row = await fetch_one(
        """
        INSERT INTO duffel_checkouts (user_id, session_id, product_type, provider_ref, quote_ref, total_amount, currency,
                                      payment_type, summary, conditions, requirements, environment, expires_at)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,$10::jsonb,$11::jsonb,$12,$13)
        RETURNING *
        """,
        user_id, session_id, product, provider_ref, fresh["quote_ref"], fresh["total"], fresh["currency"],
        fresh["payment_type"], _j(fresh["summary"]), _j(fresh["conditions"]), _j(req),
        load_config().environment, fresh["expires_at"],
    )
    return _checkout_view(row)


# ---------------------------------------------------------------------------
# Booking creation
# ---------------------------------------------------------------------------
def _validate_travelers(product: str, req: BookRequest, requirements: Dict[str, Any]) -> None:
    t = req.travelers
    problems: List[str] = []
    if product == "flight":
        needed = {p["id"] for p in requirements.get("passengers", [])}
        provided = [x.passenger_id for x in t]
        if set(provided) != needed or len(provided) != len(needed):
            problems.append("traveler details must be provided exactly once for every passenger on the offer")
        for x in t:
            for f in ("title", "born_on", "gender", "email", "phone_number"):
                if not getattr(x, f):
                    problems.append(f"{x.given_name}: {f} is required")
    elif product == "stay":
        n = requirements.get("guest_count")
        if n and len(t) != n:
            problems.append(f"details for exactly {n} guest(s) are required")
        if not (req.contact_email and req.contact_phone):
            problems.append("lead guest email and phone are required")
        if any(not x.born_on for x in t):
            problems.append("date of birth is required for every guest")
    else:
        if len(t) != 1:
            problems.append("exactly one driver is required")
        d = t[0]
        for f in ("born_on", "email", "phone_number"):
            if not getattr(d, f):
                problems.append(f"driver {f} is required")
    if problems:
        raise DuffelServiceError(422, "; ".join(problems), code="invalid_travelers")


def _build_create_request(product: str, co: Dict[str, Any], fresh: Dict[str, Any], req: BookRequest,
                          attempt_id: UUID) -> Tuple[str, Dict[str, Any]]:
    meta = {"attempt_id": str(attempt_id)}  # no personal data in supplier metadata
    t = req.travelers
    if product == "flight":
        hold = req.payment_mode == "hold"
        pax = []
        for x in t:
            p = {"id": x.passenger_id, "title": x.title, "given_name": x.given_name, "family_name": x.family_name,
                 "born_on": x.born_on.isoformat(), "gender": x.gender, "email": x.email, "phone_number": x.phone_number}
            if x.loyalty_programme_account_number and x.loyalty_airline_iata:
                p["loyalty_programme_accounts"] = [{
                    "airline_iata_code": x.loyalty_airline_iata.upper(),
                    "account_number": x.loyalty_programme_account_number}]
            pax.append(p)
        body: Dict[str, Any] = {
            "type": "hold" if hold else "instant", "selected_offers": [co["provider_ref"]],
            "passengers": pax, "metadata": meta,
        }
        if not hold:
            body["payments"] = [{
                "type": os.getenv("DUFFEL_PAYMENT_TYPE", "balance"),
                "amount": f"{fresh['total']:.2f}", "currency": fresh["currency"]}]
        return "/air/orders", body
    if product == "stay":
        body = {
            "quote_id": fresh["quote_ref"],
            "guests": [{"given_name": x.given_name, "family_name": x.family_name, "born_on": x.born_on.isoformat()} for x in t],
            "email": req.contact_email, "phone_number": req.contact_phone, "metadata": meta,
        }
        if req.special_requests:
            body["accommodation_special_requests"] = req.special_requests
        if t[0].loyalty_programme_account_number:
            body["loyalty_programme_account_number"] = t[0].loyalty_programme_account_number
        return "/stays/bookings", body
    d = t[0]
    body = {
        "quote_id": fresh["quote_ref"],
        "driver": {"given_name": d.given_name, "family_name": d.family_name, "email": d.email,
                   "phone_number": d.phone_number, "date_of_birth": d.born_on.isoformat()},
        "metadata": meta,
    }
    if req.inbound_flight_number:
        body["inbound_flight_number"] = req.inbound_flight_number
    if d.loyalty_programme_account_number:
        body["supplier_loyalty_programme_account_number"] = d.loyalty_programme_account_number
    return "/cars/bookings", body


async def book(user_id: UUID, req: BookRequest, client_ip: Optional[str] = None) -> Dict[str, Any]:
    """
    Create a reservation. Returns one of:
      {"status": "booked", "booking": ...}
      {"status": "price_changed", "current": ..., "checkout": ...}   -> user must accept the updated offer
      {"status": "pending_verification", ...}                         -> outcome unknown; reconcile, do NOT rebuy
    """
    _config_guard()
    if not req.confirmed:
        raise DuffelServiceError(422, "Explicit confirmation is required to complete this booking", code="confirmation_required")

    co = await fetch_one("SELECT * FROM duffel_checkouts WHERE id = $1", req.checkout_id)
    if not co or str(co["user_id"]) != str(user_id):
        raise DuffelServiceError(404, "Checkout not found")
    product = co["product_type"]

    # Idempotent replay of the same user action
    prior = await fetch_one(
        "SELECT * FROM duffel_booking_attempts WHERE user_id = $1 AND idempotency_key = $2", user_id, req.idempotency_key
    )
    if prior:
        return await _attempt_result(prior)
    live = await fetch_one(
        """SELECT * FROM duffel_booking_attempts WHERE checkout_id = $1 AND kind = 'create'
           AND state IN ('in_progress','unknown','needs_review','succeeded') ORDER BY created_at DESC LIMIT 1""",
        req.checkout_id,
    )
    if live:
        return await _attempt_result(live)
    if co["status"] != "ready":
        raise DuffelServiceError(409, f"This checkout is {co['status']}. Please start again from search.", code="checkout_not_ready")
    if co["expires_at"] and co["expires_at"] <= _now():
        await fetch_val("UPDATE duffel_checkouts SET status='expired', updated_at=now() WHERE id=$1 RETURNING 1", co["id"])
        raise DuffelServiceError(410, "This offer has expired. Please search again.", code="offer_expired")

    owner_id = req.on_behalf_of_user_id or user_id
    if str(owner_id) != str(user_id):
        if not await has_admin_action(user_id, "CREATE"):
            raise DuffelServiceError(403, "You are not permitted to book on behalf of another user", code="forbidden")
        if not await fetch_val("SELECT 1 FROM users WHERE id=$1 AND deleted_at IS NULL AND is_active=true", owner_id):
            raise DuffelServiceError(404, "The traveler account was not found")

    requirements = _load(co["requirements"])
    if requirements.get("payment_supported") is False:
        raise DuffelServiceError(422, requirements.get("payment_note") or "Payment method not supported",
                                 code="payment_method_unsupported")
    _validate_travelers(product, req, requirements)
    if product == "flight" and req.payment_mode == "hold":
        if requirements.get("payment_requirements", {}).get("requires_instant_payment") is not False:
            raise DuffelServiceError(422, "This fare must be paid immediately; hold is not available", code="hold_unavailable")
    if req.trip_id:
        trip = await fetch_one("SELECT owner_user_id FROM duffel_trips WHERE id=$1", req.trip_id)
        if not trip or (str(trip["owner_user_id"]) != str(owner_id) and not await has_admin_action(user_id, "UPDATE")):
            raise DuffelServiceError(404, "Trip not found")

    # Authoritative price/availability check right before purchase. Client-submitted amounts are never the price.
    stored_summary = _load(co["summary"]) if product == "car" else None
    if product == "car":
        stored_summary = {k: v for k, v in (stored_summary or {}).items() if k != "quote"}
    fresh = await _revalidate(product, co["provider_ref"], None, stored_summary)
    if not dm.same_money(req.accepted_total, req.accepted_currency, fresh["total"], fresh["currency"]):
        return await _price_changed(co, fresh, req)

    attempt_id = uuid4()
    ctx = {
        "owner_user_id": str(owner_id), "trip_id": str(req.trip_id) if req.trip_id else None,
        "new_trip_name": req.new_trip_name, "environment": co["environment"],
        "travelers": [{"name": f"{x.given_name} {x.family_name}", "email": x.email or req.contact_email} for x in req.travelers],
        "payment_mode": req.payment_mode if product == "flight" else None,
        "checkout_summary": None,
    }
    try:
        await fetch_one(
            """INSERT INTO duffel_booking_attempts (id, user_id, checkout_id, product_type, kind, idempotency_key,
                   owner_user_id, trip_id, state, amount, currency, context)
               VALUES ($1,$2,$3,$4,'create',$5,$6,$7,'in_progress',$8,$9,$10::jsonb) RETURNING id""",
            attempt_id, user_id, co["id"], product, req.idempotency_key, owner_id, req.trip_id,
            fresh["total"], fresh["currency"], _j(ctx),
        )
    except asyncpg.UniqueViolationError:
        # Lost a race with another submission of the same checkout/key: report that attempt, never buy twice.
        other = await fetch_one(
            """SELECT * FROM duffel_booking_attempts WHERE (user_id=$1 AND idempotency_key=$2)
               OR (checkout_id=$3 AND kind='create' AND state IN ('in_progress','unknown','needs_review','succeeded'))
               ORDER BY created_at DESC LIMIT 1""", user_id, req.idempotency_key, co["id"])
        if other:
            return await _attempt_result(other)
        raise DuffelServiceError(409, "A booking for this checkout is already in progress", code="duplicate_attempt")

    path, body = _build_create_request(product, co, fresh, req, attempt_id)
    try:
        # No automatic retry for purchases. (Supplier-side idempotency is not relied upon: see docs.)
        resp = await duffel_client.post(path, body, idempotency_key=req.idempotency_key, retry_safe=False)
    except DuffelTimeoutError:
        await _mark_attempt(attempt_id, "unknown", "timeout", "Supplier did not respond; outcome unknown")
        return _pending(attempt_id, "The supplier did not respond in time. We are verifying whether the booking was made; "
                                    "please do not book again.")
    except DuffelAPIError as exc:
        if exc.outcome_unknown:
            await _mark_attempt(attempt_id, "unknown", exc.code or f"http_{exc.status}", exc.message, exc.request_id)
            return _pending(attempt_id, "The supplier returned an unexpected error. We are verifying whether the booking "
                                        "was made; please do not book again.")
        await _mark_attempt(attempt_id, "failed", exc.code or f"http_{exc.status}", exc.message, exc.request_id)
        if exc.code in {"price_changed", "total_amount_mismatch"} or (exc.code and "price" in exc.code):
            refreshed = await _revalidate(product, co["provider_ref"], None, stored_summary)
            return await _price_changed(co, refreshed, req)
        if exc.code in {"offer_no_longer_available", "offer_expired", "rate_unavailable", "quote_expired"}:
            await fetch_val("UPDATE duffel_checkouts SET status='expired', updated_at=now() WHERE id=$1 RETURNING 1", co["id"])
            raise DuffelServiceError(410, "This offer is no longer available. Please search again.", code=exc.code,
                                     extra={"supplier": exc.safe_dict()})
        raise _supplier_error(exc, 422)

    data = resp.get("data") or {}
    if not data.get("id"):
        # Duffel answers uncertain bookings (HTTP 200/202) with only a message and sends the outcome by webhook.
        await _mark_attempt(attempt_id, "unknown", "accepted_pending", (data.get("message") or "Pending supplier confirmation")[:300])
        return _pending(attempt_id, "The supplier accepted the request and will confirm the outcome shortly. "
                                    "You will be notified; please do not book again.")
    # Persist the supplier reference FIRST and separately, so a later failure cannot cause a second purchase.
    await _mark_attempt(attempt_id, "unknown", "persisting", "Supplier confirmed; saving locally", provider_ref=data.get("id"))
    try:
        norm = _normalize(product, data)
        booking = await _persist_booking(attempt_id, norm, data, source="app", actor=user_id)
    except Exception:
        # The purchase succeeded at the supplier. The attempt keeps provider_ref, so reconciliation completes the record.
        logger.exception("Duffel booking %s purchased but local save failed; reconciliation will finish it", data.get("id"))
        return _pending(attempt_id, "Your booking was placed with the supplier and is being saved. "
                                    "Please do not book again; it will appear in Bookings shortly.")
    await _after_create(user_id, booking, client_ip)
    return {"status": "booked", "booking": booking}


def _normalize(product: str, data: Dict[str, Any]) -> Dict[str, Any]:
    return {"flight": dm.normalize_order, "stay": dm.normalize_stay_booking, "car": dm.normalize_car_booking}[product](data)


def _pending(attempt_id: UUID, message: str) -> Dict[str, Any]:
    return {"status": "pending_verification", "attempt_id": str(attempt_id), "message": message}


async def _price_changed(co: Dict[str, Any], fresh: Dict[str, Any], req: BookRequest) -> Dict[str, Any]:
    row = await fetch_one(
        """UPDATE duffel_checkouts SET total_amount=$2, currency=$3, quote_ref=$4, summary=$5::jsonb, conditions=$6::jsonb,
               payment_type=$7, expires_at=$8, updated_at=now() WHERE id=$1 RETURNING *""",
        co["id"], fresh["total"], fresh["currency"], fresh["quote_ref"], _j(fresh["summary"]), _j(fresh["conditions"]),
        fresh["payment_type"], fresh["expires_at"],
    )
    return {
        "status": "price_changed",
        "message": "The price or conditions changed. Please review and accept the updated offer.",
        "previous": {"amount": req.accepted_total, "currency": req.accepted_currency},
        "current": dm.money(fresh["total"], fresh["currency"]),
        "checkout": _checkout_view(row),
    }


async def _mark_attempt(attempt_id: UUID, state: str, code: Optional[str] = None, message: Optional[str] = None,
                        request_id: Optional[str] = None, provider_ref: Optional[str] = None) -> None:
    await fetch_val(
        """UPDATE duffel_booking_attempts SET state=$2, error_code=$3, error_message=$4,
               provider_request_id=COALESCE($5, provider_request_id), provider_ref=COALESCE($6, provider_ref),
               updated_at=now(), resolved_at = CASE WHEN $2::varchar IN ('failed','succeeded') THEN now() ELSE resolved_at END
           WHERE id=$1 RETURNING 1""",
        attempt_id, state, code, (message or "")[:500] or None, request_id, provider_ref,
    )


async def _attempt_result(a: Dict[str, Any]) -> Dict[str, Any]:
    if a["state"] == "succeeded" and a["booking_id"]:
        return {"status": "booked", "booking": await _booking_view_by_id(a["booking_id"]), "replayed": True}
    if a["state"] in ("in_progress", "unknown", "needs_review"):
        return _pending(a["id"], "A booking for this checkout is already being processed or is awaiting verification. "
                                 "Please do not book again; check Bookings shortly.")
    return {"status": "failed", "attempt_id": str(a["id"]), "code": a["error_code"],
            "message": a["error_message"] or "The booking could not be completed."}


# ---------------------------------------------------------------------------
# Durable persistence
# ---------------------------------------------------------------------------
async def _persist_booking(attempt_id: UUID, norm: Dict[str, Any], raw: Dict[str, Any], source: str,
                           actor: Optional[UUID]) -> Dict[str, Any]:
    attempt = await fetch_one("SELECT * FROM duffel_booking_attempts WHERE id=$1", attempt_id)
    ctx = _load(attempt["context"])
    owner_id = UUID(ctx["owner_user_id"]) if ctx.get("owner_user_id") else attempt["user_id"]
    env = ctx.get("environment") or load_config().environment
    purge = _now() + timedelta(days=PAYLOAD_RETENTION_DAYS)
    travelers = ctx.get("travelers") or []
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            trip_id = attempt["trip_id"]
            if not trip_id:
                trip_id = await conn.fetchval(
                    "INSERT INTO duffel_trips (owner_user_id, created_by_user_id, name) VALUES ($1,$2,$3) RETURNING id",
                    owner_id, attempt["user_id"], (ctx.get("new_trip_name") or norm["title"])[:255],
                )
            b = await conn.fetchrow(
                """
                INSERT INTO duffel_bookings (owner_user_id, booked_by_user_id, trip_id, product_type, environment, duffel_id,
                    supplier_reference, title, booking_status, payment_status, fulfillment_status, payment_type, total_amount,
                    base_amount, tax_amount, due_at_supplier_amount, currency, starts_at, ends_at, payment_required_by,
                    cancellable_until, summary, conditions, travelers, provider_payload, payload_purge_after, cancelled_at,
                    last_synced_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,$22::jsonb,$23::jsonb,
                        $24::jsonb,$25::jsonb,$26,$27, now())
                ON CONFLICT (environment, duffel_id) DO UPDATE SET updated_at = now()
                RETURNING *
                """,
                owner_id, attempt["user_id"], trip_id, norm["product_type"], env, norm["duffel_id"],
                norm["supplier_reference"], norm["title"][:255], norm["booking_status"], norm["payment_status"],
                norm["fulfillment_status"], norm["payment_type"], norm["total_amount"] or attempt["amount"],
                norm["base_amount"], norm["tax_amount"], norm["due_at_supplier_amount"],
                norm["currency"] or attempt["currency"], norm["starts_at"], norm["ends_at"], norm["payment_required_by"],
                norm["cancellable_until"], _j(norm["summary"]), _j(norm["conditions"]), _j(travelers), _j(raw), purge,
                norm["cancelled_at"],
            )
            await conn.execute(
                """UPDATE duffel_booking_attempts SET state='succeeded', booking_id=$2, provider_ref=$3, error_code=NULL,
                       error_message=NULL, resolved_at=now(), updated_at=now() WHERE id=$1""",
                attempt_id, b["id"], norm["duffel_id"],
            )
            if attempt["checkout_id"]:
                await conn.execute("UPDATE duffel_checkouts SET status='used', updated_at=now() WHERE id=$1", attempt["checkout_id"])
            await conn.execute(
                """INSERT INTO duffel_booking_status_history (booking_id, event_type, new_status, source, detail, actor_user_id)
                   VALUES ($1,'created',$2,$3,$4::jsonb,$5)""",
                b["id"], norm["booking_status"], source,
                _j({"payment_status": norm["payment_status"], "supplier_reference": norm["supplier_reference"]}), actor,
            )
            if travelers:  # traveler associations: one multi-row insert
                await conn.execute(
                    """INSERT INTO duffel_trip_travelers (trip_id, user_id, full_name, email)
                       SELECT $1, CASE WHEN t.i = 1 THEN $2::uuid END, t.name, t.email
                       FROM unnest($3::text[], $4::text[]) WITH ORDINALITY AS t(name, email, i)
                       ON CONFLICT DO NOTHING""",
                    trip_id, owner_id, [t["name"] for t in travelers], [t.get("email") for t in travelers],
                )
    return _booking_view(dict(b))


async def _after_create(user_id: UUID, booking: Dict[str, Any], client_ip: Optional[str]) -> None:
    """Audit + notification run only after state is durable; their failure never affects the booking."""
    try:
        from services.audit_service import log_audit_event
        await log_audit_event(
            "duffel_booking", booking["id"], "create", user_id=user_id, ip_address=client_ip,
            new_value={"product": booking["product_type"], "duffel_id": booking["duffel_id"],
                       "total": booking["total"], "environment": booking["environment"]},
        )
    except Exception:
        logger.exception("Duffel booking audit failed (booking already saved)")
    await notify_booking(booking, "Booking confirmed", f"{booking['title']} is confirmed"
                         + (f" (ref {booking['supplier_reference']})" if booking.get("supplier_reference") else "") + ".",
                         exclude_user=None)


async def notify_booking(booking: Dict[str, Any], title: str, message: str, exclude_user: Optional[UUID]) -> None:
    try:
        from models.notification_model import NotificationCreate
        from services.notification_service import create_notification
        users = {booking["owner_user_id"], booking.get("booked_by_user_id")} - {None, str(exclude_user) if exclude_user else None}
        for uid in users:  # at most two recipients
            await create_notification(NotificationCreate(
                user_id=str(uid), type="travel_booking", title=title, message=message,
                link_url=f"/travel/duffel/bookings/{booking['id']}", entity_type="duffel_booking",
                entity_id=str(booking["id"]), sender_name="Duffel Travel",
            ))
    except Exception:
        logger.exception("Duffel notification failed (state already saved)")


# ---------------------------------------------------------------------------
# Views / queries
# ---------------------------------------------------------------------------
def _iso(v: Any) -> Optional[str]:
    return v.isoformat() if hasattr(v, "isoformat") else v


def _flight_carriers(summary: Any) -> List[Dict[str, Any]]:
    """Distinct marketing carriers (name/code/logo) across a stored flight summary, for list views."""
    out: Dict[str, Dict[str, Any]] = {}
    for sl in (_load(summary) or {}).get("slices") or []:
        for seg in sl.get("segments") or []:
            c = seg.get("marketing_carrier")
            if c and (c.get("iata_code") or c.get("name")):
                out[c.get("iata_code") or c.get("name")] = c
    if not out:
        owner = (_load(summary) or {}).get("owner")
        if owner:
            out[owner.get("iata_code") or owner.get("name") or "owner"] = owner
    return list(out.values())


def _booking_view(r: Dict[str, Any], detail: bool = False) -> Dict[str, Any]:
    cur = r["currency"]
    past = bool(r.get("ends_at") and r["ends_at"] < _now())
    out = {
        "id": str(r["id"]), "product_type": r["product_type"], "title": r["title"], "provider": r["provider"],
        "environment": r["environment"], "duffel_id": r["duffel_id"], "supplier_reference": r["supplier_reference"],
        "booking_status": r["booking_status"], "payment_status": r["payment_status"],
        "fulfillment_status": r["fulfillment_status"], "payment_type": r["payment_type"],
        "total": dm.money(r["total_amount"], cur), "base": dm.money(r["base_amount"], cur),
        "tax": dm.money(r["tax_amount"], cur), "due_at_supplier": dm.money(r["due_at_supplier_amount"], cur),
        "starts_at": _iso(r["starts_at"]), "ends_at": _iso(r["ends_at"]),
        "payment_required_by": _iso(r["payment_required_by"]), "cancellable_until": _iso(r["cancellable_until"]),
        "cancelled_at": _iso(r["cancelled_at"]), "last_synced_at": _iso(r["last_synced_at"]),
        "created_at": _iso(r["created_at"]), "trip_id": str(r["trip_id"]) if r["trip_id"] else None,
        "owner_user_id": str(r["owner_user_id"]),
        "booked_by_user_id": str(r["booked_by_user_id"]) if r["booked_by_user_id"] else None,
        "carriers": _flight_carriers(r["summary"]) if r["product_type"] == "flight" else [],
        "cancellation_supported": r["booking_status"] == "confirmed" and not past,
        # Automated changes are not implemented in this release for any product.
        "changes_supported": False,
        "change_guidance": "Changes are not automated in this release. Contact travel support, or cancel and rebook "
                           "where the cancellation terms allow.",
        "can_pay_hold": r["product_type"] == "flight" and r["payment_status"] == "awaiting_payment"
                        and r["booking_status"] == "confirmed",
    }
    if detail:
        out.update({"summary": _load(r["summary"]), "conditions": _load(r["conditions"]), "travelers": _load(r["travelers"])})
    return out


async def _booking_view_by_id(booking_id: UUID) -> Dict[str, Any]:
    return _booking_view(await fetch_one("SELECT * FROM duffel_bookings WHERE id=$1", booking_id), detail=True)


async def get_booking(user_id: UUID, booking_id: UUID) -> Dict[str, Any]:
    r = await fetch_one("SELECT * FROM duffel_bookings WHERE id=$1", booking_id)
    if not r:
        raise DuffelServiceError(404, "Booking not found")
    await _assert_can_access(user_id, r, "READ")
    view = _booking_view(r, detail=True)
    history = await fetch_all(
        "SELECT event_type, old_status, new_status, source, detail, created_at FROM duffel_booking_status_history "
        "WHERE booking_id=$1 ORDER BY created_at DESC LIMIT 100", booking_id)
    canc = await fetch_all(
        "SELECT id, state, refund_amount, refund_currency, refund_to, expires_at, confirmed_at, created_at, error_message "
        "FROM duffel_cancellations WHERE booking_id=$1 ORDER BY created_at DESC LIMIT 20", booking_id)
    view["activity"] = [{**h, "detail": _load(h["detail"]), "created_at": _iso(h["created_at"])} for h in history]
    view["cancellations"] = [{
        "id": str(c["id"]), "state": c["state"], "refund": dm.money(c["refund_amount"], c["refund_currency"]),
        "refund_to": c["refund_to"], "expires_at": _iso(c["expires_at"]), "confirmed_at": _iso(c["confirmed_at"]),
        "created_at": _iso(c["created_at"]), "error": c["error_message"]} for c in canc]
    return view


async def list_bookings(user_id: UUID, *, q: Optional[str] = None, product: Optional[str] = None,
                        status: Optional[str] = None, date_from: Optional[datetime] = None,
                        date_to: Optional[datetime] = None, scope: str = "mine", page: int = 1,
                        page_size: int = 20) -> Dict[str, Any]:
    all_scope = scope == "all" and await has_admin_action(user_id, "READ")
    page, page_size = max(1, page), min(max(1, page_size), 100)
    rows = await fetch_all(
        """
        SELECT b.*, COUNT(*) OVER() AS _total FROM duffel_bookings b
        WHERE ($1::bool OR b.owner_user_id = $2 OR b.booked_by_user_id = $2)
          AND ($3::text IS NULL OR b.product_type = $3)
          AND ($4::text IS NULL OR b.booking_status = $4)
          AND ($5::text IS NULL OR b.title ILIKE '%' || $5 || '%' OR b.supplier_reference ILIKE '%' || $5 || '%'
               OR b.duffel_id = $5)
          AND ($6::timestamptz IS NULL OR b.starts_at >= $6)
          AND ($7::timestamptz IS NULL OR b.starts_at <= $7)
        ORDER BY b.starts_at DESC NULLS LAST, b.created_at DESC
        LIMIT $8 OFFSET $9
        """,
        all_scope, user_id, product, status, (q or None), date_from, date_to, page_size, (page - 1) * page_size,
    )
    total = rows[0]["_total"] if rows else 0
    return {"items": [_booking_view(dict(r)) for r in rows], "total": total, "page": page, "page_size": page_size}


# --- trips -------------------------------------------------------------------
async def create_trip(user_id: UUID, req: TripCreate) -> Dict[str, Any]:
    owner = req.owner_user_id or user_id
    if str(owner) != str(user_id) and not await has_admin_action(user_id, "CREATE"):
        raise DuffelServiceError(403, "You are not permitted to create trips for another user")
    r = await fetch_one(
        "INSERT INTO duffel_trips (owner_user_id, created_by_user_id, event_id, name) VALUES ($1,$2,$3,$4) RETURNING *",
        owner, user_id, req.event_id, req.name)
    return {"id": str(r["id"]), "name": r["name"], "owner_user_id": str(r["owner_user_id"])}


async def list_trips(user_id: UUID, scope: str = "mine") -> Dict[str, Any]:
    """Trips grouped into upcoming / previous. One query: bookings are aggregated per trip."""
    all_scope = scope == "all" and await has_admin_action(user_id, "READ")
    rows = await fetch_all(
        """
        SELECT t.id, t.name, t.owner_user_id, t.event_id, t.created_at, u.full_name AS owner_name, u.email AS owner_email,
               COALESCE(jsonb_agg(jsonb_build_object(
                   'id', b.id, 'product_type', b.product_type, 'title', b.title, 'booking_status', b.booking_status,
                   'payment_status', b.payment_status, 'supplier_reference', b.supplier_reference,
                   'starts_at', b.starts_at, 'ends_at', b.ends_at, 'total_amount', b.total_amount, 'currency', b.currency,
                   'carrier', b.summary->'owner'
               ) ORDER BY b.starts_at) FILTER (WHERE b.id IS NOT NULL), '[]'::jsonb) AS bookings,
               MIN(b.starts_at) FILTER (WHERE b.booking_status <> 'cancelled') AS first_start,
               MAX(b.ends_at) FILTER (WHERE b.booking_status <> 'cancelled') AS last_end
        FROM duffel_trips t
        LEFT JOIN users u ON u.id = t.owner_user_id
        LEFT JOIN duffel_bookings b ON b.trip_id = t.id
        WHERE $1::bool OR t.owner_user_id = $2 OR EXISTS (
              SELECT 1 FROM duffel_bookings x WHERE x.trip_id = t.id AND x.booked_by_user_id = $2)
        GROUP BY t.id, u.id ORDER BY first_start NULLS LAST, t.created_at DESC LIMIT 300
        """, all_scope, user_id)
    now = _now()
    upcoming, previous = [], []
    for r in rows:
        bookings = _load(r["bookings"])
        for b in bookings:
            b["total"] = dm.money(b.pop("total_amount"), b.pop("currency"))
        trip = {"id": str(r["id"]), "name": r["name"], "owner_user_id": str(r["owner_user_id"]),
                "owner_name": r["owner_name"], "owner_email": r["owner_email"], "is_mine": str(r["owner_user_id"]) == str(user_id),
                "starts_at": _iso(r["first_start"]), "ends_at": _iso(r["last_end"]), "bookings": bookings}
        has_active = r["last_end"] is not None
        (upcoming if (not has_active and not bookings) or (has_active and r["last_end"] >= now) else previous).append(trip)
    previous.reverse()
    return {"upcoming": upcoming, "previous": previous}


# ---------------------------------------------------------------------------
# Sync with supplier
# ---------------------------------------------------------------------------
_REMOTE_PATH = {"flight": "/air/orders/{}", "stay": "/stays/bookings/{}", "car": "/cars/bookings/{}"}


async def fetch_remote(product: str, duffel_id: str) -> Dict[str, Any]:
    return (await duffel_client.get(_REMOTE_PATH[product].format(duffel_id))).get("data") or {}


async def sync_booking_row(row: Dict[str, Any], source: str, actor: Optional[UUID]) -> Tuple[Dict[str, Any], bool]:
    """Refresh one booking from the supplier (authoritative). Returns (view, meaningful_change)."""
    try:
        raw = await fetch_remote(row["product_type"], row["duffel_id"])
    except DuffelAPIError as exc:
        raise _supplier_error(exc)
    except DuffelTimeoutError:
        raise DuffelServiceError(504, "Supplier did not respond", code="supplier_timeout")
    norm = _normalize(row["product_type"], raw)
    # Never blank out values the supplier payload happened not to include on this endpoint.
    keep = lambda k, cur: norm[k] if norm.get(k) is not None else cur  # noqa: E731
    new = await fetch_one(
        """
        UPDATE duffel_bookings SET supplier_reference=$2, booking_status=$3, payment_status=$4, fulfillment_status=$5,
            total_amount=$6, base_amount=$7, tax_amount=$8, due_at_supplier_amount=$9, currency=$10,
            starts_at=$11, ends_at=$12, payment_required_by=$13, cancellable_until=$14, summary=$15::jsonb,
            conditions=$16::jsonb, provider_payload=$17::jsonb, cancelled_at=$18, last_synced_at=now(), updated_at=now()
        WHERE id=$1 RETURNING *
        """,
        row["id"], keep("supplier_reference", row["supplier_reference"]), norm["booking_status"],
        norm["payment_status"] if norm["payment_status"] != "unknown" else row["payment_status"],
        norm["fulfillment_status"] if norm["fulfillment_status"] != "unknown" else row["fulfillment_status"],
        keep("total_amount", row["total_amount"]), keep("base_amount", row["base_amount"]),
        keep("tax_amount", row["tax_amount"]), keep("due_at_supplier_amount", row["due_at_supplier_amount"]),
        norm["currency"] or row["currency"], keep("starts_at", row["starts_at"]), keep("ends_at", row["ends_at"]),
        norm["payment_required_by"], keep("cancellable_until", row["cancellable_until"]),
        _j(_merge_summary(_load(row["summary"]), norm["summary"])),
        _j(norm["conditions"] if any(norm["conditions"].values()) else _load(row["conditions"])), _j(raw),
        keep("cancelled_at", row["cancelled_at"]),
    )
    changed = (row["booking_status"], row["payment_status"], row["fulfillment_status"]) != (
        new["booking_status"], new["payment_status"], new["fulfillment_status"])
    if changed:
        await fetch_val(
            """INSERT INTO duffel_booking_status_history (booking_id, event_type, old_status, new_status, source, detail, actor_user_id)
               VALUES ($1,'status_changed',$2,$3,$4,$5::jsonb,$6) RETURNING 1""",
            row["id"], row["booking_status"], new["booking_status"], source,
            _j({"payment_status": [row["payment_status"], new["payment_status"]],
                "fulfillment_status": [row["fulfillment_status"], new["fulfillment_status"]]}), actor)
    return _booking_view(dict(new), detail=True), changed


def _merge_summary(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(old or {})
    merged.update({k: v for k, v in new.items() if v not in (None, [], {})})
    return merged


async def refresh_booking(user_id: UUID, booking_id: UUID) -> Dict[str, Any]:
    row = await fetch_one("SELECT * FROM duffel_bookings WHERE id=$1", booking_id)
    if not row:
        raise DuffelServiceError(404, "Booking not found")
    await _assert_can_access(user_id, row, "READ")
    view, changed = await sync_booking_row(row, "sync", user_id)
    if changed:
        await notify_booking(view, "Booking updated", f"{view['title']} status changed to {view['booking_status']}.", user_id)
    return view


# ---------------------------------------------------------------------------
# Hold-order payment (flights only)
# ---------------------------------------------------------------------------
async def pay_hold(user_id: UUID, booking_id: UUID, req: PayHoldRequest) -> Dict[str, Any]:
    _config_guard()
    if not req.confirmed:
        raise DuffelServiceError(422, "Explicit confirmation is required", code="confirmation_required")
    row = await fetch_one("SELECT * FROM duffel_bookings WHERE id=$1", booking_id)
    if not row:
        raise DuffelServiceError(404, "Booking not found")
    await _assert_can_access(user_id, row, "UPDATE")
    if row["product_type"] != "flight":
        raise DuffelServiceError(422, "Only held flight orders can be paid later")
    prior = await fetch_one("SELECT * FROM duffel_booking_attempts WHERE user_id=$1 AND idempotency_key=$2",
                            user_id, req.idempotency_key)
    if prior:
        return await _attempt_result(prior) if prior["kind"] == "create" else {"status": prior["state"]}
    view, _ = await sync_booking_row(row, "sync", user_id)
    if view["payment_status"] != "awaiting_payment":
        raise DuffelServiceError(409, "This order is not awaiting payment", code="not_awaiting_payment")
    if view["payment_required_by"] and dm.parse_dt(view["payment_required_by"]) <= _now():
        raise DuffelServiceError(410, "The payment deadline for this held order has passed", code="payment_deadline_passed")
    cur_total = dm.to_decimal(view["total"]["amount"])
    if not dm.same_money(req.accepted_total, req.accepted_currency, cur_total, view["total"]["currency"]):
        return {"status": "price_changed", "current": view["total"],
                "message": "The amount due changed. Please review and accept it."}
    inflight = await fetch_val(
        """SELECT 1 FROM duffel_booking_attempts WHERE kind='pay_hold' AND provider_ref=$1
           AND state IN ('in_progress','unknown') LIMIT 1""", row["duffel_id"])
    if inflight:
        raise DuffelServiceError(409, "A payment for this order is already being verified", code="payment_in_progress")
    attempt_id = uuid4()
    await fetch_val(
        """INSERT INTO duffel_booking_attempts (id, user_id, product_type, kind, idempotency_key, owner_user_id, state,
               amount, currency, provider_ref, booking_id) VALUES ($1,$2,'flight','pay_hold',$3,$4,'in_progress',$5,$6,$7,$8)
           RETURNING 1""",
        attempt_id, user_id, req.idempotency_key, row["owner_user_id"], cur_total, view["total"]["currency"],
        row["duffel_id"], row["id"])
    try:
        await duffel_client.post("/air/payments", {
            "order_id": row["duffel_id"],
            "payment": {"type": os.getenv("DUFFEL_PAYMENT_TYPE", "balance"), "amount": f"{cur_total:.2f}",
                        "currency": view["total"]["currency"]}}, retry_safe=False)
    except DuffelTimeoutError:
        await _mark_attempt(attempt_id, "unknown", "timeout", "Payment outcome unknown")
        return _pending(attempt_id, "The supplier did not respond. We are verifying the payment; please do not pay again.")
    except DuffelAPIError as exc:
        if exc.outcome_unknown:
            await _mark_attempt(attempt_id, "unknown", exc.code, exc.message, exc.request_id)
            return _pending(attempt_id, "Unexpected supplier error. We are verifying the payment; please do not pay again.")
        await _mark_attempt(attempt_id, "failed", exc.code, exc.message, exc.request_id)
        raise _supplier_error(exc, 422)
    await _mark_attempt(attempt_id, "succeeded")
    fresh_row = await fetch_one("SELECT * FROM duffel_bookings WHERE id=$1", booking_id)
    view, _ = await sync_booking_row(fresh_row, "app", user_id)
    try:
        from services.audit_service import log_audit_event
        await log_audit_event("duffel_booking", booking_id, "pay_hold", user_id=user_id,
                              new_value={"amount": str(cur_total), "currency": view["total"]["currency"]})
    except Exception:
        logger.exception("audit failed")
    await notify_booking(view, "Payment completed", f"{view['title']} has been paid.", user_id)
    return {"status": "paid", "booking": view}


# ---------------------------------------------------------------------------
# Cancellation (always quote -> explicit confirmation -> refresh)
# ---------------------------------------------------------------------------
async def quote_cancellation(user_id: UUID, booking_id: UUID) -> Dict[str, Any]:
    _config_guard()
    row = await fetch_one("SELECT * FROM duffel_bookings WHERE id=$1", booking_id)
    if not row:
        raise DuffelServiceError(404, "Booking not found")
    await _assert_can_access(user_id, row, "UPDATE")
    if row["booking_status"] == "cancelled":
        raise DuffelServiceError(409, "This booking is already cancelled", code="already_cancelled")
    product = row["product_type"]
    refund = refund_to = expires = provider_cid = None
    note: Optional[str] = None
    detail: Dict[str, Any] = {}
    if product == "flight":
        try:
            data = (await duffel_client.post("/air/order_cancellations", {"order_id": row["duffel_id"]})).get("data") or {}
        except DuffelAPIError as exc:
            raise _supplier_error(exc, 422)
        except DuffelTimeoutError:
            raise DuffelServiceError(504, "Supplier did not respond", code="supplier_timeout")
        refund = dm.money(data.get("refund_amount"), data.get("refund_currency"))
        refund_to, expires, provider_cid = data.get("refund_to"), dm.parse_dt(data.get("expires_at")), data.get("id")
        detail = {"airline_credits": data.get("airline_credits") or []}
        if refund is None:
            note = "The airline did not state a refund amount; it may be unknown or nil."
    elif product == "stay":
        view, _ = await sync_booking_row(row, "sync", user_id)  # fresh timeline before quoting
        timeline = (view["conditions"] or {}).get("cancellation_timeline") or []
        raw_timeline = [{"before": t["before"], "refund_amount": (t["refund"] or {}).get("amount"),
                         "currency": (t["refund"] or {}).get("currency")} for t in timeline]
        res = dm.stay_refund_now(raw_timeline)
        refund, detail = res["refund"], {"window_ends": res["window_ends"], "timeline": timeline}
        note = ("Indicative refund from the supplier's cancellation timeline; the supplier confirms the final amount."
                if res["known"] else "No cancellation timeline was supplied; the supplier decides any refund or penalty.")
        if res["known"] and refund is None:
            note = "The free-cancellation window has ended; no refund is indicated by the supplier's timeline."
    else:
        items = (_load(row["conditions"]) or {}).get("items") or []
        detail = {"conditions": items}
        note = ("Duffel exposes no refund/penalty preview for car bookings. Review the cancellation terms below; "
                "the supplier applies them when you confirm.")
    c = await fetch_one(
        """INSERT INTO duffel_cancellations (booking_id, provider_cancellation_id, state, refund_amount, refund_currency,
               refund_to, detail, expires_at, requested_by_user_id)
           VALUES ($1,$2,'quoted',$3,$4,$5,$6::jsonb,$7,$8) RETURNING *""",
        booking_id, provider_cid, dm.to_decimal(refund["amount"]) if refund else None,
        refund["currency"] if refund else None, refund_to, _j(detail), expires, user_id)
    return {"cancellation_id": str(c["id"]), "product_type": product, "refund": refund, "refund_to": refund_to,
            "penalty": None,  # Duffel does not report a separate penalty amount in these workflows
            "expires_at": _iso(expires), "detail": detail, "note": note, "requires_confirmation": True}


async def confirm_cancellation(user_id: UUID, booking_id: UUID, req: CancelConfirmRequest,
                               client_ip: Optional[str] = None) -> Dict[str, Any]:
    _config_guard()
    if not req.confirmed:
        raise DuffelServiceError(422, "Explicit confirmation is required to cancel", code="confirmation_required")
    row = await fetch_one("SELECT * FROM duffel_bookings WHERE id=$1", booking_id)
    if not row:
        raise DuffelServiceError(404, "Booking not found")
    await _assert_can_access(user_id, row, "UPDATE")
    if row["booking_status"] == "cancelled":
        raise DuffelServiceError(409, "This booking is already cancelled", code="already_cancelled")
    canc = await fetch_one(
        """SELECT * FROM duffel_cancellations WHERE booking_id=$1 AND state='quoted'
           AND ($2::uuid IS NULL OR id=$2) ORDER BY created_at DESC LIMIT 1""", booking_id, req.cancellation_id)
    if not canc:
        raise DuffelServiceError(409, "Request a cancellation quote first", code="quote_required")
    if canc["expires_at"] and canc["expires_at"] <= _now():
        await fetch_val("UPDATE duffel_cancellations SET state='expired' WHERE id=$1 RETURNING 1", canc["id"])
        raise DuffelServiceError(410, "The cancellation quote expired. Please request a new one.", code="quote_expired")
    product = row["product_type"]
    if product == "flight":
        shown = canc["refund_amount"]
        if (req.accepted_refund is not None and dm.to_decimal(req.accepted_refund) != (shown if shown is not None else dm.to_decimal("0"))) \
                or (req.accepted_refund is None and shown is not None):
            raise DuffelServiceError(409, "The refund shown does not match the quote. Please review again.", code="refund_mismatch")
    path = {
        "flight": f"/air/order_cancellations/{canc['provider_cancellation_id']}/actions/confirm",
        "stay": f"/stays/bookings/{row['duffel_id']}/actions/cancel",
        "car": f"/cars/bookings/{row['duffel_id']}/actions/cancel",
    }[product]
    try:
        await duffel_client.post(path, {} if product == "flight" else None, retry_safe=False)
    except DuffelAPIError as exc:
        await fetch_val("UPDATE duffel_cancellations SET state='failed', error_message=$2 WHERE id=$1 RETURNING 1",
                        canc["id"], exc.message[:500])
        await _log_history(booking_id, "cancellation_failed", row["booking_status"], user_id, {"error": exc.safe_dict()})
        if exc.outcome_unknown:
            view, _ = await sync_booking_row(row, "sync", user_id)  # verify rather than assume
            if view["booking_status"] == "cancelled":
                return {"status": "cancelled", "booking": view}
        raise _supplier_error(exc, 422)
    except DuffelTimeoutError:
        view, _ = await sync_booking_row(row, "sync", user_id)
        if view["booking_status"] == "cancelled":
            await fetch_val("UPDATE duffel_cancellations SET state='confirmed', confirmed_at=now() WHERE id=$1 RETURNING 1", canc["id"])
            return {"status": "cancelled", "booking": view}
        await fetch_val("UPDATE duffel_cancellations SET state='failed', error_message='timeout' WHERE id=$1 RETURNING 1", canc["id"])
        raise DuffelServiceError(504, "The supplier did not confirm the cancellation. The booking is unchanged; "
                                      "please refresh before retrying.", code="supplier_timeout")
    fresh_row = await fetch_one("SELECT * FROM duffel_bookings WHERE id=$1", booking_id)
    view, _ = await sync_booking_row(fresh_row, "app", user_id)   # refresh afterwards (cars may lag; GET is authoritative)
    ok = view["booking_status"] == "cancelled"
    await fetch_val(
        "UPDATE duffel_cancellations SET state=$2::varchar, confirmed_at=CASE WHEN $2::varchar='confirmed' THEN now() END WHERE id=$1 RETURNING 1",
        canc["id"], "confirmed" if ok else "failed")
    await _log_history(booking_id, "cancellation_confirmed" if ok else "cancellation_unverified", row["booking_status"],
                       user_id, {"refund": dm.money(canc["refund_amount"], canc["refund_currency"])})
    try:
        from services.audit_service import log_audit_event
        await log_audit_event("duffel_booking", booking_id, "cancel", user_id=user_id, ip_address=client_ip,
                              new_value={"confirmed_cancelled": ok, "product": product,
                                         "refund": dm.money(canc["refund_amount"], canc["refund_currency"])})
    except Exception:
        logger.exception("audit failed")
    if ok:
        await notify_booking(view, "Booking cancelled", f"{view['title']} was cancelled.", user_id)
        return {"status": "cancelled", "booking": view}
    return {"status": "pending_verification", "booking": view,
            "message": "Cancellation was submitted but the supplier still shows the booking as active. It will be re-checked."}


async def _log_history(booking_id: UUID, event: str, status: str, actor: Optional[UUID], detail: Dict[str, Any]) -> None:
    await fetch_val(
        """INSERT INTO duffel_booking_status_history (booking_id, event_type, new_status, source, detail, actor_user_id)
           VALUES ($1,$2,$3,'app',$4::jsonb,$5) RETURNING 1""", booking_id, event, status, _j(detail), actor)


# ---------------------------------------------------------------------------
# Traveler directory (portal users + Microsoft Graph profiles) for booking on behalf of a colleague
# ---------------------------------------------------------------------------
GRAPH_DIRECTORY_FIELDS = (
    "id,displayName,givenName,surname,mail,userPrincipalName,jobTitle,department,companyName,officeLocation,"
    "city,state,country,mobilePhone,businessPhones,accountEnabled,usageLocation,employeeId,preferredLanguage"
)


def _directory_entry(email: str) -> Dict[str, Any]:
    return {
        "portal_user_id": None, "object_id": None, "display_name": None, "given_name": None, "surname": None,
        "email": email, "user_principal_name": None, "job_title": None, "department": None, "company_name": None,
        "office_location": None, "city": None, "state": None, "country": None, "usage_location": None,
        "mobile_phone": None, "business_phones": [], "employee_id": None, "preferred_language": None,
        "account_enabled": None, "in_portal": False, "in_graph": False,
    }


def merge_directory(portal_rows: List[Dict[str, Any]], graph_users: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Merge portal users and Graph profiles by e-mail. Missing fields stay None (nothing is invented)."""
    merged: Dict[str, Dict[str, Any]] = {}
    for r in portal_rows:
        email = (r.get("email") or "").lower().strip()
        if not email:
            continue
        e = merged.setdefault(email, _directory_entry(email))
        e.update(portal_user_id=str(r["id"]), in_portal=True, display_name=r.get("full_name") or e["display_name"],
                 department=r.get("department") or e["department"], job_title=r.get("job_title") or e["job_title"])
    for g in graph_users:
        email = (g.get("mail") or g.get("userPrincipalName") or "").lower().strip()
        if not email:
            continue
        e = merged.setdefault(email, _directory_entry(email))
        e.update(
            in_graph=True, object_id=g.get("id"), display_name=g.get("displayName") or e["display_name"],
            given_name=g.get("givenName"), surname=g.get("surname"), user_principal_name=g.get("userPrincipalName"),
            job_title=g.get("jobTitle") or e["job_title"], department=g.get("department") or e["department"],
            company_name=g.get("companyName"), office_location=g.get("officeLocation"), city=g.get("city"),
            state=g.get("state"), country=g.get("country"), usage_location=g.get("usageLocation"),
            mobile_phone=g.get("mobilePhone"), business_phones=g.get("businessPhones") or [],
            employee_id=g.get("employeeId"), preferred_language=g.get("preferredLanguage"),
            account_enabled=g.get("accountEnabled"),
        )
    return sorted(merged.values(), key=lambda x: ((x["display_name"] or x["email"]).lower()))


async def search_directory(user_id: UUID, q: str) -> Dict[str, Any]:
    """
    People who can be booked for. Restricted to users allowed to book on behalf of others (DUFFEL_ADMIN: CREATE),
    because it exposes directory data. Graph is best-effort: without tenant consent only portal users are returned.
    """
    if not await has_admin_action(user_id, "CREATE"):
        raise DuffelServiceError(403, "You are not permitted to browse the traveler directory", code="forbidden")
    q = (q or "").strip()[:80]
    rows = await fetch_all(
        """
        SELECT id, email, full_name, department, job_title FROM users
        WHERE is_active = true AND deleted_at IS NULL
          AND ($1::text = '' OR email ILIKE '%' || $1 || '%' OR full_name ILIKE '%' || $1 || '%'
               OR department ILIKE '%' || $1 || '%' OR job_title ILIKE '%' || $1 || '%')
        ORDER BY full_name NULLS LAST, email LIMIT 50
        """, q)
    graph_users: List[Dict[str, Any]] = []
    graph_note: Optional[str] = None
    try:
        import httpx
        from services.graph_service import GRAPH_BASE_URL, get_app_only_token
        token = await get_app_only_token()
        if not token:
            graph_note = "Microsoft Graph is unavailable (application permission not granted); showing portal users only."
        else:
            safe = q.replace('"', "").replace("'", "")
            params: Dict[str, Any] = {"$select": GRAPH_DIRECTORY_FIELDS, "$top": 50}
            headers = {"Authorization": f"Bearer {token}", "ConsistencyLevel": "eventual"}
            if len(safe) >= 2:
                params["$search"] = f'"displayName:{safe}" OR "mail:{safe}" OR "userPrincipalName:{safe}"'
            async with httpx.AsyncClient(timeout=8.0) as http:
                resp = await http.get(f"{GRAPH_BASE_URL}/users", params=params, headers=headers)
            if resp.status_code == 200:
                graph_users = resp.json().get("value", [])
            else:
                graph_note = f"Microsoft Graph returned {resp.status_code}; showing portal users only."
    except Exception as exc:  # Graph is optional
        logger.warning("Graph directory lookup failed: %s", type(exc).__name__)
        graph_note = "Microsoft Graph could not be reached; showing portal users only."
    return {"users": merge_directory([dict(r) for r in rows], graph_users), "graph_note": graph_note}
