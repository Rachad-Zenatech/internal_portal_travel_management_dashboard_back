from datetime import date, datetime
from typing import List, Optional, Union
from uuid import UUID
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# 1. Travel Events & Attendees ("Who is going")
# ---------------------------------------------------------------------------
class EventAttendeeBase(BaseModel):
    user_id: Optional[UUID] = None
    attendee_name: str
    attendee_email: str
    role_in_event: str = "Lead Drone Pilot"  # Pilot, Avionics Tech, Safety Marshal, Team Lead, Observer
    attendance_status: str = "confirmed"    # confirmed, tentative, declined
    flight_details: Optional[str] = None
    lodging_details: Optional[str] = None
    stipend_amount: float = 0.0
    special_luggage_assigned: Optional[str] = None
    notes: Optional[str] = None


class EventAttendeeCreate(EventAttendeeBase):
    pass


class EventAttendeeOut(EventAttendeeBase):
    id: UUID
    event_id: UUID
    created_at: datetime
    updated_at: datetime


class TravelEventBase(BaseModel):
    title: str
    event_type: str = "drone_combat"  # drone_combat, fpv_play_fight, conference, flight_test, exhibition
    location: str
    venue: Optional[str] = None
    start_date: date
    end_date: date
    coordinator_name: Optional[str] = None
    coordinator_email: Optional[str] = None
    status: str = "planning"  # planning, confirmed, ongoing, completed, cancelled
    description: Optional[str] = None


class TravelEventCreate(TravelEventBase):
    attendees: Optional[List[EventAttendeeCreate]] = []


class TravelEventOut(TravelEventBase):
    id: UUID
    attendees_count: int = 0
    total_budget_allocated: float = 0.0
    total_budget_spent: float = 0.0
    total_spend: Optional[float] = 0.0
    navan_event_id: Optional[str] = None
    invited_count: Optional[int] = 0
    booked_count: Optional[int] = 0
    estimated_budget: Optional[float] = 0.0
    is_group_event: Optional[bool] = True
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 2. Travel Budgets & Line Items ("Budgeting")
# ---------------------------------------------------------------------------
class BudgetLineItemBase(BaseModel):
    category: str  # Flights, Lodging, User Stipends, Drone Special Luggage, Special Coverage, Meals, Play-Fight Gear
    description: str
    estimated_amount: float = 0.0
    actual_amount: float = 0.0
    vendor: Optional[str] = None
    status: str = "planned"  # planned, committed, paid, reimbursed
    receipt_url: Optional[str] = None


class BudgetLineItemCreate(BudgetLineItemBase):
    pass


class BudgetLineItemOut(BudgetLineItemBase):
    id: UUID
    budget_id: UUID
    created_at: datetime
    updated_at: datetime


class TravelBudgetBase(BaseModel):
    event_id: Optional[UUID] = None
    title: str
    department: str = "Aviation & Robotics"
    fiscal_year: str = "2026"
    total_allocated: float = 0.0
    currency: str = "USD"
    status: str = "approved"  # draft, submitted, approved, closed
    notes: Optional[str] = None


class TravelBudgetCreate(TravelBudgetBase):
    line_items: Optional[List[BudgetLineItemCreate]] = []


class TravelBudgetOut(TravelBudgetBase):
    id: UUID
    total_spent: float = 0.0
    remaining_balance: float = 0.0
    event_title: Optional[str] = None
    line_items: List[BudgetLineItemOut] = []
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 3. Traveler Stipend ("User stiphen for who")
# ---------------------------------------------------------------------------
class TravelerStipendBase(BaseModel):
    event_id: Optional[UUID] = None
    user_id: Optional[UUID] = None
    recipient_name: str
    recipient_email: str
    daily_rate: float = 75.00
    total_days: int = 1
    total_amount: float = 75.00
    currency: str = "USD"
    destination_tier: str = "Tier 1 - High Cost Metro"
    payment_method: str = "direct_deposit"  # direct_deposit, corporate_card, cash_advance
    status: str = "approved"  # pending_approval, approved, disbursed, rejected
    disbursed_at: Optional[datetime] = None
    notes: Optional[str] = None
    is_custom_override: bool = False
    approved_by: Optional[str] = None
    approved_at: Optional[datetime] = None
    rejection_reason: Optional[str] = None
    pending_daily_rate: Optional[float] = None
    pending_total_days: Optional[int] = None
    pending_total_amount: Optional[float] = None
    pending_notes: Optional[str] = None


