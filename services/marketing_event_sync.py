"""Bring events, staff and travel budgets from the Marketing portal into this system, and tell it how booking is going.

The Marketing portal owns events (trade shows, sponsorships, webinars), the staff list ("who's going") and the travel
budget. This job reads them from its GET /api/integrations/travel/events feed and:
- creates or updates the matching travel_events row, linked by the portal's event code (e.g. EVT-2026-0003) in
  travel_events.marketing_event_code. Only events that haven't ended are brought in; the portal leaves out drafts.
- creates or updates one event_attendees row per staff assignment, linked by event_attendees.marketing_assignment_id.
  Flight, lodging, stipend and attendance status stay with the travel team once created. People taken off the event
  in the portal are marked declined.
- creates or updates one travel_budgets row per event that has a travel budget (travel_budgets.marketing_event_code),
  and keeps total_spent in line with approved/reimbursed receipts and approved/disbursed stipends.
- removes the built-in test travellers (tools/travel_router.py TESTING_AUTO_TRAVELERS) from these events.
- reports each person's booking status back (POST /api/integrations/travel/staff-status) when it differs from the feed.

Runs as a background asyncio task started from server.py's lifespan, like services/graph_sync_job.py.
Disabled by default: set MARKETING_EVENT_SYNC_ENABLED=true and MARKETING_BACKEND_URL to turn it on.
Run once by hand with:  python -m services.marketing_event_sync
"""

import asyncio
import datetime
import logging
import os
import secrets
from decimal import Decimal
from typing import Iterable, Optional
from uuid import UUID

import httpx
import jwt

from postgresql_db.database import get_pool

logger = logging.getLogger(__name__)

DEFAULT_SYNC_INTERVAL_SECONDS = 15 * 60  # 15 minutes
REQUEST_TIMEOUT_SECONDS = 10.0
STATUS_PUSH_CONCURRENCY = 5

EVENTS_SCOPE = "events:read"
STATUS_WRITE_SCOPE = "events:travel_status_write"

REMOVED_NOTE = "Removed in the Marketing portal."
TEST_TRAVELLER_NOTE_PREFIX = "Testing traveler automatically added"

# The portal's statuses → this system's (planning, confirmed, ongoing, completed, cancelled)
_STATUS_MAP = {
    "PLANNED": "planning",
    "PAUSED": "planning",
    "ACTIVE": "confirmed",
    "COMPLETED": "completed",
    "CANCELLED": "cancelled",
}

_ROLE_NAMES = {
    "LEAD": "Lead",
    "BOOTH_STAFF": "Booth staff",
    "DEMO": "Demo",
    "SPEAKER": "Speaker",
    "SETUP": "Setup",
    "EXECUTIVE": "Executive",
    "OTHER": "Other",
}

# Only set when the event is first created here, so the travel team can change it afterwards
_ONLINE_SUB_CHANNELS = {"Virtual Events", "Webinars"}

# Additive only: link columns and their unique indexes. Run at startup (server.py) and before each sync.
_LINK_COLUMN_SQL = """
ALTER TABLE travel_events ADD COLUMN IF NOT EXISTS marketing_event_code VARCHAR(20);
CREATE UNIQUE INDEX IF NOT EXISTS uq_travel_events_marketing_event_code ON travel_events(marketing_event_code);
ALTER TABLE event_attendees ADD COLUMN IF NOT EXISTS marketing_assignment_id UUID;
CREATE UNIQUE INDEX IF NOT EXISTS uq_event_attendees_marketing_assignment_id ON event_attendees(marketing_assignment_id);
ALTER TABLE travel_budgets ADD COLUMN IF NOT EXISTS marketing_event_code VARCHAR(20);
CREATE UNIQUE INDEX IF NOT EXISTS uq_travel_budgets_marketing_event_code ON travel_budgets(marketing_event_code);
"""
_LINK_COLUMNS_PRESENT_SQL = """
SELECT (SELECT COUNT(*) FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND (table_name, column_name) IN (('travel_events', 'marketing_event_code'),
                                            ('event_attendees', 'marketing_assignment_id'),
                                            ('travel_budgets', 'marketing_event_code')))
     + (SELECT COUNT(*) FROM pg_indexes
        WHERE schemaname = current_schema()
          AND indexname IN ('uq_travel_events_marketing_event_code', 'uq_event_attendees_marketing_assignment_id',
                            'uq_travel_budgets_marketing_event_code'))
"""

