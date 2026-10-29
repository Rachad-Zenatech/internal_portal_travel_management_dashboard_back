"""
FastAPI Router for Navan Travel & Expense Integration.
Exposes endpoints for connection health, real-time synchronization,
bookings query, expenses tracking, and analytics overview.
"""
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional, List, Dict, Any, Union
from fastapi import APIRouter, Query, HTTPException, status
from pydantic import BaseModel

from postgresql_db.database import fetch_all, fetch_one
from services.navan.navan_service import (
    get_navan_connection_status,
    sync_navan_to_database,
    fetch_navan_bookings_live,
    fetch_navan_expenses_live,
    sync_navan_user_directory,
    fetch_navan_users_api,
)
from services.navan.navan_client import navan_client, get_group_events

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Navan Travel & Expense Integration"])


@router.get("/api/navan/group-events")
@router.get("/api/travel/navan/group-events")
async def get_navan_group_events(
    days_back: int = Query(30, ge=1, le=3650, description="Lookback window in days"),
    trip_uuid: Optional[str] = Query(None, description="Direct Navan trip UUID to reconstruct or filter"),
):
    """
    Exposes a GET /api/navan/group-events?days_back=30&trip_uuid=... endpoint that converts days_back
    into Epoch seconds (createdFrom and createdTo), calls the get_group_events reconstruction service,
    and returns the grouped JSON payload.
    """
    now = datetime.now(timezone.utc)
    created_to = int(now.timestamp())
    created_from = int((now - timedelta(days=days_back)).timestamp())

    try:
        grouped_events = await get_group_events(
            created_from=created_from,
            created_to=created_to,
            trip_uuid=trip_uuid,
        )
        return grouped_events
    except Exception as e:
        logger.exception("Navan group-events error: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to reconstruct Navan group events: {str(e)}",
        )


@router.get("/api/travel/navan/trips/{trip_uuid}")
@router.get("/api/navan/trips/{trip_uuid}")
async def get_navan_trip(
    trip_uuid: str,
    include_transactions: bool = Query(True, description="Whether to include transaction records"),
):
    """
    Retrieves all bookings associated with a specific trip UUID from the Navan API.
    According to Navan API docs: GET /v1/bookings?tripUuid=<trip-uuid> pulls every booking
    associated with that trip, allowing complete retrieval of group trips and invited trips.
    """
    clean_uuid = trip_uuid.strip()
    if not clean_uuid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="trip_uuid is required")

    try:
        res = await navan_client.fetch_trip_bookings(clean_uuid, include_transactions=include_transactions)
        return res
    except Exception as e:
        logger.exception("Error querying Navan trip %s: %s", clean_uuid, e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch trip {clean_uuid}: {str(e)}",
        )


@router.post("/api/travel/navan/trips/{trip_uuid}/sync")
@router.post("/api/navan/trips/{trip_uuid}/sync")
async def sync_navan_trip(trip_uuid: str):
    """
    Directly pulls all bookings for the specified trip UUID from Navan and synchronizes
    them into local database tables (navan_bookings, travel_events, event_attendees).
    """
    clean_uuid = trip_uuid.strip()
    if not clean_uuid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="trip_uuid is required")

    try:
        res = await sync_navan_to_database(trip_uuid=clean_uuid)
        return res
    except Exception as e:
        logger.exception("Error syncing Navan trip %s: %s", clean_uuid, e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to sync trip {clean_uuid}: {str(e)}",
        )


@router.get("/api/travel/navan/bookings/by-uuid/{booking_uuid}")
@router.get("/api/navan/bookings/by-uuid/{booking_uuid}")
async def get_navan_booking_by_uuid(
    booking_uuid: str,
    include_transactions: bool = Query(True, description="Whether to include transaction records"),
):
    """
    Directly retrieves a single booking by bookingUuid from Navan:
    GET /v1/bookings?bookingUuid=<booking-uuid>
    """
    clean_uuid = booking_uuid.strip()
    if not clean_uuid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="booking_uuid is required")

    try:
        res = await navan_client.fetch_single_booking(clean_uuid, include_transactions=include_transactions)
        if not res or not res.get("bookings"):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No booking found with bookingUuid {clean_uuid}",
            )
        return {
            "booking": res["bookings"][0],
            "raw": res,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error querying Navan booking %s: %s", clean_uuid, e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch booking {clean_uuid}: {str(e)}",
        )


