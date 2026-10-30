"""Application-owned request models for the Sabre sandbox integration."""
from datetime import date, time
from decimal import Decimal
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

CABINS = {"economy", "premium_economy", "business", "first"}


class SabreFlightSearch(BaseModel):
    trip_type: str = Field(default="one_way", pattern="^(one_way|round_trip)$")
    origin: str = Field(min_length=3, max_length=3, description="IATA airport or city code")
    destination: str = Field(min_length=3, max_length=3)
    departure_date: date
    return_date: Optional[date] = None
    adults: int = Field(default=1, ge=1, le=9)
    children: int = Field(default=0, ge=0, le=8)
    infants: int = Field(default=0, ge=0, le=4)
    cabin: str = "economy"
    # Filters. Applied to the returned itineraries (Sabre's own preference hints are not guaranteed filters).
    airlines: List[str] = Field(default_factory=list, max_length=10)
    max_stops: Optional[int] = Field(default=None, ge=0, le=3)
    max_price: Optional[Decimal] = Field(default=None, gt=0)
    depart_after: Optional[time] = None
    depart_before: Optional[time] = None

    @field_validator("origin", "destination")
    @classmethod
    def _iata(cls, v: str) -> str:
        v = v.strip().upper()
        if not v.isalpha():
            raise ValueError("must be a 3-letter IATA code")
        return v

    @field_validator("airlines")
    @classmethod
    def _airlines(cls, v: List[str]) -> List[str]:
        out = [a.strip().upper() for a in v if a.strip()]
        if any(len(a) != 2 or not a.isalnum() for a in out):
            raise ValueError("airlines must be 2-character IATA codes")
        return out

    @field_validator("cabin")
    @classmethod
    def _cabin(cls, v: str) -> str:
        if v not in CABINS:
            raise ValueError(f"cabin must be one of {sorted(CABINS)}")
        return v

    @model_validator(mode="after")
    def _rules(self):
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
        if self.infants > self.adults:
            raise ValueError("each infant needs an adult (infants cannot exceed adults)")
        if self.adults + self.children > 9:
            raise ValueError("at most 9 seated passengers per search")
        return self


NAME_PATTERN = r"^[^\d\s]+( [^\d\s]+)*$"  # Sabre: no digits, single spaces between words


class BookingTraveler(BaseModel):
    given_name: str = Field(min_length=1, max_length=40, pattern=r"^[^\d\s]+(\s[^\d\s]+)*$")
    surname: str = Field(min_length=1, max_length=40, pattern=NAME_PATTERN)
    birth_date: Optional[date] = Field(default=None, description="Required for children and infants")
    gender: Optional[str] = Field(default=None, pattern="^(MALE|FEMALE)$")

    @field_validator("given_name", "surname")
    @classmethod
    def _clean(cls, v: str) -> str:
        return v.strip().upper()


class BookingContact(BaseModel):
    email: EmailStr
    phone: str = Field(pattern=r"^[0-9+-]{7,20}$", description="Digits, + and - only, e.g. +1-555-123-4567")


class CreateSabreBooking(BaseModel):
    session_id: UUID
    offer_id: str = Field(min_length=1, max_length=100)
    travelers: List[BookingTraveler] = Field(min_length=1, max_length=9)
    contact: BookingContact
    accepted_total: Decimal = Field(gt=0, description="The total the user saw; the booking is refused if the offer differs")


class CancelSabreBooking(BaseModel):
    confirm: bool = False