class TravelerStipendCreate(TravelerStipendBase):
    pass


class TravelerStipendOut(TravelerStipendBase):
    id: UUID
    event_title: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class GlobalStipendSetupRequest(BaseModel):
    daily_rate: float
    total_days: int
    currency: str = "USD"
    destination_tier: str = "Tier 1 - High Cost Metro"
    payment_method: str = "direct_deposit"
    notes: Optional[str] = None
    apply_to_custom_overrides: bool = False


class CustomStipendChangeRequest(BaseModel):
    event_id: UUID
    attendee_id: Optional[UUID] = None
    recipient_name: str
    recipient_email: str
    daily_rate: float
    total_days: int
    total_amount: float
    currency: str = "USD"
    destination_tier: str = "Tier 1 - High Cost Metro"
    payment_method: str = "direct_deposit"
    notes: Optional[str] = None


class StipendApprovalActionRequest(BaseModel):
    action: str = "approve"  # approve or reject
    reason: Optional[str] = None
    approved_by: Optional[str] = "Admin"


# ---------------------------------------------------------------------------
# 4. Special Coverage & Insurance ("Special civerage")
# ---------------------------------------------------------------------------
class SpecialCoverageBase(BaseModel):
    event_id: Optional[UUID] = None
    policy_title: str
    coverage_type: str = "play_fight_arena_liability"  # drone_hull_crash, play_fight_arena_liability, lipo_hazmat_in_transit, international_cargo_theft
    insurer_name: str = "SkyGuard Aero Underwriters"
    policy_number: str
    coverage_limit: float = 100000.00
    deductible: float = 500.00
    premium_paid: float = 1200.00
    currency: str = "USD"
    start_date: date
    end_date: date
    status: str = "active"  # active, pending_bind, expired, claimed
    emergency_claims_contact: Optional[str] = None
    policy_certificate_url: Optional[str] = None
    notes: Optional[str] = None


class SpecialCoverageCreate(SpecialCoverageBase):
    pass


class SpecialCoverageOut(SpecialCoverageBase):
    id: UUID
    event_title: Optional[str] = None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 5. Drone Combat Gear ("Stuff for play fight for drones")
# ---------------------------------------------------------------------------
class DroneCombatGearBase(BaseModel):
    event_id: Optional[UUID] = None
    name: str
    gear_category: str = "combat_drone"  # combat_drone, fpv_equipment, arena_protective_gear, radio_telemetry, hit_sensor_combat_kit, lipo_battery_bank, pit_repair_tools
    model_sku: Optional[str] = None
    serial_number: Optional[str] = None
    quantity: int = 1
    combat_readiness_status: str = "combat_ready"  # combat_ready, needs_prop_replacement, undergoing_repair, spare_reserve
    weight_kg: float = 0.85
    is_hazmat_battery: bool = False
    lipo_wh_rating: float = 0.0
    assigned_pilot_or_custodian: Optional[str] = None
    luggage_manifest_id: Optional[UUID] = None
    notes: Optional[str] = None


class DroneCombatGearCreate(DroneCombatGearBase):
    pass


class DroneCombatGearOut(DroneCombatGearBase):
    id: UUID
    event_title: Optional[str] = None
    case_code: Optional[str] = None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 6. Special Luggage Manifests ("Special luggage")
# ---------------------------------------------------------------------------
class SpecialLuggageManifestBase(BaseModel):
    event_id: Optional[UUID] = None
    case_code: str  # PELICAN-AIR-1615-01
    case_name: str
    luggage_classification: str = "oversized_hard_case"  # oversized_hard_case, lipo_fireproof_vault, precision_optics_trunk, arena_hardware_crate
    carrier_airline: Optional[str] = "Delta Air Lines"
    baggage_tag_number: Optional[str] = None
    tracking_number: Optional[str] = None
    dimensions_cm: Optional[str] = "75 x 48 x 32"
    gross_weight_kg: float = 22.5
    max_airline_allowance_kg: float = 23.0
    excess_baggage_fee: float = 0.0
    iata_lipo_compliant: bool = True
    carnet_customs_declaration: Optional[str] = None
    custodian_name: str
    custodian_email: Optional[str] = None
    status: str = "packed"  # packed, checked_in, in_transit, customs_inspected, delivered_at_venue, returned
    handling_instructions: Optional[str] = None


