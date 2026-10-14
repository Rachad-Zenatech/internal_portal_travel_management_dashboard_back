from typing import List, Dict, Any, Optional
from uuid import UUID
from fastapi import APIRouter, HTTPException, Query, Depends

from models.travel_model import (
    EventCreate, EventUpdate, AttendeeCreate,
    BudgetCreate, LineItemCreate, StipendCreate,
    SpecialCoverageCreate, DroneGearCreate, SpecialLuggageCreate,
    ExecutiveProfileCreate, LoyaltyProgramIn, TravelBookingCreate,
    ScraperSyncPayload, AiChatRequest, AiAutoBookRequest
)
from services import travel_service

router = APIRouter(prefix="/travel", tags=["Travel Management"])

# =========================================================================
# 1. SUMMARY
# =========================================================================
@router.get("/dashboard/summary")
async def get_dashboard_summary():
    return await travel_service.get_dashboard_summary()

# =========================================================================
# 2. EVENTS & ATTENDEES
# =========================================================================
@router.get("/events")
async def get_events():
    return await travel_service.get_all_events()

@router.get("/events/{event_id}")
async def get_event(event_id: UUID):
    event = await travel_service.get_event_detail(event_id)
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    return event

@router.post("/events")
async def create_event(data: EventCreate):
    return await travel_service.create_event(data)

@router.put("/events/{event_id}")
async def update_event(event_id: UUID, data: EventUpdate):
    event = await travel_service.update_event(event_id, data)
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    return event

@router.delete("/events/{event_id}")
async def delete_event(event_id: UUID):
    success = await travel_service.delete_event(event_id)
    if not success:
        raise HTTPException(status_code=404, detail="Event not found")
    return {"status": "success", "message": "Event deleted successfully"}

@router.post("/events/{event_id}/attendees")
async def add_attendee(event_id: UUID, data: AttendeeCreate):
    return await travel_service.add_attendee(event_id, data)

@router.delete("/attendees/{attendee_id}")
async def remove_attendee(attendee_id: UUID):
    success = await travel_service.remove_attendee(attendee_id)
    if not success:
        raise HTTPException(status_code=404, detail="Attendee not found")
    return {"status": "success", "message": "Attendee removed successfully"}

# =========================================================================
# 3. BUDGETS & LINE ITEMS
# =========================================================================
@router.get("/budgets/realtime-forecast")
async def get_realtime_budget_forecast():
    return await travel_service.get_realtime_budget_forecast()

@router.get("/budgets")
async def get_budgets():
    return await travel_service.get_all_budgets()

@router.get("/budgets/{budget_id}")
async def get_budget(budget_id: UUID):
    budget = await travel_service.get_budget_detail(budget_id)
    if not budget:
        raise HTTPException(status_code=404, detail="Budget not found")
    return budget

@router.post("/budgets")
async def create_budget(data: BudgetCreate):
    return await travel_service.create_budget(data)

@router.post("/budgets/{budget_id}/line-items")
async def add_budget_line_item(budget_id: UUID, data: LineItemCreate):
    return await travel_service.add_budget_line_item(budget_id, data)

@router.delete("/budgets/{budget_id}")
async def delete_budget(budget_id: UUID):
    success = await travel_service.delete_budget(budget_id)
    if not success:
        raise HTTPException(status_code=404, detail="Budget not found")
    return {"status": "success", "message": "Budget deleted successfully"}

# =========================================================================
# 4. STIPENDS
# =========================================================================
@router.get("/stipends")
async def get_stipends():
    return await travel_service.get_all_stipends()

@router.post("/stipends")
async def create_stipend(data: StipendCreate):
    return await travel_service.create_stipend(data)

@router.put("/stipends/{stipend_id}/disburse")
async def disburse_stipend(stipend_id: UUID):
    stipend = await travel_service.disburse_stipend(stipend_id)
    if not stipend:
        raise HTTPException(status_code=404, detail="Stipend not found")
    return stipend

@router.delete("/stipends/{stipend_id}")
async def delete_stipend(stipend_id: UUID):
    success = await travel_service.delete_stipend(stipend_id)
    if not success:
        raise HTTPException(status_code=404, detail="Stipend not found")
    return {"status": "success", "message": "Stipend deleted successfully"}

