"""
Sabre sandbox (CERT) service: lookups, flight search and bookings.

Only operations whose access was verified against CERT with the sandbox credentials are enabled (see CAPABILITIES).
Hotels, rental cars, Flight Check and the Geo services are reported as unavailable with a reason; no results are ever
fabricated for them. Bookings are held PNRs in the CERT sandbox (createBooking/getBooking/cancelBooking); nothing here pays or tickets.
"""
import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

import asyncpg

from models.sabre.sabre_model import CreateSabreBooking, SabreFlightSearch
from postgresql_db.database import fetch_all, fetch_one, fetch_val
from services.sabre import sabre_flight_mapper as mapper
from services.sabre.sabre_catalog import BOOKING_PROBES, CATALOG, classify, newer_jobs
from services.sabre.sabre_client import (
    SabreAPIError,
    SabreConfigError,
    SabreTimeoutError,
    load_config,
    sabre_client,
    validate_config,
)

logger = logging.getLogger("sabre_service")

SEARCH_TTL_MINUTES = int(os.getenv("SABRE_SEARCH_TTL_MINUTES", "30"))
MAX_RESULTS = int(os.getenv("SABRE_MAX_RESULTS", "100"))
ADMIN_PAGE_CODE = "SABRE_ADMIN"  # PBAC module: READ = diagnostics view, UPDATE = run live probes

BFM_PATH = "/v5/offers/shop"
AIRLINES_PATH = "/v1/lists/utilities/airlines"
CITY_AIRPORTS_PATH = "/v1/lists/supported/cities/{city}/airports"
CABIN_CODES = {"economy": "Y", "premium_economy": "S", "business": "C", "first": "F"}

# What the app exposes. Derived from the CERT probe of the developer-portal catalog (see sabre_catalog.py);
# `enabled` is what users can use, `status` is the probe finding.
CAPABILITIES: List[Dict[str, Any]] = [
    {"key": "airline_lookup", "label": "Airline Lookup", "enabled": True, "status": "verified",
     "api": f"GET {AIRLINES_PATH}", "version": "v1", "reason": None},
    {"key": "airports_at_cities", "label": "Airports & Multi-Airport Cities", "enabled": True, "status": "verified",
     "api": f"GET {CITY_AIRPORTS_PATH}", "version": "v1", "reason": None},
    {"key": "flight_search", "label": "Flight Search (Bargain Finder Max)", "enabled": True, "status": "verified",
     "api": f"POST {BFM_PATH}", "version": "v5",
     "reason": "Flagged 'premium' in Sabre's catalog: works in CERT, confirm commercial terms before production use."},
    {"key": "flight_booking", "label": "Flight booking (Booking Management API 1.34)", "enabled": True, "status": "denied",
     "api": "POST /v1/trip/orders/createBooking, getBooking, cancelBooking", "version": "1.34",
     "reason": "Creates a held booking only (no payment or ticketing). The last check showed Sabre refusing booking for this "
               "sandbox account (UNAUTHORIZED_ACCESS), so attempts are rejected until your account manager enables it."},
    {"key": "flight_check", "label": "Flight Check (price re-validation)", "enabled": False, "status": "unverified",
     "api": "POST /v1/offers/flightcheck", "version": "v1",
     "reason": "Reachable, but it needs offerItemIds from Flight Shop offers and Flight Shop returned no offers on CERT."},
    {"key": "flight_shop", "label": "Flight Shop / Shop Lite", "enabled": False, "status": "unverified",
     "api": "POST /v1/offers/flightshop, /v1/offers/flightshoplite", "version": "v1",
     "reason": "A valid request is accepted but returns no offers on CERT, so results cannot be verified."},
    {"key": "geo_autocomplete", "label": "Geo Autocomplete", "enabled": False, "status": "unverified",
     "api": "GET /v2/geo/autocomplete", "version": "v2",
     "reason": "Returned no suggestions for the tested query. The built-in airport search is used instead."},
    {"key": "geo_search_code", "label": "Geo Search / Geo Code", "enabled": False, "status": "unverified",
     "api": "POST /v4/geo/search, /v4/geo/geocode", "version": "v4",
     "reason": "Routes exist but the request schema could not be verified."},
    {"key": "hotel_search", "label": "Hotel search (Avail / Details / Content / List)", "enabled": False,
     "status": "unverified", "api": "POST /v4.1.0/get/hotelavail", "version": "v4.1",
     "reason": "Hotel Avail v5 answers (v4.1 fails server-side) but rejects every request body tried; the schema is not verified."},
    {"key": "hotel_price_check", "label": "Hotel Price Check", "enabled": False, "status": "unverified",
     "api": "POST /v4.0.0/hotel/pricecheck", "version": "v4", "reason": "Depends on hotel search, which is disabled."},
    {"key": "vehicle_search", "label": "Rental cars", "enabled": False, "status": "unavailable",
     "api": "n/a", "version": None,
     "reason": "Get Vehicle Availability v2 answers, but its request schema is not verified and Vehicle Price Check was not found."},
]

