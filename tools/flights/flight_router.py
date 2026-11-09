import json
import logging
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from models.flights.flight_model import (
    BookingFallbackRequest,
    FlightActivityBatchRequest,
    BookingSessionEventRequest,
    CreateBookingSessionRequest,
    FlightSearchRequest,
    FlightSearchResponse,
    SaveFlightOptionRequest,
)
from postgresql_db.database import execute
from services.shared.reference.airport_service import search_airports
from services.shared.core.auth_service import get_current_user_id_dependency
from services.flights.flight_collector_service import collector_service
from services.flights.flight_session_service import (
    create_booking_session,
    get_activity_events,
    get_booking_session,
    get_recent_sessions,
    record_activity_events,
    get_saved_options,
    record_session_event,
    save_flight_option,
    submit_verification_fallback,
)

logger = logging.getLogger("flight_router")

router = APIRouter(prefix="/api/travel/flights", tags=["Flight Explorer"])


@router.get("/airports")
async def api_search_airports(q: str = Query("", description="Search term for airport code, city, name, or country")):
    """Searchable airport endpoint returning airport name, city, country, and IATA code."""
    return search_airports(q)


@router.post("/search", response_model=FlightSearchResponse)
async def api_search_flights(
    req: FlightSearchRequest,
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Executes flight collection with bounded concurrency and caching."""
    # Validate origin and destination are distinct
    if req.origin_airport.upper() == req.destination_airport.upper():
        raise HTTPException(status_code=400, detail="Origin and destination airports must be different")

    # Validate dates
    if req.trip_type == "round_trip":
        if not req.return_date:
            raise HTTPException(status_code=400, detail="Return date is required for round trip searches")
        if req.return_date < req.departure_date:
            raise HTTPException(status_code=400, detail="Return date cannot be earlier than departure date")

    # Run collector
    response = await collector_service.search(req)

    # Record search query in database for analytics & history
    try:
        await execute(
            """
            INSERT INTO flight_searches (
                user_id, trip_type, origin_airport, destination_airport,
                departure_date, return_date, adults, children, infants,
                cabin, currency, search_market, filters, results_count
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
            """,
            user_id,
            req.trip_type,
            req.origin_airport.upper(),
            req.destination_airport.upper(),
            req.departure_date,
            req.return_date,
            req.adults,
            req.children,
            req.infants,
            req.cabin,
            req.currency,
            req.search_market,
            json.dumps({
                "max_price": req.max_price,
                "max_stops": req.max_stops,
                "preferred_airlines": req.preferred_airlines,
                "excluded_airlines": req.excluded_airlines,
                "max_duration_minutes": req.max_duration_minutes,
                "sort_by": req.sort_by,
            }),
            response.total_results,
        )
    except Exception as e:
        logger.warning(f"Failed to record flight search history: {e}")

    return response


@router.post("/activity")
async def api_record_activity(
    req: FlightActivityBatchRequest,
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Batch-ingests the user's Flight Explorer actions (searches, filters, views, saves, booking steps)."""
    return await record_activity_events(user_id, req)


@router.get("/activity")
async def api_get_activity(
    explorer_session_id: Optional[UUID] = None,
    limit: int = Query(100, ge=1, le=500),
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Returns the user's activity timeline, newest first."""
    return await get_activity_events(user_id, explorer_session_id, limit)


@router.post("/save-option")
async def api_save_flight_option(
    req: SaveFlightOptionRequest,
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Saves a selected flight option to user's saved list."""
    return await save_flight_option(user_id, req)


@router.get("/saved-options")
async def api_get_saved_options(
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Retrieves user's saved flight options."""
    return await get_saved_options(user_id)


@router.post("/sessions")
async def api_create_booking_session(
    req: CreateBookingSessionRequest,
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Initializes a short-lived booking tracking session."""
    return await create_booking_session(user_id, req)


@router.get("/sessions")
async def api_get_recent_sessions(
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Gets recent booking sessions for current user."""
    return await get_recent_sessions(user_id)


@router.get("/sessions/{session_id}")
async def api_get_session_details(
    session_id: UUID,
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Gets details, segments, and audit logs of a booking session."""
    return await get_booking_session(session_id, user_id)


@router.post("/sessions/{session_id}/events")
async def api_record_session_event(
    session_id: UUID,
    req: BookingSessionEventRequest,
    user_id: Optional[UUID] = Depends(get_current_user_id_dependency),
):
    """
    Ingests live telemetry from companion Chrome extension or web application
    (e.g. BOOKING_LINK_OPENED, PRICE_UPDATED, CONFIRMATION_DETECTED).
    """
    return await record_session_event(session_id, user_id, req)


@router.post("/sessions/{session_id}/fallback")
async def api_submit_fallback(
    session_id: UUID,
    req: BookingFallbackRequest,
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """
    Manual verification fallback: submit confirmation reference (PNR), paid amount,
    and optional document upload.
    """
    return await submit_verification_fallback(session_id, user_id, req)


@router.post("/sessions/{session_id}/cancel")
async def api_cancel_session(
    session_id: UUID,
    user_id: UUID = Depends(get_current_user_id_dependency),
):
    """Cancels a booking session."""
    event_req = BookingSessionEventRequest(
        event_type="CANCELLED",
        source="web_app",
        raw_payload={"reason": "User cancelled tracking"},
    )
    return await record_session_event(session_id, user_id, event_req)