class SpecialLuggageManifestCreate(SpecialLuggageManifestBase):
    pass


class SpecialLuggageManifestOut(SpecialLuggageManifestBase):
    id: UUID
    event_title: Optional[str] = None
    item_count: int = 0
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 7. Executive Profiles & Loyalty Programs
# ---------------------------------------------------------------------------
class LoyaltyProgramBase(BaseModel):
    program_name: str
    account_number: str
    tier_status: str
    points_balance: float = 0
    perks_summary: Optional[str] = None


class LoyaltyProgramCreate(LoyaltyProgramBase):
    executive_id: UUID


class LoyaltyProgramOut(LoyaltyProgramBase):
    id: UUID
    executive_id: UUID
    created_at: datetime


class ExecutiveProfileBase(BaseModel):
    name: str
    email: str
    title: str
    assigned_ea_name: str = "Vanessa"
    assigned_ea_email: str = "vanessa@zenatech.com"
    preferred_airlines: Optional[str] = "Air Canada, Delta, United"
    preferred_seat_class: Optional[str] = "Business / First (Row 1-3, Aisle)"
    preferred_hotel_chains: Optional[str] = "Marriott Bonvoy, Four Seasons, Ritz-Carlton"
    preferred_car_rental: Optional[str] = "Hertz President Circle (Full Size SUV / Premium)"
    home_time_zone: Optional[str] = "America/Toronto"
    notes: Optional[str] = None


class ExecutiveProfileCreate(ExecutiveProfileBase):
    loyalty_programs: Optional[List[LoyaltyProgramBase]] = []


class ExecutiveProfileOut(ExecutiveProfileBase):
    id: UUID
    loyalty_programs: List[LoyaltyProgramOut] = []
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 8. Travel Bookings (Live Itineraries, Scraped & Central Dispatch)
# ---------------------------------------------------------------------------
class TravelBookingBase(BaseModel):
    traveler_name: str
    traveler_email: str
    booked_by_name: str = "Vanessa"
    booked_by_role: str = "Executive Assistant"
    booking_reference: str
    carrier_airline: str = "Air Canada"
    flight_numbers: str
    hotel_name: Optional[str] = None
    car_rental_details: Optional[str] = None
    origin_city: str
    destination_city: str
    departure_date: datetime
    return_date: datetime
    seat_assignment: Optional[str] = "1B (Business)"
    total_cost: float = 0.0
    currency: str = "USD"
    booking_source: str = "air_canada_scraper"  # air_canada_scraper, ai_assistant, central_travel_dept, navan
    status: str = "confirmed"  # confirmed, ticketed, in_flight, completed, cancelled
    sync_status: str = "synced_live"  # synced_live, scraper_queued, manual
    has_schedule_conflict: bool = False
    conflict_details: Optional[str] = None
    time_zone_departure: str = "America/Toronto"
    time_zone_destination: str = "America/Los_Angeles"
    requires_drone_luggage: bool = False
    pelican_case_tag: Optional[str] = None
    raw_scraped_data: Optional[dict] = None

    # Navan Open API Standard Aligned Fields
    booking_id: Optional[str] = None
    booking_status: Optional[str] = "CONFIRMED"
    employee_id: Optional[str] = None
    rental_company_name: Optional[str] = None
    rental_company_logo_url: Optional[str] = None
    vehicle_name: Optional[str] = None
    car_description: Optional[str] = None
    car_image_url: Optional[str] = None
    pickup_time: Optional[datetime] = None
    drop_off_time: Optional[datetime] = None
    departure_address: Optional[str] = None
    arrival_address: Optional[str] = None
    passengers: Optional[int] = None
    bags: Optional[int] = None
    mileage: Optional[str] = None
    standard_fare: Optional[float] = 0.0
    offered_fare: Optional[float] = 0.0
    base_fare: Optional[float] = 0.0
    fare_tax: Optional[float] = 0.0
    flight_number: Optional[str] = None
    airline_code: Optional[str] = None
    confirmation_number: Optional[str] = None
    cabin_class: Optional[str] = None
    departure_airport_code: Optional[str] = None
    arrival_airport_code: Optional[str] = None
    hotel_telephone: Optional[str] = None
    hotel_address: Optional[str] = None
    hotel_room_name: Optional[str] = None
    hotel_city_name: Optional[str] = None