# One statement for the whole batch: create new events, update linked ones only when something changed.
# event_type and description are only set on create, so the travel team can edit them.
_UPSERT_SQL = """
INSERT INTO travel_events (
    marketing_event_code, title, event_type, location, venue, start_date, end_date,
    coordinator_name, coordinator_email, status, description
)
SELECT * FROM unnest(
    $1::varchar[], $2::varchar[], $3::varchar[], $4::varchar[], $5::varchar[], $6::date[], $7::date[],
    $8::varchar[], $9::varchar[], $10::varchar[], $11::text[]
)
ON CONFLICT (marketing_event_code) DO UPDATE SET
    title = EXCLUDED.title,
    location = EXCLUDED.location,
    venue = EXCLUDED.venue,
    start_date = EXCLUDED.start_date,
    end_date = EXCLUDED.end_date,
    coordinator_name = EXCLUDED.coordinator_name,
    coordinator_email = EXCLUDED.coordinator_email,
    status = EXCLUDED.status,
    updated_at = NOW()
WHERE (travel_events.title, travel_events.location, travel_events.venue, travel_events.start_date,
       travel_events.end_date, travel_events.coordinator_name, travel_events.coordinator_email,
       travel_events.status)
   IS DISTINCT FROM
      (EXCLUDED.title, EXCLUDED.location, EXCLUDED.venue, EXCLUDED.start_date, EXCLUDED.end_date,
       EXCLUDED.coordinator_name, EXCLUDED.coordinator_email, EXCLUDED.status)
RETURNING (xmax = 0) AS created
"""

_EVENT_IDS_SQL = "SELECT id, marketing_event_code FROM travel_events WHERE marketing_event_code = ANY($1::varchar[])"

# The built-in test travellers don't belong on Marketing events
_REMOVE_TEST_TRAVELLERS_SQL = """
DELETE FROM event_attendees
WHERE event_id = ANY($1::uuid[])
  AND marketing_assignment_id IS NULL
  AND LOWER(attendee_email) = ANY($2::varchar[])
  AND notes LIKE $3
"""

# Staff: name, email, role, notes and user link follow the portal. flight_details, lodging_details, stipend_amount
# and attendance_status belong to the travel team (attendance_status is only set on create, or to bring back
# someone this job marked as removed). Cargo only fills an empty special_luggage_assigned.
_UPSERT_STAFF_SQL = """
INSERT INTO event_attendees (
    marketing_assignment_id, event_id, user_id, attendee_name, attendee_email,
    role_in_event, attendance_status, special_luggage_assigned, notes
)
SELECT s.assignment_id, s.event_id, u.id, s.name, s.email, s.role, 'confirmed', s.cargo, s.notes
FROM unnest($1::uuid[], $2::uuid[], $3::varchar[], $4::varchar[], $5::varchar[], $6::varchar[], $7::text[])
     AS s(assignment_id, event_id, name, email, role, cargo, notes)
LEFT JOIN LATERAL (
    SELECT id FROM users WHERE LOWER(users.email) = LOWER(s.email) LIMIT 1
) u ON true
ON CONFLICT (marketing_assignment_id) DO UPDATE SET
    event_id = EXCLUDED.event_id,
    user_id = COALESCE(EXCLUDED.user_id, event_attendees.user_id),
    attendee_name = EXCLUDED.attendee_name,
    attendee_email = EXCLUDED.attendee_email,
    role_in_event = EXCLUDED.role_in_event,
    notes = EXCLUDED.notes,
    special_luggage_assigned = COALESCE(NULLIF(event_attendees.special_luggage_assigned, ''),
                                        EXCLUDED.special_luggage_assigned),
    attendance_status = CASE
        WHEN event_attendees.attendance_status = 'declined' AND event_attendees.notes LIKE '%' || $8::text
        THEN 'confirmed' ELSE event_attendees.attendance_status END,
    updated_at = NOW()
WHERE (event_attendees.event_id, event_attendees.user_id, event_attendees.attendee_name,
       event_attendees.attendee_email, event_attendees.role_in_event, event_attendees.notes,
       event_attendees.special_luggage_assigned)
   IS DISTINCT FROM
      (EXCLUDED.event_id, COALESCE(EXCLUDED.user_id, event_attendees.user_id), EXCLUDED.attendee_name,
       EXCLUDED.attendee_email, EXCLUDED.role_in_event, EXCLUDED.notes,
       COALESCE(NULLIF(event_attendees.special_luggage_assigned, ''), EXCLUDED.special_luggage_assigned))
RETURNING (xmax = 0) AS created
"""

