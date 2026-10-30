"""Application-owned request models for the LiteAPI integration (the frontend never sees LiteAPI response shapes)."""
from datetime import date
from decimal import Decimal
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator


class HotelSearchCriteria(BaseModel):
    country_code: str = Field(min_length=2, max_length=2, description="ISO 3166-1 alpha-2, e.g. SG")
    city_name: str = Field(min_length=2, max_length=80)
    check_in: date
    check_out: date
    adults: int = Field(default=1, ge=1, le=8)
    child_ages: List[int] = Field(default_factory=list, max_length=6)
    rooms: int = Field(default=1, ge=1, le=4)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    guest_nationality: str = Field(default="US", min_length=2, max_length=2)
    max_hotels: int = Field(default=25, ge=1, le=50)

    @field_validator("country_code", "currency", "guest_nationality")
    @classmethod
    def _upper(cls, v: str) -> str:
        v = v.strip().upper()
        if not v.isalpha():
            raise ValueError("must contain letters only")
        return v

    @field_validator("child_ages")
    @classmethod
    def _child_ages(cls, v: List[int]) -> List[int]:
        if any(a < 0 or a > 17 for a in v):
            raise ValueError("child ages must be between 0 and 17")
        return v

    @model_validator(mode="after")
    def _dates(self):
        if self.check_in < date.today():
            raise ValueError("check_in cannot be in the past")
        if self.check_out <= self.check_in:
            raise ValueError("check_out must be after check_in")
        if (self.check_out - self.check_in).days > 30:
            raise ValueError("stays are limited to 30 nights")
        return self


class PrebookRequest(BaseModel):
    session_id: UUID
    offer_id: str = Field(min_length=1, max_length=2000)


class GuestInfo(BaseModel):
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    email: EmailStr = Field(description="LiteAPI requires an email for every guest")


class BookRequest(BaseModel):
    checkout_id: UUID
    holder: GuestInfo
    guests: List[GuestInfo] = Field(default_factory=list, max_length=8)
    owner_user_id: Optional[UUID] = Field(default=None, description="Book on behalf of another user (needs admin CREATE)")
    accepted_total: Optional[Decimal] = Field(
        default=None, description="Required when prebook changed the price: the total the user accepted"
    )


class CancelRequest(BaseModel):
    confirm: bool = False
