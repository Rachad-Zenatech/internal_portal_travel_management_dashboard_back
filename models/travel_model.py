from typing import List, Optional, Any, Dict
from pydantic import BaseModel, Field
from uuid import UUID

# --- Event Models ---
class AttendeeIn(BaseModel):
    user_id: Optional[UUID] = None
    attendee_name: str
    attendee_email: str
    role_in_event: str
    attendance_status: str = "confirmed"
    flight_details: Optional[str] = None
    lodging_details: Optional[str] = None
    stipend_amount: float = 0.0
    special_luggage_assigned: Optional[str] = None
    notes: Optional[str] = None

class EventCreate(BaseModel):
    title: str
    event_type: str
    location: str
    venue: Optional[str] = None
    start_date: str
    end_date: str
    coordinator_name: Optional[str] = None
    coordinator_email: Optional[str] = None
    status: str = "planning"
    description: Optional[str] = None
    attendees: Optional[List[AttendeeIn]] = None

class EventUpdate(BaseModel):
    title: Optional[str] = None
    event_type: Optional[str] = None
    location: Optional[str] = None
    venue: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    coordinator_name: Optional[str] = None
    coordinator_email: Optional[str] = None
    status: Optional[str] = None
    description: Optional[str] = None

class AttendeeCreate(AttendeeIn):
    pass

# --- Budget Models ---
class BudgetLineItemIn(BaseModel):
    category: str
    description: str
    estimated_amount: float = 0.0
    actual_amount: float = 0.0
    vendor: Optional[str] = None
    status: str = "planned"
    receipt_url: Optional[str] = None

class BudgetCreate(BaseModel):
    event_id: Optional[UUID] = None
    title: str
    department: str
    fiscal_year: str
    total_allocated: float = 0.0
    total_spent: float = 0.0
    currency: str = "USD"
    status: str = "draft"
    notes: Optional[str] = None
    line_items: Optional[List[BudgetLineItemIn]] = None

class LineItemCreate(BudgetLineItemIn):
    pass

# --- Stipend Models ---
class StipendCreate(BaseModel):
    event_id: Optional[UUID] = None
    user_id: Optional[UUID] = None
    recipient_name: str
    recipient_email: str
    daily_rate: float = 0.0
    total_days: int = 1
    total_amount: float = 0.0
    currency: str = "USD"
    destination_tier: str = "Tier 1"
    payment_method: str = "Direct Deposit"
    status: str = "pending"
    notes: Optional[str] = None

# --- Special Coverage Models ---
class SpecialCoverageCreate(BaseModel):
    event_id: Optional[UUID] = None
    policy_title: str
    coverage_type: str
    insurer_name: str
    policy_number: str
    coverage_limit: float = 0.0
    deductible: float = 0.0
    premium_paid: float = 0.0
    currency: str = "USD"
    start_date: str
    end_date: str
    status: str = "active"
    emergency_claims_contact: Optional[str] = None
    policy_certificate_url: Optional[str] = None
    notes: Optional[str] = None

# --- Drone Gear Models ---
class DroneGearCreate(BaseModel):
    event_id: Optional[UUID] = None
    name: str
    gear_category: str
    model_sku: Optional[str] = None
    serial_number: Optional[str] = None
    quantity: int = 1
    combat_readiness_status: str = "combat_ready"
    weight_kg: float = 0.0
    is_hazmat_battery: bool = False
    lipo_wh_rating: float = 0.0
    assigned_pilot_or_custodian: Optional[str] = None
    luggage_manifest_id: Optional[UUID] = None
    case_code: Optional[str] = None
    notes: Optional[str] = None

# --- Special Luggage Manifest Models ---
class SpecialLuggageCreate(BaseModel):
    event_id: Optional[UUID] = None
    case_code: str
    case_name: str
    luggage_classification: str
    carrier_airline: Optional[str] = None
    baggage_tag_number: Optional[str] = None
    tracking_number: Optional[str] = None
    dimensions_cm: Optional[str] = None
    gross_weight_kg: float = 0.0
    max_airline_allowance_kg: float = 23.0
    excess_baggage_fee: float = 0.0
    iata_lipo_compliant: bool = True
    carnet_customs_declaration: Optional[str] = None
    custodian_name: str
    custodian_email: Optional[str] = None
    status: str = "packed"
    handling_instructions: Optional[str] = None
    item_count: int = 1

# --- Executive & Loyalty Models ---
class LoyaltyProgramIn(BaseModel):
    program_name: str
    account_number: str
    tier_status: str
    points_balance: int = 0
    perks_summary: Optional[str] = None

class ExecutiveProfileCreate(BaseModel):
    name: str
    email: str
    title: str
    assigned_ea_name: str
    assigned_ea_email: str
    preferred_airlines: Optional[str] = None
    preferred_seat_class: Optional[str] = None
    preferred_hotel_chains: Optional[str] = None
    preferred_car_rental: Optional[str] = None
    home_time_zone: Optional[str] = None
    notes: Optional[str] = None
    loyalty_programs: Optional[List[LoyaltyProgramIn]] = None

# --- Travel Booking Models ---
class TravelBookingCreate(BaseModel):
    traveler_name: str
    traveler_email: str
    booked_by_name: str
    booked_by_role: str = "Executive EA"
    booking_reference: str
    carrier_airline: str
    flight_numbers: str
    hotel_name: Optional[str] = None
    car_rental_details: Optional[str] = None
    origin_city: str
    destination_city: str
    departure_date: str
    return_date: str
    seat_assignment: Optional[str] = None
    total_cost: float = 0.0
    currency: str = "USD"
    booking_source: str = "EA Portal"
    status: str = "Confirmed"
    sync_status: str = "Live"
    has_schedule_conflict: bool = False
    conflict_details: Optional[str] = None
    time_zone_departure: str = "EST"
    time_zone_destination: str = "PST"
    time_zone_diff_hours: float = 0.0
    time_zone_diff_label: Optional[str] = None
    routing_tier: str = "Executive EA"
    requires_drone_luggage: bool = False
    pelican_case_tag: Optional[str] = None
    raw_scraped_data: Optional[Dict[str, Any]] = None

# --- Scraper Models ---
class ScraperSyncPayload(BaseModel):
    carrier: Optional[str] = "Air Canada"
    booking_reference: str
    initiated_by: Optional[str] = "Screen Scraper"
    target_url: Optional[str] = None
    passenger_name: Optional[str] = None
    raw_text_or_html: Optional[str] = None

# --- AI Planner Models ---
class AiChatRequest(BaseModel):
    conversation_id: Optional[str] = None
    assistant_name: str
    executive_target: str
    message_text: str
    destination: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    budget_cap: Optional[float] = None

class AiAutoBookRequest(BaseModel):
    conversation_id: Optional[str] = None
    traveler_name: str
    traveler_email: str
    booked_by_name: str
    itinerary_payload: Dict[str, Any]