class TravelBookingCreate(TravelBookingBase):
    pass


class TravelBookingOut(TravelBookingBase):
    id: UUID
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 9. Screen Scraper & AI Chat Request Payloads
# ---------------------------------------------------------------------------
class ScraperSyncRequest(BaseModel):
    carrier: str = "Air Canada"
    booking_reference: str
    initiated_by: Optional[str] = None
    raw_text_or_html: Optional[str] = None
    passenger_name: Optional[str] = None
    target_url: Optional[str] = None


class AiPlannerChatRequest(BaseModel):
    conversation_id: Optional[UUID] = None
    assistant_name: Optional[str] = None
    executive_target: Optional[str] = None
    message_text: str
    destination: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    budget_cap: Optional[float] = 5000.0
    model: Optional[str] = "zena-travel-agent"


class AiAutoBookRequest(BaseModel):
    conversation_id: Optional[UUID] = None
    traveler_name: str
    traveler_email: str
    booked_by_name: Optional[str] = None
    itinerary_payload: dict


# ---------------------------------------------------------------------------
# 10. Vehicle Library & Navan Standard Car Models
# ---------------------------------------------------------------------------
class TravelVehicleBase(BaseModel):
    vehicle_name: str
    make: str = "General"
    model: str = "Passenger Vehicle"
    year: int = 2026
    rental_agency: str = "Hertz"
    vehicle_class: str = "Luxury Full-Size SUV"
    license_plate: Optional[str] = None
    confirmation_code: Optional[str] = None
    seating_capacity: int = 7
    cargo_cases_capacity: int = 4
    assigned_event_id: Optional[UUID] = None
    assigned_driver: str = "Vanessa"
    seat_layout: Optional[List[dict]] = []
    current_passengers: Optional[List[str]] = []
    daily_rate_usd: float = 220.00
    total_cost_usd: float = 1100.00
    status: str = "active_on_road"  # available, reserved, active_on_road, returned
    notes: Optional[str] = None
    event_title: Optional[str] = None
    event_location: Optional[str] = None
    event_start_date: Optional[str] = None
    event_end_date: Optional[str] = None
    departure_status: Optional[str] = "idle"  # idle, loading_up, leaving_soon, en_route, arrived, cancelled
    departure_location: Optional[str] = None
    departure_time: Optional[str] = None
    departure_message: Optional[str] = None
    departure_updated_at: Optional[datetime] = None
    departure_updated_by: Optional[str] = None

    # Strict Navan Open API Standard Fields (aligned with Car schema)
    rental_company_name: Optional[str] = None
    rental_company_logo_url: Optional[str] = None
    car_description: Optional[str] = None
    car_image_url: Optional[str] = None
    pickup_time: Optional[datetime] = None
    drop_off_time: Optional[datetime] = None
    departure_address: Optional[str] = None
    arrival_address: Optional[str] = None
    automatic: Optional[bool] = True
    passengers: Optional[int] = 5
    bags: Optional[int] = 4
    mileage: Optional[str] = "Unlimited"
    confirmation_number: Optional[str] = None
    amount: Optional[float] = 0.00
    currency: Optional[str] = "USD"
    service_fee: Optional[float] = 0.00
    booking_id: Optional[str] = None
    booking_status: Optional[str] = "CONFIRMED"
    employee_id: Optional[str] = None
    traveler_name: Optional[str] = None
    traveler_email: Optional[str] = None
    raw_navan_data: Optional[dict] = None
    navan_url: Optional[str] = None
    navan_pickup_url: Optional[str] = None
    navan_dropoff_url: Optional[str] = None
    navan_printable_url: Optional[str] = None
    passenger_description: Optional[str] = None
    bag_description: Optional[str] = None


class VehicleScrapeRequest(BaseModel):
    url: str
    vehicle_id: Optional[UUID] = None
    vendor: Optional[str] = None
    raw_html: Optional[str] = None


class TravelVehicleCreate(TravelVehicleBase):
    pass