# People no longer in the portal's staff list for an event that is still in the feed
_DECLINE_REMOVED_SQL = """
UPDATE event_attendees
SET attendance_status = 'declined',
    notes = CASE WHEN COALESCE(notes, '') = '' THEN $3::text ELSE notes || E'\\n' || $3::text END,
    updated_at = NOW()
WHERE marketing_assignment_id IS NOT NULL
  AND event_id = ANY($1::uuid[])
  AND NOT (marketing_assignment_id = ANY($2::uuid[]))
  AND attendance_status IS DISTINCT FROM 'declined'
RETURNING id
"""

_UPSERT_BUDGETS_SQL = """
INSERT INTO travel_budgets (marketing_event_code, event_id, title, department, fiscal_year, total_allocated,
                            currency, status, notes)
SELECT b.code, b.event_id, b.title, 'Marketing', b.fiscal_year, b.amount, b.currency, 'approved',
       'Travel budget from the Marketing portal (' || b.code || ').'
FROM unnest($1::varchar[], $2::uuid[], $3::varchar[], $4::varchar[], $5::numeric[], $6::varchar[])
     AS b(code, event_id, title, fiscal_year, amount, currency)
ON CONFLICT (marketing_event_code) DO UPDATE SET
    event_id = EXCLUDED.event_id,
    title = EXCLUDED.title,
    total_allocated = EXCLUDED.total_allocated,
    currency = EXCLUDED.currency,
    updated_at = NOW()
WHERE (travel_budgets.event_id, travel_budgets.title, travel_budgets.total_allocated, travel_budgets.currency)
   IS DISTINCT FROM (EXCLUDED.event_id, EXCLUDED.title, EXCLUDED.total_allocated, EXCLUDED.currency)
RETURNING (xmax = 0) AS created
"""

# The portal cleared the travel budget: keep the row (and its spending) but nothing is allocated any more
_CLEAR_BUDGETS_SQL = """
UPDATE travel_budgets SET total_allocated = 0, updated_at = NOW()
WHERE marketing_event_code = ANY($1::varchar[]) AND total_allocated <> 0
RETURNING id
"""

# total_spent of Marketing-linked budgets = approved/reimbursed receipts + approved/disbursed stipends.
# Receipts count in their own currency when it matches the budget's, else amount_cad for CAD budgets; anything else
# is left out and counted in `skipped`. Stipends count when their currency matches.
_REFRESH_SPENT_SQL = """
WITH b AS (
    SELECT id, event_id, UPPER(COALESCE(currency, 'USD')) AS currency
    FROM travel_budgets
    WHERE marketing_event_code IS NOT NULL AND event_id IS NOT NULL
      AND ($1::uuid IS NULL OR event_id = $1::uuid)
),
r AS (
    SELECT b.id,
           SUM(CASE WHEN UPPER(COALESCE(x.currency, 'USD')) = b.currency THEN x.total_amount
                    WHEN b.currency = 'CAD' THEN x.amount_cad END) AS amount,
           COUNT(*) FILTER (WHERE UPPER(COALESCE(x.currency, 'USD')) <> b.currency
                              AND NOT (b.currency = 'CAD' AND x.amount_cad IS NOT NULL)) AS skipped
    FROM b JOIN travel_receipts x ON x.event_id = b.event_id AND x.status IN ('approved', 'reimbursed')
    GROUP BY b.id
),
s AS (
    SELECT b.id,
           SUM(x.total_amount) FILTER (WHERE UPPER(COALESCE(x.currency, 'USD')) = b.currency) AS amount,
           COUNT(*) FILTER (WHERE UPPER(COALESCE(x.currency, 'USD')) <> b.currency) AS skipped
    FROM b JOIN traveler_stipends x ON x.event_id = b.event_id AND x.status IN ('approved', 'disbursed')
    GROUP BY b.id
),
totals AS (
    SELECT b.id, ROUND(COALESCE(r.amount, 0) + COALESCE(s.amount, 0), 2) AS spent,
           COALESCE(r.skipped, 0) + COALESCE(s.skipped, 0) AS skipped
    FROM b LEFT JOIN r ON r.id = b.id LEFT JOIN s ON s.id = b.id
),
upd AS (
    UPDATE travel_budgets t SET total_spent = totals.spent, updated_at = NOW()
    FROM totals
    WHERE t.id = totals.id AND t.total_spent IS DISTINCT FROM totals.spent
    RETURNING t.id
)
SELECT (SELECT COUNT(*) FROM totals) AS budgets,
       (SELECT COUNT(*) FROM upd) AS updated,
       (SELECT COALESCE(SUM(skipped), 0) FROM totals) AS skipped
"""