_airline_names: Dict[str, str] = {}


class SabreServiceError(Exception):
    def __init__(self, status: int, detail: str, code: Optional[str] = None):
        super().__init__(detail)
        self.status, self.detail, self.code = status, detail, code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _j(value: Any) -> str:
    return json.dumps(value, default=str)


def _wrap(exc: Exception) -> SabreServiceError:
    if isinstance(exc, SabreConfigError):
        return SabreServiceError(503, f"Sabre integration is not configured: {exc}", code="sabre_not_configured")
    if isinstance(exc, SabreTimeoutError):
        return SabreServiceError(504, "Sabre did not respond in time", code="sabre_timeout")
    assert isinstance(exc, SabreAPIError)
    messages = {
        "auth_invalid": (502, "Sabre rejected the sandbox credentials. Check the configured sandbox ID and password."),
        "access_denied": (403, "Sabre denied access to this operation for the sandbox account."),
        "rate_limited": (429, "Sabre is rate limiting requests. Please retry shortly."),
        "invalid_request": (400, f"Sabre could not process the request: {exc.message}"),
        "no_results": (404, "No results were found."),
        "deprecated": (502, "This Sabre API version is deprecated."),
        "upstream": (502, "Sabre is temporarily unavailable."),
    }
    status, detail = messages.get(exc.kind, (502, f"Sabre error: {exc.message}"))
    return SabreServiceError(status, detail, code=f"sabre_{exc.kind}")


def _guard() -> None:
    try:
        validate_config(load_config())
    except SabreConfigError as exc:
        raise _wrap(exc)


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------
async def has_admin_action(user_id: UUID, action: str) -> bool:
    from services.shared.core.auth_service import user_can_access_page
    return bool(await user_can_access_page(user_id, ADMIN_PAGE_CODE, action))


# ---------------------------------------------------------------------------
# Status / capabilities
# ---------------------------------------------------------------------------
def public_capabilities() -> List[Dict[str, Any]]:
    """What the UI may show to any signed-in user: no endpoints, no technical detail."""
    return [
        {"key": c["key"], "label": c["label"], "enabled": c["enabled"],
         "reason": None if c["enabled"] else c["reason"]}
        for c in CAPABILITIES
    ]


async def get_status(user_id: UUID) -> Dict[str, Any]:
    cfg = load_config()
    out: Dict[str, Any] = {
        "environment": "cert", "sandbox": True, "banner": "Sabre sandbox — sample data, nothing is booked",
        "configured": False, "config_error": None, "capabilities": public_capabilities(),
        "permissions": {"diagnostics": await has_admin_action(user_id, "READ")},
    }
    try:
        validate_config(cfg)
        out["configured"] = True
    except SabreConfigError as exc:
        out["config_error"] = str(exc)
    run = await _latest_probe()
    check = ((run or {}).get("results") or {}).get("bm_create_booking_auth") or {}
    out["booking"] = {"entitlement": {"denied": "denied", "reachable": "unknown"}.get(check.get("outcome"), "unknown"),
                      "checked_at": run["checked_at"].isoformat() if run else None}
    return out


# Outcomes meaning "a route answered at this version" (even if the account is denied or the request was empty).
_ANSWERING = {"working", "reachable", "accepted_no_data", "invalid_request", "denied", "rate_limited", "upstream_error"}


def _vkey(version: Optional[str]) -> tuple:
    """Sortable key for versions such as v4.1, 4.3.0, 2.0.0 or '1.0 beta' (numbers only)."""
    nums = re.findall(r"\d+", version or "")
    return tuple(int(n) for n in nums) or (0,)