class TravelVehicleOut(TravelVehicleBase):
    id: UUID
    occupied_seats_count: int = 0
    available_seats_count: int = 7
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Navan Open API Standardized Schemas (Direct OpenAPI Contract Mapping)
# ---------------------------------------------------------------------------
class NavanCarBooking(BaseModel):
    bookingId: str
    bookingStatus: str = "CONFIRMED"
    employeeId: str
    amount: float
    currency: str = "USD"
    serviceFee: float = 0.0
    cancelable: bool = False
    personal: bool = False
    confirmationNumber: Optional[str] = None
    rentalCompanyName: str
    rentalCompanyLogoUrl: Optional[str] = None
    vehicleName: str
    carDescription: str
    pickupTime: Optional[str] = None
    dropOffTime: Optional[str] = None
    departureAddress: Optional[str] = None
    arrivalAddress: Optional[str] = None
    automatic: bool = True
    passengers: int = 5
    bags: int = 4
    mileage: str = "Unlimited"
    carImageUrl: Optional[str] = None
    saving: float = 0.0


class NavanFlightBooking(BaseModel):
    bookingId: str
    bookingStatus: str = "CONFIRMED"
    employeeId: str
    amount: float
    currency: str = "USD"
    serviceFee: float = 0.0
    flightNumber: Optional[str] = None
    airlineCode: Optional[str] = None
    confirmationNumber: Optional[str] = None
    cabinClass: str = "Economy"
    departureTime: Optional[str] = None
    arrivalTime: Optional[str] = None
    departureAirportCode: Optional[str] = None
    arrivalAirportCode: Optional[str] = None
    standardFare: Optional[float] = None
    offeredFare: Optional[float] = None
    baseFare: Optional[float] = None
    fareTax: Optional[float] = None


class NavanHotelBooking(BaseModel):
    bookingId: str
    bookingStatus: str = "CONFIRMED"
    employeeId: str
    amount: float
    currency: str = "USD"
    serviceFee: float = 0.0
    hotelName: str
    hotelNameEn: Optional[str] = None
    address: Optional[str] = None
    telephone: Optional[str] = None
    confirmationNumber: Optional[str] = None
    startTime: Optional[str] = None
    endTime: Optional[str] = None
    roomName: Optional[str] = None
    cityName: Optional[str] = None
    standardFare: Optional[float] = None
    offeredFare: Optional[float] = None
    baseFare: Optional[float] = None
    fareTax: Optional[float] = None


class NavanUserSync(BaseModel):
    id: Optional[str] = None
    userName: str
    firstName: Optional[str] = None
    lastName: Optional[str] = None
    fullName: Optional[str] = None
    employeeId: Optional[str] = None
    department: Optional[str] = None
    costCentre: Optional[str] = None
    region: Optional[str] = None
    subsidiary: Optional[str] = None
    approverName: Optional[str] = None
    approverEmail: Optional[str] = None
    managerName: Optional[str] = None
    managerEmail: Optional[str] = None
    policyLevel: Optional[str] = "DEFAULT"
    policyName: Optional[str] = None
    phoneNumber: Optional[str] = None
    vip: bool = False
    active: bool = True



class VehicleSeatAssignmentRequest(BaseModel):
    passenger_name: str
    row_number: int
    seat_position: str
    action: str = "assign"  # assign or unassign


class VehicleDepartureBroadcastRequest(BaseModel):
    departure_status: str = "loading_up"  # loading_up, leaving_soon, en_route, arrived, cancelled
    departure_location: Optional[str] = None
    departure_time: Optional[str] = None
    message: Optional[str] = None
    broadcaster_name: Optional[str] = None
    broadcaster_email: Optional[str] = None


class VehicleCheckInRequest(BaseModel):
    passenger_name: str
    passenger_email: Optional[str] = None
    seat_position: Optional[str] = None
    row_number: Optional[int] = None
    action: str = "check_in"  # check_in or check_out


class VehicleDriverAssignRequest(BaseModel):
    assigned_driver: str


class VehicleLookupRequest(BaseModel):
    make: str
    model: Optional[str] = None
    year: Optional[int] = 2026
    vin: Optional[str] = None


class VehicleScrapeRequest(BaseModel):
    url: str
    vehicle_id: Optional[str] = None
    vendor: Optional[str] = "National"


