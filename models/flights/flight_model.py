from datetime import date, datetime
from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field
from uuid import UUID

class FlightSearchRequest(BaseModel):
    trip_type: str = Field(default="one_way", description="'one_way' or 'round_trip'")
    origin_airport: str = Field(min_length=3, max_length=4, description="Origin IATA code, e.g. YYZ")
    destination_airport: str = Field(min_length=3, max_length=4, description="Destination IATA code, e.g. YVR")
    departure_date: date
    return_date: Optional[date] = None
    adults: int = Field(default=1, ge=1, le=9)
    children: int = Field(default=0, ge=0, le=9)
    infants: int = Field(default=0, ge=0, le=4)
    cabin: str = Field(default="economy", description="economy, premium_economy, business, or first")
    currency: str = Field(default="CAD")
    search_market: str = Field(default="CA")
    # Filters
    max_price: Optional[float] = None
    max_stops: Optional[int] = Field(default=None, description="0 for nonstop, 1 for 1 stop max, etc.")
    preferred_airlines: Optional[List[str]] = None
    excluded_airlines: Optional[List[str]] = None
    max_duration_minutes: Optional[int] = None
    sort_by: Optional[str] = Field(default="recommended", description="recommended, lowest_price, shortest_duration, departure_time, arrival_time")

class FlightSegment(BaseModel):
    departure_airport: str
    arrival_airport: str
    departure_time: str
    arrival_time: str
    marketing_airline: str
    operating_airline: Optional[str] = None
    flight_number: str
    cabin_class: str = "economy"
    duration_minutes: int = 0
    aircraft: Optional[str] = None
    layover_minutes_after: Optional[int] = None
    layover_airport_after: Optional[str] = None

class FlightItinerary(BaseModel):
    itinerary_id: str
    direction: str = "outbound" # "outbound" or "return"
    origin_airport: str
    destination_airport: str
    departure_time: str
    arrival_time: str
    total_duration_minutes: int
    stops_count: int
    airline_name: str
    flight_numbers: str
    segments: List[FlightSegment] = []

class FlightSearchResultItem(BaseModel):
    option_id: str
    trip_type: str # "one_way" or "round_trip"
    price: float
    departure_price: Optional[float] = None
    return_price: Optional[float] = None
    currency: str = "CAD"
    airline_name: str
    flight_numbers: str
    outbound: FlightItinerary
    return_flight: Optional[FlightItinerary] = None
    total_duration_minutes: int
    stops_summary: str
    baggage_info: Optional[str] = None
    emissions_info: Optional[str] = None
    fare_type: Optional[str] = "Standard Economy"
    booking_provider: str = "Air Canada"
    provider_price: Optional[float] = None
    booking_url: str
    source: str = "google_flights_collector"
    flight_category: Optional[str] = "Top Departing Flight"
    collected_at: datetime
    completeness: str = "complete"

class FlightSearchResponse(BaseModel):
    search_id: Optional[str] = None
    trip_type: str
    origin_airport: str
    destination_airport: str
    departure_date: str
    return_date: Optional[str] = None
    currency: str
    total_results: int
    collection_timestamp: datetime
    is_cached: bool = False
    collector_error: Optional[str] = None
    results: List[FlightSearchResultItem] = []

class SaveFlightOptionRequest(BaseModel):
    search_id: Optional[str] = None
    trip_type: str
    origin_airport: str
    destination_airport: str
    departure_date: date
    return_date: Optional[date] = None
    airline_name: str
    flight_numbers: str
    displayed_price: float
    currency: str = "CAD"
    source_url: str
    itinerary_payload: Dict[str, Any]
    notes: Optional[str] = None

class CreateBookingSessionRequest(BaseModel):
    saved_option_id: Optional[str] = None
    provider_name: str = "Air Canada"
    booking_url: str
    observed_price: float
    currency: str = "CAD"
    itinerary_summary: Dict[str, Any]
    segments: List[Dict[str, Any]] = []

class BookingSessionEventRequest(BaseModel):
    event_type: str # "BOOKING_LINK_OPENED", "PRICE_UPDATED", "TRAVELERS_ENTERED", "CONFIRMATION_DETECTED"
    source: str = "extension" # "extension", "web_app", "fallback"
    provider_price: Optional[float] = None
    final_amount_paid: Optional[float] = None
    confirmation_reference: Optional[str] = None
    ticket_number: Optional[str] = None
    traveler_names: Optional[List[str]] = None
    raw_payload: Optional[Dict[str, Any]] = None

class BookingFallbackRequest(BaseModel):
    confirmation_reference: str = Field(min_length=3, max_length=50)
    provider_name: str
    ticket_number: Optional[str] = None
    final_amount_paid: float
    currency: str = "CAD"
    traveler_names: List[str] = []
    verification_notes: Optional[str] = None
    attachment_url: Optional[str] = None


class FlightActivityEvent(BaseModel):
    event_type: str = Field(min_length=1, max_length=60)
    summary: str = Field(default="", max_length=300)
    payload: Dict[str, Any] = Field(default_factory=dict)
    occurred_at: Optional[datetime] = None


class FlightActivityBatchRequest(BaseModel):
    explorer_session_id: UUID
    events: List[FlightActivityEvent] = Field(min_length=1, max_length=50)