# Booking status for the portal: declined → CANCELLED, flight or lodging set → BOOKED, otherwise REQUESTED
_STATUS_SELECT = """
SELECT ea.marketing_assignment_id::text AS assignment_id,
       CASE WHEN ea.attendance_status IN ('declined', 'cancelled') THEN 'CANCELLED'
            WHEN NULLIF(TRIM(COALESCE(ea.flight_details, '')), '') IS NOT NULL
              OR NULLIF(TRIM(COALESCE(ea.lodging_details, '')), '') IS NOT NULL THEN 'BOOKED'
            ELSE 'REQUESTED' END AS travel_status
FROM event_attendees ea
"""
_STATUS_BY_ASSIGNMENT_SQL = _STATUS_SELECT + "WHERE ea.marketing_assignment_id = ANY($1::uuid[])"
_STATUS_BY_ATTENDEE_SQL = _STATUS_SELECT + "WHERE ea.id = $1 AND ea.marketing_assignment_id IS NOT NULL"


def _flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def marketing_event_sync_enabled() -> bool:
    return _flag("MARKETING_EVENT_SYNC_ENABLED", "false")


def _sync_interval_seconds() -> int:
    try:
        return max(60, int(os.getenv("MARKETING_EVENT_SYNC_INTERVAL_SECONDS", str(DEFAULT_SYNC_INTERVAL_SECONDS))))
    except (TypeError, ValueError):
        return DEFAULT_SYNC_INTERVAL_SECONDS


def _base_url() -> str:
    return os.getenv("MARKETING_BACKEND_URL", "").strip().rstrip("/")


def _service_token(scopes: Iterable[str] = (EVENTS_SCOPE,)) -> str:
    """A short-lived service token for the Marketing portal, in the same format as
    services/service_security_policy.py::generate_scoped_outbound_token.

    Signed with MARKETING_JWT_SECRET when the two systems don't share a signing secret, otherwise with this
    system's own secret.
    """
    secret = os.getenv("MARKETING_JWT_SECRET") or os.getenv("JWT_SECRET") or os.getenv("SESSION_SECRET")
    if not secret:
        raise RuntimeError("No signing secret: set MARKETING_JWT_SECRET (or JWT_SECRET / SESSION_SECRET).")
    now = datetime.datetime.now(datetime.timezone.utc)
    claims = {
        "sub": "service:travel-management",
        "service": "travel-management",
        "target_service": "marketing",
        "is_service_token": True,
        "scopes": list(scopes),
        "iss": os.getenv("JWT_ISSUER", "zenatech-internal-portal"),
        "iat": int(now.timestamp()),
        "jti": secrets.token_urlsafe(16),
        "exp": int((now + datetime.timedelta(minutes=10)).timestamp()),
    }
    return jwt.encode(claims, secret, algorithm="HS256")


async def ensure_marketing_link_schema(conn=None) -> None:
    """Add the link columns (marketing_event_code, marketing_assignment_id) if they aren't there yet.

    ALTER TABLE needs an exclusive lock even when the column exists, so it only runs when something is missing,
    and gives up after a few seconds instead of queueing every other query behind it.
    """
    async def _ensure(c) -> None:
        present = await c.fetchval(_LINK_COLUMNS_PRESENT_SQL)
        if present == 6:
            return
        async with c.transaction():
            await c.execute("SET LOCAL lock_timeout = '5s'")
            await c.execute(_LINK_COLUMN_SQL)

    if conn is not None:
        await _ensure(conn)
        return
    async with get_pool().acquire() as own_conn:
        await _ensure(own_conn)