@router.get("/api/travel/navan/status")
@router.get("/api/navan/status")
async def navan_status():
    """Returns the current connection, token, and IP validation state with Navan."""
    status_info = await get_navan_connection_status()
    # Check database counts as well
    db_bookings_count = 0
    db_expenses_count = 0
    try:
        b_row = await fetch_one("SELECT COUNT(*) as count FROM navan_bookings")
        if b_row:
            db_bookings_count = int(b_row["count"])
        e_row = await fetch_one("SELECT COUNT(*) as count FROM navan_expenses")
        if e_row:
            db_expenses_count = int(e_row["count"])
    except Exception:
        pass

    status_info["database"] = {
        "stored_bookings": db_bookings_count,
        "stored_expenses": db_expenses_count,
    }
    return status_info


class NavanSyncRequest(BaseModel):
    trip_uuid: Optional[str] = None
    date_filter_type: Optional[str] = None  # "created" or "startDate"
    from_date: Optional[Union[int, str]] = None
    to_date: Optional[Union[int, str]] = None
    start_date_from: Optional[Union[int, str]] = None
    start_date_to: Optional[Union[int, str]] = None
    created_from: Optional[Union[int, str]] = None
    created_to: Optional[Union[int, str]] = None


@router.post("/api/travel/navan/sync")
@router.post("/api/navan/sync")
async def navan_sync(
    payload: Optional[NavanSyncRequest] = None,
    trip_uuid: Optional[str] = Query(None),
    date_filter_type: Optional[str] = Query(None),
    from_date: Optional[Union[int, str]] = Query(None),
    to_date: Optional[Union[int, str]] = Query(None),
    start_date_from: Optional[Union[int, str]] = Query(None),
    start_date_to: Optional[Union[int, str]] = Query(None),
    created_from: Optional[Union[int, str]] = Query(None),
    created_to: Optional[Union[int, str]] = Query(None),
):
    """Triggers real-time synchronization of Navan bookings and expenses into the local database."""
    try:
        t_uuid = payload.trip_uuid if payload and payload.trip_uuid else trip_uuid
        d_type = payload.date_filter_type if payload and payload.date_filter_type else date_filter_type
        f_date = payload.from_date if payload and payload.from_date is not None else from_date
        t_date = payload.to_date if payload and payload.to_date is not None else to_date
        s_from = payload.start_date_from if payload and payload.start_date_from is not None else start_date_from
        s_to = payload.start_date_to if payload and payload.start_date_to is not None else start_date_to
        c_from = payload.created_from if payload and payload.created_from is not None else created_from
        c_to = payload.created_to if payload and payload.created_to is not None else created_to

        result = await sync_navan_to_database(
            trip_uuid=t_uuid,
            date_filter_type=d_type,
            from_date=f_date,
            to_date=t_date,
            start_date_from=s_from,
            start_date_to=s_to,
            created_from=c_from,
            created_to=c_to,
        )
        return result
    except Exception as e:
        logger.exception("Navan sync error: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to synchronize with Navan: {str(e)}",
        )


