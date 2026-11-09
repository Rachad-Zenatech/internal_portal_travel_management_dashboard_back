"""
FastAPI router for the LiteAPI travel booking module (hotels first). All LiteAPI traffic happens server-side;
responses use application-owned shapes only. Booking access is enforced in the service layer (owner / booker, or the
LITEAPI_ADMIN permission module).
"""
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from models.liteapi.liteapi_model import BookRequest, CancelRequest, HotelSearchCriteria, PrebookRequest
from services.liteapi import liteapi_service as svc
from services.liteapi import liteapi_webhook_service as hooks
from services.microsoft_graph.graph_service import search_user_profiles
from services.shared.core.auth_service import get_current_user_id_dependency

logger = logging.getLogger("liteapi_router")

router = APIRouter(prefix="/api/travel/liteapi", tags=["LiteAPI Travel Booking"])
webhook_router = APIRouter(tags=["LiteAPI Webhooks"])  # unauthenticated: authenticated by shared secret

User = Depends(get_current_user_id_dependency)


async def _run(coro):
    try:
        return await coro
    except svc.LiteAPIServiceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail, headers={"X-LiteAPI-Error-Code": exc.code or ""})


@router.get("/status")
async def liteapi_status(user_id: UUID = User):
    return await svc.get_status(user_id)


@router.get("/directory")
async def directory(q: str = Query("", max_length=80), user_id: UUID = User):
    return await _run(svc.search_directory(q, search_user_profiles))


@router.post("/hotels/search")
async def hotels_search(criteria: HotelSearchCriteria, user_id: UUID = User):
    return await _run(svc.search_hotels(user_id, criteria))


@router.post("/hotels/prebook")
async def hotels_prebook(req: PrebookRequest, user_id: UUID = User):
    return await _run(svc.prebook(user_id, req.session_id, req.offer_id))


@router.post("/hotels/book")
async def hotels_book(req: BookRequest, user_id: UUID = User):
    return await _run(svc.book(user_id, req))


@router.get("/bookings")
async def bookings(
    scope: str = Query("mine", pattern="^(mine|all)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user_id: UUID = User,
):
    return await _run(svc.list_bookings(user_id, scope, page, page_size))


@router.get("/bookings/{booking_id}")
async def booking_detail(booking_id: UUID, user_id: UUID = User):
    return await _run(svc.get_booking(user_id, booking_id))


@router.post("/bookings/{booking_id}/refresh")
async def booking_refresh(booking_id: UUID, user_id: UUID = User):
    return await _run(svc.refresh_booking(user_id, booking_id))


@router.post("/bookings/{booking_id}/cancel")
async def booking_cancel(booking_id: UUID, req: CancelRequest, user_id: UUID = User):
    return await _run(svc.cancel_booking(user_id, booking_id, req.confirm))


@router.post("/admin/reconcile")
async def admin_reconcile(user_id: UUID = User):
    if not await svc.has_admin_action(user_id, "UPDATE"):
        raise HTTPException(status_code=403, detail="Administrative permission required")
    return await hooks.reconcile_once()


@webhook_router.post("/api/webhooks/liteapi", include_in_schema=False)
async def liteapi_webhook(request: Request):
    raw = await request.body()
    try:
        return await hooks.handle_webhook(raw, request.headers.get("authorization"))
    except hooks.WebhookError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)