async def fetch_marketing_events() -> list[dict]:
    """Every current, upcoming and recently ended event from the Marketing portal (drafts are never included)."""
    base_url = _base_url()
    if not base_url:
        raise RuntimeError("MARKETING_BACKEND_URL is not set.")
    headers = {"Authorization": f"Bearer {_service_token()}", "X-Source-Service": "travel-management"}
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
        response = await client.get(f"{base_url}/api/integrations/travel/events", headers=headers)
    if response.status_code != 200:
        raise RuntimeError(f"Marketing portal returned {response.status_code}: {response.text[:200]}")
    return response.json()


def _location(event: dict) -> str:
    """'Las Vegas, US', 'Online · Zoom', or 'TBC' (travel_events.location can't be empty)."""
    if event.get("platform") and not event.get("city"):
        return f"Online · {event['platform']}"
    parts = [p for p in (event.get("city"), event.get("country_code")) if p]
    return ", ".join(parts) if parts else "TBC"


def _row(event: dict) -> tuple:
    online = event.get("sub_channel") in _ONLINE_SUB_CHANNELS
    details = " · ".join(p for p in (event.get("brand"), event.get("sub_channel")) if p)
    return (
        event["event_code"],
        (event.get("name") or event["event_code"])[:255],
        "conference" if online else "exhibition",
        _location(event)[:255],
        (event.get("venue") or None),
        datetime.date.fromisoformat(event["start_date"]),
        datetime.date.fromisoformat(event.get("end_date") or event["start_date"]),
        event.get("owner_name"),
        event.get("owner_email"),
        _STATUS_MAP.get(event.get("status") or "", "planning"),
        f"From the Marketing portal ({event['event_code']}). {details}".strip(),
    )


def _staff_notes(person: dict) -> Optional[str]:
    """The portal's notes plus one line with the trip details, e.g.
    'Travelling from Toronto · arrives 2026-11-02 · leaves 2026-11-05 · needs: flight, hotel · cargo: 2 cases'."""
    trip = []
    if person.get("departs_from"):
        trip.append(f"Travelling from {person['departs_from']}")
    if person.get("arrive_on"):
        trip.append(f"arrives {person['arrive_on']}")
    if person.get("depart_on"):
        trip.append(f"leaves {person['depart_on']}")
    needs = [label for key, label in (("needs_flight", "flight"), ("needs_hotel", "hotel"),
                                      ("needs_ground_transport", "ground transport"), ("needs_stipend", "stipend"))
             if person.get(key)]
    if needs:
        trip.append("needs: " + ", ".join(needs))
    if person.get("cargo_note"):
        trip.append(f"cargo: {person['cargo_note']}")
    parts = [p for p in ((person.get("notes") or "").strip(), " · ".join(trip)) if p]
    return "\n".join(parts) or None


def _staff_row(person: dict, event_id: UUID) -> tuple:
    email = (person.get("email") or "").strip()
    cargo = (person.get("cargo_note") or "").strip()
    return (
        UUID(str(person["assignment_id"])),
        event_id,
        ((person.get("full_name") or "").strip() or email)[:255],
        email[:255],
        _ROLE_NAMES.get(person.get("role") or "", "Other"),
        cargo[:255] or None,
        _staff_notes(person),
    )


def _test_traveller_emails() -> list[str]:
    try:
        from tools.travel_router import TESTING_AUTO_TRAVELERS
        return [t["email"].lower() for t in TESTING_AUTO_TRAVELERS]
    except Exception:  # the router can't be imported here: nothing is removed
        return []