@router.get("/api/travel/navan/events")
@router.get("/api/navan/events")
async def get_navan_events(
    event_status: Optional[str] = Query(None, description="Filter by event status: ongoing (in-progress), completed, confirmed, or ALL"),
):
    """
    Returns events and their attendee rosters that are synchronized from Navan bookings,
    with explicit grouping and breakdown for in-progress and completed expeditions.
    """
    where_parts = ["(e.description ILIKE '%Navan%' OR EXISTS (SELECT 1 FROM navan_bookings nb WHERE nb.event_id = e.id))"]
    params: List[Any] = []
    
    if isinstance(event_status, str) and event_status.upper() != "ALL":
        where_parts.append(f"e.status = ${len(params) + 1}")
        params.append(event_status.lower())

    query = f"""
        SELECT e.id, e.title, e.event_type, e.location, e.venue, e.start_date, e.end_date,
               e.coordinator_name, e.coordinator_email, e.status, e.description,
               COUNT(DISTINCT a.id) as attendees_count,
               GREATEST(COALESCE(SUM(b.total_spent), 0), COALESCE(nb.active_spend, 0)) as total_spent,
               GREATEST(COALESCE(SUM(b.total_allocated), 0), 10000.0) as total_budget
        FROM travel_events e
        LEFT JOIN event_attendees a ON e.id = a.event_id
        LEFT JOIN travel_budgets b ON e.id = b.event_id
        LEFT JOIN (
            SELECT event_id,
                   SUM(usd_grand_total) FILTER (WHERE booking_status IN ('CONFIRMED', 'TICKETED')) as active_spend
            FROM navan_bookings
            WHERE event_id IS NOT NULL
            GROUP BY event_id
        ) nb ON nb.event_id = e.id
        WHERE {" AND ".join(where_parts)}
        GROUP BY e.id, nb.active_spend
        ORDER BY e.start_date DESC
    """
    try:
        events = await fetch_all(query, *params)

        # Fetch all attendee rosters in one query instead of one per event
        rosters: Dict[Any, List[Dict[str, Any]]] = {}
        if events:
            attendees = await fetch_all("""
                SELECT event_id, id, attendee_name, attendee_email, role_in_event, attendance_status,
                       flight_details, lodging_details, stipend_amount, notes
                FROM event_attendees
                WHERE event_id = ANY($1::uuid[])
                ORDER BY attendee_name ASC
            """, [ev["id"] for ev in events])
            for a in attendees:
                ad = dict(a)
                event_id = ad.pop("event_id")
                ad["id"] = str(ad["id"])
                ad["stipend_amount"] = float(ad["stipend_amount"] or 0.0)
                rosters.setdefault(event_id, []).append(ad)

        results = []
        for ev in events:
            ev_dict = dict(ev)
            ev_dict["id"] = str(ev_dict["id"])
            ev_dict["start_date"] = ev_dict["start_date"].isoformat() if ev_dict.get("start_date") else None
            ev_dict["end_date"] = ev_dict["end_date"].isoformat() if ev_dict.get("end_date") else None
            ev_dict["total_spent"] = float(ev_dict.get("total_spent") or 0.0)
            ev_dict["total_budget"] = float(ev_dict.get("total_budget") or 0.0)
            ev_dict["roster"] = rosters.get(ev["id"], [])
            results.append(ev_dict)

        return {
            "total": len(results),
            "events": results,
        }
    except Exception as e:
        logger.exception("Error querying Navan events: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to query Navan events: {str(e)}",
        )


