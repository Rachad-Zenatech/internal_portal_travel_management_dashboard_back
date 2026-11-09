"""
FastAPI router for the Duffel travel booking module (flights, hotels/stays, rental cars).
All Duffel traffic happens server-side; responses use application-owned shapes only.
Authorization: every endpoint requires an authenticated user; booking-level access is enforced in the service layer
(owner / authorised booker, or the DUFFEL_ADMIN permission module for delegated and administrative access).
"""
import logging
from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from models.duffel.duffel_model import (
    BookRequest,
    CancelConfirmRequest,
    CarSearchCriteria,
    CheckoutRequest,
    FlightSearchCriteria,
    PayHoldRequest,
    StayRatesRequest,
    StaySearchCriteria,
    TripCreate,
)
from services.duffel import duffel_service as svc
from services.duffel import duffel_webhook_service as hooks
from services.microsoft_graph.graph_service import search_user_profiles
from services.shared.core.auth_service import get_current_user_id_dependency

logger = logging.getLogger("duffel_router")

router = APIRouter(prefix="/api/travel/duffel", tags=["Duffel Travel Booking"])
webhook_router = APIRouter(tags=["Duffel Webhooks"])  # unauthenticated: authenticated by signature

User = Depends(get_current_user_id_dependency)


def _ip(request: Request) -> Optional[str]:
    return request.client.host if request.client else None


async def _run(coro):
    """Translate service errors into HTTP errors with a string `detail` (what the frontend API client expects)."""
    try:
        return await coro
    except svc.DuffelServiceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail, headers={"X-Duffel-Error-Code": exc.code or ""})


@router.get("/status")
async def duffel_status(refresh: bool = False, user_id: UUID = User):
    out = await svc.get_status(refresh)
    out["permissions"] = {
        "admin_read": await svc.has_admin_action(user_id, "READ"),
        "book_on_behalf": await svc.has_admin_action(user_id, "CREATE"),
    }
    return out


@router.get("/sandbox-preset")
async def sandbox_preset(user_id: UUID = User):
    return svc.get_sandbox_preset()


@router.get("/places")
async def places(q: str = Query("", max_length=80), user_id: UUID = User):
    return await _run(svc.suggest_places(q))


@router.get("/locations")
async def locations(q: str = Query("", max_length=120), user_id: UUID = User):
    return await svc.search_locations(q)


# --- search ------------------------------------------------------------------
@router.post("/flights/search")
async def flights_search(criteria: FlightSearchCriteria, user_id: UUID = User):
    return await _run(svc.search_flights(user_id, criteria))


@router.post("/stays/search")
async def stays_search(criteria: StaySearchCriteria, user_id: UUID = User):
    return await _run(svc.search_stays(user_id, criteria))


@router.post("/stays/rates")
async def stays_rates(req: StayRatesRequest, user_id: UUID = User):
    return await _run(svc.get_stay_rates(user_id, req.session_id, req.search_result_id))


@router.post("/cars/search")
async def cars_search(criteria: CarSearchCriteria, user_id: UUID = User):
    return await _run(svc.search_cars(user_id, criteria))


@router.get("/searches/{session_id}")
async def search_session(session_id: UUID, user_id: UUID = User):
    return await _run(svc.get_search_session(user_id, session_id))


# --- checkout & booking --------------------------------------------------------
@router.post("/checkout")
async def checkout(req: CheckoutRequest, user_id: UUID = User):
    return await _run(svc.prepare_checkout(user_id, req.session_id, req.product_type, req.provider_ref))


@router.post("/book")
async def book(req: BookRequest, request: Request, user_id: UUID = User):
    return await _run(svc.book(user_id, req, _ip(request)))


# --- bookings & trips ------------------------------------------------------------
@router.get("/bookings")
async def bookings(
    q: Optional[str] = Query(None, max_length=100),
    product: Optional[str] = Query(None, pattern="^(flight|stay|car)$"),
    status: Optional[str] = Query(None, pattern="^(confirmed|cancelled|pending|failed)$"),
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    scope: str = Query("mine", pattern="^(mine|all)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user_id: UUID = User,
):
    return await _run(svc.list_bookings(
        user_id, q=q, product=product, status=status, date_from=date_from, date_to=date_to,
        scope=scope, page=page, page_size=page_size))


@router.get("/bookings/{booking_id}")
async def booking_detail(booking_id: UUID, user_id: UUID = User):
    return await _run(svc.get_booking(user_id, booking_id))


@router.post("/bookings/{booking_id}/refresh")
async def booking_refresh(booking_id: UUID, user_id: UUID = User):
    return await _run(svc.refresh_booking(user_id, booking_id))


@router.post("/bookings/{booking_id}/pay")
async def booking_pay(booking_id: UUID, req: PayHoldRequest, user_id: UUID = User):
    return await _run(svc.pay_hold(user_id, booking_id, req))


@router.post("/bookings/{booking_id}/cancellation-quote")
async def cancellation_quote(booking_id: UUID, user_id: UUID = User):
    return await _run(svc.quote_cancellation(user_id, booking_id))


@router.post("/bookings/{booking_id}/cancel")
async def cancellation_confirm(booking_id: UUID, req: CancelConfirmRequest, request: Request, user_id: UUID = User):
    return await _run(svc.confirm_cancellation(user_id, booking_id, req, _ip(request)))


@router.get("/trips")
async def trips(scope: str = Query("mine", pattern="^(mine|all)$"), user_id: UUID = User):
    return await _run(svc.list_trips(user_id, scope))


@router.post("/trips")
async def trip_create(req: TripCreate, user_id: UUID = User):
    return await _run(svc.create_trip(user_id, req))


@router.get("/directory")
async def directory(q: str = Query("", max_length=80), user_id: UUID = User):
    return await _run(svc.search_directory(user_id, q, search_user_profiles))


# --- admin / ops ---------------------------------------------------------------
@router.post("/admin/reconcile")
async def admin_reconcile(user_id: UUID = User):
    if not await svc.has_admin_action(user_id, "UPDATE"):
        raise HTTPException(status_code=403, detail="Administrative permission required")
    return await hooks.reconcile_once()


# --- webhooks (signature-verified; not user-authenticated) ---------------------------
@webhook_router.post("/api/travel/duffel/webhooks", include_in_schema=False)
async def duffel_webhook(request: Request):
    raw = await request.body()  # the signature covers the raw bytes
    try:
        return await hooks.handle_webhook(raw, request.headers.get("X-Duffel-Signature"))
    except hooks.WebhookError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)