async def refresh_marketing_budget_spent(event_id=None) -> dict:
    """Recompute total_spent for Marketing-linked budgets (all of them, or just one event's).

    Called at the end of every sync and from the receipt/stipend endpoints. Never raises.
    """
    try:
        if event_id is not None and not isinstance(event_id, UUID):
            event_id = UUID(str(event_id))
        async with get_pool().acquire() as conn:
            row = await conn.fetchrow(_REFRESH_SPENT_SQL, event_id)
        result = {"budgets": row["budgets"], "updated": row["updated"], "skipped": int(row["skipped"])}
        if result["skipped"]:
            logger.warning(
                f"Some approved costs were left out of Marketing travel budgets (different currency): {result}",
                extra={"event": "marketing_budget_currency_skipped"},
            )
        return result
    except Exception as exc:
        logger.warning(f"Could not refresh Marketing travel budget spending: {exc}",
                       extra={"event": "marketing_budget_refresh_failed"})
        return {"budgets": 0, "updated": 0, "skipped": 0, "error": str(exc)}


async def _post_statuses(statuses: list[tuple[str, str]]) -> dict:
    """POST each (assignment_id, travel_status) to the portal. Returns sent/failed counts."""
    base_url = _base_url()
    if not statuses or not base_url:
        return {"sent": 0, "failed": 0}
    headers = {
        "Authorization": f"Bearer {_service_token([STATUS_WRITE_SCOPE])}",
        "X-Source-Service": "travel-management",
    }
    url = f"{base_url}/api/integrations/travel/staff-status"
    limit = asyncio.Semaphore(STATUS_PUSH_CONCURRENCY)

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
        async def _send(assignment_id: str, travel_status: str) -> bool:
            async with limit:
                try:
                    response = await client.post(
                        url, headers=headers, json={"assignment_id": assignment_id, "travel_status": travel_status}
                    )
                except httpx.HTTPError as exc:
                    logger.warning(f"Booking status for {assignment_id} not sent: {exc}")
                    return False
                if response.status_code >= 300:
                    logger.warning(
                        f"Marketing portal refused booking status for {assignment_id}: "
                        f"{response.status_code} {response.text[:200]}"
                    )
                    return False
                return True

        results = await asyncio.gather(*(_send(a, s) for a, s in statuses))
    sent = sum(1 for ok in results if ok)
    return {"sent": sent, "failed": len(results) - sent}


async def push_marketing_status_for_attendee(attendee_id) -> None:
    """Send one attendee's booking status to the portal (after their flight or lodging changed). Never raises."""
    try:
        if not (marketing_event_sync_enabled() and _base_url()):
            return
        async with get_pool().acquire() as conn:
            row = await conn.fetchrow(_STATUS_BY_ATTENDEE_SQL, UUID(str(attendee_id)))
        if row:
            await _post_statuses([(row["assignment_id"], row["travel_status"])])
    except Exception as exc:
        logger.warning(f"Could not send booking status for attendee {attendee_id}: {exc}")


_background_pushes: set = set()


def schedule_marketing_status_push(attendee_id) -> None:
    """Fire and forget: the user's request never waits for, or fails because of, the portal."""
    if not (marketing_event_sync_enabled() and _base_url()):
        return
    try:
        task = asyncio.get_running_loop().create_task(push_marketing_status_for_attendee(attendee_id))
    except RuntimeError:
        return
    _background_pushes.add(task)
    task.add_done_callback(_background_pushes.discard)


