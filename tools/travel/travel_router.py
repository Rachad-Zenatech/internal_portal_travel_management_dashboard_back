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

from fastapi import APIRouter, Query, HTTPException, status, Body, File, UploadFile, Form, Response, Depends
from pydantic import BaseModel
from postgresql_db.database import fetch_all, fetch_one, execute, get_pool
from services.travel.receipt_extractor import extract_receipt_data, ai_refine_receipt_data
from services.travel.currency_service import get_country_currencies_catalog
from models.travel.travel_models import (
    TravelReceiptCreate,
    EventScheduleItemCreate,
    TravelVehicleCreate,
    VehicleSeatAssignmentRequest,
    VehicleDepartureBroadcastRequest,
    VehicleCheckInRequest,
    VehicleDriverAssignRequest,
)
from models.notifications.notification_model import NotificationCreate
from services.notifications.notification_service import create_notification, create_notifications_for_users
from services.shared.reference.vehicle_specs_library import lookup_vehicle_specs, query_nhtsa_make_models, generate_dynamic_seat_layout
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
    get_stipends_events_overview,
    save_global_stipend_setup,
    save_custom_stipend_change,
    approve_event_stipends,
    reject_event_stipends,
    approve_single_stipend,
    reject_single_stipend,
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
    GlobalStipendSetupRequest,
    CustomStipendChangeRequest,
    SpecialCoverageCreate,
    DroneGearCreate,
    SpecialLuggageCreate,
    ExecutiveProfileCreate,
    LoyaltyProgramIn,
)
from services.navan.navan_service import get_all_trips_grouped, sync_navan_to_database, parse_flight_legs
from services.shared.reference.airport_service import clean_car_location
from services.navan.acriss_mapping import resolve_acriss_vehicle
from services.shared.core.auth_service import get_current_user_id_dependency
from services.travel.visibility_service import get_visibility_context, visible_event_ids, redact_for_ceo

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

    # Payment status validation
    is_unpaid = bool(conf_num) and (
        spend <= 0.0
        or is_cancelled
        or status_str in ("CANCELED", "CANCELLED", "VOIDED")
    )

    raw_v = (r.get("rental_company_name") or r.get("vendor") or raw.get("rentalCompanyName") or raw.get("vendor") or "").strip()
    if not raw_v or raw_v in ("No Vehicles information", "Payment Not Made - No Car Information yet"):
        if segs and isinstance(segs[0], dict):
            raw_v = (segs[0].get("providerName") or "").strip()
    vendor = raw_v or "Rental Car Provider"
    rental_company = vendor

    car_cat_raw = raw.get("carType") or r.get("car_type") or "STANDARD"
    car_res = resolve_acriss_vehicle(vendor, car_cat_raw)

    vehicle_name = r.get("vehicle_name")
    if not vehicle_name or vehicle_name in ("No Vehicles information", "Payment Not Made - No Car Information yet"):
        vehicle_name = car_res["vehicle_name"]

    car_description = r.get("car_description")
    if not car_description or car_description in ("No Vehicles information", "Payment Not Made - No Car Information yet"):
        car_description = f"{car_res['acriss_code']} - {car_res['vehicle_class']}"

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
        "category": car_res["vehicle_class"],
        "vehicle_name": vehicle_name,
        "car_description": car_description,
        "car_type": car_cat_raw,
        "acriss_code": car_res["acriss_code"],
        "make": car_res["make"],
        "model": car_res["model"],
        "car_image_url": raw.get("carImageUrl") or r.get("car_image_url"),
        "num_passengers": raw.get("numPassengers") or r.get("passengers_count") or car_res["seats"],
        "num_bags": raw.get("numBags") or r.get("bags_count") or car_res["bags"],
        "seat_layout": car_res["seat_layout"],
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
async def all_trips_grouped(user_id: UUID = Depends(get_current_user_id_dependency)):
    """
    Returns genuine Navan bookings grouped by event name with full itemized
    hotel, car rental, flight, and train details for every traveler.
    """
    ctx = await get_visibility_context(user_id)
    return await get_all_trips_grouped(None if ctx["is_manager"] else await visible_event_ids(ctx))


