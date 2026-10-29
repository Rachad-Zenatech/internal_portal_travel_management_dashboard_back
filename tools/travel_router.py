"""
Clean Travel Router.
Extracts hotel, car rental, train, and flight information directly from
Navan API bookings and database records without mock scraping, hardcoded links,
or fake fallback datasets.
"""
import asyncio
import base64
import json
import logging
from datetime import datetime, timezone, timedelta, date
from typing import Optional, List, Dict, Any, Union
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, HTTPException, status, Body, File, UploadFile, Form, Response
from pydantic import BaseModel
from postgresql_db.database import fetch_all, fetch_one, execute, get_pool
from services.travel.receipt_extractor import extract_receipt_data, ai_refine_receipt_data
from services.travel.currency_service import get_country_currencies_catalog
from models.travel.travel_models import TravelReceiptCreate
from services.travel.travel_service import (
    get_all_budgets,
    get_budget_detail,
    create_budget,
    add_budget_line_item,
    delete_budget,
    get_all_stipends,
    create_stipend,
    disburse_stipend,
    delete_stipend,
    get_all_coverages,
    create_coverage,
    delete_coverage,
    get_all_drone_gear,
    create_drone_gear,
    delete_drone_gear,
    get_all_special_luggage,
    create_special_luggage,
    delete_special_luggage,
    get_all_executives,
    create_executive,
    add_loyalty_program,
    get_realtime_budget_forecast,
    BudgetCreate,
    LineItemCreate,
    StipendCreate,
    SpecialCoverageCreate,
    DroneGearCreate,
    SpecialLuggageCreate,
    ExecutiveProfileCreate,
    LoyaltyProgramIn,
)
from services.navan.navan_service import get_all_trips_grouped, sync_navan_to_database, parse_flight_legs
from services.shared.airport_service import clean_car_location

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/travel", tags=["Travel Management Operations"])


# ---------------------------------------------------------------------------
# Helper: Extract Itemized Travel Details from Navan Booking Payload
# ---------------------------------------------------------------------------
def parse_booking_raw(raw_data: Any) -> Dict[str, Any]:
    if isinstance(raw_data, dict):
        return raw_data
    if isinstance(raw_data, str) and raw_data.strip():
        try:
            return json.loads(raw_data)
        except Exception:
            return {}
    return {}


def format_address(addr_obj: Any) -> Optional[str]:
    if isinstance(addr_obj, str):
        return addr_obj.strip() or None
    if isinstance(addr_obj, dict):
        parts = [
            addr_obj.get("address"),
            addr_obj.get("city"),
            addr_obj.get("state"),
            addr_obj.get("postalCode") or addr_obj.get("zip"),
            addr_obj.get("country"),
        ]
        res = ", ".join(filter(None, [str(p).strip() for p in parts if p]))
        return res or None
    return None


def extract_flight_record(r: Dict[str, Any]) -> Dict[str, Any]:
    raw = parse_booking_raw(r.get("raw_data"))
    segs = raw.get("segments") if isinstance(raw.get("segments"), list) else []
    f_seg = segs[0] if segs and isinstance(segs[0], dict) else {}
    l_seg = segs[-1] if segs and isinstance(segs[-1], dict) else f_seg
    d_seg = f_seg.get("departure") if isinstance(f_seg.get("departure"), dict) else {}
    a_seg = l_seg.get("arrival") if isinstance(l_seg.get("arrival"), dict) else {}

    flight_nos = [str(s.get("flightNumber")) for s in segs if isinstance(s, dict) and s.get("flightNumber")]
    flight_number = r.get("flight_number") or (", ".join(flight_nos) if flight_nos else None) or "No Flight information"

    airline = f_seg.get("providerName") or r.get("vendor") or "No Flight information"
    airline_code = r.get("airline_code") or f_seg.get("providerCode")
    cabin = r.get("cabin_class") or f_seg.get("cabin") or f_seg.get("cabinPurchased") or raw.get("cabin")

    dep_airport = r.get("departure_airport_code") or d_seg.get("airportCode") or (raw.get("origin") or {}).get("airportCode")
    arr_airport = r.get("arrival_airport_code") or a_seg.get("airportCode") or (raw.get("destination") or {}).get("airportCode")

    dep_time = f_seg.get("startLocalDateTime") or (r["start_date"].isoformat() if r.get("start_date") else None)
    arr_time = l_seg.get("endLocalDateTime") or (r["end_date"].isoformat() if r.get("end_date") else None)

    booking_amount = float(r.get("usd_grand_total") or r.get("grand_total") or 0.0)
    flt_legs = parse_flight_legs(raw, dict(r), booking_amount)

    return {
        "id": str(r.get("id") or r.get("uuid") or ""),
        "booking_id": r.get("booking_id"),
        "booking_type": "FLIGHT",
        "booking_status": r.get("booking_status"),
        "traveler_name": r.get("traveler_name"),
        "traveler_email": r.get("traveler_email"),
        "event_name": r.get("event_name") or r.get("trip_name"),
        "airline": airline,
        "airline_code": airline_code,
        "flight_number": flight_number,
        "cabin_class": cabin,
        "departure_airport": dep_airport,
        "arrival_airport": arr_airport,
        "origin": flt_legs["outbound"]["origin"] if flt_legs and flt_legs.get("outbound") else r.get("origin"),
        "destination": flt_legs["outbound"]["destination"] if flt_legs and flt_legs.get("outbound") else r.get("destination"),
        "departure_time": dep_time,
        "arrival_time": arr_time,
        "confirmation_number": r.get("confirmation_number"),
        "total_cost": flt_legs["flight_total_amount"],
        "flight_total_amount": flt_legs["flight_total_amount"],
        "departure_flight_amount": flt_legs["departure_flight_amount"],
        "return_flight_amount": flt_legs["return_flight_amount"],
        "is_round_trip": flt_legs["is_round_trip"],
        "route_type": flt_legs["route_type"],
        "outbound": flt_legs["outbound"],
        "return_leg": flt_legs["return_leg"],
        "parent_booking_uuid": flt_legs["parent_booking_uuid"],
        "currency": "USD",
        "segments": segs,
    }


def extract_hotel_record(r: Dict[str, Any]) -> Dict[str, Any]:
    raw = parse_booking_raw(r.get("raw_data"))
    segs = raw.get("segments") if isinstance(raw.get("segments"), list) else []
    f_seg = segs[0] if segs and isinstance(segs[0], dict) else {}
    l_seg = segs[-1] if segs and isinstance(segs[-1], dict) else f_seg
    d_seg = f_seg.get("departure") if isinstance(f_seg.get("departure"), dict) else {}

    hotel_name = r.get("vendor") or raw.get("hotelName") or "No Hotel information"
    hotel_addr = r.get("hotel_address") or format_address(d_seg) or format_address(raw.get("address")) or "No Hotel information"
    hotel_city = r.get("hotel_city_name") or d_seg.get("city") or (raw.get("destination") or {}).get("city")
    room_name = r.get("hotel_room_name") or raw.get("roomName") or "No Hotel information"

    check_in = f_seg.get("startLocalDateTime") or (r["start_date"].isoformat() if r.get("start_date") else None)
    check_out = l_seg.get("endLocalDateTime") or (r["end_date"].isoformat() if r.get("end_date") else None)

    return {
        "id": str(r.get("id") or r.get("uuid") or ""),
        "booking_id": r.get("booking_id"),
        "booking_type": "HOTEL",
        "booking_status": r.get("booking_status"),
        "traveler_name": r.get("traveler_name"),
        "traveler_email": r.get("traveler_email"),
        "event_name": r.get("event_name") or r.get("trip_name"),
        "hotel_name": hotel_name,
        "room_name": room_name,
        "hotel_address": hotel_addr,
        "city": hotel_city,
        "check_in_date": check_in,
        "check_out_date": check_out,
        "confirmation_number": r.get("confirmation_number"),
        "resort_fee": float(raw.get("resortFee") or 0.0),
        "total_cost": float(r.get("usd_grand_total") or r.get("grand_total") or 0.0),
        "currency": "USD",
    }