def _resolve_item(item: Dict[str, Any], results: Dict[str, Any]):
    """All probed versions of one API plus the latest one that answered (the row's result and tested path)."""
    base = results.get(item["key"]) or {}
    base_outcome = base.get("outcome") or ("not_probed" if not item["probe"] else "unchecked")
    versions = [{"version": item["version"], "outcome": base_outcome, "http": base.get("http"),
                 "path": base.get("path"), "ms": base.get("ms"), "origin": "portal"}]
    for n in item["newer"]:
        r = results.get(f"{item['key']}@{n['version']}") or {}
        versions.append({"version": n["version"], "outcome": r.get("outcome") or "unchecked", "http": r.get("http"),
                         "path": r.get("path"), "ms": r.get("ms"), "origin": "candidate"})
    answering = [v for v in versions if v["outcome"] in _ANSWERING]
    latest = max(answering, key=lambda v: _vkey(v["version"])) if answering else versions[0]
    for v in versions:
        v["latest"] = v is latest
    return versions, latest


def _summary(results: Dict[str, Any]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for item in CATALOG:
        outcome = _resolve_item(item, results)[1]["outcome"]
        out[outcome] = out.get(outcome, 0) + 1
    return out


def _probe_body(kind: Any) -> Dict[str, Any]:
    depart = (_now() + timedelta(days=45)).date()
    if kind == "bfm":
        return _build_bfm_request(SabreFlightSearch(origin="YYZ", destination="LAS", departure_date=depart))
    if kind == "shop":
        return {"journeys": [{"departureLocation": {"airportCode": "YYZ"}, "arrivalLocation": {"airportCode": "LAS"},
                              "departureDate": depart.isoformat()}],
                "travelers": [{"passengerTypeCode": "ADT"}]}
    if kind == "bm_unbookable":
        day = (depart + timedelta(days=15)).isoformat()
        return {"receivedFrom": "Entitlement probe", "retrieveBooking": False, "returnRequest": False,
                "flightDetails": {"flights": [{"flightNumber": 9999, "airlineCode": "ZZ", "fromAirportCode": "DFW",
                                               "toAirportCode": "LAX", "departureDate": day, "departureTime": "10:00",
                                               "bookingClass": "Y", "flightStatusCode": "NN"}]},
                "travelers": [{"givenName": "Probe", "surname": "Notreal", "passengerCode": "ADT"}],
                "contactInfo": {"phones": ["+1-555-000-0000"], "emails": ["probe@example.com"]}}
    return kind if isinstance(kind, dict) else {}


async def _probe_one(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Runs one safe CERT request and classifies the outcome. Empty bodies are used for write-style endpoints."""
    t0 = time.monotonic()
    cfg = load_config()
    if spec["method"] == "TOKEN":
        try:
            await sabre_client.get_token()
            return {"outcome": "working", "http": 200, "ms": int((time.monotonic() - t0) * 1000)}
        except SabreAPIError as exc:
            return {"outcome": "denied", "http": exc.status, "ms": int((time.monotonic() - t0) * 1000)}
    d0 = (_now() + timedelta(days=45)).date().isoformat()
    d1 = (_now() + timedelta(days=50)).date().isoformat()
    last: Dict[str, Any] = {"outcome": "not_found", "http": 404}
    for path in spec["paths"]:
        path = path.replace("{d0}", d0).replace("{d1}", d1)
        try:
            if spec["method"] == "GET":
                body = await sabre_client.request("GET", path)
            else:
                body = await sabre_client.request("POST", path, json=_probe_body(spec["body"]), retry_safe=False)
            last = {"outcome": classify(200, body, spec["exercised"], spec["method"]), "http": 200}
        except SabreAPIError as exc:
            last = {"outcome": classify(exc.status, {"message": exc.message, "errorCode": exc.code},
                                        spec["exercised"], spec["method"]), "http": exc.status}
        except SabreTimeoutError:
            last = {"outcome": "upstream_error", "http": 0}
        last["path"] = path.split("?")[0]
        if last["outcome"] != "not_found":
            break
    last["ms"] = int((time.monotonic() - t0) * 1000)
    return last


async def _latest_probe() -> Optional[Dict[str, Any]]:
    row = await fetch_one("SELECT checked_at, results FROM sabre_probe_runs ORDER BY checked_at DESC LIMIT 1")
    if not row:
        return None
    if isinstance(row["results"], str):
        row["results"] = json.loads(row["results"])
    return row


async def get_diagnostics(user_id: UUID) -> Dict[str, Any]:
    if not await has_admin_action(user_id, "READ"):
        raise SabreServiceError(403, "Diagnostics permission required")
    cfg = load_config()
    expires = sabre_client.token_expires_at
    run = await _latest_probe()
    results = (run or {}).get("results") or {}
    apis = []
    for item in CATALOG:
        versions, latest = _resolve_item(item, results)
        apis.append({**{k: item[k] for k in ("key", "title", "version", "category", "function", "audience", "flags",
                                               "note", "used_in_app", "source", "doc_version")},
                     "tested_version": latest["version"], "outcome": latest["outcome"], "http": latest["http"],
                     "path": latest["path"], "ms": latest["ms"], "versions": versions})
    booking = [{"key": b["key"], "title": b["title"], "version": b["version"],
                **{k: (results.get(b["key"]) or {}).get(k) for k in ("outcome", "http", "path")}}
               for b in BOOKING_PROBES]
    return {
        "environment": "cert",
        "base_host": cfg.base_url.replace("https://", ""),
        "credentials_configured": cfg.credentials_configured,
        "pseudo_city_code": cfg.pseudo_city_code,
        "token_cached": expires is not None,
        "token_expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat() if expires else None,
        "last_checked_at": run["checked_at"].isoformat() if run else None,
        "summary": _summary(results),
        "catalog_total": sum(1 for c in CATALOG if c["source"] == "catalog"),
        "collection_total": sum(1 for c in CATALOG if c["source"] == "collection"),
        "apis": apis,
        "booking": booking,
        "capabilities": CAPABILITIES,
    }


async def run_probe(user_id: UUID) -> Dict[str, Any]:
    """Live, read-only check of every catalog API (empty bodies where a real request would write). Admin only."""
    if not await has_admin_action(user_id, "UPDATE"):
        raise SabreServiceError(403, "Administrative permission required")
    _guard()
    gate = asyncio.Semaphore(4)

    async def one(key: str, spec: Dict[str, Any]):
        async with gate:
            return key, await _probe_one(spec)

    jobs = ([one(i["key"], i["probe"]) for i in CATALOG if i["probe"]]
            + [one(b["key"], b["probe"]) for b in BOOKING_PROBES]
            + [one(n["key"], n["probe"]) for n in newer_jobs()])
    results = dict(await asyncio.gather(*jobs))
    await fetch_one("INSERT INTO sabre_probe_runs (checked_by, results) VALUES ($1, $2::jsonb) RETURNING id",
                    user_id, _j(results))
    return {"checked_at": _now().isoformat(), "summary": _summary(results)}


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------
async def lookup_airlines(codes: List[str]) -> Dict[str, str]:
    wanted = sorted({c.strip().upper() for c in codes if len(c.strip()) == 2})
    missing = [c for c in wanted if c not in _airline_names]
    if missing:
        _guard()
        try:
            data = await sabre_client.get(AIRLINES_PATH, {"airlinecode": ",".join(missing)})
        except (SabreAPIError, SabreTimeoutError) as exc:
            raise _wrap(exc)
        for a in data.get("AirlineInfo", []):
            if a.get("AirlineCode") and a.get("AirlineName"):
                _airline_names[a["AirlineCode"]] = a["AirlineName"]
    return {c: _airline_names[c] for c in wanted if c in _airline_names}


async def city_airports(city: str) -> Dict[str, Any]:
    city = city.strip().upper()
    if len(city) != 3 or not city.isalpha():
        raise SabreServiceError(400, "city must be a 3-letter IATA city code")
    _guard()
    try:
        data = await sabre_client.get(CITY_AIRPORTS_PATH.format(city=city))
    except SabreAPIError as exc:
        if exc.kind in ("not_found", "no_results"):
            return {"city": city, "airports": [], "multi_airport": False}
        raise _wrap(exc)
    except SabreTimeoutError as exc:
        raise _wrap(exc)
    airports = [{"code": a["code"], "name": a.get("name")} for a in data.get("Airports", []) if a.get("code")]
    return {"city": city, "airports": airports, "multi_airport": len(airports) > 1}


# ---------------------------------------------------------------------------
# Flight search
# ---------------------------------------------------------------------------
def _build_bfm_request(c: SabreFlightSearch) -> Dict[str, Any]:
    cfg = load_config()
    odis = [{"RPH": "1", "DepartureDateTime": f"{c.departure_date.isoformat()}T00:00:00",
             "OriginLocation": {"LocationCode": c.origin}, "DestinationLocation": {"LocationCode": c.destination}}]
    if c.trip_type == "round_trip" and c.return_date:
        odis.append({"RPH": "2", "DepartureDateTime": f"{c.return_date.isoformat()}T00:00:00",
                     "OriginLocation": {"LocationCode": c.destination}, "DestinationLocation": {"LocationCode": c.origin}})
    pax = [{"Code": "ADT", "Quantity": c.adults}]
    if c.children:
        pax.append({"Code": "CNN", "Quantity": c.children})
    if c.infants:
        pax.append({"Code": "INF", "Quantity": c.infants})
    return {"OTA_AirLowFareSearchRQ": {
        "Version": "5",
        "POS": {"Source": [{"PseudoCityCode": cfg.pseudo_city_code,
                            "RequestorID": {"Type": "1", "ID": "1", "CompanyName": {"Code": "TN"}}}]},
        "OriginDestinationInformation": odis,
        "TravelPreferences": {
            "CabinPref": [{"Cabin": CABIN_CODES[c.cabin], "PreferLevel": "Preferred"}],
            "TPA_Extensions": {"DataSources": {"NDC": "Disable", "ATPCO": "Enable", "LCC": "Disable"}},
        },
        "TravelerInfoSummary": {"AirTravelerAvail": [{"PassengerTypeQuantity": pax}]},
        "TPA_Extensions": {"IntelliSellTransaction": {"RequestType": {"Name": "50ITINS"}}},
    }}


def _apply_filters(offers: List[Dict[str, Any]], c: SabreFlightSearch) -> List[Dict[str, Any]]:
    out = []
    for o in offers:
        if c.max_stops is not None and o["max_stops"] > c.max_stops:
            continue
        if c.airlines and not set(c.airlines) & set(o["carriers"]):
            continue
        if c.max_price is not None and Decimal(o["total_amount"]) > c.max_price:
            continue
        dep = o["legs"][0]["departure_local"]  # local wall-clock time at the origin airport
        if dep and (c.depart_after or c.depart_before):
            local_time = datetime.fromisoformat(dep).time().replace(tzinfo=None)
            if c.depart_after and local_time < c.depart_after:
                continue
            if c.depart_before and local_time > c.depart_before:
                continue
        out.append(o)
    return out


async def search_flights(user_id: UUID, c: SabreFlightSearch) -> Dict[str, Any]:
    _guard()
    try:
        raw = await sabre_client.post(BFM_PATH, _build_bfm_request(c), retry_safe=True)
    except SabreAPIError as exc:
        if exc.kind == "no_results":
            raw = {}
        else:
            raise _wrap(exc)
    except SabreTimeoutError as exc:
        raise _wrap(exc)

    offers = mapper.map_bfm_response(raw, cabin=c.cabin)
    total_before_filters = len(offers)
    offers = _apply_filters(offers, c)
    offers.sort(key=lambda o: Decimal(o["total_amount"]))
    offers = offers[:MAX_RESULTS]
    for o in offers:
        o["offer_id"] = uuid4().hex

    try:
        names = await lookup_airlines([code for o in offers for code in o["carriers"]])
    except SabreServiceError:
        names = dict(_airline_names)  # names are a nicety; never fail the search over them
    for o in offers:
        o["carrier_names"] = {code: names.get(code) for code in o["carriers"]}

    searched_at = _now()
    expires_at = searched_at + timedelta(minutes=SEARCH_TTL_MINUTES)
    session_id = await fetch_val(
        """INSERT INTO sabre_search_sessions (user_id, criteria, results, searched_at, expires_at)
           VALUES ($1, $2::jsonb, $3::jsonb, $4, $5) RETURNING id""",
        user_id, _j(c.model_dump(mode="json")), _j(offers), searched_at, expires_at)
    return {
        "session_id": str(session_id), "sandbox": True, "searched_at": searched_at.isoformat(),
        "expires_at": expires_at.isoformat(), "total_before_filters": total_before_filters,
        "currencies": sorted({o["currency"] for o in offers}), "offers": offers,
    }


# ---------------------------------------------------------------------------
# Bookings (Booking Management API v1.34: createBooking / getBooking / cancelBooking)
# A booking here is a held PNR in Sabre's CERT sandbox. Ticketing, payment, voids and refunds are not implemented.
# ---------------------------------------------------------------------------
BOOKING_BASE = "/v1/trip/orders"
RECEIVED_FROM = "Zena Travel Portal"
PRICE_TOLERANCE_PERCENT = Decimal(os.getenv("SABRE_PRICE_TOLERANCE_PERCENT", "2"))
PASSENGER_CODES = ("ADT", "CNN", "INF")  # in the order travelers are collected: adults, children, infants

BOOKING_REFUSED = ("Sabre refused this booking because the sandbox account is not authorized to create bookings. "
                   "Ask your Sabre account manager to enable booking, then try again.")


def passenger_plan(criteria: Dict[str, Any]) -> List[str]:
    return (["ADT"] * int(criteria.get("adults", 1)) + ["CNN"] * int(criteria.get("children", 0))
            + ["INF"] * int(criteria.get("infants", 0)))


def build_create_booking_request(offer: Dict[str, Any], plan: List[str], travelers: List[Any], contact: Any) -> Dict[str, Any]:
    """Maps a stored offer plus traveler details onto the Booking Management createBooking body (ATPCO flights)."""
    flights = []
    for leg in offer["legs"]:
        for seg in leg["segments"]:
            digits = re.findall(r"\d+", seg["flight_number"].split(" ", 1)[-1])
            dep = seg.get("departure_local") or ""
            if not seg.get("booking_class") or not digits or len(dep) < 16:
                raise SabreServiceError(409, "This offer is missing details needed to book it. Search again.",
                                        code="offer_incomplete")
            flights.append({
                "flightNumber": int(digits[0]), "airlineCode": seg["marketing_carrier"],
                "fromAirportCode": seg["origin"], "toAirportCode": seg["destination"],
                "departureDate": dep[:10], "departureTime": dep[11:16],
                "bookingClass": seg["booking_class"], "flightStatusCode": "NN",
            })
    pax = []
    for code, t in zip(plan, travelers):
        entry: Dict[str, Any] = {"givenName": t.given_name, "surname": t.surname, "passengerCode": code}
        if t.birth_date:
            entry["birthDate"] = t.birth_date.isoformat()
        if t.gender:
            entry["gender"] = t.gender
        pax.append(entry)
    return {
        "receivedFrom": RECEIVED_FROM,
        "errorHandlingPolicy": ["HALT_ON_ERROR"],
        "retrieveBooking": True,
        "returnRequest": False,
        "flightDetails": {
            "flights": flights,
            # Stop instead of booking at a materially higher price than the one the user accepted.
            "flightPricing": [{"priceComparisons": [{
                "desiredAmount": offer["total_amount"], "comparisonType": "INCREASE_BY_PERCENT",
                "percent": f"{PRICE_TOLERANCE_PERCENT:.2f}"}]}],
        },
        "travelers": pax,
        "contactInfo": {"emails": [str(contact.email)], "phones": [contact.phone]},
    }


def interpret_booking_response(resp: Dict[str, Any]) -> Dict[str, Any]:
    """Normalizes a Booking Management response. Sabre reports many failures inside an HTTP 200 `errors` array."""
    errors = [e for e in (resp.get("errors") or []) if isinstance(e, dict)]
    if errors:
        unauthorized = any(e.get("category") == "UNAUTHORIZED" or e.get("type") == "UNAUTHORIZED_ACCESS" for e in errors)
        first = errors[0]
        text = BOOKING_REFUSED if unauthorized else (first.get("description") or first.get("type") or "Sabre returned an error")
        return {"ok": False, "unauthorized": unauthorized, "code": first.get("type") or first.get("category"),
                "message": str(text)[:500], "confirmation_id": None, "booking": None}
    confirmation = resp.get("confirmationId") or ((resp.get("booking") or {}).get("bookingId"))
    if not confirmation:
        return {"ok": False, "unauthorized": False, "code": "no_confirmation",
                "message": "Sabre did not return a booking reference.", "confirmation_id": None, "booking": None}
    return {"ok": True, "unauthorized": False, "code": None, "message": None,
            "confirmation_id": str(confirmation), "booking": resp.get("booking")}


def _booking_view(row: Dict[str, Any]) -> Dict[str, Any]:
    row = _decode(row, "selection", "travelers", "contact", "provider_refs", "booking_snapshot")
    row["quoted_amount"] = str(row["quoted_amount"])
    row["label"] = {"confirmed": "Booked in Sabre sandbox — not ticketed", "pending": "Booking in progress",
                    "unknown": "Outcome unknown — check with Sabre", "failed": "Booking failed",
                    "cancelled": "Cancelled"}.get(row["status"], row["status"])
    row.pop("booking_snapshot", None)
    return row


def _decode(row: Dict[str, Any], *keys: str) -> Dict[str, Any]:
    for k in keys:
        if isinstance(row.get(k), str):
            row[k] = json.loads(row[k])
    return row


async def create_booking(user_id: UUID, req: CreateSabreBooking) -> Dict[str, Any]:
    _guard()
    session = await fetch_one("SELECT * FROM sabre_search_sessions WHERE id = $1 AND user_id = $2", req.session_id, user_id)
    if not session:
        raise SabreServiceError(404, "Search session not found")
    if session["expires_at"] < _now():
        raise SabreServiceError(410, "These results have expired. Search again before booking.", code="search_expired")
    session = _decode(session, "results", "criteria")
    offer = next((o for o in session["results"] if o.get("offer_id") == req.offer_id), None)
    if not offer:
        raise SabreServiceError(404, "Offer not found in this search")
    if Decimal(offer["total_amount"]) != req.accepted_total:
        raise SabreServiceError(409, "The price changed since you saw it. Review the new total and try again.",
                                code="price_changed")
    plan = passenger_plan(session["criteria"])
    if len(req.travelers) != len(plan):
        raise SabreServiceError(400, f"This search is for {len(plan)} traveler(s); provide details for each.", code="traveler_count")
    for code, t in zip(plan, req.travelers):
        if code in ("CNN", "INF") and not t.birth_date:
            raise SabreServiceError(400, "Date of birth is required for children and infants.", code="birth_date_required")
    payload = build_create_booking_request(offer, plan, req.travelers, req.contact)
    first = offer["legs"][0]
    title = f"{first['origin']} → {first['destination']} · {', '.join(offer['carriers'])}"
    refs = {"sabre_itinerary_id": offer.get("sabre_itinerary_id"), "validating_carrier": offer.get("validating_carrier"),
            "source": "sabre_booking_management_1_34_cert"}

    try:  # durable record BEFORE the supplier call: the unique index blocks a second submit
        booking_id = await fetch_val(
            """INSERT INTO sabre_bookings (owner_user_id, session_id, offer_id, title, quoted_amount, currency, selection,
                                           travelers, contact, provider_refs)
               VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8::jsonb,$9::jsonb,$10::jsonb) RETURNING id""",
            user_id, req.session_id, req.offer_id, title, Decimal(offer["total_amount"]), offer["currency"], _j(offer),
            _j([{"type": c, **t.model_dump(mode="json")} for c, t in zip(plan, req.travelers)]),
            _j({"email": str(req.contact.email), "phone": req.contact.phone}), _j(refs))
    except asyncpg.UniqueViolationError:
        raise SabreServiceError(409, "This flight is already booked or being booked from this search.", code="duplicate_booking")

    async def finish(status: str, code: Optional[str], message: Optional[str], confirmation: Optional[str] = None,
                     snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        row = await fetch_one(
            """UPDATE sabre_bookings SET status=$2::varchar, error_code=$3, error_message=$4, confirmation_id=$5,
                   booking_snapshot=$6::jsonb, ticketed=COALESCE(($6::jsonb->>'isTicketed')::boolean, FALSE), updated_at=NOW()
               WHERE id=$1 RETURNING *""",
            booking_id, status, code, (message or "")[:500] or None, confirmation, _j(snapshot) if snapshot else None)
        return _booking_view(row)

    try:
        resp = await sabre_client.post(f"{BOOKING_BASE}/createBooking", payload, retry_safe=False)
    except SabreTimeoutError:
        await finish("unknown", "timeout", "Sabre did not respond; the booking may or may not exist.")
        raise SabreServiceError(202, "Sabre did not respond. The booking outcome is unknown; do not retry, check with Sabre.",
                                code="outcome_unknown")
    except SabreAPIError as exc:
        if exc.status >= 500:
            await finish("unknown", exc.kind, exc.message)
            raise SabreServiceError(202, "Sabre failed while booking. The outcome is unknown; do not retry, check with Sabre.",
                                    code="outcome_unknown")
        await finish("failed", exc.kind, exc.message)
        raise _wrap(exc)

    result = interpret_booking_response(resp)
    if not result["ok"]:
        await finish("failed", result["code"], result["message"])
        raise SabreServiceError(403 if result["unauthorized"] else 422, result["message"],
                                code="sabre_booking_refused" if result["unauthorized"] else "sabre_booking_failed")
    return await finish("confirmed", None, None, result["confirmation_id"], result["booking"])


async def list_bookings(user_id: UUID) -> List[Dict[str, Any]]:
    rows = await fetch_all("SELECT * FROM sabre_bookings WHERE owner_user_id = $1 ORDER BY created_at DESC LIMIT 200", user_id)
    return [_booking_view(r) for r in rows]


async def _owned_booking(user_id: UUID, booking_id: UUID) -> Dict[str, Any]:
    row = await fetch_one("SELECT * FROM sabre_bookings WHERE id = $1 AND owner_user_id = $2", booking_id, user_id)
    if not row:
        raise SabreServiceError(404, "Booking not found")
    return row


async def get_booking(user_id: UUID, booking_id: UUID) -> Dict[str, Any]:
    return _booking_view(await _owned_booking(user_id, booking_id))


async def refresh_booking(user_id: UUID, booking_id: UUID) -> Dict[str, Any]:
    row = await _owned_booking(user_id, booking_id)
    if not row["confirmation_id"]:
        raise SabreServiceError(409, "This booking has no Sabre reference to refresh.", code="no_confirmation")
    _guard()
    try:
        resp = await sabre_client.post(f"{BOOKING_BASE}/getBooking", {"confirmationId": row["confirmation_id"]}, retry_safe=True)
    except (SabreAPIError, SabreTimeoutError) as exc:
        raise _wrap(exc)
    result = interpret_booking_response({**resp, "confirmationId": row["confirmation_id"]})
    if not result["ok"]:
        raise SabreServiceError(403 if result["unauthorized"] else 422, result["message"], code="sabre_refresh_failed")
    snapshot = {k: v for k, v in resp.items() if k not in ("request", "errors")}
    updated = await fetch_one(
        """UPDATE sabre_bookings SET booking_snapshot=$2::jsonb, ticketed=COALESCE(($2::jsonb->>'isTicketed')::boolean, FALSE),
               updated_at=NOW() WHERE id=$1 RETURNING *""", booking_id, _j(snapshot))
    return _booking_view(updated)


async def cancel_booking(user_id: UUID, booking_id: UUID, confirm: bool) -> Dict[str, Any]:
    row = await _owned_booking(user_id, booking_id)
    if row["status"] == "cancelled":
        return _booking_view(row)
    if row["status"] != "confirmed" or not row["confirmation_id"]:
        raise SabreServiceError(409, "Only a confirmed booking can be cancelled.", code="not_cancellable")
    if row["ticketed"]:
        raise SabreServiceError(409, "This booking has tickets; ticket refunds are not supported here.", code="ticketed")
    if not confirm:
        return {"requires_confirmation": True, "message": "Cancelling releases the held reservation. Send confirm=true to proceed.",
                "booking": _booking_view(row)}
    _guard()
    body = {"confirmationId": row["confirmation_id"], "cancelAll": True, "retrieveBooking": False,
            "errorHandlingPolicy": "HALT_ON_ERROR", "receivedFrom": RECEIVED_FROM}
    try:
        resp = await sabre_client.post(f"{BOOKING_BASE}/cancelBooking", body, retry_safe=False)
    except SabreTimeoutError:
        raise SabreServiceError(202, "Sabre did not respond. Refresh the booking before trying again.", code="outcome_unknown")
    except SabreAPIError as exc:
        raise _wrap(exc)
    errors = [e for e in (resp.get("errors") or []) if isinstance(e, dict)]
    if errors:
        unauthorized = any(e.get("category") == "UNAUTHORIZED" for e in errors)
        raise SabreServiceError(403 if unauthorized else 422,
                                BOOKING_REFUSED if unauthorized else str(errors[0].get("description") or "Sabre could not cancel"),
                                code="sabre_cancel_failed")
    updated = await fetch_one(
        "UPDATE sabre_bookings SET status='cancelled', cancelled_at=NOW(), updated_at=NOW() WHERE id=$1 RETURNING *", booking_id)
    return _booking_view(updated)