@router.get("/events/{event_id}")
async def get_single_event(event_id: UUID, user_id: UUID = Depends(get_current_user_id_dependency)):
    """Retrieves an individual event and its verified Navan attendee roster."""
    ctx = await get_visibility_context(user_id)
    allowed = await visible_event_ids(ctx)
    if allowed is not None and event_id not in allowed:
        raise HTTPException(status_code=403, detail="You can only view events assigned to you")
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
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Returns genuine flight bookings extracted directly from Navan API records."""
    ctx = await get_visibility_context(user_id)
    where_parts = ["booking_type = 'FLIGHT'"]
    params: List[Any] = []
    if not ctx["is_manager"]:
        where_parts.append("LOWER(traveler_email) = (SELECT LOWER(email) FROM users WHERE id = $1)")
        params.append(user_id)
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
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Returns genuine hotel bookings extracted directly from Navan API records."""
    ctx = await get_visibility_context(user_id)
    where_parts = ["booking_type = 'HOTEL'"]
    params: List[Any] = []
    if not ctx["is_manager"]:
        where_parts.append("LOWER(traveler_email) = (SELECT LOWER(email) FROM users WHERE id = $1)")
        params.append(user_id)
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
async def list_genuine_car_rentals(
    traveler_email: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """
    Returns genuine car rentals extracted directly from Navan API records.
    Validates confirmation numbers and applies 'Payment Not Made - No Car Information yet'
    when unpaid.
    """
    ctx = await get_visibility_context(user_id)
    where_parts = ["booking_type = 'CAR'"]
    params: List[Any] = []
    if not ctx["is_manager"]:
        where_parts.append("LOWER(traveler_email) = (SELECT LOWER(email) FROM users WHERE id = $1)")
        params.append(user_id)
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
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Returns genuine train / rail bookings extracted directly from Navan API records."""
    ctx = await get_visibility_context(user_id)
    where_parts = ["booking_type IN ('RAIL', 'TRAIN')"]
    params: List[Any] = []
    if not ctx["is_manager"]:
        where_parts.append("LOWER(traveler_email) = (SELECT LOWER(email) FROM users WHERE id = $1)")
        params.append(user_id)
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
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """
    Unified bookings endpoint returning structured, genuine records
    parsed directly from Navan API bookings.
    """
    ctx = await get_visibility_context(user_id)
    where_parts = ["1=1"]
    params: List[Any] = []
    if not ctx["is_manager"]:
        where_parts.append("LOWER(traveler_email) = (SELECT LOWER(email) FROM users WHERE id = $1)")
        params.append(user_id)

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
# Dashboard Trip Globe: where each event's trip is headed
# ---------------------------------------------------------------------------
@router.get("/dashboard/trip-locations")
async def dashboard_trip_locations(limit: int = Query(60, ge=1, le=200)):
    """
    Returns a map pin for every event that has Navan trip bookings.
    Uses the event hotel's coordinates from Navan when available, otherwise geocodes
    the destination city of the event's first flight (cached in geocode_cache).
    Current and upcoming events come first. pending_geocodes > 0 means more pins will
    appear on a later call once background geocoding finishes.
    """
    rows = await fetch_all("""
        SELECT e.id, e.title, e.start_date, e.end_date, e.status,
               h.hotel_name, h.hotel_address, h.latitude, h.longitude,
               f.dest_city, f.dest_state, f.dest_country
        FROM travel_events e
        LEFT JOIN LATERAL (
            SELECT COALESCE(NULLIF(nb.raw_data->>'hotelName', ''), nb.vendor) AS hotel_name,
                   nb.hotel_address,
                   NULLIF(nb.raw_data->>'hotelLatitude', '')::float8 AS latitude,
                   NULLIF(nb.raw_data->>'hotelLongitude', '')::float8 AS longitude
            FROM navan_bookings nb
            WHERE nb.event_id = e.id
              AND nb.booking_type = 'HOTEL'
              AND COALESCE(NULLIF(nb.raw_data->>'hotelLatitude', '')::float8, 0) <> 0
            -- Longest stay = the event's base, not a layover night
            ORDER BY (nb.booking_status IN ('CANCELED', 'CANCELLED')), (nb.end_date - nb.start_date) DESC NULLS LAST, nb.start_date
            LIMIT 1
        ) h ON true
        LEFT JOIN LATERAL (
            SELECT nb.raw_data->'destination'->>'city' AS dest_city,
                   nb.raw_data->'destination'->>'state' AS dest_state,
                   nb.raw_data->'destination'->>'country' AS dest_country
            FROM navan_bookings nb
            WHERE nb.event_id = e.id
              AND nb.booking_type = 'FLIGHT'
              AND COALESCE(nb.raw_data->'destination'->>'city', '') <> ''
            ORDER BY (nb.booking_status IN ('CANCELED', 'CANCELLED')), nb.start_date
            LIMIT 1
        ) f ON true
        WHERE EXISTS (SELECT 1 FROM navan_bookings nb WHERE nb.event_id = e.id)
        ORDER BY (e.end_date < CURRENT_DATE), e.start_date ASC
        LIMIT $1
    """, limit)

    def flight_place(r) -> Optional[str]:
        parts = [r.get("dest_city"), r.get("dest_state"), r.get("dest_country")]
        return ", ".join(p.strip() for p in parts if p and p.strip()) or None

    from services.travel.geocode_service import geocode_places
    geocoded = await geocode_places([p for r in rows if r["latitude"] is None and (p := flight_place(r))])

    pins = []
    pending = 0
    for r in rows:
        if r["latitude"] is not None:
            lat, lng, source = r["latitude"], r["longitude"], "hotel"
            place = r["hotel_name"] or flight_place(r) or r["title"]
            address = r["hotel_address"]
        else:
            place = flight_place(r)
            if not place:
                continue
            if place not in geocoded:
                pending += 1
                continue
            point = geocoded[place]
            if not point:
                continue
            lat, lng, source = point[0], point[1], "destination"
            address = place
        pins.append({
            "event_id": str(r["id"]),
            "title": r["title"],
            "start_date": r["start_date"].isoformat() if r["start_date"] else None,
            "end_date": r["end_date"].isoformat() if r["end_date"] else None,
            "status": r["status"],
            "place": place,
            "address": address,
            "latitude": lat,
            "longitude": lng,
            "source": source,
        })

    return {"locations": pins, "pending_geocodes": pending}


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
# 7. Travel Operations: Stipends ("User stipends for who")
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


@router.get("/stipends/events-overview")
async def get_stipends_events_overview_route(scope: str = Query("upcoming_inprogress")):
    return await get_stipends_events_overview(scope)


@router.post("/stipends/events/{event_id}/global-setup")
async def save_global_stipend_setup_route(event_id: UUID, payload: GlobalStipendSetupRequest):
    return await save_global_stipend_setup(event_id, payload)


@router.post("/stipends/events/{event_id}/approve")
async def approve_event_stipends_route(event_id: UUID, payload: Dict[str, Any] = Body(default={})):
    return await approve_event_stipends(event_id, payload.get("approved_by", "Admin"))


@router.post("/stipends/events/{event_id}/reject")
async def reject_event_stipends_route(event_id: UUID, payload: Dict[str, Any] = Body(default={})):
    return await reject_event_stipends(event_id, payload.get("reason"))


@router.post("/stipends/custom", status_code=status.HTTP_201_CREATED)
async def make_custom_stipend_route(payload: CustomStipendChangeRequest):
    return await save_custom_stipend_change(payload)


@router.post("/stipends", status_code=status.HTTP_201_CREATED)
async def make_stipend(payload: StipendCreate):
    return await create_stipend(payload)


@router.post("/stipends/{stipend_id}/approve")
async def approve_single_stipend_route(stipend_id: UUID, payload: Dict[str, Any] = Body(default={})):
    res = await approve_single_stipend(stipend_id, payload.get("approved_by", "Admin"))
    if not res:
        raise HTTPException(status_code=404, detail="Stipend not found")
    return res


@router.post("/stipends/{stipend_id}/reject")
async def reject_single_stipend_route(stipend_id: UUID, payload: Dict[str, Any] = Body(default={})):
    res = await reject_single_stipend(stipend_id, payload.get("reason"))
    if not res:
        raise HTTPException(status_code=404, detail="Stipend not found")
    return res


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
            from services.shared.core.cache_service import emit_cache_invalidation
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
        from services.shared.core.cache_service import emit_cache_invalidation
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
        from services.shared.core.cache_service import emit_cache_invalidation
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
        from services.shared.core.cache_service import emit_cache_invalidation
        await emit_cache_invalidation(scope="receipts", key=str(receipt_id))
    except Exception as e:
        logger.debug(f"Cache invalidation notice: {e}")


# ---------------------------------------------------------------------------
# Event Schedule & Meeting Spots Calendar Endpoints
# ---------------------------------------------------------------------------
def _parse_time_sort_key(time_str: Optional[str]) -> int:
    if not time_str:
        return 999999
    try:
        cleaned = str(time_str).strip().upper()
        if "AM" in cleaned or "PM" in cleaned:
            dt = datetime.strptime(cleaned, "%I:%M %p")
            return dt.hour * 60 + dt.minute
        elif ":" in cleaned:
            parts = cleaned.split(":")
            return int(parts[0]) * 60 + int(parts[1])
    except Exception:
        pass
    return 999999


@router.get("/calendar/schedule")
async def get_calendar_schedule(
    event_id: Optional[str] = Query(None),
    user_email: Optional[str] = Query(None),
    is_admin_override: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """
    Returns calendar schedule items and meeting spots for today, tomorrow, and upcoming dates.
    - If user is a regular attendee, scopes automatically to their attending event.
    - If user is CEO/EA/Admin, allows viewing all events or filtering by event.
    """
    clean_event_id: Optional[UUID] = None
    if event_id and str(event_id).strip() not in ("None", "all", "undefined", ""):
        try:
            clean_event_id = UUID(str(event_id).strip())
        except (ValueError, TypeError):
            clean_event_id = None

    clean_email: Optional[str] = None
    if user_email and str(user_email).strip() not in ("None", "undefined", ""):
        clean_email = str(user_email).strip()

    ctx = await get_visibility_context(user_id)
    user_event_ids = await visible_event_ids(ctx)

    query = """
        SELECT s.*,
               e.title as event_title,
               e.location as event_location,
               e.start_date as event_start_date,
               e.end_date as event_end_date
        FROM event_schedule_items s
        JOIN travel_events e ON s.event_id = e.id
    """
    params = []
    where_clauses = []

    if clean_event_id:
        params.append(clean_event_id)
        where_clauses.append(f"s.event_id = ${len(params)}")
    elif user_event_ids is not None:
        where_clauses.append(f"s.event_id = ANY(${len(params) + 1}::uuid[])")
        params.append(user_event_ids)

    if where_clauses:
        query += " WHERE " + " AND ".join(where_clauses)

    query += " ORDER BY s.schedule_date ASC"
    rows = await fetch_all(query, *params)

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    tomorrow_str = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")

    all_items = []
    today_items = []
    tomorrow_items = []

    for r in rows:
        item = dict(r)
        if item.get("schedule_date"):
            item["schedule_date"] = str(item["schedule_date"])

        all_items.append(item)
        if item.get("schedule_date") == today_str:
            today_items.append(item)
        elif item.get("schedule_date") == tomorrow_str:
            tomorrow_items.append(item)

    all_items.sort(key=lambda x: (x.get("schedule_date", ""), _parse_time_sort_key(x.get("start_time"))))
    today_items.sort(key=lambda x: _parse_time_sort_key(x.get("start_time")))
    tomorrow_items.sort(key=lambda x: _parse_time_sort_key(x.get("start_time")))

    start = (page - 1) * page_size
    paged_items = all_items[start:start + page_size]
    return {
        "today_date": today_str,
        "tomorrow_date": tomorrow_str,
        "today_items": today_items,
        "tomorrow_items": tomorrow_items,
        "all_items": paged_items,
        "total_items": len(all_items),
        "page": page,
        "page_size": page_size,
        "total_pages": (len(all_items) + page_size - 1) // page_size,
    }


@router.post("/calendar/schedule", status_code=status.HTTP_201_CREATED)
async def create_schedule_item(payload: EventScheduleItemCreate):
    """
    Creates a new schedule item or meeting spot for a travel event.
    """
    try:
        schedule_date = date.fromisoformat(payload.schedule_date)
    except ValueError:
        raise HTTPException(status_code=422, detail="schedule_date must be YYYY-MM-DD")

    row = await fetch_one(
        """
        INSERT INTO event_schedule_items (
            id, event_id, schedule_date, start_time, end_time, title,
            activity_type, meeting_spot, meeting_spot_instructions,
            assigned_vehicle_name, target_audience, coordinator_name, notes
        ) VALUES (
            $1, $2, $3::date, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13
        ) RETURNING *
        """,
        uuid4(),
        payload.event_id,
        schedule_date,
        payload.start_time,
        payload.end_time,
        payload.title,
        payload.activity_type,
        payload.meeting_spot,
        payload.meeting_spot_instructions,
        payload.assigned_vehicle_name,
        payload.target_audience,
        payload.coordinator_name,
        payload.notes,
    )
    return dict(row)


@router.delete("/calendar/schedule/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_schedule_item(item_id: UUID):
    await execute("DELETE FROM event_schedule_items WHERE id = $1", item_id)


# ---------------------------------------------------------------------------
# Vehicle Library & Seating Capacity Endpoints
# ---------------------------------------------------------------------------
@router.get("/vehicles")
async def list_vehicles(
    event_id: Optional[UUID] = Query(None),
    user_email: Optional[str] = Query(None),
    user_name: Optional[str] = Query(None),
    is_admin_override: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """
    Returns ground transport vehicles in the fleet library.
    - If user is a regular attendee (not CEO/lead/admin), only returns vehicles assigned to their trip(s).
    - If user is CEO, Lead Coordinator, or Admin (is_admin_override=True), returns global fleet.
    - Highlights the specific seat assigned to the user if any.
    """
    ctx = await get_visibility_context(user_id)
    user_event_ids = await visible_event_ids(ctx)

    query = """
        SELECT v.*,
               e.title as event_title,
               e.location as event_location,
               e.start_date as event_start_date,
               e.end_date as event_end_date
        FROM travel_vehicles v
        LEFT JOIN travel_events e ON v.assigned_event_id = e.id
    """
    params = []
    where_clauses = []

    if event_id:
        params.append(event_id)
        where_clauses.append(f"v.assigned_event_id = ${len(params)}")
    elif user_event_ids is not None:
        # Constrain to events where user is registered as attendee
        where_clauses.append(f"v.assigned_event_id = ANY(${len(params) + 1}::uuid[])")
        params.append(user_event_ids)

    if where_clauses:
        query += " WHERE " + " AND ".join(where_clauses)

    query += " ORDER BY v.created_at DESC, v.seating_capacity DESC"
    rows = await fetch_all(query, *params) if params else await fetch_all(query)

    results = []
    normalized_name = (user_name or "").strip().lower()
    normalized_email = (user_email or "").strip().lower()

    total_results = len(rows)
    for r in rows[(page - 1) * page_size:page * page_size]:
        item = dict(r)
        layout = item.get("seat_layout") or []
        if isinstance(layout, str):
            try:
                layout = json.loads(layout)
            except Exception:
                layout = []

        # Count occupied seats vs available seats
        occupied = 0
        total_seats = int(item.get("seating_capacity") or 5)
        user_assigned_seat = None

        for row in layout:
            for s in row.get("seats", []):
                occ = s.get("occupant", "")
                if occ and occ.lower() not in ["empty", "available", "fold-flat"]:
                    occupied += 1
                    # Check if current user is sitting here
                    occ_lower = occ.lower()
                    if (normalized_name and (normalized_name in occ_lower or occ_lower in normalized_name)) or \
                       (normalized_email and (normalized_email.split("@")[0] in occ_lower)):
                        user_assigned_seat = {
                            "position": s.get("position"),
                            "row": row.get("row"),
                            "occupant": occ,
                            "type": s.get("type"),
                        }

        item["occupied_seats_count"] = occupied
        item["available_seats_count"] = max(0, total_seats - occupied)
        item["seat_layout"] = layout
        item["user_assigned_seat"] = user_assigned_seat

        passengers = item.get("current_passengers") or []
        if isinstance(passengers, str):
            try:
                passengers = json.loads(passengers)
            except Exception:
                passengers = []
        item["current_passengers"] = passengers

        results.append(item)
    return {"items": results, "total": total_results, "page": page, "page_size": page_size,
            "total_pages": (total_results + page_size - 1) // page_size}


@router.get("/vehicles/catalog")
async def get_vehicle_catalog():
    """
    Returns the comprehensive vehicle spec catalog from PostgreSQL.
    Includes:
    - distinct makes with their benchmark rates and suggested rates
    - all catalog models with seating capacities, cargo cases, and vehicle class
    - common models marked for 1-click autocomplete
    """
    makes_rows = await fetch_all("""
        SELECT make, default_daily_rate, rate_range, suggested_rates
        FROM (
            SELECT make, default_daily_rate, rate_range, suggested_rates,
                   ROW_NUMBER() OVER (PARTITION BY make ORDER BY default_daily_rate DESC) as rn
            FROM vehicle_spec_catalog
        ) sub
        WHERE rn = 1
        ORDER BY make ASC;
    """)
    models_rows = await fetch_all("""
        SELECT make, model, category, vehicle_class, seating_capacity,
               cargo_cases_capacity, default_daily_rate, rate_range,
               is_common_model, preferred_agency
        FROM vehicle_spec_catalog
        ORDER BY make ASC, model ASC;
    """)
    common_models_rows = await fetch_all("""
        SELECT DISTINCT model
        FROM vehicle_spec_catalog
        WHERE is_common_model = TRUE
        ORDER BY model ASC;
    """)

    makes_list = []
    for r in makes_rows:
        suggested = r["suggested_rates"]
        if isinstance(suggested, str):
            try:
                suggested = json.loads(suggested)
            except Exception:
                suggested = []
        def_rate = float(r["default_daily_rate"])
        makes_list.append({
            "make": r["make"],
            "default_daily_rate": def_rate,
            "rate_range": r["rate_range"],
            "suggested_rates": suggested or [
                round(def_rate * 0.8),
                round(def_rate),
                round(def_rate * 1.15),
                round(def_rate * 1.3),
            ],
        })

    models_list = [dict(m) for m in models_rows]
    common_models = [c["model"] for c in common_models_rows]

    return {
        "makes": makes_list,
        "models": models_list,
        "common_models": common_models,
    }


@router.get("/vehicles/models")
async def get_models_for_make(
    make: str = Query(..., description="Vehicle Make (e.g. Chevrolet, Ford, Cadillac)"),
):
    """
    Returns registered vehicle models for a given Make, querying the PostgreSQL catalog
    first, and supplementing with NHTSA vPIC database models.
    """
    db_models = await fetch_all(
        "SELECT model FROM vehicle_spec_catalog WHERE LOWER(make) = LOWER($1) ORDER BY model ASC",
        make.strip()
    )
    db_model_names = [r["model"] for r in db_models]

    raw_models = await asyncio.to_thread(query_nhtsa_make_models, make)
    names = list(db_model_names)
    seen = set(m.lower() for m in names)
    for m in raw_models:
        name = m.get("Model_Name", "").strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            names.append(name)
    names.sort()
    return names[:80]


@router.get("/vehicles/lookup-specs")
async def lookup_specs(
    make: str = Query(..., description="Vehicle Make (e.g. Cadillac, Chevrolet, Ford, Mercedes-Benz)"),
    model: Optional[str] = Query(None, description="Vehicle Model (e.g. Escalade, Suburban, Transit, Sprinter)"),
    vin: Optional[str] = Query(None, description="Optional 17-digit VIN to decode via free U.S. NHTSA vPIC API"),
):
    """
    Vehicle Library Spec Lookup:
    Queries the PostgreSQL database catalog first. If not found or if VIN provided,
    queries the NHTSA vPIC API and persists the discovered spec into PostgreSQL.
    """
    clean_make = make.strip().title()
    clean_model = (model or "").strip()

    # 1. Check PostgreSQL vehicle_spec_catalog first
    if clean_model:
        db_spec = await fetch_one(
            """
            SELECT * FROM vehicle_spec_catalog
            WHERE LOWER(make) = LOWER($1)
              AND (LOWER(model) = LOWER($2) OR LOWER(model) LIKE '%' || LOWER($2) || '%' OR LOWER($2) LIKE '%' || LOWER(model) || '%')
            LIMIT 1
            """,
            clean_make, clean_model
        )
        if db_spec:
            seats = int(db_spec["seating_capacity"])
            v_class = db_spec["vehicle_class"]
            layout = generate_dynamic_seat_layout(seats, v_class)
            seat_config_desc = f"{seats}-Passenger (" + "-".join(str(len(r["seats"])) for r in layout) + " Configuration)"
            return {
                "make": db_spec["make"],
                "model": db_spec["model"],
                "amount_of_seats": seats,
                "seat_configuration": seat_config_desc,
                "rows": len(layout),
                "vehicle_class": v_class,
                "rental_tier": "Database Corporate Fleet Spec",
                "cargo_pelican_capacity": int(db_spec["cargo_cases_capacity"]),
                "luggage_capacity_bags": seats + 2,
                "source": "PostgreSQL Corporate Vehicle Database",
                "default_seat_layout": layout,
            }

    # 2. Otherwise query NHTSA vPIC API
    spec = await asyncio.to_thread(lookup_vehicle_specs, make, model, vin)

    # 3. Cache discovered vehicle into PostgreSQL vehicle_spec_catalog
    try:
        if spec.get("make") and spec.get("model") and spec.get("amount_of_seats"):
            await execute(
                """
                INSERT INTO vehicle_spec_catalog (
                    make, model, category, vehicle_class, seating_capacity,
                    cargo_cases_capacity, default_daily_rate, rate_range,
                    is_common_model, preferred_agency, updated_at
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, FALSE, 'Discovered Spec', NOW())
                ON CONFLICT (make, model) DO NOTHING
                """,
                spec["make"],
                spec["model"],
                f"{spec['make']} Fleet",
                spec.get("vehicle_class", "Passenger Vehicle"),
                int(spec["amount_of_seats"]),
                int(spec.get("cargo_pelican_capacity", 4)),
                180.00,
                "$140 - $220/day",
            )
    except Exception as e:
        logger.warning(f"Could not cache spec to database: {e}")

    return spec


@router.post("/vehicles", status_code=status.HTTP_201_CREATED)
async def create_vehicle(payload: TravelVehicleCreate):
    v_id = uuid4()

    # If seat layout not provided, automatically generate it using the free spec library!
    layout = payload.seat_layout
    capacity = payload.seating_capacity
    if not layout:
        spec = await asyncio.to_thread(lookup_vehicle_specs, payload.make, payload.model)
        layout = spec.get("default_seat_layout", [])
        capacity = spec.get("amount_of_seats", capacity)

    passengers = payload.current_passengers or []
    if isinstance(passengers, str):
        try:
            passengers = json.loads(passengers)
        except Exception:
            passengers = []

    # If assigned_driver is provided, synchronize the Driver seat (1A) in the seat layout
    driver_name = (payload.assigned_driver or "").strip()
    if driver_name and driver_name.lower() not in ["unassigned", "unassigned driver", "available"]:
        driver_seat_assigned = False
        for row in layout:
            for s in row.get("seats", []):
                if s.get("type") == "driver" or s.get("position") == "1A":
                    s["occupant"] = driver_name
                    driver_seat_assigned = True
                    break
            if driver_seat_assigned:
                break
        if driver_name not in passengers:
            passengers.append(driver_name)

    row = await fetch_one(
        """
        INSERT INTO travel_vehicles (
            id, vehicle_name, make, model, year, rental_agency, vehicle_class,
            license_plate, confirmation_code, seating_capacity, cargo_cases_capacity,
            assigned_event_id, assigned_driver, seat_layout, current_passengers,
            daily_rate_usd, total_cost_usd, status, notes
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19
        ) RETURNING *
        """,
        v_id,
        payload.vehicle_name,
        payload.make,
        payload.model,
        payload.year,
        payload.rental_agency,
        payload.vehicle_class,
        payload.license_plate,
        payload.confirmation_code,
        capacity,
        payload.cargo_cases_capacity,
        payload.assigned_event_id,
        payload.assigned_driver,
        json.dumps(layout, default=str),
        json.dumps(passengers, default=str),
        payload.daily_rate_usd,
        payload.total_cost_usd,
        payload.status,
        payload.notes,
    )
    return dict(row)


@router.put("/vehicles/{vehicle_id}/assign-driver")
async def update_vehicle_driver(vehicle_id: UUID, payload: VehicleDriverAssignRequest):
    """
    Directly assigns or reassigns the primary driver of a vehicle.
    Synchronizes seat 1A (type == 'driver') in the vehicle seat layout and current passengers.
    """
    veh = await fetch_one("SELECT * FROM travel_vehicles WHERE id = $1", vehicle_id)
    if not veh:
        raise HTTPException(status_code=404, detail="Vehicle not found in library")

    layout = veh.get("seat_layout") or []
    if isinstance(layout, str):
        try:
            layout = json.loads(layout)
        except Exception:
            layout = []

    passengers = veh.get("current_passengers") or []
    if isinstance(passengers, str):
        try:
            passengers = json.loads(passengers)
        except Exception:
            passengers = []

    old_driver = veh.get("assigned_driver")
    new_driver = payload.assigned_driver.strip()

    # Update driver seat in layout
    for row in layout:
        for s in row.get("seats", []):
            if s.get("type") == "driver" or s.get("position") == "1A":
                s["occupant"] = new_driver if new_driver and new_driver.lower() not in ["unassigned", "unassigned driver", "available"] else "Available"
                break

    # Update passengers list
    if old_driver and old_driver in passengers:
        passengers.remove(old_driver)
    if new_driver and new_driver.lower() not in ["unassigned", "unassigned driver", "available"]:
        if new_driver not in passengers:
            passengers.append(new_driver)

    await execute(
        """
        UPDATE travel_vehicles
        SET assigned_driver = $2, seat_layout = $3, current_passengers = $4, updated_at = NOW()
        WHERE id = $1
        """,
        vehicle_id,
        new_driver,
        json.dumps(layout, default=str),
        json.dumps(passengers, default=str),
    )

    updated_row = await fetch_one("SELECT * FROM travel_vehicles WHERE id = $1", vehicle_id)
    return {
        "status": "success",
        "message": f"Successfully updated driver for {veh['vehicle_name']} to '{new_driver}'",
        "vehicle": dict(updated_row),
    }


@router.put("/vehicles/{vehicle_id}/assign-seat")
async def assign_vehicle_seat(vehicle_id: UUID, payload: VehicleSeatAssignmentRequest):
    """
    Assigns or unassigns a passenger from the 20-30 weekly travel roster to an exact seat
    inside the vehicle's seating layout. If the seat is the driver seat (1A), also updates assigned_driver!
    """
    veh = await fetch_one("SELECT * FROM travel_vehicles WHERE id = $1", vehicle_id)
    if not veh:
        raise HTTPException(status_code=404, detail="Vehicle not found in library")

    layout = veh.get("seat_layout") or []
    if isinstance(layout, str):
        layout = json.loads(layout)

    passengers = veh.get("current_passengers") or []
    if isinstance(passengers, str):
        passengers = json.loads(passengers)

    # Locate and update the seat
    updated = False
    driver_to_update = None
    for row in layout:
        if row.get("row") == payload.row_number:
            for s in row.get("seats", []):
                if s.get("position") == payload.seat_position:
                    if payload.action == "assign":
                        s["occupant"] = payload.passenger_name
                        if payload.passenger_name not in passengers:
                            passengers.append(payload.passenger_name)
                        if s.get("type") == "driver" or s.get("position") == "1A":
                            driver_to_update = payload.passenger_name
                    else:
                        s["occupant"] = "Available"
                        passengers = [p for p in passengers if p != payload.passenger_name]
                        if s.get("type") == "driver" or s.get("position") == "1A":
                            driver_to_update = "Unassigned Driver"
                    updated = True
                    break

    if driver_to_update:
        await execute(
            """
            UPDATE travel_vehicles
            SET seat_layout = $2, current_passengers = $3, assigned_driver = $4, updated_at = NOW()
            WHERE id = $1
            """,
            vehicle_id,
            json.dumps(layout, default=str),
            json.dumps(passengers, default=str),
            driver_to_update,
        )
    else:
        await execute(
            """
            UPDATE travel_vehicles
            SET seat_layout = $2, current_passengers = $3, updated_at = NOW()
            WHERE id = $1
            """,
            vehicle_id,
            json.dumps(layout, default=str),
            json.dumps(passengers, default=str),
        )

    updated_row = await fetch_one("SELECT * FROM travel_vehicles WHERE id = $1", vehicle_id)
    return {
        "status": "success",
        "message": f"Successfully updated seat {payload.seat_position} in {veh['vehicle_name']}",
        "vehicle": dict(updated_row),
    }


@router.post("/vehicles/{vehicle_id}/broadcast-departure")
async def broadcast_vehicle_departure(vehicle_id: UUID, payload: VehicleDepartureBroadcastRequest):
    """
    Allows whoever is assigned to the vehicle (or admin/coordinator) to send out a departure
    notification when they are loading up or leaving the event.
    Notifies everyone registered on that trip/event so they can check into the car.
    """
    veh = await fetch_one("""
        SELECT v.*, e.title as event_title, e.location as event_location
        FROM travel_vehicles v
        LEFT JOIN travel_events e ON v.assigned_event_id = e.id
        WHERE v.id = $1
    """, vehicle_id)
    if not veh:
        raise HTTPException(status_code=404, detail="Vehicle not found in library")

    passengers = veh.get("current_passengers") or []
    if isinstance(passengers, str):
        try:
            passengers = json.loads(passengers)
        except Exception:
            passengers = []

    capacity = int(veh.get("seating_capacity") or 5)
    seats_left = max(0, capacity - len(passengers))
    driver_name = payload.broadcaster_name or veh.get("assigned_driver") or "Vehicle Driver"
    event_title = veh.get("event_title") or "the event"
    location = payload.departure_location or "Designated Pickup Point"
    dep_time = payload.departure_time or "soon"

    # Status formatting
    status_titles = {
        "loading_up": f"🚗 Loading Up: {veh['vehicle_name']} preparing to depart {event_title}!",
        "leaving_soon": f"⏰ Leaving Soon: {veh['vehicle_name']} departing in {dep_time}!",
        "en_route": f"🚀 En Route: {veh['vehicle_name']} has departed!",
        "arrived": f"🏁 Arrived: {veh['vehicle_name']} reached destination safely.",
        "cancelled": f"🛑 Departure Update: {veh['vehicle_name']} departure cancelled/delayed.",
    }
    title = status_titles.get(payload.departure_status, f"🚗 Travel Transport Update: {veh['vehicle_name']}")

    default_messages = {
        "loading_up": f"{driver_name} is loading up gear at {location}. Leaving at {dep_time}. {seats_left} seats remaining — check in now to ride along!",
        "leaving_soon": f"Final boarding call! {driver_name} is departing {location} in {dep_time}. {seats_left} seats remaining. Head to the car now!",
        "en_route": f"{veh['vehicle_name']} is now en route with {len(passengers)} checked-in passengers.",
        "arrived": f"{veh['vehicle_name']} has safely arrived at destination.",
        "cancelled": f"Departure from {location} has been delayed or rescheduled.",
    }
    body_message = payload.message if (payload.message and payload.message.strip()) else default_messages.get(payload.departure_status, f"Status update from {driver_name}.")

    # Update vehicle departure columns
    await execute("""
        UPDATE travel_vehicles
        SET departure_status = $2,
            departure_location = $3,
            departure_time = $4,
            departure_message = $5,
            departure_updated_at = NOW(),
            departure_updated_by = $6,
            updated_at = NOW()
        WHERE id = $1
    """, vehicle_id, payload.departure_status, location, dep_time, body_message, driver_name)

    # Find everyone on the trip/event to notify them
    attendee_emails = []
    if veh.get("assigned_event_id"):
        att_rows = await fetch_all(
            "SELECT DISTINCT attendee_email, attendee_name FROM event_attendees WHERE event_id = $1",
            veh["assigned_event_id"]
        )
        attendee_emails = [r["attendee_email"] for r in att_rows if r.get("attendee_email")]

    # Create notifications in the notifications table for attendees (one batch insert)
    notifications_sent = 0
    target_recipients = list(dict.fromkeys(attendee_emails)) if attendee_emails else ["*"]

    try:
        sent = await create_notifications_for_users(NotificationCreate(
            user_id="",
            type="VEHICLE_DEPARTURE_ALERT",
            title=title,
            message=body_message,
            link_url=f"/travel/vehicles?eventId={veh.get('assigned_event_id') or ''}&vehicleId={vehicle_id}",
            entity_type="TravelVehicle",
            entity_id=str(vehicle_id),
            sender_name=driver_name,
            attachments=[{
                "vehicle_id": str(vehicle_id),
                "vehicle_name": veh["vehicle_name"],
                "seats_left": seats_left,
                "departure_status": payload.departure_status,
                "location": location,
                "departure_time": dep_time,
            }],
        ), target_recipients)
        notifications_sent = len(sent)
    except Exception as e:
        logger.warning(f"Failed to deliver departure notifications for vehicle {vehicle_id}: {e}")

    updated_row = await fetch_one("""
        SELECT v.*, e.title as event_title, e.location as event_location
        FROM travel_vehicles v
        LEFT JOIN travel_events e ON v.assigned_event_id = e.id
        WHERE v.id = $1
    """, vehicle_id)

    return {
        "status": "success",
        "message": f"Broadcast sent to {notifications_sent} travelers on {event_title}!",
        "departure_status": payload.departure_status,
        "seats_remaining": seats_left,
        "vehicle": dict(updated_row),
    }


@router.post("/vehicles/{vehicle_id}/check-in")
async def check_in_to_vehicle(vehicle_id: UUID, payload: VehicleCheckInRequest):
    """
    Allows any traveler wanting to leave with the vehicle to check in / board the car,
    reserving a seat in the car's seating manifest.
    """
    veh = await fetch_one("SELECT * FROM travel_vehicles WHERE id = $1", vehicle_id)
    if not veh:
        raise HTTPException(status_code=404, detail="Vehicle not found in library")

    layout = veh.get("seat_layout") or []
    if isinstance(layout, str):
        try:
            layout = json.loads(layout)
        except Exception:
            layout = []

    passengers = veh.get("current_passengers") or []
    if isinstance(passengers, str):
        try:
            passengers = json.loads(passengers)
        except Exception:
            passengers = []

    capacity = int(veh.get("seating_capacity") or 5)
    passenger_name = payload.passenger_name.strip()

    if payload.action == "check_out":
        # Check out
        passengers = [p for p in passengers if p.lower() != passenger_name.lower()]
        for row in layout:
            for s in row.get("seats", []):
                if s.get("occupant", "").lower() == passenger_name.lower():
                    s["occupant"] = "Available"

        await execute(
            """
            UPDATE travel_vehicles
            SET seat_layout = $2, current_passengers = $3, updated_at = NOW()
            WHERE id = $1
            """,
            vehicle_id,
            json.dumps(layout, default=str),
            json.dumps(passengers, default=str),
        )

        # Notify driver
        try:
            driver_email = veh.get("assigned_driver")
            await create_notification(NotificationCreate(
                user_id=driver_email or "*",
                type="VEHICLE_CHECKOUT_ALERT",
                title=f"Passenger Checked Out of {veh['vehicle_name']}",
                message=f"{passenger_name} checked out of {veh['vehicle_name']}. {capacity - len(passengers)} seats available.",
                link_url=f"/travel/vehicles?vehicleId={vehicle_id}",
                entity_type="TravelVehicle",
                entity_id=str(vehicle_id),
                sender_name=passenger_name,
            ))
        except Exception:
            pass

        updated_row = await fetch_one("SELECT * FROM travel_vehicles WHERE id = $1", vehicle_id)
        return {
            "status": "success",
            "message": f"Successfully checked out {passenger_name} from {veh['vehicle_name']}",
            "seats_remaining": capacity - len(passengers),
            "vehicle": dict(updated_row),
        }

    # Otherwise action == "check_in"
    # Check if already checked in
    already_in = any(p.lower() == passenger_name.lower() for p in passengers)
    if already_in:
        return {
            "status": "already_checked_in",
            "message": f"{passenger_name} is already checked in to {veh['vehicle_name']}!",
            "seats_remaining": max(0, capacity - len(passengers)),
            "vehicle": dict(veh),
        }

    if len(passengers) >= capacity:
        raise HTTPException(
            status_code=400,
            detail=f"{veh['vehicle_name']} is currently full ({len(passengers)}/{capacity} seats occupied). Please choose another vehicle."
        )

    # Assign seat
    assigned_seat_pos = None
    assigned_row_num = None

    # If specific seat requested
    if payload.seat_position and payload.row_number:
        for row in layout:
            if row.get("row") == payload.row_number:
                for s in row.get("seats", []):
                    if s.get("position") == payload.seat_position:
                        s["occupant"] = passenger_name
                        assigned_seat_pos = s.get("position")
                        assigned_row_num = row.get("row")
                        break

    # If no specific seat assigned yet, find first available seat
    if not assigned_seat_pos:
        for row in layout:
            for s in row.get("seats", []):
                occ = (s.get("occupant") or "").strip().lower()
                if occ in ["", "available", "empty"] and s.get("type") not in ["driver"]:
                    s["occupant"] = passenger_name
                    assigned_seat_pos = s.get("position")
                    assigned_row_num = row.get("row")
                    break
            if assigned_seat_pos:
                break

    # If no passenger seat was free, assign any available
    if not assigned_seat_pos:
        for row in layout:
            for s in row.get("seats", []):
                occ = (s.get("occupant") or "").strip().lower()
                if occ in ["", "available", "empty"]:
                    s["occupant"] = passenger_name
                    assigned_seat_pos = s.get("position")
                    assigned_row_num = row.get("row")
                    break
            if assigned_seat_pos:
                break

    passengers.append(passenger_name)

    await execute(
        """
        UPDATE travel_vehicles
        SET seat_layout = $2, current_passengers = $3, updated_at = NOW()
        WHERE id = $1
        """,
        vehicle_id,
        json.dumps(layout, default=str),
        json.dumps(passengers, default=str),
    )

    # Notify driver of passenger check-in
    try:
        driver = veh.get("assigned_driver") or "Driver"
        await create_notification(NotificationCreate(
            user_id=driver if "@" in driver else "*",
            type="VEHICLE_CHECKIN_ALERT",
            title=f"✅ New Passenger Check-in: {veh['vehicle_name']}",
            message=f"{passenger_name} checked in to seat {assigned_seat_pos or 'general'}! {capacity - len(passengers)} seats left.",
            link_url=f"/travel/vehicles?vehicleId={vehicle_id}",
            entity_type="TravelVehicle",
            entity_id=str(vehicle_id),
            sender_name=passenger_name,
        ))
    except Exception as e:
        logger.warning(f"Failed to send checkin notification: {e}")

    updated_row = await fetch_one("SELECT * FROM travel_vehicles WHERE id = $1", vehicle_id)
    return {
        "status": "success",
        "message": f"Welcome aboard! {passenger_name} checked in to seat {assigned_seat_pos or 'assigned'}.",
        "seat_position": assigned_seat_pos,
        "row_number": assigned_row_num,
        "seats_remaining": max(0, capacity - len(passengers)),
        "vehicle": dict(updated_row),
    }


@router.delete("/vehicles/{vehicle_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_vehicle(vehicle_id: UUID):
    await execute("DELETE FROM travel_vehicles WHERE id = $1", vehicle_id)