def extract_car_record(r: Dict[str, Any]) -> Dict[str, Any]:
    raw = parse_booking_raw(r.get("raw_data"))
    segs = raw.get("segments") if isinstance(raw.get("segments"), list) else []
    f_seg = segs[0] if segs and isinstance(segs[0], dict) else {}
    l_seg = segs[-1] if segs and isinstance(segs[-1], dict) else f_seg
    d_seg = f_seg.get("departure") if isinstance(f_seg.get("departure"), dict) else {}
    a_seg = l_seg.get("arrival") if isinstance(l_seg.get("arrival"), dict) else {}

    spend = float(r.get("usd_grand_total") or r.get("grand_total") or 0.0)
    status_str = str(r.get("booking_status") or "").upper()
    is_cancelled = status_str in ("CANCELED", "CANCELLED", "VOIDED")
    conf_num = r.get("confirmation_number") or r.get("booking_id")

    # Payment Not Made validation
    is_unpaid = bool(conf_num) and (
        spend <= 0.0
        or is_cancelled
        or r.get("vehicle_name") == "Payment Not Made - No Car Information yet"
        or r.get("rental_company_name") == "Payment Not Made - No Car Information yet"
    )

    if is_unpaid:
        msg = "Payment Not Made - No Car Information yet"
        vendor = msg
        rental_company = msg
        vehicle_name = None
        car_description = None
    else:
        vendor = r.get("vendor") or raw.get("rentalCompanyName") or "No Vehicles information"
        rental_company = r.get("rental_company_name") or vendor or "No Vehicles information"
        vehicle_name = None
        car_description = None

    # Extract car_uuid and trip_uuid directly from Navan payload
    car_uuid = raw.get("uuid") or str(r.get("uuid") or r.get("id") or "")
    if not car_uuid:
        for cf in (raw.get("customFields") or []):
            if isinstance(cf, dict) and cf.get("name") == "car_booking_uuid":
                car_uuid = cf.get("value")
    t_uuids = raw.get("tripUuids")
    trip_uuid = t_uuids[0] if isinstance(t_uuids, list) and t_uuids else (raw.get("tripUuid") or r.get("trip_uuid"))

    pickup_time = f_seg.get("startLocalDateTime") or (r["start_date"].isoformat() if r.get("start_date") else None)
    drop_off_time = l_seg.get("endLocalDateTime") or (r["end_date"].isoformat() if r.get("end_date") else None)

    d_addr = d_seg.get("address") or r.get("departure_address")
    d_code = d_seg.get("airportCode")
    orig_val = r.get("origin")
    pickup_loc = clean_car_location(d_addr, d_code, orig_val)

    a_addr = a_seg.get("address") or r.get("arrival_address")
    a_code = a_seg.get("airportCode")
    dest_val = r.get("destination")
    dropoff_loc = clean_car_location(a_addr, a_code, dest_val) or pickup_loc

    return {
        "id": str(r.get("id") or r.get("uuid") or ""),
        "booking_id": r.get("booking_id"),
        "booking_type": "CAR",
        "booking_status": r.get("booking_status"),
        "traveler_name": r.get("traveler_name"),
        "traveler_email": r.get("traveler_email"),
        "event_name": r.get("event_name") or r.get("trip_name"),
        "vendor": vendor,
        "rental_company": rental_company,
        "category": raw.get("carType") or r.get("category") or "Full-Size",
        "vehicle_name": vehicle_name,
        "car_description": car_description,
        "car_type": raw.get("carType"),
        "car_image_url": raw.get("carImageUrl") or r.get("car_image_url"),
        "num_passengers": raw.get("numPassengers") or r.get("passengers_count"),
        "num_bags": raw.get("numBags") or r.get("bags_count"),
        "car_uuid": str(car_uuid) if car_uuid else None,
        "trip_uuid": str(trip_uuid) if trip_uuid else None,
        "pickup_location": pickup_loc,
        "dropoff_location": dropoff_loc,
        "pickup_time": pickup_time,
        "drop_off_time": drop_off_time,
        "confirmation_number": conf_num,
        "is_unpaid": is_unpaid,
        "total_cost": spend if not is_cancelled else 0.0,
        "currency": "USD",
    }


def extract_train_record(r: Dict[str, Any]) -> Dict[str, Any]:
    raw = parse_booking_raw(r.get("raw_data"))
    segs = raw.get("segments") if isinstance(raw.get("segments"), list) else []
    f_seg = segs[0] if segs and isinstance(segs[0], dict) else {}
    l_seg = segs[-1] if segs and isinstance(segs[-1], dict) else f_seg
    d_seg = f_seg.get("departure") if isinstance(f_seg.get("departure"), dict) else {}
    a_seg = l_seg.get("arrival") if isinstance(l_seg.get("arrival"), dict) else {}

    train_nos = [str(s.get("flightNumber") or s.get("trainNumber")) for s in segs if isinstance(s, dict) and (s.get("flightNumber") or s.get("trainNumber"))]
    train_number = r.get("flight_number") or (", ".join(train_nos) if train_nos else None) or "No Train information"
    operator = f_seg.get("providerName") or r.get("vendor") or "No Train information"

    dep_time = f_seg.get("startLocalDateTime") or (r["start_date"].isoformat() if r.get("start_date") else None)
    arr_time = l_seg.get("endLocalDateTime") or (r["end_date"].isoformat() if r.get("end_date") else None)

    return {
        "id": str(r.get("id") or r.get("uuid") or ""),
        "booking_id": r.get("booking_id"),
        "booking_type": "RAIL",
        "booking_status": r.get("booking_status"),
        "traveler_name": r.get("traveler_name"),
        "traveler_email": r.get("traveler_email"),
        "event_name": r.get("event_name") or r.get("trip_name"),
        "rail_carrier": operator,
        "train_number": train_number,
        "origin_station": d_seg.get("address") or d_seg.get("city") or r.get("origin"),
        "destination_station": a_seg.get("address") or a_seg.get("city") or r.get("destination"),
        "departure_time": dep_time,
        "arrival_time": arr_time,
        "confirmation_number": r.get("confirmation_number"),
        "total_cost": float(r.get("usd_grand_total") or r.get("grand_total") or 0.0),
        "currency": "USD",
    }


# ---------------------------------------------------------------------------
# 1. Trips / Events Accordion (Primary Navan Grouped View)
# ---------------------------------------------------------------------------
@router.get("/all-trips")
@router.get("/trips-events")
@router.get("/trips/all")
@router.get("/events")
@router.get("/group-travel/list")
@router.get("/group-travel")
async def all_trips_grouped():
    """
    Returns genuine Navan bookings grouped by event name with full itemized
    hotel, car rental, flight, and train details for every traveler.
    """
    return await get_all_trips_grouped()


