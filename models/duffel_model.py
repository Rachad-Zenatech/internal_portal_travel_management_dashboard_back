"""Application-owned request models for the Duffel integration (the frontend never sees Duffel response shapes)."""
from datetime import date
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

CABINS = {"economy", "premium_economy", "business", "first"}


class FlightSearchCriteria(BaseModel):
    trip_type: str = Field(default="one_way", pattern="^(one_way|round_trip)$")
    origin: str = Field(min_length=3, max_length=3, description="IATA airport or city code")
    destination: str = Field(min_length=3, max_length=3)
    departure_date: date
    return_date: Optional[date] = None
    adults: int = Field(default=1, ge=1, le=9)
    child_ages: List[int] = Field(default_factory=list, max_length=8)
    cabin_class: str = "economy"
    max_connections: Optional[int] = Field(default=None, ge=0, le=2)

    @field_validator("origin", "destination")
    @classmethod
    def _upper_alpha(cls, v: str) -> str:
        v = v.strip().upper()
        if not v.isalpha():
            raise ValueError("must be a 3-letter IATA code")
        return v

    @field_validator("child_ages")
    @classmethod
    def _child_ages(cls, v: List[int]) -> List[int]:
        if any(a < 2 or a > 17 for a in v):
            raise ValueError("child ages must be between 2 and 17 (infants are not supported in this release)")
        return v

    @field_validator("cabin_class")
    @classmethod
    def _cabin(cls, v: str) -> str:
        if v not in CABINS:
            raise ValueError(f"cabin_class must be one of {sorted(CABINS)}")
        return v

    @model_validator(mode="after")
    def _dates(self):
        if self.origin == self.destination:
            raise ValueError("origin and destination must be different")
        if self.departure_date < date.today():
            raise ValueError("departure_date cannot be in the past")
        if self.trip_type == "round_trip":
            if not self.return_date:
                raise ValueError("return_date is required for round trips")
            if self.return_date < self.departure_date:
                raise ValueError("return_date cannot be earlier than departure_date")
        elif self.return_date:
            raise ValueError("return_date is only valid for round trips")
        if self.adults + len(self.child_ages) > 9:
            raise ValueError("at most 9 passengers per search")
        return self


class GeoPoint(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    label: Optional[str] = Field(default=None, max_length=200)


class StaySearchCriteria(BaseModel):
    # Duffel documents search by coordinates + radius; searching by accommodation IDs is not documented in the
    # stays-search reference, so it is deliberately not offered.
    location: GeoPoint
    radius_km: int = Field(default=5, ge=1, le=100)
    check_in_date: date
    check_out_date: date
    rooms: int = Field(default=1, ge=1, le=9)
    adults: int = Field(default=1, ge=1, le=9)
    child_ages: List[int] = Field(default_factory=list, max_length=8)

    @field_validator("child_ages")
    @classmethod
    def _child_ages(cls, v: List[int]) -> List[int]:
        if any(a < 0 or a > 17 for a in v):
            raise ValueError("child ages must be between 0 and 17")
        return v

    @model_validator(mode="after")
    def _check(self):
        if self.check_in_date < date.today():
            raise ValueError("check_in_date cannot be in the past")
        if self.check_out_date <= self.check_in_date:
            raise ValueError("check_out_date must be after check_in_date")
        if (self.check_in_date - date.today()).days > 330:
            raise ValueError("check_in_date can be at most 330 days ahead")
        if (self.check_out_date - self.check_in_date).days > 99:
            raise ValueError("a stay can be at most 99 nights")
        if self.adults < self.rooms:
            raise ValueError("at least one adult per room is required")
        return self


class CarSearchCriteria(BaseModel):
    pickup_location: GeoPoint
    dropoff_location: Optional[GeoPoint] = Field(default=None, description="Omit to return to the pickup location")
    # Duffel rejects car-search radii above 10 (422: Field 'radius' must be <= 10; verified against the API)
    radius_km: int = Field(default=5, ge=1, le=10)
    pickup_date: date
    pickup_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    dropoff_date: date
    dropoff_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    driver_age: int = Field(ge=18, le=99)
    residence_country_code: str = Field(min_length=2, max_length=2)

    @field_validator("residence_country_code")
    @classmethod
    def _cc(cls, v: str) -> str:
        return v.strip().upper()

    @model_validator(mode="after")
    def _check(self):
        if self.pickup_date < date.today():
            raise ValueError("pickup_date cannot be in the past")
        if (self.dropoff_date, self.dropoff_time) <= (self.pickup_date, self.pickup_time):
            raise ValueError("drop-off must be after pick-up")
        return self


class CheckoutRequest(BaseModel):
    session_id: UUID
    product_type: str = Field(pattern="^(flight|stay|car)$")
    provider_ref: str = Field(min_length=3, max_length=200, description="offer id (flight) or rate id (stay/car)")


class StayRatesRequest(BaseModel):
    session_id: UUID
    search_result_id: str = Field(min_length=3, max_length=200)


class Traveler(BaseModel):
    """Traveler / guest / driver. Passport or card data is intentionally not accepted."""
    passenger_id: Optional[str] = Field(default=None, description="Flights: offer passenger id this person fills")
    title: Optional[str] = Field(default=None, pattern="^(mr|ms|mrs|miss|dr)$")
    given_name: str = Field(min_length=1, max_length=80)
    family_name: str = Field(min_length=1, max_length=80)
    born_on: Optional[date] = None
    gender: Optional[str] = Field(default=None, pattern="^(m|f)$")
    email: Optional[str] = Field(default=None, max_length=254)
    phone_number: Optional[str] = Field(default=None, pattern=r"^\+[1-9]\d{6,14}$", description="E.164")
    loyalty_programme_account_number: Optional[str] = Field(default=None, max_length=40)
    loyalty_airline_iata: Optional[str] = Field(default=None, min_length=2, max_length=3)


class BookRequest(BaseModel):
    checkout_id: UUID
    idempotency_key: str = Field(min_length=8, max_length=100, description="Client-generated; reuse on retry of the same click")
    accepted_total: str = Field(description="Total the user saw/accepted; compared with the supplier total, never used as the price")
    accepted_currency: str = Field(min_length=3, max_length=3)
    travelers: List[Traveler] = Field(min_length=1, max_length=10)
    contact_email: Optional[str] = Field(default=None, max_length=254)
    contact_phone: Optional[str] = Field(default=None, pattern=r"^\+[1-9]\d{6,14}$")
    payment_mode: str = Field(default="instant", pattern="^(instant|hold)$", description="flights only: hold needs offer support")
    trip_id: Optional[UUID] = None
    new_trip_name: Optional[str] = Field(default=None, max_length=255)
    on_behalf_of_user_id: Optional[UUID] = None
    special_requests: Optional[str] = Field(default=None, max_length=500)
    inbound_flight_number: Optional[str] = Field(default=None, max_length=10)
    confirmed: bool = Field(default=False, description="Explicit final-review confirmation")


class CancelConfirmRequest(BaseModel):
    cancellation_id: Optional[UUID] = None
    accepted_refund: Optional[str] = Field(default=None, description="Refund amount shown to the user (flights)")
    confirmed: bool = False


class PayHoldRequest(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=100)
    accepted_total: str
    accepted_currency: str = Field(min_length=3, max_length=3)
    confirmed: bool = False


class TripCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    owner_user_id: Optional[UUID] = None
    event_id: Optional[UUID] = None