async def sync_marketing_events() -> dict:
    """Fetch the portal's events and create/update events, staff and budgets here. Returns counts for the log."""
    events = await fetch_marketing_events()
    today = datetime.date.today()
    rows, kept, skipped_no_dates, skipped_ended = [], [], 0, 0
    for event in events:
        if not event.get("event_code"):
            continue
        if not event.get("start_date"):
            skipped_no_dates += 1  # travel_events needs dates; it comes in once the portal has them
            continue
        last_day = datetime.date.fromisoformat(event.get("end_date") or event["start_date"])
        if last_day < today:
            skipped_ended += 1  # no old events for now
            continue
        rows.append(_row(event))
        kept.append(event)

    created = updated = 0
    staff_created = staff_updated = staff_declined = test_removed = 0
    budgets_changed = budgets_cleared = 0
    feed_readiness: dict[str, str] = {}
    if rows:
        codes = [r[0] for r in rows]
        columns = list(zip(*rows))
        async with get_pool().acquire() as conn:
            await ensure_marketing_link_schema(conn)
            async with conn.transaction():
                result = await conn.fetch(_UPSERT_SQL, *[list(c) for c in columns])
                event_ids = {r["marketing_event_code"]: r["id"] for r in await conn.fetch(_EVENT_IDS_SQL, codes)}
                synced_ids = list(event_ids.values())

                test_removed = int((await conn.execute(
                    _REMOVE_TEST_TRAVELLERS_SQL, synced_ids, _test_traveller_emails(),
                    TEST_TRAVELLER_NOTE_PREFIX + "%",
                )).split()[-1])

                staff = {}
                for event in kept:
                    event_id = event_ids.get(event["event_code"])
                    for person in event.get("staff") or []:
                        if event_id and person.get("assignment_id") and person.get("email"):
                            staff[str(person["assignment_id"])] = _staff_row(person, event_id)
                            feed_readiness[str(person["assignment_id"])] = person.get("readiness") or ""
                if staff:
                    staff_columns = [list(c) for c in zip(*staff.values())]
                    staff_result = await conn.fetch(_UPSERT_STAFF_SQL, *staff_columns, REMOVED_NOTE)
                    staff_created = sum(1 for r in staff_result if r["created"])
                    staff_updated = len(staff_result) - staff_created
                declined = await conn.fetch(
                    _DECLINE_REMOVED_SQL, synced_ids, [UUID(a) for a in staff], REMOVED_NOTE
                )
                staff_declined = len(declined)

                budget_rows, cleared_codes = [], []
                for event in kept:
                    event_id = event_ids.get(event["event_code"])
                    if not event_id:
                        continue
                    if event.get("travel_budget_amount") is None:
                        cleared_codes.append(event["event_code"])
                        continue
                    budget_rows.append((
                        event["event_code"],
                        event_id,
                        f"{(event.get('name') or event['event_code'])[:240]} travel",
                        str(event["start_date"])[:4],
                        Decimal(str(event["travel_budget_amount"])).quantize(Decimal("0.01")),
                        (event.get("currency") or "USD").upper()[:10],
                    ))
                if budget_rows:
                    budgets_changed = len(await conn.fetch(
                        _UPSERT_BUDGETS_SQL, *[list(c) for c in zip(*budget_rows)]
                    ))
                if cleared_codes:
                    budgets_cleared = len(await conn.fetch(_CLEAR_BUDGETS_SQL, cleared_codes))
        created = sum(1 for r in result if r["created"])
        updated = len(result) - created

    spent = await refresh_marketing_budget_spent()

    status_push = {"sent": 0, "failed": 0}
    if feed_readiness:
        async with get_pool().acquire() as conn:
            current = await conn.fetch(_STATUS_BY_ASSIGNMENT_SQL, [UUID(a) for a in feed_readiness])
        changed = [(r["assignment_id"], r["travel_status"]) for r in current
                   if r["travel_status"] != feed_readiness.get(r["assignment_id"])]
        status_push = await _post_statuses(changed)

    summary = {
        "fetched": len(events),
        "created": created,
        "updated": updated,
        "unchanged": len(rows) - created - updated,
        "skipped_ended": skipped_ended,
        "skipped_no_dates": skipped_no_dates,
        "staff_created": staff_created,
        "staff_updated": staff_updated,
        "staff_declined": staff_declined,
        "test_travellers_removed": test_removed,
        "budgets_changed": budgets_changed,
        "budgets_cleared": budgets_cleared,
        "budgets_spent_updated": spent.get("updated", 0),
        "status_sent": status_push["sent"],
        "status_failed": status_push["failed"],
    }
    logger.info(f"Marketing event sync finished: {summary}", extra={"event": "marketing_event_sync_finished"})
    return summary


async def marketing_event_sync_loop(interval_seconds: Optional[int] = None) -> None:
    """Run the sync now and then every MARKETING_EVENT_SYNC_INTERVAL_SECONDS. Never crashes the app."""
    interval = interval_seconds or _sync_interval_seconds()
    while True:
        try:
            await sync_marketing_events()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(f"Marketing event sync failed: {exc}", extra={"event": "marketing_event_sync_failed"})
        await asyncio.sleep(interval)


if __name__ == "__main__":
    from dotenv import load_dotenv

    from postgresql_db.database import close_pool, create_pool

    load_dotenv()

    async def _run_once():
        await create_pool()
        try:
            print(await sync_marketing_events())
        finally:
            await close_pool()

    asyncio.run(_run_once())