@router.get("/events/{event_id}")
async def get_single_event(event_id: UUID):
    """Retrieves an individual event and its verified Navan attendee roster."""
    ev = await fetch_one("SELECT * FROM travel_events WHERE id = $1", event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Event not found")
    ev_dict = dict(ev)
    attendees = await fetch_all(
        "SELECT * FROM event_attendees WHERE event_id = $1 ORDER BY attendee_name ASC",
        event_id,
    )
    ev_dict["roster"] = [dict(a) for a in attendees]
    return ev_dict


# ---------------------------------------------------------------------------
# 2. Genuine Travel Categories: Flights, Hotels, Cars, Trains
# ---------------------------------------------------------------------------
@router.get("/flights")
async def list_genuine_flights(
    traveler_email: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
):
    """Returns genuine flight bookings extracted directly from Navan API records."""
    where_parts = ["booking_type = 'FLIGHT'"]
    params: List[Any] = []
    if isinstance(traveler_email, str) and traveler_email:
        params.append(traveler_email.lower())
        where_parts.append(f"LOWER(traveler_email) = ${len(params)}")
    if isinstance(status_filter, str) and status_filter and status_filter.upper() != "ALL":
        params.append(status_filter.upper())
        where_parts.append(f"booking_status = ${len(params)}")

    params.append(limit)
    rows = await fetch_all(f"""
        SELECT * FROM navan_bookings
        WHERE {" AND ".join(where_parts)}
        ORDER BY start_date DESC NULLS LAST
        LIMIT ${len(params)}
    """, *params)

    return [extract_flight_record(dict(r)) for r in rows]


@router.get("/hotels")
async def list_genuine_hotels(
    traveler_email: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
):
    """Returns genuine hotel bookings extracted directly from Navan API records."""
    where_parts = ["booking_type = 'HOTEL'"]
    params: List[Any] = []
    if isinstance(traveler_email, str) and traveler_email:
        params.append(traveler_email.lower())
        where_parts.append(f"LOWER(traveler_email) = ${len(params)}")
    if isinstance(status_filter, str) and status_filter and status_filter.upper() != "ALL":
        params.append(status_filter.upper())
        where_parts.append(f"booking_status = ${len(params)}")

    params.append(limit)
    rows = await fetch_all(f"""
        SELECT * FROM navan_bookings
        WHERE {" AND ".join(where_parts)}
        ORDER BY start_date DESC NULLS LAST
        LIMIT ${len(params)}
    """, *params)

    return [extract_hotel_record(dict(r)) for r in rows]


@router.get("/car-rentals")
@router.get("/vehicles")
async def list_genuine_car_rentals(
    traveler_email: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
):
    """
    Returns genuine car rentals extracted directly from Navan API records.
    Validates confirmation numbers and applies 'Payment Not Made - No Car Information yet'
    when unpaid.
    """
    where_parts = ["booking_type = 'CAR'"]
    params: List[Any] = []
    if isinstance(traveler_email, str) and traveler_email:
        params.append(traveler_email.lower())
        where_parts.append(f"LOWER(traveler_email) = ${len(params)}")
    if isinstance(status_filter, str) and status_filter and status_filter.upper() != "ALL":
        params.append(status_filter.upper())
        where_parts.append(f"booking_status = ${len(params)}")

    params.append(limit)
    rows = await fetch_all(f"""
        SELECT * FROM navan_bookings
        WHERE {" AND ".join(where_parts)}
        ORDER BY start_date DESC NULLS LAST
        LIMIT ${len(params)}
    """, *params)

    return [extract_car_record(dict(r)) for r in rows]


@router.get("/trains")
async def list_genuine_trains(
    traveler_email: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
):
    """Returns genuine train / rail bookings extracted directly from Navan API records."""
    where_parts = ["booking_type IN ('RAIL', 'TRAIN')"]
    params: List[Any] = []
    if isinstance(traveler_email, str) and traveler_email:
        params.append(traveler_email.lower())
        where_parts.append(f"LOWER(traveler_email) = ${len(params)}")

    params.append(limit)
    rows = await fetch_all(f"""
        SELECT * FROM navan_bookings
        WHERE {" AND ".join(where_parts)}
        ORDER BY start_date DESC NULLS LAST
        LIMIT ${len(params)}
    """, *params)

    return [extract_train_record(dict(r)) for r in rows]


# ---------------------------------------------------------------------------
# 3. Generic Bookings Query & Weekly Traveler Matrix
# ---------------------------------------------------------------------------
@router.get("/bookings")
async def list_all_bookings(
    booking_type: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    traveler_email: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """
    Unified bookings endpoint returning structured, genuine records
    parsed directly from Navan API bookings.
    """
    where_parts = ["1=1"]
    params: List[Any] = []

    if isinstance(booking_type, str) and booking_type and booking_type.upper() != "ALL":
        params.append(booking_type.upper())
        where_parts.append(f"booking_type = ${len(params)}")

    if isinstance(status, str) and status and status.upper() != "ALL":
        params.append(status.upper())
        where_parts.append(f"booking_status = ${len(params)}")

    if isinstance(traveler_email, str) and traveler_email:
        params.append(traveler_email.lower())
        where_parts.append(f"LOWER(traveler_email) = ${len(params)}")

    if isinstance(search, str) and search:
        s_term = f"%{search}%"
        params.append(s_term)
        idx = len(params)
        where_parts.append(f"(traveler_name ILIKE ${idx} OR vendor ILIKE ${idx} OR event_name ILIKE ${idx} OR trip_name ILIKE ${idx})")

    params.extend([limit, offset])
    query = f"""
        SELECT * FROM navan_bookings
        WHERE {" AND ".join(where_parts)}
        ORDER BY start_date DESC NULLS LAST
        LIMIT ${len(params) - 1} OFFSET ${len(params)}
    """
    rows = await fetch_all(query, *params)

    results = []
    for r in rows:
        b_dict = dict(r)
        b_type = (b_dict.get("booking_type") or "").upper()
        if b_type == "FLIGHT":
            results.append(extract_flight_record(b_dict))
        elif b_type == "HOTEL":
            results.append(extract_hotel_record(b_dict))
        elif b_type == "CAR":
            results.append(extract_car_record(b_dict))
        elif b_type in ("RAIL", "TRAIN"):
            results.append(extract_train_record(b_dict))
        else:
            results.append(extract_flight_record(b_dict))

    return results


@router.get("/roster/weekly")
async def get_weekly_travel_roster():
    """
    Returns weekly traveler matrix built directly from verified active Navan bookings.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT * FROM navan_bookings
            WHERE booking_status IN ('CONFIRMED', 'TICKETED')
              AND (end_date IS NULL OR end_date >= CURRENT_DATE - INTERVAL '7 days')
            ORDER BY start_date ASC
        """)

        roster_by_email: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            email = (d.get("traveler_email") or "").strip().lower()
            name = d.get("traveler_name") or "Corporate Traveler"
            key = email or name.lower()

            if key not in roster_by_email:
                roster_by_email[key] = {
                    "traveler_name": name,
                    "traveler_email": email,
                    "active_trips_count": 0,
                    "total_spend": 0.0,
                    "current_event": d.get("event_name") or d.get("trip_name"),
                    "flights": [],
                    "hotels": [],
                    "cars": [],
                }

            entry = roster_by_email[key]
            entry["active_trips_count"] += 1

            b_type = (d.get("booking_type") or "").upper()
            spend_val = float(d.get("usd_grand_total") or 0.0)
            if b_type == "FLIGHT":
                flt_record = extract_flight_record(d)
                entry["flights"].append(flt_record)
                spend_val = float(flt_record.get("flight_total_amount") or spend_val)
            elif b_type == "HOTEL":
                entry["hotels"].append(extract_hotel_record(d))
            elif b_type == "CAR":
                entry["cars"].append(extract_car_record(d))

            entry["total_spend"] = round(entry["total_spend"] + spend_val, 2)

        return list(roster_by_email.values())


# ---------------------------------------------------------------------------
# 4. Dashboard Summary (100% Dynamically Aggregated)
# ---------------------------------------------------------------------------
@router.get("/dashboard/summary")
async def dashboard_summary():
    """
    Returns dynamic high-level statistics calculated 100% from genuine Navan bookings
    and active travel operations without mock or hardcoded numbers.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        # 1. Total bookings & spend by type
        stats_rows = await conn.fetch("""
            SELECT booking_type,
                   COUNT(*) as booking_count,
                   SUM(usd_grand_total) FILTER (WHERE booking_status IN ('CONFIRMED', 'TICKETED')) as active_spend
            FROM navan_bookings
            GROUP BY booking_type
        """)

        by_type: Dict[str, Dict[str, Any]] = {}
        total_bookings = 0
        total_spend = 0.0

        for sr in stats_rows:
            bt = (sr["booking_type"] or "OTHER").upper()
            cnt = int(sr["booking_count"] or 0)
            spd = float(sr["active_spend"] or 0.0)
            by_type[bt] = {"count": cnt, "spend": round(spd, 2)}
            total_bookings += cnt
            total_spend += spd

        # 2. Distinct travelers
        t_row = await conn.fetchrow("""
            SELECT COUNT(DISTINCT LOWER(traveler_email)) as traveler_count
            FROM navan_bookings
            WHERE traveler_email IS NOT NULL AND traveler_email != ''
        """)
        travelers_count = int(t_row["traveler_count"] or 0) if t_row else 0

        # 3. Active Events & Attendees
        e_row = await conn.fetchrow("""
            SELECT COUNT(*) as event_count,
                   (SELECT COUNT(DISTINCT attendee_email) FROM event_attendees) as attendees_count
            FROM travel_events
        """)
        events_count = int(e_row["event_count"] or 0) if e_row else 0
        attendees_count = int(e_row["attendees_count"] or 0) if e_row else 0

        # Recent events for Dashboard widget
        recent_events_rows = await conn.fetch("""
            SELECT id, title, event_type, location, start_date, end_date, status
            FROM travel_events
            ORDER BY start_date DESC NULLS LAST
            LIMIT 5
        """)
        recent_events = [
            {
                "id": str(r["id"]),
                "title": r["title"],
                "event_type": r.get("event_type") or "group_travel",
                "location": r.get("location") or "Corporate Travel",
                "start_date": r["start_date"].isoformat() if r.get("start_date") else "",
                "end_date": r["end_date"].isoformat() if r.get("end_date") else "",
                "status": r.get("status") or "confirmed",
            }
            for r in recent_events_rows
        ]

        # 4. Budget summary
        b_row = await conn.fetchrow("""
            SELECT COALESCE(SUM(total_allocated), 0) as allocated,
                   COALESCE(SUM(total_spent), 0) as spent
            FROM travel_budgets
        """)
        allocated = float(b_row["allocated"] or 0.0) if b_row else 0.0
        spent = float(b_row["spent"] or 0.0) if b_row else 0.0

        # 5. Stipends summary
        s_row = await conn.fetchrow("""
            SELECT COUNT(*) as total_recipients,
                   COALESCE(SUM(total_amount), 0) as total_amount,
                   COUNT(*) FILTER (WHERE status = 'disbursed') as disbursed_count
            FROM traveler_stipends
        """)
        stipends_summary = {
            "total_recipients": int(s_row["total_recipients"] or 0) if s_row else 0,
            "total_amount": float(s_row["total_amount"] or 0.0) if s_row else 0.0,
            "disbursed_count": int(s_row["disbursed_count"] or 0) if s_row else 0,
        }

        # 6. Drone Combat Gear summary
        g_row = await conn.fetchrow("""
            SELECT COALESCE(SUM(quantity), 0) as total_gear_units,
                   COALESCE(SUM(quantity) FILTER (WHERE combat_readiness_status = 'combat_ready'), 0) as combat_ready,
                   COALESCE(SUM(quantity) FILTER (WHERE is_hazmat_battery = TRUE OR gear_category = 'lipo_battery'), 0) as lipo_packs
            FROM drone_combat_gear
        """)
        gear_summary = {
            "total_gear_units": int(g_row["total_gear_units"] or 0) if g_row else 0,
            "combat_ready": int(g_row["combat_ready"] or 0) if g_row else 0,
            "lipo_packs": int(g_row["lipo_packs"] or 0) if g_row else 0,
        }

        # 7. Special Luggage summary
        l_row = await conn.fetchrow("""
            SELECT COUNT(*) as cases_count,
                   COALESCE(SUM(gross_weight_kg), 0) as total_weight_kg,
                   COALESCE(SUM(excess_baggage_fee), 0) as excess_baggage_fees
            FROM special_luggage_manifests
        """)
        luggage_summary = {
            "cases_count": int(l_row["cases_count"] or 0) if l_row else 0,
            "total_weight_kg": float(l_row["total_weight_kg"] or 0.0) if l_row else 0.0,
            "excess_baggage_fees": float(l_row["excess_baggage_fees"] or 0.0) if l_row else 0.0,
        }

        # 8. Special Coverage summary
        c_row = await conn.fetchrow("""
            SELECT COUNT(*) FILTER (WHERE status = 'active') as active_policies,
                   COALESCE(SUM(coverage_limit), 0) as total_coverage_limit,
                   COALESCE(SUM(premium_paid), 0) as total_premium
            FROM travel_special_coverages
        """)
        coverage_summary = {
            "active_policies": int(c_row["active_policies"] or 0) if c_row else 0,
            "total_coverage_limit": float(c_row["total_coverage_limit"] or 0.0) if c_row else 0.0,
            "total_premium": float(c_row["total_premium"] or 0.0) if c_row else 0.0,
        }

        return {
            "events": {
                "total": events_count,
                "attendees": attendees_count or travelers_count,
                "recent": recent_events,
            },
            "budget": {
                "allocated": allocated,
                "spent": spent,
                "remaining": round(allocated - spent, 2),
            },
            "stipends": stipends_summary,
            "drone_combat_gear": gear_summary,
            "special_luggage": luggage_summary,
            "special_coverage": coverage_summary,
            "total_bookings": total_bookings,
            "total_spend": round(total_spend, 2),
            "distinct_travelers": travelers_count,
            "events_count": events_count,
            "categories": {
                "flights": by_type.get("FLIGHT", {"count": 0, "spend": 0.0}),
                "hotels": by_type.get("HOTEL", {"count": 0, "spend": 0.0}),
                "car_rentals": by_type.get("CAR", {"count": 0, "spend": 0.0}),
                "trains": by_type.get("RAIL", {"count": 0, "spend": 0.0}),
            },
            "source": "live_navan_api_and_database",
        }


# ---------------------------------------------------------------------------
# 5. Navan Real-Time Synchronization Trigger
# ---------------------------------------------------------------------------
@router.post("/navan/sync")
async def trigger_navan_sync(
    payload: Optional[Dict[str, Any]] = Body(None),
    trip_uuid: Optional[str] = Query(None),
    date_filter_type: Optional[str] = Query(None),
    from_date: Optional[Union[int, str]] = Query(None),
    to_date: Optional[Union[int, str]] = Query(None),
    start_date_from: Optional[Union[int, str]] = Query(None),
    start_date_to: Optional[Union[int, str]] = Query(None),
    created_from: Optional[Union[int, str]] = Query(None),
    created_to: Optional[Union[int, str]] = Query(None),
):
    """Triggers live synchronization of Navan bookings and expenses into the database."""
    try:
        p = payload if isinstance(payload, dict) else {}
        t_uuid = p.get("trip_uuid") or trip_uuid
        d_type = p.get("date_filter_type") or date_filter_type
        f_date = p.get("from_date") if p.get("from_date") is not None else from_date
        t_date = p.get("to_date") if p.get("to_date") is not None else to_date
        s_from = p.get("start_date_from") if p.get("start_date_from") is not None else start_date_from
        s_to = p.get("start_date_to") if p.get("start_date_to") is not None else start_date_to
        c_from = p.get("created_from") if p.get("created_from") is not None else created_from
        c_to = p.get("created_to") if p.get("created_to") is not None else created_to

        res = await sync_navan_to_database(
            trip_uuid=t_uuid,
            date_filter_type=d_type,
            from_date=f_date,
            to_date=t_date,
            start_date_from=s_from,
            start_date_to=s_to,
            created_from=c_from,
            created_to=c_to,
        )
        return res
    except Exception as e:
        logger.exception("Navan sync error: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to synchronize with Navan API: {str(e)}",
        )


# ---------------------------------------------------------------------------
# 6. Travel Operations: Budgets
# ---------------------------------------------------------------------------
@router.get("/budgets")
async def list_budgets():
    return await get_all_budgets()


@router.get("/budgets/realtime-forecast")
async def budget_forecast():
    return await get_realtime_budget_forecast()


@router.get("/budgets/{budget_id}")
async def fetch_budget(budget_id: UUID):
    res = await get_budget_detail(budget_id)
    if not res:
        raise HTTPException(status_code=404, detail="Budget not found")
    return res


@router.post("/budgets", status_code=status.HTTP_201_CREATED)
async def make_budget(payload: BudgetCreate):
    return await create_budget(payload)


@router.post("/budgets/{budget_id}/line-items", status_code=status.HTTP_201_CREATED)
async def add_line_item(budget_id: UUID, payload: LineItemCreate):
    return await add_budget_line_item(budget_id, payload)


@router.delete("/budgets/{budget_id}/line-items/{item_id}")
@router.delete("/budget-line-items/{item_id}")
async def remove_line_item(item_id: UUID, budget_id: Optional[UUID] = None):
    await execute("DELETE FROM budget_line_items WHERE id = $1", item_id)
    return {"deleted": True, "item_id": str(item_id)}


@router.delete("/budgets/{budget_id}")
async def remove_budget(budget_id: UUID):
    await delete_budget(budget_id)
    return {"deleted": True, "budget_id": str(budget_id)}


# ---------------------------------------------------------------------------
# 7. Travel Operations: Stipends
# ---------------------------------------------------------------------------
@router.get("/stipends")
async def list_stipends():
    return await get_all_stipends()


@router.get("/stipends/events")
async def list_stipend_events():
    """Events with their attendee rosters and any stipend already assigned to each attendee."""
    events = await fetch_all("""
        SELECT id, title, location, start_date, end_date, status
        FROM travel_events
        ORDER BY start_date DESC
    """)
    if not events:
        return {"total": 0, "events": []}
    event_ids = [e["id"] for e in events]
    attendees = await fetch_all("""
        SELECT event_id, id, attendee_name, attendee_email, role_in_event
        FROM event_attendees
        WHERE event_id = ANY($1::uuid[])
        ORDER BY attendee_name ASC
    """, event_ids)
    stipends = await fetch_all("""
        SELECT id, event_id, recipient_email, daily_rate, total_days, total_amount, currency, status
        FROM traveler_stipends
        WHERE event_id = ANY($1::uuid[])
    """, event_ids)
    stipend_by_key = {(s["event_id"], (s["recipient_email"] or "").lower()): s for s in stipends}
    rosters: dict = {}
    for a in attendees:
        s = stipend_by_key.get((a["event_id"], (a["attendee_email"] or "").lower()))
        rosters.setdefault(a["event_id"], []).append({
            "attendee_id": str(a["id"]),
            "name": a["attendee_name"],
            "email": a["attendee_email"],
            "role": a["role_in_event"],
            "stipend": {
                "id": str(s["id"]),
                "daily_rate": float(s["daily_rate"]),
                "total_days": s["total_days"],
                "total_amount": float(s["total_amount"]),
                "currency": s["currency"],
                "status": s["status"],
            } if s else None,
        })
    results = [{
        "id": str(e["id"]),
        "title": e["title"],
        "location": e["location"],
        "start_date": e["start_date"].isoformat() if e["start_date"] else None,
        "end_date": e["end_date"].isoformat() if e["end_date"] else None,
        "status": e["status"],
        "roster": rosters.get(e["id"], []),
    } for e in events]
    return {"total": len(results), "events": results}


@router.post("/stipends", status_code=status.HTTP_201_CREATED)
@router.post("/stipends/custom", status_code=status.HTTP_201_CREATED)
async def make_stipend(payload: StipendCreate):
    return await create_stipend(payload)


@router.put("/stipends/{stipend_id}/disburse")
async def disburse_stipend_route(stipend_id: UUID):
    return await disburse_stipend(stipend_id)


@router.delete("/stipends/{stipend_id}")
async def remove_stipend(stipend_id: UUID):
    await delete_stipend(stipend_id)
    return {"deleted": True, "stipend_id": str(stipend_id)}


# ---------------------------------------------------------------------------
# 8. Travel Operations: Drone Gear & Special Cargo
# ---------------------------------------------------------------------------
@router.get("/special-coverages")
async def list_coverages():
    return await get_all_coverages()


@router.post("/special-coverages", status_code=status.HTTP_201_CREATED)
async def make_coverage(payload: SpecialCoverageCreate):
    return await create_coverage(payload)


@router.delete("/special-coverages/{coverage_id}")
async def remove_coverage(coverage_id: UUID):
    await delete_coverage(coverage_id)
    return {"deleted": True, "coverage_id": str(coverage_id)}


@router.get("/drone-gear")
async def list_drone_gear():
    return await get_all_drone_gear()


@router.post("/drone-gear", status_code=status.HTTP_201_CREATED)
async def make_drone_gear(payload: DroneGearCreate):
    return await create_drone_gear(payload)


@router.delete("/drone-gear/{gear_id}")
async def remove_drone_gear(gear_id: UUID):
    await delete_drone_gear(gear_id)
    return {"deleted": True, "gear_id": str(gear_id)}


@router.get("/special-luggage")
async def list_luggage():
    return await get_all_special_luggage()


@router.post("/special-luggage", status_code=status.HTTP_201_CREATED)
async def make_luggage(payload: SpecialLuggageCreate):
    return await create_special_luggage(payload)


@router.delete("/special-luggage/{luggage_id}")
async def remove_luggage(luggage_id: UUID):
    await delete_special_luggage(luggage_id)
    return {"deleted": True, "luggage_id": str(luggage_id)}


# ---------------------------------------------------------------------------
# 9. Executives
# ---------------------------------------------------------------------------
@router.get("/executives")
async def list_executives():
    return await get_all_executives()


@router.post("/executives", status_code=status.HTTP_201_CREATED)
async def make_executive(payload: ExecutiveProfileCreate):
    return await create_executive(payload)


@router.post("/executives/{executive_id}/loyalty", status_code=status.HTTP_201_CREATED)
async def make_loyalty_program(executive_id: UUID, payload: LoyaltyProgramIn):
    return await add_loyalty_program(executive_id, payload)


# ---------------------------------------------------------------------------
# 10. Receipts & Expenses (with AI OCR Extraction)
# ---------------------------------------------------------------------------
async def _resolve_valid_event_uuid(raw_event_id: Any) -> Optional[UUID]:
    """Resolves a raw event_id (UUID, Navan event ID, or event title) to a valid travel_events.id UUID."""
    if not raw_event_id or hasattr(raw_event_id, "default"):
        return None
    s = str(raw_event_id).strip()
    if s in ("", "all", "None", "undefined", "null"):
        return None
    try:
        candidate = UUID(s)
        row = await fetch_one("SELECT id FROM travel_events WHERE id = $1", candidate)
        if row:
            return candidate
    except (ValueError, TypeError):
        pass

    row = await fetch_one(
        "SELECT id FROM travel_events WHERE LOWER(title) = LOWER($1) OR navan_event_id = $1 LIMIT 1",
        s,
    )
    if row and row.get("id"):
        return row["id"]
    return None


@router.post("/receipts/upload-extract")
async def upload_and_extract_receipt(
    file: UploadFile = File(...),
    event_id: Optional[str] = Form(None),
    user_hint: Optional[str] = Form(None),
):
    """
    Accepts an uploaded receipt file (image/jpeg, png, pdf) and uses AI / multimodal OCR
    to automatically extract merchant, date, amounts, tax, tip, category, line items, and payment method.
    """
    try:
        file_bytes = await file.read()
        extracted = await extract_receipt_data(
            file_bytes=file_bytes,
            filename=file.filename or "receipt.jpg",
            content_type=file.content_type,
            user_hint=user_hint,
        )
        if event_id and event_id not in ("all", "undefined", "None", ""):
            extracted["event_id"] = event_id
        return extracted
    except Exception as e:
        logger.exception("Error extracting receipt: %s", e)
        raise HTTPException(status_code=500, detail=f"Failed to process receipt: {str(e)}")


@router.post("/receipts/batch-upload")
@router.post("/receipts/batch-upload-extract")
async def batch_upload_and_extract_receipts(
    files: List[UploadFile] = File(...),
    event_id: Optional[str] = Form(None),
    user_email: Optional[str] = Form(None),
    user_name: Optional[str] = Form(None),
    user_hint: Optional[str] = Form(None),
    auto_save_draft: bool = Form(True),
):
    """
    Accepts multiple uploaded receipt files (images/PDFs), extracts metadata concurrently using AI vision,
    and automatically saves them into the travel_receipts table with status='draft'.
    """
    if not files:
        raise HTTPException(status_code=400, detail="No files provided for batch upload.")

    clean_event_id = await _resolve_valid_event_uuid(event_id)

    default_email = str(user_email).strip() if user_email else "alex.rivera@zenatech.com"
    default_name = str(user_name).strip() if user_name else "Alex Rivera"

    sem = asyncio.Semaphore(3)
    successful_items = []
    errors = []

    async def _process_single(upload: UploadFile):
        async with sem:
            filename = upload.filename or "receipt.jpg"
            try:
                file_bytes = await upload.read()
                extracted = await extract_receipt_data(
                    file_bytes=file_bytes,
                    filename=filename,
                    content_type=upload.content_type,
                    user_hint=user_hint,
                )
                if clean_event_id:
                    extracted["event_id"] = str(clean_event_id)

                if auto_save_draft:
                    r_id = uuid4()
                    exchange_rate = float(extracted.get("exchange_rate", 1.0) or 1.0)
                    total_amount = float(extracted.get("total_amount", 0.0) or 0.0)
                    amount_cad = float(extracted.get("amount_cad") or round(total_amount * exchange_rate, 2))
                    policy_str = extracted.get("policy") or "Standard Corporate Travel Policy"
                    desc_str = extracted.get("description") or f"{extracted.get('merchant_name')} expense"

                    t_date = None
                    raw_date = extracted.get("transaction_date")
                    if raw_date:
                        try:
                            cleaned_str = str(raw_date).split("T")[0].strip()
                            t_date = datetime.strptime(cleaned_str, "%Y-%m-%d").date()
                        except Exception:
                            t_date = datetime.now(timezone.utc).date()
                    if not t_date:
                        t_date = datetime.now(timezone.utc).date()

                    line_items_data = extracted.get("line_items", [])
                    line_items_json = json.dumps(line_items_data)

                    extraction_meta = {
                        "batch_uploaded": True,
                        "subtotal_amount": extracted.get("subtotal_amount"),
                        "discount_amount": extracted.get("discount_amount"),
                        "net_subtotal": extracted.get("net_subtotal"),
                        "calculation_verified": extracted.get("calculation_verified", False),
                        "discount_details": extracted.get("discount_details"),
                    }

                    row = await fetch_one(
                        """
                        INSERT INTO travel_receipts (
                            id, event_id, user_email, user_name, receipt_number,
                            merchant_name, transaction_date, total_amount, tax_amount,
                            tip_amount, currency, expense_category, payment_method,
                            line_items, raw_extracted_text, extraction_confidence,
                            extraction_metadata, file_name, file_type, file_size_bytes,
                            file_data, status, notes,
                            policy, amount_cad, exchange_rate, description,
                            is_reimbursable, is_billable, project_code, attendees
                        ) VALUES (
                            $1, $2, $3, $4, $5,
                            $6, $7, $8, $9,
                            $10, $11, $12, $13,
                            $14::jsonb, $15, $16,
                            $17::jsonb, $18, $19, $20,
                            $21, $22, $23,
                            $24, $25, $26, $27,
                            $28, $29, $30, $31
                        ) RETURNING *
                        """,
                        r_id,
                        clean_event_id,
                        default_email,
                        default_name,
                        extracted.get("receipt_number") or f"REC-{datetime.now().strftime('%m%d%H%M')}-{r_id.hex[:4].upper()}",
                        extracted.get("merchant_name") or "Unknown Vendor",
                        t_date,
                        total_amount,
                        float(extracted.get("tax_amount", 0.0) or 0.0),
                        float(extracted.get("tip_amount", 0.0) or 0.0),
                        extracted.get("currency") or "CAD",
                        extracted.get("expense_category") or "other",
                        extracted.get("payment_method") or "Company Corporate Card",
                        line_items_json,
                        extracted.get("raw_extracted_text") or "",
                        float(extracted.get("extraction_confidence", 95.0) or 95.0),
                        json.dumps(extraction_meta),
                        filename,
                        upload.content_type or extracted.get("file_type") or "image/jpeg",
                        len(file_bytes),
                        extracted.get("file_data"),
                        "draft",
                        desc_str,
                        policy_str,
                        amount_cad,
                        exchange_rate,
                        desc_str,
                        bool(extracted.get("is_reimbursable", False)),
                        False,
                        "INTERNAL-CORP",
                        None,
                    )
                    row_dict = dict(row)
                    row_dict["subtotal_amount"] = extracted.get("subtotal_amount")
                    row_dict["discount_amount"] = extracted.get("discount_amount")
                    row_dict["net_subtotal"] = extracted.get("net_subtotal")
                    row_dict["calculation_verified"] = extracted.get("calculation_verified")
                    row_dict["discount_details"] = extracted.get("discount_details")
                    successful_items.append(row_dict)
                else:
                    successful_items.append(extracted)
            except Exception as e:
                logger.exception(f"Error processing batch receipt file {filename}: {e}")
                errors.append({"file_name": filename, "error": str(e)})

    await asyncio.gather(*[_process_single(f) for f in files])

    if auto_save_draft and successful_items:
        try:
            from services.shared.cache_service import emit_cache_invalidation
            await emit_cache_invalidation(scope="receipts", key="*")
        except Exception as e:
            logger.debug(f"Cache invalidation notice: {e}")

    return {
        "total": len(files),
        "success_count": len(successful_items),
        "failed_count": len(errors),
        "items": successful_items,
        "errors": errors,
    }


class ReceiptAiRefineRequest(BaseModel):
    raw_text: Optional[str] = None
    current_data: Optional[dict] = None
    notes_or_hint: Optional[str] = None


@router.post("/receipts/ai-refine")
async def ai_refine_receipt(payload: ReceiptAiRefineRequest):
    """
    Refines raw receipt OCR text and current fields using Gemini 2.5 Flash reasoning model.
    """
    try:
        refined = await ai_refine_receipt_data(
            raw_text=payload.raw_text,
            current_data=payload.current_data,
            notes_or_hint=payload.notes_or_hint,
        )
        return refined
    except Exception as e:
        logger.exception("Error in AI refine: %s", e)
        raise HTTPException(status_code=500, detail=f"AI Refine failed: {str(e)}")


@router.post("/receipts", status_code=status.HTTP_201_CREATED)
async def create_receipt(payload: TravelReceiptCreate):
    """
    Saves a confirmed/reviewed receipt into the travel_receipts table with Zoho Expense attributes.
    """
    r_id = uuid4()
    clean_event_id = await _resolve_valid_event_uuid(payload.event_id)
    exchange_rate = float(payload.exchange_rate or 1.0)
    amount_cad = float(payload.amount_cad) if payload.amount_cad is not None else round(payload.total_amount * exchange_rate, 2)
    policy_str = payload.policy or "Standard Corporate Travel Policy"
    description_str = payload.description or payload.notes or f"{payload.merchant_name} expense"

    t_date = None
    if payload.transaction_date:
        if isinstance(payload.transaction_date, date):
            t_date = payload.transaction_date
        elif isinstance(payload.transaction_date, datetime):
            t_date = payload.transaction_date.date()
        elif isinstance(payload.transaction_date, str):
            try:
                cleaned_str = str(payload.transaction_date).split("T")[0].strip()
                t_date = datetime.strptime(cleaned_str, "%Y-%m-%d").date()
            except Exception:
                t_date = datetime.now(timezone.utc).date()
    if not t_date:
        t_date = datetime.now(timezone.utc).date()

    meta = payload.extraction_metadata or {}
    if payload.subtotal_amount is not None:
        meta["subtotal_amount"] = payload.subtotal_amount
    if payload.discount_amount is not None:
        meta["discount_amount"] = payload.discount_amount
    if payload.net_subtotal is not None:
        meta["net_subtotal"] = payload.net_subtotal
    if payload.calculation_verified is not None:
        meta["calculation_verified"] = payload.calculation_verified
    if payload.discount_details:
        meta["discount_details"] = payload.discount_details

    row = await fetch_one(
        """
        INSERT INTO travel_receipts (
            id, event_id, user_email, user_name, receipt_number,
            merchant_name, transaction_date, total_amount, tax_amount,
            tip_amount, currency, expense_category, payment_method,
            line_items, raw_extracted_text, extraction_confidence,
            extraction_metadata, file_name, file_type, file_size_bytes,
            file_data, status, notes,
            policy, amount_cad, exchange_rate, description,
            is_reimbursable, is_billable, project_code, attendees
        ) VALUES (
            $1, $2, $3, $4, $5,
            $6, $7, $8, $9,
            $10, $11, $12, $13,
            $14::jsonb, $15, $16,
            $17::jsonb, $18, $19, $20,
            $21, $22, $23,
            $24, $25, $26, $27,
            $28, $29, $30, $31
        ) RETURNING *
        """,
        r_id,
        clean_event_id,
        payload.user_email,
        payload.user_name,
        payload.receipt_number,
        payload.merchant_name,
        t_date,
        payload.total_amount,
        payload.tax_amount,
        payload.tip_amount,
        payload.currency,
        payload.expense_category,
        payload.payment_method,
        json.dumps([li.model_dump() for li in payload.line_items]),
        payload.raw_extracted_text,
        payload.extraction_confidence,
        json.dumps(meta),
        payload.file_name,
        payload.file_type,
        payload.file_size_bytes or 0,
        payload.file_data,
        payload.status,
        payload.notes,
        policy_str,
        amount_cad,
        exchange_rate,
        description_str,
        bool(payload.is_reimbursable),
        bool(payload.is_billable),
        payload.project_code,
        payload.attendees,
    )
    try:
        from services.shared.cache_service import emit_cache_invalidation
        await emit_cache_invalidation(scope="receipts", key=str(r_id))
    except Exception as e:
        logger.debug(f"Cache invalidation notice: {e}")

    row_dict = dict(row)
    for k in ["subtotal_amount", "discount_amount", "net_subtotal", "calculation_verified", "discount_details"]:
        if k in meta:
            row_dict[k] = meta[k]
    return row_dict


@router.get("/receipts")
async def get_receipts(
    event_id: Optional[str] = Query(None),
    user_email: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    is_admin_override: bool = Query(False),
):
    """
    Retrieves expense receipts with event title, attendee scoping, and high-level expense metrics.
    """
    clean_event_id = await _resolve_valid_event_uuid(event_id)

    clean_email: Optional[str] = None
    if user_email and str(user_email).strip() not in ("None", "undefined", "") and not hasattr(user_email, "default"):
        clean_email = str(user_email).strip()

    clean_admin: bool = False
    if is_admin_override and not hasattr(is_admin_override, "default"):
        clean_admin = bool(is_admin_override)

    clean_status: Optional[str] = None
    if status and str(status).strip() not in ("None", "all", "undefined", "") and not hasattr(status, "default"):
        clean_status = str(status).strip()

    clean_category: Optional[str] = None
    if category and str(category).strip() not in ("None", "all", "undefined", "") and not hasattr(category, "default"):
        clean_category = str(category).strip()

    query = """
        SELECT r.*,
               e.title as event_title,
               e.location as event_location
        FROM travel_receipts r
        LEFT JOIN travel_events e ON r.event_id = e.id
    """
    where_clauses = []
    params: List[Any] = []

    if clean_event_id:
        params.append(clean_event_id)
        where_clauses.append(f"r.event_id = ${len(params)}")

    if clean_email and not clean_admin:
        is_exec = any(k in (clean_email.lower()) for k in ["ceo", "vanessa", "sajjad", "admin", "marcus", "rachad", "alvin"])
        if not is_exec:
            params.append(clean_email.lower())
            where_clauses.append(f"LOWER(r.user_email) = ${len(params)}")

    if clean_status:
        params.append(clean_status)
        where_clauses.append(f"r.status = ${len(params)}")

    if clean_category:
        params.append(clean_category)
        where_clauses.append(f"r.expense_category = ${len(params)}")

    if where_clauses:
        query += " WHERE " + " AND ".join(where_clauses)

    query += " ORDER BY r.transaction_date DESC, r.created_at DESC"
    rows = await fetch_all(query, *params) if params else await fetch_all(query)

    receipts_list = []
    total_amount = 0.0
    pending_amount = 0.0
    approved_amount = 0.0
    reimbursed_amount = 0.0

    for r in rows:
        item = dict(r)
        if item.get("transaction_date"):
            item["transaction_date"] = str(item["transaction_date"])

        if isinstance(item.get("line_items"), str):
            try:
                item["line_items"] = json.loads(item["line_items"])
            except Exception:
                item["line_items"] = []
        elif not item.get("line_items"):
            item["line_items"] = []

        if isinstance(item.get("extraction_metadata"), str):
            try:
                item["extraction_metadata"] = json.loads(item["extraction_metadata"])
            except Exception:
                item["extraction_metadata"] = {}
        elif not item.get("extraction_metadata"):
            item["extraction_metadata"] = {}

        meta = item.get("extraction_metadata") or {}
        if isinstance(meta, dict):
            for k in ["subtotal_amount", "discount_amount", "net_subtotal", "calculation_verified", "discount_details"]:
                if k in meta and item.get(k) is None:
                    item[k] = meta[k]

        amt = float(item.get("total_amount") or 0.0)
        total_amount += amt
        s = item.get("status")
        if s == "pending_approval":
            pending_amount += amt
        elif s == "approved":
            approved_amount += amt
        elif s == "reimbursed":
            reimbursed_amount += amt
        receipts_list.append(item)

    return {
        "receipts": receipts_list,
        "stats": {
            "total_receipts": len(receipts_list),
            "total_amount": round(total_amount, 2),
            "pending_amount": round(pending_amount, 2),
            "approved_amount": round(approved_amount, 2),
            "reimbursed_amount": round(reimbursed_amount, 2),
        },
    }


@router.get("/receipts/currencies")
async def get_spend_currencies():
    """
    Returns currency definitions compiled using the country-currencies python library,
    including currency code, country associations, symbols, and default exchange rate to CAD.
    """
    currencies = get_country_currencies_catalog()
    return {
        "currencies": currencies,
        "total": len(currencies),
        "source": "country-currencies python library",
    }


@router.get("/receipts/{receipt_id}")
async def get_receipt(receipt_id: UUID):
    row = await fetch_one(
        """
        SELECT r.*,
               e.title as event_title,
               e.location as event_location
        FROM travel_receipts r
        LEFT JOIN travel_events e ON r.event_id = e.id
        WHERE r.id = $1
        """,
        receipt_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Receipt not found")
    item = dict(row)
    if item.get("transaction_date"):
        item["transaction_date"] = str(item["transaction_date"])

    if isinstance(item.get("line_items"), str):
        try:
            item["line_items"] = json.loads(item["line_items"])
        except Exception:
            item["line_items"] = []
    elif not item.get("line_items"):
        item["line_items"] = []

    if isinstance(item.get("extraction_metadata"), str):
        try:
            item["extraction_metadata"] = json.loads(item["extraction_metadata"])
        except Exception:
            item["extraction_metadata"] = {}
    elif not item.get("extraction_metadata"):
        item["extraction_metadata"] = {}

    meta = item.get("extraction_metadata") or {}
    if isinstance(meta, dict):
        for k in ["subtotal_amount", "discount_amount", "net_subtotal", "calculation_verified", "discount_details"]:
            if k in meta and item.get(k) is None:
                item[k] = meta[k]

    return item


@router.put("/receipts/{receipt_id}")
async def update_receipt(receipt_id: UUID, payload: dict):
    existing = await fetch_one("SELECT * FROM travel_receipts WHERE id = $1", receipt_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Receipt not found")

    status_val = payload.get("status", existing["status"])
    notes_val = payload.get("notes", existing["notes"])
    merchant_val = payload.get("merchant_name", existing["merchant_name"])
    amount_val = float(payload.get("total_amount", existing["total_amount"]))
    category_val = payload.get("expense_category", existing["expense_category"])
    policy_val = payload.get("policy", existing.get("policy") or "Standard Corporate Travel Policy")
    exchange_rate_val = float(payload.get("exchange_rate", existing.get("exchange_rate") or 1.0))
    amount_cad_val = float(payload.get("amount_cad")) if payload.get("amount_cad") is not None else round(amount_val * exchange_rate_val, 2)
    description_val = payload.get("description", existing.get("description") or notes_val)
    payment_method_val = payload.get("payment_method", existing.get("payment_method") or "Corporate Card")

    receipt_num_val = payload.get("receipt_number", existing.get("receipt_number"))
    tax_val = float(payload.get("tax_amount", existing.get("tax_amount") or 0.0))
    tip_val = float(payload.get("tip_amount", existing.get("tip_amount") or 0.0))
    currency_val = payload.get("currency", existing.get("currency") or "USD")
    reimbursable_val = bool(payload.get("is_reimbursable", existing.get("is_reimbursable") if existing.get("is_reimbursable") is not None else False))
    billable_val = bool(payload.get("is_billable", existing.get("is_billable") if existing.get("is_billable") is not None else False))
    project_code_val = payload.get("project_code", existing.get("project_code") or "INTERNAL-CORP")
    attendees_val = payload.get("attendees", existing.get("attendees"))

    file_name_val = payload.get("file_name", existing.get("file_name"))
    file_type_val = payload.get("file_type", existing.get("file_type"))
    file_size_val = int(payload.get("file_size_bytes", existing.get("file_size_bytes") or 0))
    file_data_val = payload.get("file_data", existing.get("file_data"))
    raw_ocr_val = payload.get("raw_extracted_text", existing.get("raw_extracted_text"))

    line_items_data = payload.get("line_items", existing.get("line_items"))
    if isinstance(line_items_data, (list, dict)):
        line_items_json = json.dumps(line_items_data)
    elif isinstance(line_items_data, str):
        line_items_json = line_items_data
    else:
        line_items_json = "[]"

    t_date = existing.get("transaction_date")
    raw_date = payload.get("transaction_date")
    if raw_date:
        if isinstance(raw_date, date):
            t_date = raw_date
        elif isinstance(raw_date, datetime):
            t_date = raw_date.date()
        elif isinstance(raw_date, str):
            try:
                cleaned_str = raw_date.split("T")[0].strip()
                t_date = datetime.strptime(cleaned_str, "%Y-%m-%d").date()
            except Exception:
                pass

    row = await fetch_one(
        """
        UPDATE travel_receipts
        SET status = $2,
            notes = $3,
            merchant_name = $4,
            total_amount = $5,
            expense_category = $6,
            policy = $7,
            amount_cad = $8,
            exchange_rate = $9,
            description = $10,
            payment_method = $11,
            receipt_number = $12,
            tax_amount = $13,
            tip_amount = $14,
            currency = $15,
            is_reimbursable = $16,
            is_billable = $17,
            project_code = $18,
            attendees = $19,
            file_name = $20,
            file_type = $21,
            file_size_bytes = $22,
            file_data = $23,
            raw_extracted_text = $24,
            line_items = $25::jsonb,
            transaction_date = $26,
            updated_at = NOW()
        WHERE id = $1
        RETURNING *
        """,
        receipt_id,
        status_val,
        notes_val,
        merchant_val,
        amount_val,
        category_val,
        policy_val,
        amount_cad_val,
        exchange_rate_val,
        description_val,
        payment_method_val,
        receipt_num_val,
        tax_val,
        tip_val,
        currency_val,
        reimbursable_val,
        billable_val,
        project_code_val,
        attendees_val,
        file_name_val,
        file_type_val,
        file_size_val,
        file_data_val,
        raw_ocr_val,
        line_items_json,
        t_date,
    )
    try:
        from services.shared.cache_service import emit_cache_invalidation
        await emit_cache_invalidation(scope="receipts", key=str(receipt_id))
    except Exception as e:
        logger.debug(f"Cache invalidation notice: {e}")
    return dict(row)


@router.get("/receipts/{receipt_id}/attachment")
async def download_receipt_attachment(receipt_id: UUID, inline: bool = Query(False)):
    """
    Downloads or previews the attached receipt document (PDF or image).
    Decodes base64 data URIs or returns stored binary content.
    """
    row = await fetch_one("SELECT file_name, file_type, file_data FROM travel_receipts WHERE id = $1", receipt_id)
    if not row or not row.get("file_data"):
        raise HTTPException(status_code=404, detail="No receipt attachment found for this expense")

    raw_data = row["file_data"]
    filename = row.get("file_name") or f"receipt_{receipt_id}.jpg"
    mime_type = row.get("file_type") or "application/octet-stream"

    file_bytes = b""
    if raw_data.startswith("data:"):
        try:
            header, encoded = raw_data.split(",", 1)
            if ";" in header:
                detected_mime = header.split(";")[0].replace("data:", "").strip()
                if detected_mime:
                    mime_type = detected_mime
            file_bytes = base64.b64decode(encoded)
        except Exception as e:
            logger.error("Failed to decode base64 data URI: %s", e)
            raise HTTPException(status_code=500, detail="Invalid attachment format")
    else:
        try:
            file_bytes = base64.b64decode(raw_data)
        except Exception:
            file_bytes = raw_data.encode("utf-8")

    disposition = "inline" if inline else "attachment"
    safe_filename = filename.replace('"', '').replace('\n', '').replace('\r', '')
    return Response(
        content=file_bytes,
        media_type=mime_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{safe_filename}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@router.delete("/receipts/{receipt_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_receipt(receipt_id: UUID):
    await execute("DELETE FROM travel_receipts WHERE id = $1", receipt_id)
    try:
        from services.shared.cache_service import emit_cache_invalidation
        await emit_cache_invalidation(scope="receipts", key=str(receipt_id))
    except Exception as e:
        logger.debug(f"Cache invalidation notice: {e}")
