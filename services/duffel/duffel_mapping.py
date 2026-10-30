"""
Pure mapping helpers: Duffel payloads -> application-owned shapes. No I/O, so they are unit-testable.

Rule: never invent data. Missing supplier fields map to None / empty lists, not to guesses.
"""
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

try:  # tzdata may be missing on Windows; local->UTC conversion then degrades to None
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

_DURATION_RE = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$")


# --- generic helpers -------------------------------------------------------
def to_decimal(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def money(amount: Any, currency: Optional[str]) -> Optional[Dict[str, Any]]:
    d = to_decimal(amount)
    if d is None:
        return None
    return {"amount": f"{d:.2f}", "currency": currency}


def same_money(a_amount: Any, a_cur: Optional[str], b_amount: Any, b_cur: Optional[str]) -> bool:
    da, db = to_decimal(a_amount), to_decimal(b_amount)
    return da is not None and db is not None and da == db and (a_cur or "").upper() == (b_cur or "").upper()


def parse_iso_duration_minutes(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    m = _DURATION_RE.match(value)
    if not m:
        return None
    days, hours, mins = (int(x) if x else 0 for x in m.groups())
    return days * 1440 + hours * 60 + mins


def parse_dt(value: Optional[str]) -> Optional[datetime]:
    """Parse an ISO timestamp; naive values are returned naive (airport-local)."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def local_to_utc(value: Optional[str], tz_name: Optional[str]) -> Optional[datetime]:
    dt = parse_dt(value)
    if dt is None:
        return None
    if dt.tzinfo:
        return dt.astimezone(timezone.utc)
    if tz_name and ZoneInfo:
        try:
            return dt.replace(tzinfo=ZoneInfo(tz_name)).astimezone(timezone.utc)
        except Exception:
            pass
    return dt.replace(tzinfo=timezone.utc)  # best effort: treat as UTC for ordering only


def _carrier(c: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not c:
        return None
    return {"iata_code": c.get("iata_code"), "name": c.get("name"), "logo_url": c.get("logo_symbol_url")}


def _place(p: Optional[Dict[str, Any]], terminal: Optional[str] = None) -> Dict[str, Any]:
    p = p or {}
    return {
        "iata_code": p.get("iata_code"),
        "name": p.get("name"),
        "city_name": p.get("city_name"),
        "country_code": p.get("iata_country_code"),
        "time_zone": p.get("time_zone"),
        "terminal": terminal,
    }


def _condition(c: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not c:
        return None
    return {
        "allowed": c.get("allowed"),
        "penalty": money(c.get("penalty_amount"), c.get("penalty_currency")),
    }


# --- flights ----------------------------------------------------------------
def map_segment(seg: Dict[str, Any]) -> Dict[str, Any]:
    mk, op = seg.get("marketing_carrier") or {}, seg.get("operating_carrier") or {}
    mk_no = seg.get("marketing_carrier_flight_number") or ""
    op_no = seg.get("operating_carrier_flight_number") or ""
    pax0 = (seg.get("passengers") or [{}])[0]
    differs = bool(op.get("iata_code")) and (op.get("iata_code") != mk.get("iata_code"))
    return {
        "id": seg.get("id"),
        "marketing_carrier": _carrier(mk),
        "operating_carrier": _carrier(op) if differs else None,
        "flight_number": f"{mk.get('iata_code') or ''}{mk_no}",
        "operating_flight_number": f"{op.get('iata_code') or ''}{op_no}" if differs else None,
        "origin": _place(seg.get("origin"), seg.get("origin_terminal")),
        "destination": _place(seg.get("destination"), seg.get("destination_terminal")),
        "departing_at": seg.get("departing_at"),
        "arriving_at": seg.get("arriving_at"),
        "duration_minutes": parse_iso_duration_minutes(seg.get("duration")),
        "aircraft": (seg.get("aircraft") or {}).get("name"),
        "cabin_class": pax0.get("cabin_class"),
        "cabin_name": pax0.get("cabin_class_marketing_name"),
        "fare_basis_code": pax0.get("fare_basis_code"),
        "baggages": [
            {"type": b.get("type"), "quantity": b.get("quantity")} for b in (pax0.get("baggages") or [])
        ],
        "technical_stops": len(seg.get("stops") or []),
    }


def map_slice(sl: Dict[str, Any]) -> Dict[str, Any]:
    segs = [map_segment(s) for s in sl.get("segments") or []]
    first, last = segs[0], segs[-1]
    connections = []
    for prev, nxt in zip(segs, segs[1:]):
        a, b = parse_dt(prev["arriving_at"]), parse_dt(nxt["departing_at"])
        layover = int((b - a).total_seconds() // 60) if a and b and (a.tzinfo is None) == (b.tzinfo is None) else None
        connections.append({"airport": prev["destination"], "layover_minutes": layover})
    dep, arr = parse_dt(first["departing_at"]), parse_dt(last["arriving_at"])
    day_offset = (arr.date() - dep.date()).days if dep and arr else 0
    duration = parse_iso_duration_minutes(sl.get("duration"))
    if duration is None:
        duration = sum(s["duration_minutes"] or 0 for s in segs) + sum(c["layover_minutes"] or 0 for c in connections)
    return {
        "origin": first["origin"],
        "destination": last["destination"],
        "departing_at": first["departing_at"],
        "arriving_at": last["arriving_at"],
        "arrival_day_offset": day_offset,
        "duration_minutes": duration,
        "stops": len(segs) - 1,
        "connections": connections,
        "segments": segs,
        "fare_brand_name": sl.get("fare_brand_name"),
        "conditions": {
            "change_before_departure": _condition((sl.get("conditions") or {}).get("change_before_departure")),
            "refund_before_departure": _condition((sl.get("conditions") or {}).get("refund_before_departure")),
        },
    }


def map_flight_offer(offer: Dict[str, Any]) -> Dict[str, Any]:
    slices = [map_slice(s) for s in offer.get("slices") or []]
    passengers = [
        {"id": p.get("id"), "type": p.get("type"), "age": p.get("age")} for p in offer.get("passengers") or []
    ]
    n = max(len(passengers), 1)
    total = to_decimal(offer.get("total_amount"))
    airlines = sorted({
        c["name"]
        for s in slices for seg in s["segments"]
        for c in (seg["marketing_carrier"], seg["operating_carrier"]) if c and c.get("name")
    })
    conds = offer.get("conditions") or {}
    pay = offer.get("payment_requirements") or {}
    return {
        "provider_ref": offer.get("id"),
        "product_type": "flight",
        "expires_at": offer.get("expires_at"),
        "owner": _carrier(offer.get("owner")),
        "airlines": airlines,
        "slices": slices,
        "total_duration_minutes": sum(s["duration_minutes"] or 0 for s in slices),
        "max_stops": max((s["stops"] for s in slices), default=0),
        "outbound_departing_at": slices[0]["departing_at"] if slices else None,
        # Total for the whole party (all passengers, all slices). The average is derived, not supplied by Duffel.
        "total": money(offer.get("total_amount"), offer.get("total_currency")),
        "base": money(offer.get("base_amount"), offer.get("base_currency")),
        "tax": money(offer.get("tax_amount"), offer.get("tax_currency")),
        "passenger_count": len(passengers),
        "average_per_passenger": money(f"{(total / n):.2f}", offer.get("total_currency")) if total is not None else None,
        "passengers": passengers,
        "conditions": {
            "change_before_departure": _condition(conds.get("change_before_departure")),
            "refund_before_departure": _condition(conds.get("refund_before_departure")),
        },
        "payment_requirements": {
            "requires_instant_payment": pay.get("requires_instant_payment"),
            "payment_required_by": pay.get("payment_required_by"),
            "price_guarantee_expires_at": pay.get("price_guarantee_expires_at"),
        },
        "identity_documents_required": bool(offer.get("passenger_identity_documents_required")),
    }



def _timing_key(offer: Dict[str, Any]) -> tuple:
    return tuple(
        (sl["departing_at"], sl["arriving_at"], tuple(g["duration_minutes"] for g in sl["segments"])) for sl in offer["slices"]
    )


def flag_test_offers(offers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Duffel's sandbox adds synthetic offers to every search: the test airline "Duffel Airways" (carrier ZZ) plus lookalikes
    from real airline names that copy its exact timing (always the same departure time on every route, priced far below
    the other offers). They are not real schedules or fares.

    An offer is flagged `is_test_offer` when its owner is the documented ZZ test airline, or when its flights have exactly
    the same departure/arrival/durations as a ZZ offer in the same response. Nothing is removed here; the flag lets the
    UI hide or label them. Live Duffel never returns ZZ, so live results are unaffected.
    """
    seeds = {_timing_key(o) for o in offers if (o.get("owner") or {}).get("iata_code") == "ZZ"}
    for o in offers:
        o["is_test_offer"] = bool(seeds) and _timing_key(o) in seeds
    return offers


# --- stays ------------------------------------------------------------------
def _stay_rate(rate: Dict[str, Any]) -> Dict[str, Any]:
    cur = rate.get("total_currency")
    return {
        "rate_id": rate.get("id"),
        "name": rate.get("name"),
        "description": rate.get("description"),
        "board_type": rate.get("board_type"),
        "payment_type": rate.get("payment_type"),
        "available_payment_methods": rate.get("available_payment_methods"),
        "total": money(rate.get("total_amount"), cur),
        "base": money(rate.get("base_amount"), rate.get("base_currency")),
        "tax": money(rate.get("tax_amount"), rate.get("tax_currency")),
        "fee": money(rate.get("fee_amount"), rate.get("fee_currency")),
        "due_at_accommodation": money(rate.get("due_at_accommodation_amount"), rate.get("due_at_accommodation_currency")),
        "cancellation_timeline": [
            {"before": t.get("before"), "refund": money(t.get("refund_amount"), t.get("currency"))}
            for t in rate.get("cancellation_timeline") or []
        ],
        "conditions": [{"title": c.get("title"), "description": c.get("description")} for c in rate.get("conditions") or []],
        "benefits": [{"title": b.get("title"), "description": b.get("description")} for b in rate.get("benefits") or []],
        "quantity_available": rate.get("quantity_available"),
        "expires_at": rate.get("expires_at"),
        "loyalty_programme_required": rate.get("loyalty_programme_required"),
    }


def _stay_accommodation(acc: Dict[str, Any], with_rooms: bool = False) -> Dict[str, Any]:
    loc = acc.get("location") or {}
    out = {
        "id": acc.get("id"),
        "name": acc.get("name"),
        "description": acc.get("description"),
        "rating": acc.get("rating"),
        "review_score": acc.get("review_score"),
        "review_count": acc.get("review_count"),
        "photos": [p.get("url") for p in (acc.get("photos") or []) if p.get("url")][:12],
        "amenities": [a.get("description") or a.get("type") for a in acc.get("amenities") or []],
        "address": loc.get("address"),
        "coordinates": loc.get("geographic_coordinates"),
        "phone_number": acc.get("phone_number"),
        "email": acc.get("email"),
        "check_in_information": acc.get("check_in_information"),
        "key_collection": (acc.get("key_collection") or {}).get("instructions"),
    }
    if with_rooms:
        out["rooms"] = [
            {
                "name": r.get("name"),
                "beds": r.get("beds") or [],
                "photos": [p.get("url") for p in (r.get("photos") or []) if p.get("url")][:6],
                "rates": [_stay_rate(x) for x in r.get("rates") or []],
            }
            for r in acc.get("rooms") or []
        ]
    return out


def map_stay_search_result(r: Dict[str, Any]) -> Dict[str, Any]:
    """Search results carry a *from* price only; the final price comes from a quote."""
    return {
        "provider_ref": r.get("id"),
        "product_type": "stay",
        "search_result_id": r.get("id"),
        "accommodation": _stay_accommodation(r.get("accommodation") or {}),
        "check_in_date": r.get("check_in_date"),
        "check_out_date": r.get("check_out_date"),
        "expires_at": r.get("expires_at"),
        "from_price": {
            "kind": "from",
            "total": money(r.get("cheapest_rate_total_amount"), r.get("cheapest_rate_currency")),
            "due_at_accommodation": money(
                r.get("cheapest_rate_due_at_accommodation_amount"), r.get("cheapest_rate_due_at_accommodation_currency")
            ),
        },
    }


def map_stay_rates(result: Dict[str, Any]) -> Dict[str, Any]:
    out = map_stay_search_result(result)
    out["accommodation"] = _stay_accommodation(result.get("accommodation") or {}, with_rooms=True)
    return out


def map_stay_quote(q: Dict[str, Any]) -> Dict[str, Any]:
    cur = q.get("total_currency")
    acc = q.get("accommodation") or {}
    rate = next((x for room in acc.get("rooms") or [] for x in room.get("rates") or []), {})
    return {
        "kind": "quote",
        "quote_id": q.get("id"),
        "accommodation": _stay_accommodation(acc),
        "check_in_date": q.get("check_in_date"),
        "check_out_date": q.get("check_out_date"),
        "rooms": q.get("rooms"),
        "total": money(q.get("total_amount"), cur),
        "base": money(q.get("base_amount"), q.get("base_currency")),
        "tax": money(q.get("tax_amount"), q.get("tax_currency")),
        "fee": money(q.get("fee_amount"), q.get("fee_currency")),
        "due_at_accommodation": money(q.get("due_at_accommodation_amount"), q.get("due_at_accommodation_currency")),
        "deposit": money(q.get("deposit_amount"), q.get("deposit_currency")),
        "rate": _stay_rate(rate) if rate else None,
        "expires_at": rate.get("expires_at") if rate else None,
        "supported_loyalty_programme": q.get("supported_loyalty_programme"),
    }


# --- cars -------------------------------------------------------------------
def _car_location(loc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not loc:
        return None
    return {
        "name": loc.get("name"),
        "address": loc.get("address"),
        "phone_number": loc.get("phone_number"),
        "opening_hours": loc.get("opening_hours") or [],
        "coordinates": loc.get("geographic_coordinates"),
        "additional_information": [
            {"title": i.get("title"), "text": i.get("text")} for i in loc.get("additional_information") or []
        ],
        "access": loc.get("access"),
    }


def map_car_rate(r: Dict[str, Any]) -> Dict[str, Any]:
    car = r.get("car") or {}
    sup = r.get("supplier") or {}
    return {
        "provider_ref": r.get("id"),
        "product_type": "car",
        "car": {
            "name": car.get("name"),
            "code": car.get("code"),
            "category": car.get("category"),
            "type": car.get("type"),
            "transmission": car.get("transmission"),
            "fuel": car.get("fuel"),
            "air_conditioning": car.get("air_conditioning"),
            "max_passengers": car.get("max_passengers"),
            "baggage": car.get("baggage"),
            "image_url": ((car.get("images") or [{}])[0] or {}).get("url"),
        },
        "supplier": {"name": sup.get("name"), "logo_url": sup.get("logo_url")},
        "pickup_location": _car_location(r.get("pickup_location")),
        "dropoff_location": _car_location(r.get("dropoff_location")),
        "payment_type": r.get("payment_type"),
        "mileage": r.get("mileage"),
        "total": money(r.get("total_amount"), r.get("total_currency")),
        "base": money(r.get("base_amount"), r.get("base_currency")),
    }


def map_car_quote(q: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "kind": "quote",
        "quote_id": q.get("id"),
        "total": money(q.get("total_amount"), q.get("total_currency")),
        "base": money(q.get("base_amount"), q.get("base_currency")),
        "conditions": [{"title": c.get("title"), "text": c.get("text")} for c in q.get("conditions") or []],
        "charges": [
            {"description": c.get("description"), "amount": money(c.get("amount"), c.get("currency"))}
            for c in q.get("charges") or []
        ],
        "privacy_policies": q.get("privacy_policies") or [],
        "expires_at": q.get("expires_at"),
        "deposit": money(q.get("deposit_amount"), q.get("deposit_currency")),
        "payment_type": q.get("payment_type"),
        "mileage": q.get("mileage"),
    }


# --- durable booking normalisation -------------------------------------------
def _flight_title(order: Dict[str, Any]) -> str:
    slices = order.get("slices") or []
    if not slices:
        return "Flight"
    o = (slices[0].get("origin") or {}).get("iata_code")
    d = (slices[0].get("destination") or {}).get("iata_code")
    return f"Flight {o}→{d}" + (" (round trip)" if len(slices) > 1 else "")


def normalize_order(order: Dict[str, Any]) -> Dict[str, Any]:
    """Map a Duffel order to the columns of duffel_bookings."""
    slices = order.get("slices") or []
    mapped = [map_slice(s) for s in slices] if slices else []
    pay = order.get("payment_status") or {}
    docs = order.get("documents") or []
    cancelled = bool(order.get("cancelled_at"))
    if pay.get("paid_at"):
        payment_status = "paid"
    elif pay.get("awaiting_payment"):
        payment_status = "awaiting_payment"
    else:
        payment_status = "unknown"
    first_seg = slices[0]["segments"][0] if slices and slices[0].get("segments") else None
    last_seg = slices[-1]["segments"][-1] if slices and slices[-1].get("segments") else None
    conds = order.get("conditions") or {}
    return {
        "duffel_id": order.get("id"),
        "product_type": "flight",
        "title": _flight_title(order),
        "supplier_reference": order.get("booking_reference"),
        "booking_status": "cancelled" if cancelled else "confirmed",
        "payment_status": payment_status,
        "fulfillment_status": "ticketed" if any(d.get("type") == "electronic_ticket" for d in docs) else "not_ticketed",
        "payment_type": order.get("type"),
        "total_amount": to_decimal(order.get("total_amount")),
        "base_amount": to_decimal(order.get("base_amount")),
        "tax_amount": to_decimal(order.get("tax_amount")),
        "due_at_supplier_amount": None,
        "currency": order.get("total_currency"),
        "starts_at": local_to_utc(first_seg.get("departing_at"), (first_seg.get("origin") or {}).get("time_zone")) if first_seg else None,
        "ends_at": local_to_utc(last_seg.get("arriving_at"), (last_seg.get("destination") or {}).get("time_zone")) if last_seg else None,
        "payment_required_by": parse_dt(pay.get("payment_required_by")),
        "cancellable_until": None,
        "cancelled_at": parse_dt(order.get("cancelled_at")),
        "summary": {
            "slices": mapped,
            "booking_references": [
                {"reference": b.get("booking_reference"), "carrier": (b.get("carrier") or {}).get("name")}
                for b in order.get("booking_references") or []
            ],
            "documents": [{"type": d.get("type"), "unique_identifier": d.get("unique_identifier")} for d in docs],
            "available_actions": order.get("available_actions") or [],
            "airline_initiated_changes": order.get("airline_initiated_changes"),
            "synced_at": order.get("synced_at"),
            "owner": _carrier(order.get("owner")),
        },
        "conditions": {
            "change_before_departure": _condition(conds.get("change_before_departure")),
            "refund_before_departure": _condition(conds.get("refund_before_departure")),
        },
    }


def _tz_free_date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _active_status(raw: Optional[str]) -> str:
    """Duffel documents confirmed/cancelled; anything else (e.g. a not-yet-confirmed state) is surfaced as pending."""
    return "confirmed" if raw in (None, "confirmed") else "pending"


def normalize_stay_booking(b: Dict[str, Any]) -> Dict[str, Any]:
    acc = b.get("accommodation") or {}
    rate = next((x for room in acc.get("rooms") or [] for x in room.get("rates") or []), {})
    cancelled = b.get("status") == "cancelled" or bool(b.get("cancelled_at"))
    status = "cancelled" if cancelled else _active_status(b.get("status"))
    cur = rate.get("total_currency")
    ptype = rate.get("payment_type")
    return {
        "duffel_id": b.get("id"),
        "product_type": "stay",
        "title": acc.get("name") or "Hotel stay",
        "supplier_reference": b.get("reference"),
        "booking_status": status,
        "payment_status": "pay_at_supplier" if ptype == "pay_at_accommodation" else ("paid" if ptype else "unknown"),
        "fulfillment_status": "n/a",
        "payment_type": ptype,
        "total_amount": to_decimal(rate.get("total_amount")),
        "base_amount": to_decimal(rate.get("base_amount")),
        "tax_amount": to_decimal(rate.get("tax_amount")),
        "due_at_supplier_amount": to_decimal(rate.get("due_at_accommodation_amount")),
        "currency": cur,
        "starts_at": _tz_free_date(b.get("check_in_date")),
        "ends_at": _tz_free_date(b.get("check_out_date")),
        "payment_required_by": None,
        "cancellable_until": _cancellable_until(rate.get("cancellation_timeline")),
        "cancelled_at": parse_dt(b.get("cancelled_at")),
        "summary": {
            "accommodation": _stay_accommodation(acc),
            "room": next(({"name": r.get("name"), "beds": r.get("beds")} for r in acc.get("rooms") or []), None),
            "rate": _stay_rate(rate) if rate else None,
            "check_in_date": b.get("check_in_date"),
            "check_out_date": b.get("check_out_date"),
            "rooms": b.get("rooms"),
            "guest_types": b.get("guest_types"),
            "key_collection": (acc.get("key_collection") or {}).get("instructions"),
            "deposit": money(b.get("deposit_amount"), b.get("deposit_currency")),
        },
        "conditions": {
            "cancellation_timeline": _stay_rate(rate)["cancellation_timeline"] if rate else [],
            "items": _stay_rate(rate)["conditions"] if rate else [],
        },
    }


def _cancellable_until(timeline: Optional[List[Dict[str, Any]]]) -> Optional[datetime]:
    """Latest `before` instant of any entry that still refunds something."""
    best = None
    for t in timeline or []:
        amt = to_decimal(t.get("refund_amount"))
        dt = parse_dt(t.get("before"))
        if dt and amt is not None and amt > 0 and (best is None or dt > best):
            best = dt
    return best


def stay_refund_now(timeline: Optional[List[Dict[str, Any]]], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Indicative refund from the supplier's cancellation timeline: first window whose `before` is still ahead."""
    now = now or datetime.now(timezone.utc)
    entries = sorted(
        (t for t in timeline or [] if parse_dt(t.get("before"))), key=lambda t: parse_dt(t["before"])
    )
    for t in entries:
        if parse_dt(t["before"]) > now:
            return {"refund": money(t.get("refund_amount"), t.get("currency")), "window_ends": t["before"], "known": True}
    return {"refund": None, "window_ends": None, "known": bool(entries)}


def normalize_car_booking(b: Dict[str, Any]) -> Dict[str, Any]:
    car = b.get("car") or {}
    cancelled = b.get("status") == "cancelled" or bool(b.get("cancelled_at"))
    status = "cancelled" if cancelled else _active_status(b.get("status"))
    ptype = b.get("payment_type")

    def _dt(d, t):
        return parse_dt(f"{d}T{t}") if d and t else None

    pickup, dropoff = _dt(b.get("pickup_date"), b.get("pickup_time")), _dt(b.get("dropoff_date"), b.get("dropoff_time"))
    return {
        "duffel_id": b.get("id"),
        "product_type": "car",
        "title": f"{(b.get('supplier') or {}).get('name') or 'Car'} – {car.get('name') or car.get('category') or 'rental'}",
        "supplier_reference": b.get("reference"),
        "booking_status": status,
        "payment_status": {"prepaid": "paid", "postpaid": "pay_at_supplier", "guarantee": "guarantee"}.get(ptype, "unknown"),
        "fulfillment_status": "n/a",
        "payment_type": ptype,
        "total_amount": to_decimal(b.get("total_amount")),
        "base_amount": to_decimal(b.get("base_amount")),
        "tax_amount": None,
        "due_at_supplier_amount": to_decimal(b.get("total_amount")) if ptype == "postpaid" else None,
        "currency": b.get("total_currency"),
        "starts_at": pickup.replace(tzinfo=timezone.utc) if pickup else None,
        "ends_at": dropoff.replace(tzinfo=timezone.utc) if dropoff else None,
        "payment_required_by": None,
        "cancellable_until": None,
        "cancelled_at": parse_dt(b.get("cancelled_at")),
        "summary": {
            "car": map_car_rate({"car": car})["car"],
            "supplier": (b.get("supplier") or {}).get("name"),
            "pickup_location": _car_location(b.get("pickup_location")),
            "dropoff_location": _car_location(b.get("dropoff_location")),
            "pickup": {"date": b.get("pickup_date"), "time": b.get("pickup_time")},
            "dropoff": {"date": b.get("dropoff_date"), "time": b.get("dropoff_time")},
            "mileage": b.get("mileage"),
            "charges": b.get("charges") or [],
            "confirmed_at": b.get("confirmed_at"),
        },
        "conditions": {
            "items": [{"title": c.get("title"), "text": c.get("text")} for c in b.get("conditions") or []],
            "privacy_policies": b.get("privacy_policies") or [],
        },
    }