@router.get("/api/travel/navan/bookings")
@router.get("/api/navan/bookings")
async def get_navan_bookings(
    booking_type: Optional[str] = Query(None, description="FLIGHT, HOTEL, CAR, RAIL, or ALL"),
    booking_status: Optional[str] = Query(None, description="CONFIRMED, CANCELLED, PENDING, or ALL"),
    trip_uuid: Optional[str] = Query(None, description="Filter by Navan trip UUID (group/individual trip)"),
    booking_uuid: Optional[str] = Query(None, description="Filter by Navan booking UUID"),
    search: Optional[str] = Query(None, description="Search traveler name, vendor, route, or trip"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """Retrieves synchronized Navan bookings with search, filter, and tripUuid / bookingUuid capabilities."""
    conditions = ["1=1"]
    params: List[Any] = []
    idx = 1

    if booking_type and booking_type.upper() != "ALL":
        conditions.append(f"booking_type = ${idx}")
        params.append(booking_type.upper())
        idx += 1

    if booking_status and booking_status.upper() != "ALL":
        conditions.append(f"booking_status = ${idx}")
        params.append(booking_status.upper())
        idx += 1

    if trip_uuid:
        t_clean = trip_uuid.strip()
        conditions.append(f"(trip_uuid = ${idx} OR (raw_data->'tripUuids') ? ${idx})")
        params.append(t_clean)
        idx += 1

    if booking_uuid:
        b_clean = booking_uuid.strip()
        conditions.append(f"(uuid = ${idx} OR booking_id = ${idx})")
        params.append(b_clean)
        idx += 1

    if search:
        s_term = f"%{search}%"
        conditions.append(
            f"(traveler_name ILIKE ${idx} OR vendor ILIKE ${idx} OR origin ILIKE ${idx} OR destination ILIKE ${idx} OR trip_name ILIKE ${idx})"
        )
        params.append(s_term)
        idx += 1

    where_clause = " AND ".join(conditions)
    query = f"""
        SELECT id, uuid, booking_id, booking_type, booking_status, trip_name, event_name,
               event_id, traveler_name, traveler_email, vendor, airline_route,
               origin, destination, start_date, end_date, cabin, grand_total,
               usd_grand_total, currency, out_of_policy, out_of_policy_violations,
               approval_status, hotel_name, car_type, synced_at,
               rental_company_name, rental_company_logo_url, vehicle_name, car_description,
               car_image_url, pickup_time, drop_off_time, departure_address, arrival_address,
               passengers, bags, mileage, standard_fare, offered_fare, base_fare, fare_tax,
               flight_number, airline_code, confirmation_number, cabin_class,
               departure_airport_code, arrival_airport_code, hotel_telephone, hotel_address,
               hotel_room_name, hotel_city_name, employee_id, trip_uuid
        FROM navan_bookings
        WHERE {where_clause}
        ORDER BY start_date ASC
        LIMIT ${idx} OFFSET ${idx + 1}
    """
    params.extend([limit, offset])

    try:
        rows = await fetch_all(query, *params)
        count_query = f"SELECT COUNT(*) as count FROM navan_bookings WHERE {where_clause}"
        total_row = await fetch_one(count_query, *params[:-2])
        total = int(total_row["count"]) if total_row else 0

        results = []
        for r in rows:
            d = dict(r)
            if "id" in d and d["id"]:
                d["id"] = str(d["id"])
            if "event_id" in d and d["event_id"]:
                d["event_id"] = str(d["event_id"])
            if "trip_uuid" in d and d["trip_uuid"]:
                d["trip_uuid"] = str(d["trip_uuid"])
            if "start_date" in d and d["start_date"]:
                d["start_date"] = d["start_date"].isoformat()
            if "end_date" in d and d["end_date"]:
                d["end_date"] = d["end_date"].isoformat()
            if "pickup_time" in d and d["pickup_time"]:
                d["pickup_time"] = d["pickup_time"].isoformat()
            if "drop_off_time" in d and d["drop_off_time"]:
                d["drop_off_time"] = d["drop_off_time"].isoformat()
            if "synced_at" in d and d["synced_at"]:
                d["synced_at"] = d["synced_at"].isoformat()
            if "grand_total" in d and d["grand_total"] is not None:
                d["grand_total"] = float(d["grand_total"])
            if "usd_grand_total" in d and d["usd_grand_total"] is not None:
                d["usd_grand_total"] = float(d["usd_grand_total"])
            if "standard_fare" in d and d["standard_fare"] is not None:
                d["standard_fare"] = float(d["standard_fare"])
            if "offered_fare" in d and d["offered_fare"] is not None:
                d["offered_fare"] = float(d["offered_fare"])
            if "base_fare" in d and d["base_fare"] is not None:
                d["base_fare"] = float(d["base_fare"])
            if "fare_tax" in d and d["fare_tax"] is not None:
                d["fare_tax"] = float(d["fare_tax"])
            results.append(d)

        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "bookings": results,
        }
    except Exception as e:
        logger.exception("Error querying navan_bookings: %s", e)
        # Fallback to direct live fetch
        fallback = await fetch_navan_bookings_live(
            size=limit,
            booking_type=booking_type,
            booking_status=booking_status,
            include_transactions=True,
        )
        return {
            "total": fallback.get("total", 0),
            "limit": limit,
            "offset": offset,
            "bookings": fallback.get("bookings", []),
        }


@router.get("/api/travel/navan/bookings/live")
@router.get("/api/navan/bookings/live")
async def get_live_navan_bookings(
    start_date_from: Optional[str] = Query(None, description="Start date from (e.g. 2026-01-01 or Unix epoch seconds)"),
    start_date_to: Optional[str] = Query(None, description="Start date to (e.g. 2026-10-22 or Unix epoch seconds)"),
    created_from: Optional[str] = Query(None, description="Created from (e.g. 2026-01-01 or Unix epoch seconds)"),
    created_to: Optional[str] = Query(None, description="Created to (e.g. 2026-10-22 or Unix epoch seconds)"),
    booking_type: Optional[str] = Query(None, description="FLIGHT, HOTEL, CAR, RAIL, or ALL"),
    booking_status: Optional[str] = Query(None, description="CONFIRMED, CANCELLED, PENDING, or ALL"),
    page: int = Query(0, ge=0),
    size: int = Query(10, ge=1, le=100),
    fetch_all: bool = Query(False, description="Whether to paginate through all pages"),
):
    """
    Direct live query to Navan /v1/bookings API.
    Normalizes records and extracts embedded transactions.
    """
    try:
        return await navan_client.fetch_bookings(
            start_date_from=start_date_from,
            start_date_to=start_date_to,
            created_from=created_from,
            created_to=created_to,
            booking_type=booking_type,
            booking_status=booking_status,
            page=page,
            size=size,
            fetch_all_pages=fetch_all,
            include_transactions=True,
        )
    except Exception as e:
        logger.exception("Navan live bookings query failed: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Navan live bookings query failed: {str(e)}",
        )


@router.get("/api/travel/navan/expenses/live")
@router.get("/api/navan/expenses/live")
async def get_live_navan_expenses(
    from_date: Optional[str] = Query(None, description="Date from (e.g. 2026-01-01 or Unix epoch seconds)"),
    to_date: Optional[str] = Query(None, description="Date to (e.g. 2026-10-22 or Unix epoch seconds)"),
    page: int = Query(0, ge=0),
    size: int = Query(50, ge=1, le=100),
    fetch_all: bool = Query(False, description="Whether to paginate through all pages"),
):
    """
    Direct live query to Navan Liquid Expense API.
    Captures 403 Forbidden with clear diagnostic instructions if Liquid is not enabled for tenant.
    """
    try:
        return await navan_client.fetch_expenses(
            from_date=from_date,
            to_date=to_date,
            page=page,
            size=size,
            fetch_all_pages=fetch_all,
        )
    except Exception as e:
        logger.exception("Navan live expenses query failed: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Navan live expenses query failed: {str(e)}",
        )


@router.get("/api/travel/navan/bookings-by-user")
@router.get("/api/navan/bookings-by-user")
async def get_navan_bookings_by_user(
    booking_type: Optional[str] = Query(None, description="FLIGHT, HOTEL, CAR, RAIL, or ALL"),
    booking_status: Optional[str] = Query(None, description="CONFIRMED, CANCELLED, PENDING, or ALL"),
    search: Optional[str] = Query(None, description="Search traveler name or email"),
):
    """
    Returns every synchronized Navan booking, grouped by traveler (email, else name).
    Each user carries their booking count, spend per currency-agnostic USD total, and bookings.
    """
    conditions = ["1=1"]
    params: List[Any] = []

    if booking_type and booking_type.upper() != "ALL":
        params.append(booking_type.upper())
        conditions.append(f"nb.booking_type = ${len(params)}")
    if booking_status and booking_status.upper() != "ALL":
        params.append(booking_status.upper())
        conditions.append(f"nb.booking_status = ${len(params)}")
    if search:
        params.append(f"%{search}%")
        conditions.append(f"(nb.traveler_name ILIKE ${len(params)} OR nb.traveler_email ILIKE ${len(params)})")

    query = f"""
        SELECT nb.id, nb.uuid, nb.booking_id, nb.booking_type, nb.booking_status, nb.trip_name,
               nb.event_id, e.title AS event_title, nb.traveler_name, nb.traveler_email,
               nb.vendor, nb.origin, nb.destination, nb.start_date, nb.end_date,
               nb.grand_total, nb.usd_grand_total, nb.currency, nb.out_of_policy,
               nb.approval_status, nb.confirmation_number, nb.employee_id
        FROM navan_bookings nb
        LEFT JOIN travel_events e ON e.id = nb.event_id
        WHERE {" AND ".join(conditions)}
        ORDER BY nb.traveler_name ASC, nb.start_date ASC NULLS LAST
    """
    try:
        rows = await fetch_all(query, *params)
    except Exception as e:
        logger.exception("Error querying bookings by user: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch bookings by user: {str(e)}",
        )

    users: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        key = (d.get("traveler_email") or d.get("traveler_name") or "").strip().lower()
        user = users.setdefault(key, {
            "traveler_name": d.get("traveler_name"),
            "traveler_email": d.get("traveler_email"),
            "employee_id": d.get("employee_id"),
            "bookings_count": 0,
            "total_spend_usd": 0.0,
            "by_type": {},
            "bookings": [],
        })
        for k in ("id", "event_id"):
            if d.get(k):
                d[k] = str(d[k])
        for k in ("start_date", "end_date"):
            if d.get(k):
                d[k] = d[k].isoformat()
        for k in ("grand_total", "usd_grand_total"):
            if d.get(k) is not None:
                d[k] = float(d[k])

        user["bookings_count"] += 1
        if (d.get("booking_status") or "").upper() in ("CONFIRMED", "TICKETED"):
            user["total_spend_usd"] = round(user["total_spend_usd"] + (d.get("usd_grand_total") or 0.0), 2)
        b_type = d.get("booking_type")
        user["by_type"][b_type] = user["by_type"].get(b_type, 0) + 1
        user["bookings"].append(d)

    grouped = sorted(users.values(), key=lambda u: (u["traveler_name"] or "").lower())
    return {
        "total_users": len(grouped),
        "total_bookings": len(rows),
        "users": grouped,
    }


@router.get("/api/travel/navan/expenses")
@router.get("/api/navan/expenses")
async def get_navan_expenses(
    category: Optional[str] = Query(None, description="flight, lodging, meals, baggage, or ALL"),
    search: Optional[str] = Query(None, description="Search user name, merchant, or report"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """Retrieves synchronized Navan Liquid expense transactions."""
    conditions = ["1=1"]
    params: List[Any] = []
    idx = 1

    if category and category.upper() != "ALL":
        conditions.append(f"LOWER(category) = LOWER(${idx})")
        params.append(category)
        idx += 1

    if search:
        s_term = f"%{search}%"
        conditions.append(f"(user_name ILIKE ${idx} OR merchant_name ILIKE ${idx} OR report_id ILIKE ${idx})")
        params.append(s_term)
        idx += 1

    where_clause = " AND ".join(conditions)
    query = f"""
        SELECT id, transaction_id, report_id, user_name, user_email, merchant_name,
               amount, usd_amount, currency, category, payment_method, status,
               transaction_date, receipt_url, policy_compliant, approver_name, synced_at
        FROM navan_expenses
        WHERE {where_clause}
        ORDER BY transaction_date DESC
        LIMIT ${idx} OFFSET ${idx + 1}
    """
    params.extend([limit, offset])

    try:
        rows = await fetch_all(query, *params)
        count_query = f"SELECT COUNT(*) as count FROM navan_expenses WHERE {where_clause}"
        total_row = await fetch_one(count_query, *params[:-2])
        total = int(total_row["count"]) if total_row else 0

        results = []
        for r in rows:
            d = dict(r)
            if "id" in d and d["id"]:
                d["id"] = str(d["id"])
            if "transaction_date" in d and d["transaction_date"]:
                d["transaction_date"] = d["transaction_date"].isoformat()
            if "synced_at" in d and d["synced_at"]:
                d["synced_at"] = d["synced_at"].isoformat()
            if "amount" in d and d["amount"] is not None:
                d["amount"] = float(d["amount"])
            if "usd_amount" in d and d["usd_amount"] is not None:
                d["usd_amount"] = float(d["usd_amount"])
            results.append(d)

        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "expenses": results,
        }
    except Exception as e:
        logger.exception("Error querying navan_expenses: %s", e)
        fallback = await fetch_navan_expenses_live(size=limit, category=category)
        return {
            "total": fallback.get("total", 0),
            "limit": limit,
            "offset": offset,
            "expenses": fallback.get("expenses", []),
        }


@router.get("/api/travel/navan/overview")
@router.get("/api/navan/overview")
async def get_navan_overview():
    """Aggregates high-level Navan metrics across bookings, expenses, policies, and trips."""
    # Ensure tables populated
    status_info = await get_navan_connection_status()
    try:
        # 1. Total bookings stats
        booking_stats = await fetch_one("""
            SELECT
                COUNT(*) as total_bookings,
                COALESCE(SUM(usd_grand_total), 0) as total_booking_spend,
                COUNT(*) FILTER (WHERE booking_type = 'FLIGHT') as flights_count,
                COUNT(*) FILTER (WHERE booking_type = 'HOTEL') as hotels_count,
                COUNT(*) FILTER (WHERE booking_type = 'CAR') as cars_count,
                COUNT(*) FILTER (WHERE booking_type = 'RAIL') as rail_count,
                COUNT(*) FILTER (WHERE out_of_policy = TRUE) as out_of_policy_count,
                COUNT(*) FILTER (WHERE approval_status = 'PENDING_REVIEW') as pending_approvals
            FROM navan_bookings
        """)

        # 2. Total expenses stats
        expense_stats = await fetch_one("""
            SELECT
                COUNT(*) as total_transactions,
                COALESCE(SUM(usd_amount), 0) as total_expense_spend,
                COUNT(*) FILTER (WHERE policy_compliant = FALSE) as non_compliant_expenses
            FROM navan_expenses
        """)

        # 3. Category distribution
        categories = await fetch_all("""
            SELECT category, COUNT(*) as count, COALESCE(SUM(usd_amount), 0) as amount
            FROM navan_expenses
            GROUP BY category
            ORDER BY amount DESC
        """)

        # 4. Recent bookings
        recent_bookings = await fetch_all("""
            SELECT uuid, booking_id, booking_type, traveler_name, vendor, origin, destination,
                   start_date, usd_grand_total, booking_status, out_of_policy
            FROM navan_bookings
            ORDER BY created_at DESC
            LIMIT 5
        """)

        # 5. Recent expenses
        recent_expenses = await fetch_all("""
            SELECT transaction_id, user_name, merchant_name, category, usd_amount,
                   transaction_date, status
            FROM navan_expenses
            ORDER BY transaction_date DESC
            LIMIT 5
        """)

        formatted_bookings = []
        for b in recent_bookings:
            d = dict(b)
            if d.get("start_date"):
                d["start_date"] = d["start_date"].isoformat()
            if d.get("usd_grand_total") is not None:
                d["usd_grand_total"] = float(d["usd_grand_total"])
            formatted_bookings.append(d)

        formatted_expenses = []
        for e in recent_expenses:
            d = dict(e)
            if d.get("transaction_date"):
                d["transaction_date"] = d["transaction_date"].isoformat()
            if d.get("usd_amount") is not None:
                d["usd_amount"] = float(d["usd_amount"])
            formatted_expenses.append(d)

        cat_list = [
            {"category": c["category"], "count": int(c["count"]), "amount": float(c["amount"])}
            for c in categories
        ]

        return {
            "connection": status_info,
            "metrics": {
                "total_bookings": int(booking_stats["total_bookings"]) if booking_stats else 0,
                "total_booking_spend": float(booking_stats["total_booking_spend"]) if booking_stats else 0.0,
                "flights_count": int(booking_stats["flights_count"]) if booking_stats else 0,
                "hotels_count": int(booking_stats["hotels_count"]) if booking_stats else 0,
                "cars_count": int(booking_stats["cars_count"]) if booking_stats else 0,
                "rail_count": int(booking_stats["rail_count"]) if booking_stats else 0,
                "out_of_policy_count": int(booking_stats["out_of_policy_count"]) if booking_stats else 0,
                "pending_approvals": int(booking_stats["pending_approvals"]) if booking_stats else 0,
                "total_transactions": int(expense_stats["total_transactions"]) if expense_stats else 0,
                "total_expense_spend": float(expense_stats["total_expense_spend"]) if expense_stats else 0.0,
                "non_compliant_expenses": int(expense_stats["non_compliant_expenses"]) if expense_stats else 0,
            },
            "category_distribution": cat_list,
            "recent_bookings": formatted_bookings,
            "recent_expenses": formatted_expenses,
        }
    except Exception as e:
        logger.exception("Navan overview error: %s", e)
        return {
            "connection": status_info,
            "metrics": {
                "total_bookings": 0,
                "total_booking_spend": 0.0,
                "flights_count": 0,
                "hotels_count": 0,
                "cars_count": 0,
                "rail_count": 0,
                "out_of_policy_count": 0,
                "pending_approvals": 0,
                "total_transactions": 0,
                "total_expense_spend": 0.0,
                "non_compliant_expenses": 0,
            },
            "category_distribution": [],
            "recent_bookings": [],
            "recent_expenses": [],
        }


# ---------------------------------------------------------------------------
# Roster & User Directory Sync Endpoints (GET /v1/users Integration)
# ---------------------------------------------------------------------------
@router.post("/api/travel/navan/sync-users")
@router.post("/api/navan/sync-users")
async def trigger_navan_users_sync():
    """
    Triggers enterprise Roster & User Directory Synchronization.
    Calls Navan Open API GET /v1/users to update participant profiles, VIP tiers,
    policy levels, and department mappings.
    """
    try:
        res = await sync_navan_user_directory()
        return res
    except Exception as e:
        logger.exception("Error during Navan user directory sync: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to synchronize Navan user directory: {str(e)}",
        )


@router.get("/api/travel/navan/users")
@router.get("/api/navan/users")
async def get_navan_users(
    search: Optional[str] = Query(None, description="Search by name, email, or department"),
    department: Optional[str] = Query(None, description="Filter by department"),
    vip_only: Optional[bool] = Query(None, description="Filter for VIP participants"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """
    Returns company user directory synchronized with Navan Open API,
    including VIP tier status, policy level, department, and manager hierarchy.
    """
    conditions = ["1=1"]
    params: List[Any] = []
    idx = 1

    if search:
        s_term = f"%{search}%"
        conditions.append(f"(full_name ILIKE ${idx} OR email ILIKE ${idx} OR department ILIKE ${idx})")
        params.append(s_term)
        idx += 1

    if department:
        conditions.append(f"department ILIKE ${idx}")
        params.append(f"%{department}%")
        idx += 1

    if vip_only is True:
        conditions.append("vip = TRUE")

    where_clause = " AND ".join(conditions)
    query = f"""
        SELECT id, email, full_name, department, job_title, employee_id, navan_id,
               cost_centre, region, subsidiary, manager_name, manager_email,
               approver_name, approver_email, policy_level, policy_name, vip,
               phone_number, is_active, navan_synced_at, created_at
        FROM users
        WHERE {where_clause}
        ORDER BY vip DESC, full_name ASC
        LIMIT ${idx} OFFSET ${idx + 1}
    """
    params.extend([limit, offset])

    try:
        rows = await fetch_all(query, *params)
        count_query = f"SELECT COUNT(*) as count FROM users WHERE {where_clause}"
        total_row = await fetch_one(count_query, *params[:-2])
        total = int(total_row["count"]) if total_row else 0

        users_list = []
        for r in rows:
            d = dict(r)
            if "id" in d and d["id"]:
                d["id"] = str(d["id"])
            if "navan_synced_at" in d and d["navan_synced_at"]:
                d["navan_synced_at"] = d["navan_synced_at"].isoformat()
            if "created_at" in d and d["created_at"]:
                d["created_at"] = d["created_at"].isoformat()
            users_list.append(d)

        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "users": users_list,
        }
    except Exception as e:
        logger.exception("Error querying users directory: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch user directory: {str(e)}",
        )


@router.get("/api/travel/vehicles/by-event/{event_id}")
@router.get("/api/travel/navan/vehicles/by-event/{event_id}")
async def get_vehicles_by_event(event_id: str):
    """
    Retrieves vehicles and car rental bookings strictly assigned to the given event ID,
    completely aligned with the Navan Open API Car schema.
    """
    query = """
        SELECT id, vehicle_name, make, model, year, rental_agency, rental_company_name,
               rental_company_logo_url, vehicle_class, car_description, car_image_url,
               license_plate, confirmation_code, confirmation_number, seating_capacity,
               cargo_cases_capacity, passengers, bags, mileage, assigned_event_id,
               assigned_driver, seat_layout, current_passengers, daily_rate_usd, total_cost_usd,
               amount, currency, status, notes, traveler_name, traveler_email,
               pickup_time, drop_off_time, departure_address, arrival_address,
               departure_status, departure_location, departure_time, departure_message,
               booking_id, booking_status, employee_id, created_at, updated_at
        FROM travel_vehicles
        WHERE assigned_event_id::text = $1
        ORDER BY pickup_time ASC NULLS LAST, created_at ASC
    """
    try:
        rows = await fetch_all(query, event_id.strip())
        vehicles = []
        for r in rows:
            d = dict(r)
            if "id" in d and d["id"]:
                d["id"] = str(d["id"])
            if "assigned_event_id" in d and d["assigned_event_id"]:
                d["assigned_event_id"] = str(d["assigned_event_id"])
            if "pickup_time" in d and d["pickup_time"]:
                d["pickup_time"] = d["pickup_time"].isoformat()
            if "drop_off_time" in d and d["drop_off_time"]:
                d["drop_off_time"] = d["drop_off_time"].isoformat()
            if "created_at" in d and d["created_at"]:
                d["created_at"] = d["created_at"].isoformat()
            if "updated_at" in d and d["updated_at"]:
                d["updated_at"] = d["updated_at"].isoformat()
            if "daily_rate_usd" in d and d["daily_rate_usd"] is not None:
                d["daily_rate_usd"] = float(d["daily_rate_usd"])
            if "total_cost_usd" in d and d["total_cost_usd"] is not None:
                d["total_cost_usd"] = float(d["total_cost_usd"])
            if "amount" in d and d["amount"] is not None:
                d["amount"] = float(d["amount"])
            vehicles.append(d)

        return {
            "event_id": event_id,
            "total": len(vehicles),
            "vehicles": vehicles,
        }
    except Exception as e:
        logger.exception("Error querying vehicles for event %s: %s", event_id, e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch vehicles for event: {str(e)}",
        )