# =========================================================================
# 5. SPECIAL COVERAGES
# =========================================================================
@router.get("/special-coverages")
async def get_special_coverages():
    return await travel_service.get_all_coverages()

@router.post("/special-coverages")
async def create_special_coverage(data: SpecialCoverageCreate):
    return await travel_service.create_coverage(data)

@router.delete("/special-coverages/{coverage_id}")
async def delete_special_coverage(coverage_id: UUID):
    success = await travel_service.delete_coverage(coverage_id)
    if not success:
        raise HTTPException(status_code=404, detail="Coverage not found")
    return {"status": "success", "message": "Coverage deleted successfully"}

# =========================================================================
# 6. DRONE COMBAT GEAR
# =========================================================================
@router.get("/drone-gear")
async def get_drone_gear():
    return await travel_service.get_all_drone_gear()

@router.post("/drone-gear")
async def create_drone_gear(data: DroneGearCreate):
    return await travel_service.create_drone_gear(data)

@router.delete("/drone-gear/{gear_id}")
async def delete_drone_gear(gear_id: UUID):
    success = await travel_service.delete_drone_gear(gear_id)
    if not success:
        raise HTTPException(status_code=404, detail="Gear not found")
    return {"status": "success", "message": "Gear deleted successfully"}

# =========================================================================
# 7. SPECIAL LUGGAGE
# =========================================================================
@router.get("/special-luggage")
async def get_special_luggage():
    return await travel_service.get_all_special_luggage()

@router.post("/special-luggage")
async def create_special_luggage(data: SpecialLuggageCreate):
    return await travel_service.create_special_luggage(data)

@router.delete("/special-luggage/{manifest_id}")
async def delete_special_luggage(manifest_id: UUID):
    success = await travel_service.delete_special_luggage(manifest_id)
    if not success:
        raise HTTPException(status_code=404, detail="Manifest not found")
    return {"status": "success", "message": "Manifest deleted successfully"}

# =========================================================================
# 8. EXECUTIVES & LOYALTY
# =========================================================================
@router.get("/executives")
async def get_executives():
    return await travel_service.get_all_executives()

@router.post("/executives")
async def create_executive(data: ExecutiveProfileCreate):
    return await travel_service.create_executive(data)

@router.post("/executives/{executive_id}/loyalty")
async def add_loyalty_program(executive_id: UUID, data: LoyaltyProgramIn):
    return await travel_service.add_loyalty_program(executive_id, data)

# =========================================================================
# 9. BOOKINGS & ROSTER
# =========================================================================
@router.get("/bookings")
async def get_bookings(status: Optional[str] = None, routing_tier: Optional[str] = None):
    params = {}
    if status:
        params["status"] = status
    if routing_tier:
        params["routing_tier"] = routing_tier
    return await travel_service.get_all_bookings(params)

@router.post("/bookings")
async def create_booking(data: TravelBookingCreate):
    return await travel_service.create_booking(data)

@router.get("/roster/weekly")
async def get_weekly_roster():
    return await travel_service.get_weekly_roster()

# =========================================================================
# 10. SCREEN SCRAPER
# =========================================================================
@router.post("/scraper/sync-booking")
async def sync_scraped_booking(payload: ScraperSyncPayload):
    return await travel_service.sync_scraped_booking(payload)

@router.get("/scraper/logs")
async def get_scraper_logs(limit: int = Query(20, ge=1, le=100)):
    return await travel_service.get_scraper_logs(limit)

# =========================================================================
# 11. AI PLANNER
# =========================================================================
@router.get("/ai-planner/conversations")
async def get_ai_conversations():
    return await travel_service.get_ai_conversations()

@router.post("/ai-planner/chat")
async def send_ai_chat(data: AiChatRequest):
    return await travel_service.send_ai_chat(data)

@router.post("/ai-planner/auto-book")
async def auto_book_ai_itinerary(data: AiAutoBookRequest):
    return await travel_service.auto_book_ai_itinerary(data)
