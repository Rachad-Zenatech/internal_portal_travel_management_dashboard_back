"""Costs the Marketing portal reads for its events (GET /api/travel/integrations/marketing/costs).

Only events linked to the portal (travel_events.marketing_event_code) are included:
- receipts that are approved, reimbursed or rejected (pending ones are not sent yet)
- stipends that are approved, disbursed, cancelled or rejected

The caller is the Marketing portal's service, not a person: it signs an HS256 token with its own JWT secret, which
this system knows as MARKETING_JWT_SECRET. The check lives here so this system's own sign-in is unchanged.
"""

import datetime
import logging
import os
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

import jwt
from fastapi import APIRouter, HTTPException, Query, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from postgresql_db.database import fetch_all

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/travel/integrations/marketing", tags=["Marketing integration"])

MARKETING_ISSUER = "marketing-portal"
MARKETING_SERVICE = "marketing"
COSTS_SCOPE = "travel:costs_read"
THIS_SERVICE = "travel-management"

_bearer = HTTPBearer(auto_error=False)

_RECEIPT_CATEGORIES = {
    "flight": "FLIGHT",
    "lodging": "LODGING",
    "ground_transport": "GROUND_TRANSPORT",
    "drone_gear_cargo": "CARGO",
    "meals_entertainment": "MEALS",
}
_RECEIPT_STATUSES = {"approved": "APPROVED", "reimbursed": "PAID", "rejected": "REJECTED"}
_STIPEND_STATUSES = {"approved": "APPROVED", "disbursed": "PAID", "cancelled": "CANCELLED", "rejected": "CANCELLED"}

# One query for both kinds of cost. The assignment is the Marketing staff assignment of the person on that event.
_COSTS_SQL = """
SELECT 'receipt' AS kind, r.id, e.marketing_event_code AS event_code, a.marketing_assignment_id AS assignment_id,
       r.expense_category AS category, COALESCE(NULLIF(r.description, ''), r.notes) AS description,
       r.merchant_name AS vendor, r.total_amount AS amount, r.currency, r.transaction_date AS incurred_on,
       r.status, NULL::timestamptz AS paid_at, r.updated_at, r.created_at
FROM travel_receipts r
JOIN travel_events e ON e.id = r.event_id AND e.marketing_event_code IS NOT NULL
LEFT JOIN LATERAL (
    SELECT marketing_assignment_id FROM event_attendees
    WHERE event_id = r.event_id AND marketing_assignment_id IS NOT NULL
      AND LOWER(attendee_email) = LOWER(r.user_email)
    LIMIT 1
) a ON true
WHERE r.status = ANY($3::varchar[])
  AND ($1::timestamptz IS NULL OR r.updated_at >= $1::timestamptz)
  AND ($2::varchar IS NULL OR e.marketing_event_code = $2::varchar)
UNION ALL
SELECT 'stipend', s.id, e.marketing_event_code, a.marketing_assignment_id,
       'stipend', COALESCE(NULLIF(s.notes, ''), 'Stipend for ' || s.recipient_name),
       NULL, s.total_amount, s.currency, COALESCE(e.start_date, s.created_at::date),
       s.status, s.disbursed_at, s.updated_at, s.created_at
FROM traveler_stipends s
JOIN travel_events e ON e.id = s.event_id AND e.marketing_event_code IS NOT NULL
LEFT JOIN LATERAL (
    SELECT marketing_assignment_id FROM event_attendees
    WHERE event_id = s.event_id AND marketing_assignment_id IS NOT NULL
      AND LOWER(attendee_email) = LOWER(s.recipient_email)
    LIMIT 1
) a ON true
WHERE s.status = ANY($4::varchar[])
  AND ($1::timestamptz IS NULL OR s.updated_at >= $1::timestamptz)
  AND ($2::varchar IS NULL OR e.marketing_event_code = $2::varchar)
ORDER BY updated_at ASC
"""


def _require_marketing_token(credentials: Optional[HTTPAuthorizationCredentials]) -> dict:
    """401 for a missing or invalid token, 403 when it isn't the Marketing portal's service with the costs scope."""
    if not credentials or not credentials.credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing authentication credentials",
                            headers={"WWW-Authenticate": "Bearer"})
    secret = os.getenv("MARKETING_JWT_SECRET")
    if not secret:
        logger.warning("MARKETING_JWT_SECRET is not set: Marketing cost requests are refused")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    try:
        claims = jwt.decode(credentials.credentials, secret, algorithms=["HS256"], issuer=MARKETING_ISSUER,
                            options={"require": ["exp", "iss"], "verify_aud": False})
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Service token has expired") from None
    except jwt.PyJWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token") from None

    scopes = claims.get("scopes") or []
    if isinstance(scopes, str):
        scopes = scopes.split()
    target = claims.get("target_service")
    if (claims.get("service") != MARKETING_SERVICE or not claims.get("is_service_token")
            or (target and target != THIS_SERVICE) or COSTS_SCOPE not in scopes):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not allowed to read travel costs")
    return claims


def _iso(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime.datetime) and value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return value.isoformat()


def _cost(row: dict) -> Optional[dict]:
    if row["kind"] == "receipt":
        cost_status = _RECEIPT_STATUSES.get(row["status"])
        category = _RECEIPT_CATEGORIES.get(row["category"] or "", "OTHER")
        paid_on = row["updated_at"].date() if cost_status == "PAID" and row["updated_at"] else None
    else:
        cost_status = _STIPEND_STATUSES.get(row["status"])
        category = "STIPEND"
        paid_at = row["paid_at"] or (row["updated_at"] if cost_status == "PAID" else None)
        paid_on = paid_at.date() if cost_status == "PAID" and paid_at else None
    if not cost_status:
        return None
    amount = Decimal(row["amount"] or 0).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "id": f"{row['kind']}:{row['id']}",
        "event_code": row["event_code"],
        "assignment_id": str(row["assignment_id"]) if row["assignment_id"] else None,
        "category": category,
        "description": row["description"],
        "vendor": row["vendor"],
        "amount": float(amount),
        "currency": (row["currency"] or "USD").strip().upper(),
        "incurred_on": (row["incurred_on"] or row["created_at"].date()).isoformat(),
        "status": cost_status,
        "paid_on": paid_on.isoformat() if paid_on else None,
        "updated_at": _iso(row["updated_at"] or row["created_at"]),
    }


@router.get("/costs")
async def list_marketing_costs(
    updated_since: Optional[datetime.datetime] = Query(None),
    event_code: Optional[str] = Query(None),
    credentials: Optional[HTTPAuthorizationCredentials] = Security(_bearer),
):
    """Approved, paid, cancelled and rejected travel costs on Marketing events, oldest change first."""
    _require_marketing_token(credentials)
    server_time = datetime.datetime.now(datetime.timezone.utc)
    if updated_since is not None and updated_since.tzinfo is None:
        updated_since = updated_since.replace(tzinfo=datetime.timezone.utc)
    code = (event_code or "").strip().upper() or None
    rows = await fetch_all(_COSTS_SQL, updated_since, code, list(_RECEIPT_STATUSES), list(_STIPEND_STATUSES))
    costs = [c for c in (_cost(r) for r in rows) if c]
    return {"costs": costs, "server_time": server_time.isoformat()}