# ---------------------------------------------------------------------------
# 11. Event Schedule & Meeting Spots Models
# ---------------------------------------------------------------------------
class EventScheduleItemBase(BaseModel):
    event_id: UUID
    schedule_date: str  # YYYY-MM-DD
    start_time: str     # e.g. "08:30 AM"
    end_time: Optional[str] = None  # e.g. "10:00 AM"
    title: str
    activity_type: str = "meeting"  # meeting, transport, flight_test, dogfight, dinner, briefing
    meeting_spot: str
    meeting_spot_instructions: Optional[str] = None
    assigned_vehicle_name: Optional[str] = None
    target_audience: str = "All Attendees"
    coordinator_name: str = "Captain Marcus Vance"
    notes: Optional[str] = None


class EventScheduleItemCreate(EventScheduleItemBase):
    pass


class EventScheduleItemOut(EventScheduleItemBase):
    id: UUID
    event_title: Optional[str] = None
    event_location: Optional[str] = None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 12. Receipt Uploads & OCR AI Extraction Models
# ---------------------------------------------------------------------------
class ReceiptLineItem(BaseModel):
    description: str
    quantity: float = 1.0
    unit_price: float = 0.0
    amount: float = 0.0


class TravelReceiptBase(BaseModel):
    event_id: Optional[Union[UUID, str]] = None
    user_email: str
    user_name: str
    merchant_name: str
    receipt_number: Optional[str] = None
    transaction_date: str  # YYYY-MM-DD
    total_amount: float
    tax_amount: float = 0.0
    tip_amount: float = 0.0
    currency: str = "USD"
    expense_category: str = "other"  # flight, lodging, ground_transport, meals_entertainment, drone_gear_cargo, fuel, equipment_supplies, other
    payment_method: str = "Corporate Card"
    policy: Optional[str] = "Standard Corporate Travel Policy"
    amount_cad: Optional[float] = None
    exchange_rate: Optional[float] = 1.0
    subtotal_amount: Optional[float] = None
    discount_amount: Optional[float] = 0.0
    net_subtotal: Optional[float] = None
    calculation_verified: Optional[bool] = False
    discount_details: Optional[str] = None
    description: Optional[str] = None
    is_reimbursable: Optional[bool] = False
    is_billable: Optional[bool] = False
    project_code: Optional[str] = None
    attendees: Optional[str] = None
    line_items: List[ReceiptLineItem] = []
    raw_extracted_text: Optional[str] = None
    extraction_confidence: float = 95.0
    extraction_metadata: Optional[dict] = {}
    file_name: Optional[str] = None
    file_type: Optional[str] = None
    file_size_bytes: Optional[int] = 0
    file_data: Optional[str] = None
    status: str = "pending_approval"  # draft, pending_approval, approved, reimbursed, rejected
    notes: Optional[str] = None


class TravelReceiptCreate(TravelReceiptBase):
    pass


class TravelReceiptOut(TravelReceiptBase):
    id: UUID
    event_title: Optional[str] = None
    event_location: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class ReceiptExtractionResult(BaseModel):
    merchant_name: str
    transaction_date: str
    total_amount: float
    tax_amount: float = 0.0
    tip_amount: float = 0.0
    subtotal_amount: Optional[float] = None
    discount_amount: Optional[float] = 0.0
    net_subtotal: Optional[float] = None
    calculation_verified: Optional[bool] = False
    discount_details: Optional[str] = None
    currency: str = "USD"
    expense_category: str = "other"
    payment_method: Optional[str] = "Corporate Card"
    policy: Optional[str] = "Standard Corporate Travel Policy"
    amount_cad: Optional[float] = None
    exchange_rate: Optional[float] = 1.0
    description: Optional[str] = None
    is_reimbursable: Optional[bool] = False
    is_billable: Optional[bool] = False
    project_code: Optional[str] = None
    attendees: Optional[str] = None
    receipt_number: Optional[str] = None
    line_items: List[ReceiptLineItem] = []
    extraction_confidence: float = 95.0
    raw_extracted_text: str = ""
    extraction_metadata: dict = {}
    file_name: str = ""
    file_type: str = ""
    file_size_bytes: int = 0
    file_data: Optional[str] = None
    event_id: Optional[str] = None


class ReceiptStatsSummary(BaseModel):
    total_receipts: int = 0
    total_amount: float = 0.0
    pending_amount: float = 0.0
    approved_amount: float = 0.0
    reimbursed_amount: float = 0.0



