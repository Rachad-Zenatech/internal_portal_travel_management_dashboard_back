"""
FastAPI router for the Sabre sandbox integration (flight search + bookings).
All Sabre traffic happens server-side; credentials and tokens never reach the frontend.
Every endpoint requires an authenticated user. Bookings are owner-scoped; diagnostics need the SABRE_ADMIN module.
"""
import logging
from typing import List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from models.sabre.sabre_model import CancelSabreBooking, CreateSabreBooking, SabreFlightSearch
from services.sabre import sabre_service as svc
from services.shared.reference.airport_service import search_airports
from services.shared.core.auth_service import get_current_user_id_dependency

logger = logging.getLogger("sabre_router")

router = APIRouter(prefix="/api/travel/sabre", tags=["Sabre Sandbox"])

User = Depends(get_current_user_id_dependency)


async def _run(coro):
    try:
        return await coro
    except svc.SabreServiceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail, headers={"X-Sabre-Error-Code": exc.code or ""})


@router.get("/status")
async def sabre_status(user_id: UUID = User):
    return await svc.get_status(user_id)


@router.get("/airports")
async def airports(q: str = Query("", max_length=80), user_id: UUID = User):
    """Airport autocomplete. Sabre Geo Autocomplete is unavailable in CERT, so the built-in airport directory is used."""
    return search_airports(q)


@router.get("/cities/{city}/airports")
async def airports_in_city(city: str, user_id: UUID = User):
    return await _run(svc.city_airports(city))


@router.get("/airlines")
async def airlines(codes: str = Query(..., max_length=60), user_id: UUID = User):
    return await _run(svc.lookup_airlines([c for c in codes.split(",") if c]))


@router.post("/flights/search")
async def flights_search(criteria: SabreFlightSearch, user_id: UUID = User):
    return await _run(svc.search_flights(user_id, criteria))


@router.post("/bookings")
async def booking_create(req: CreateSabreBooking, user_id: UUID = User):
    return await _run(svc.create_booking(user_id, req))


@router.get("/bookings")
async def bookings(user_id: UUID = User):
    return await _run(svc.list_bookings(user_id))


@router.get("/bookings/{booking_id}")
async def booking_detail(booking_id: UUID, user_id: UUID = User):
    return await _run(svc.get_booking(user_id, booking_id))


@router.post("/bookings/{booking_id}/refresh")
async def booking_refresh(booking_id: UUID, user_id: UUID = User):
    return await _run(svc.refresh_booking(user_id, booking_id))


@router.post("/bookings/{booking_id}/cancel")
async def booking_cancel(booking_id: UUID, req: CancelSabreBooking, user_id: UUID = User):
    return await _run(svc.cancel_booking(user_id, booking_id, req.confirm))


@router.get("/diagnostics")
async def diagnostics(user_id: UUID = User):
    return await _run(svc.get_diagnostics(user_id))


@router.post("/diagnostics/probe")
async def diagnostics_probe(user_id: UUID = User):
    return await _run(svc.run_probe(user_id))
