import json
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import HTTPException
from models.flights.flight_model import (
    BookingFallbackRequest,
    FlightActivityBatchRequest,
    BookingSessionEventRequest,
    CreateBookingSessionRequest,
    SaveFlightOptionRequest,
)
from models.notifications.notification_model import NotificationResponse
from postgresql_db.database import execute, fetch_all, fetch_one
from services.notifications.notification_service import broadcaster

logger = logging.getLogger("flight_session_service")


async def save_flight_option(user_id: UUID, req: SaveFlightOptionRequest) -> Dict[str, Any]:
    sql = """
        INSERT INTO saved_flight_options (
            user_id, search_id, trip_type, origin_airport, destination_airport,
            departure_date, return_date, airline_name, flight_numbers,
            displayed_price, currency, source_url, collected_at, itinerary_payload, notes
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, NOW(), $13, $14)
        RETURNING *
    """
    row = await execute(
        sql,
        user_id,
        UUID(req.search_id) if req.search_id else None,
        req.trip_type,
        req.origin_airport.upper(),
        req.destination_airport.upper(),
        req.departure_date,
        req.return_date,
        req.airline_name,
        req.flight_numbers,
        req.displayed_price,
        req.currency,
        req.source_url,
        json.dumps(req.itinerary_payload),
        req.notes,
    )
    if not row:
        raise HTTPException(status_code=500, detail="Failed to save flight option")
    
    d = dict(row)
    if isinstance(d.get("itinerary_payload"), str):
        d["itinerary_payload"] = json.loads(d["itinerary_payload"])
    return d


async def get_saved_options(user_id: UUID) -> List[Dict[str, Any]]:
    sql = """
        SELECT * FROM saved_flight_options
        WHERE user_id = $1
        ORDER BY created_at DESC
        LIMIT 50
    """
    rows = await fetch_all(sql, user_id)
    out = []
    for r in rows:
        d = dict(r)
        if isinstance(d.get("itinerary_payload"), str):
            d["itinerary_payload"] = json.loads(d["itinerary_payload"])
        out.append(d)
    return out


def parse_flight_datetime(val: Any) -> datetime:
    """Robustly parses flight datetime strings into timezone-aware datetime."""
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if not val or not isinstance(val, str):
        return datetime.now(timezone.utc)

    val_str = val.strip()
    day_offset = 0
    day_match = re.search(r"\+(\d+)", val_str)
    if day_match:
        try:
            day_offset = int(day_match.group(1))
        except ValueError:
            pass

    val_str = re.sub(r"\s*\+\d+", "", val_str)
    val_str = re.sub(r"\(.*?\)", "", val_str).strip()

    dt = None
    try:
        dt = datetime.fromisoformat(val_str)
    except Exception:
        pass

    if dt is None:
        formats = [
            "%Y-%m-%d %I:%M %p",
            "%Y-%m-%d %I:%M%p",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
        ]
        for fmt in formats:
            try:
                dt = datetime.strptime(val_str, fmt)
                break
            except ValueError:
                continue

    if dt is None:
        dt = datetime.now(timezone.utc)
    elif not dt.tzinfo:
        dt = dt.replace(tzinfo=timezone.utc)

    if day_offset:
        dt += timedelta(days=day_offset)

    return dt


async def create_booking_session(user_id: UUID, req: CreateBookingSessionRequest) -> Dict[str, Any]:
    session_token = f"fl_sess_{secrets.token_urlsafe(24)}"
    expires_at = datetime.now(timezone.utc) + timedelta(hours=2)

    sql = """
        INSERT INTO flight_booking_sessions (
            session_token, user_id, saved_option_id, provider_name,
            booking_url, status, observed_price, currency,
            itinerary_summary, expires_at
        )
        VALUES ($1, $2, $3, $4, 'SELECTED', $5, $6, $7, $8, $9)
        RETURNING *
    """
    # Fix parameter binding
    row = await execute(
        """
        INSERT INTO flight_booking_sessions (
            session_token, user_id, saved_option_id, provider_name,
            booking_url, status, observed_price, currency,
            itinerary_summary, expires_at
        )
        VALUES ($1, $2, $3, $4, $5, 'SELECTED', $6, $7, $8, $9)
        RETURNING *
        """,
        session_token,
        user_id,
        UUID(req.saved_option_id) if req.saved_option_id else None,
        req.provider_name,
        req.booking_url,
        req.observed_price,
        req.currency,
        json.dumps(req.itinerary_summary),
        expires_at,
    )
    if not row:
        raise HTTPException(status_code=500, detail="Failed to create booking session")

    session = dict(row)
    session_id = session["id"]

    # Insert initial segments if provided (using atomic UNNEST batch to eliminate N+1 queries)
    if req.segments:
        session_ids = []
        directions = []
        segment_orders = []
        departure_airports = []
        arrival_airports = []
        departure_times = []
        arrival_times = []
        marketing_airlines = []
        operating_airlines = []
        flight_numbers = []
        cabin_classes = []
        duration_minutes_list = []

        for idx, seg in enumerate(req.segments):
            session_ids.append(session_id)
            directions.append(seg.get("direction", "outbound"))
            segment_orders.append(seg.get("segment_order", idx + 1))
            departure_airports.append(seg.get("departure_airport", "YYZ"))
            arrival_airports.append(seg.get("arrival_airport", "YVR"))
            departure_times.append(parse_flight_datetime(seg.get("departure_time")))
            arrival_times.append(parse_flight_datetime(seg.get("arrival_time")))
            marketing_airlines.append(seg.get("marketing_airline", "Air Canada"))
            operating_airlines.append(seg.get("operating_airline"))
            flight_numbers.append(seg.get("flight_number", "AC 103"))
            cabin_classes.append(seg.get("cabin_class", "economy"))
            duration_minutes_list.append(int(seg.get("duration_minutes", 255) or 255))

        await execute(
            """
            INSERT INTO flight_booking_segments (
                session_id, direction, segment_order, departure_airport,
                arrival_airport, departure_time, arrival_time, marketing_airline,
                operating_airline, flight_number, cabin_class, duration_minutes
            )
            SELECT * FROM UNNEST(
                $1::uuid[],
                $2::text[],
                $3::int[],
                $4::text[],
                $5::text[],
                $6::timestamptz[],
                $7::timestamptz[],
                $8::text[],
                $9::text[],
                $10::text[],
                $11::text[],
                $12::int[]
            )
            """,
            session_ids,
            directions,
            segment_orders,
            departure_airports,
            arrival_airports,
            departure_times,
            arrival_times,
            marketing_airlines,
            operating_airlines,
            flight_numbers,
            cabin_classes,
            duration_minutes_list,
        )

    # Initial audit log
    await record_audit_log(
        session_id=session_id,
        actor_id=user_id,
        event_type="SESSION_CREATED",
        source="web_app",
        payload={
            "observed_price": req.observed_price,
            "provider": req.provider_name,
            "session_token": session_token,
        },
    )

    # Broadcast session creation
    _broadcast_session_update(session_id, user_id, "SELECTED", "Session initialized")

    return _format_session_dict(session)


async def get_booking_session(session_id: UUID, user_id: UUID) -> Dict[str, Any]:
    row = await fetch_one(
        "SELECT * FROM flight_booking_sessions WHERE id = $1 AND user_id = $2",
        session_id,
        user_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Booking session not found")

    session = _format_session_dict(dict(row))

    # Fetch segments
    seg_rows = await fetch_all(
        "SELECT * FROM flight_booking_segments WHERE session_id = $1 ORDER BY segment_order ASC",
        session_id,
    )
    session["segments"] = [dict(r) for r in seg_rows]

    # Fetch audit logs
    audit_rows = await fetch_all(
        "SELECT * FROM flight_booking_audit_logs WHERE session_id = $1 ORDER BY created_at ASC",
        session_id,
    )
    session["audit_logs"] = [dict(r) for r in audit_rows]

    return session


async def get_recent_sessions(user_id: UUID, limit: int = 20) -> List[Dict[str, Any]]:
    rows = await fetch_all(
        """
        SELECT * FROM flight_booking_sessions
        WHERE user_id = $1
        ORDER BY created_at DESC
        LIMIT $2
        """,
        user_id,
        limit,
    )
    return [_format_session_dict(dict(r)) for r in rows]


async def record_session_event(
    session_id: UUID,
    actor_id: Optional[UUID],
    req: BookingSessionEventRequest,
) -> Dict[str, Any]:
    """Processes extension telemetry and updates session status."""
    row = await fetch_one(
        "SELECT * FROM flight_booking_sessions WHERE id = $1",
        session_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Booking session not found")

    curr_session = dict(row)
    user_id = curr_session["user_id"]
    current_status = curr_session["status"]

    new_status = current_status
    provider_price = req.provider_price or curr_session.get("provider_price")
    final_amount = req.final_amount_paid or curr_session.get("final_amount_paid")
    pnr = req.confirmation_reference or curr_session.get("confirmation_reference")
    ticket_num = req.ticket_number or curr_session.get("ticket_number")
    travelers = req.traveler_names or curr_session.get("traveler_names")

    # State transition logic based on requirement
    if req.event_type == "BOOKING_LINK_OPENED":
        new_status = "BOOKING_LINK_OPENED"
    elif req.event_type == "PRICE_UPDATED":
        # Price observed on provider checkout page
        pass
    elif req.event_type == "CONFIRMATION_DETECTED":
        # Check credible evidence requirement: Must have confirmation reference
        if pnr and len(pnr.strip()) >= 3:
            # Check duplicate prevention
            dup = await fetch_one(
                """
                SELECT id FROM flight_booking_sessions
                WHERE LOWER(provider_name) = LOWER($1)
                  AND UPPER(confirmation_reference) = UPPER($2)
                  AND status = 'CONFIRMED'
                  AND id != $3
                """,
                curr_session["provider_name"],
                pnr.strip(),
                session_id,
            )
            if dup:
                raise HTTPException(
                    status_code=409,
                    detail=f"A confirmed booking with reference {pnr.strip()} already exists for provider {curr_session['provider_name']}.",
                )
            new_status = "CONFIRMED"
        else:
            new_status = "PENDING_VERIFICATION"

    # Update database
    await execute(
        """
        UPDATE flight_booking_sessions
        SET status = $1::varchar,
            provider_price = $2,
            final_amount_paid = $3,
            confirmation_reference = $4,
            ticket_number = $5,
            traveler_names = $6,
            verified_at = CASE WHEN $1::varchar = 'CONFIRMED' THEN NOW() ELSE verified_at END,
            updated_at = NOW()
        WHERE id = $7
        """,
        new_status,
        provider_price,
        final_amount,
        pnr,
        ticket_num,
        json.dumps(travelers) if travelers is not None else None,
        session_id,
    )

    # Record audit log
    await record_audit_log(
        session_id=session_id,
        actor_id=actor_id or user_id,
        event_type=req.event_type,
        source=req.source,
        payload=req.raw_payload or {
            "status": new_status,
            "provider_price": provider_price,
            "final_amount": final_amount,
            "confirmation_reference": pnr,
        },
    )

    # Broadcast real-time SSE update
    _broadcast_session_update(
        session_id=session_id,
        user_id=user_id,
        status=new_status,
        message=f"Booking status updated: {new_status} (Ref: {pnr or 'N/A'})",
    )

    return await get_booking_session(session_id, user_id)


async def submit_verification_fallback(
    session_id: UUID,
    user_id: UUID,
    req: BookingFallbackRequest,
) -> Dict[str, Any]:
    """Manual verification fallback when extension is absent or unsupported."""
    row = await fetch_one(
        "SELECT * FROM flight_booking_sessions WHERE id = $1 AND user_id = $2",
        session_id,
        user_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Booking session not found")

    curr_session = dict(row)

    # Check duplicate prevention
    pnr = req.confirmation_reference.strip().upper()
    dup = await fetch_one(
        """
        SELECT id FROM flight_booking_sessions
        WHERE LOWER(provider_name) = LOWER($1)
          AND UPPER(confirmation_reference) = UPPER($2)
          AND status = 'CONFIRMED'
          AND id != $3
        """,
        req.provider_name,
        pnr,
        session_id,
    )
    if dup:
        raise HTTPException(
            status_code=409,
            detail=f"A confirmed booking with reference {pnr} already exists for provider {req.provider_name}.",
        )

    # Update session to CONFIRMED via fallback review
    await execute(
        """
        UPDATE flight_booking_sessions
        SET status = 'CONFIRMED',
            provider_name = $1,
            confirmation_reference = $2,
            ticket_number = $3,
            final_amount_paid = $4,
            traveler_names = $5,
            verification_source = 'manual_fallback',
            verification_notes = $6,
            attachment_url = $7,
            verified_at = NOW(),
            updated_at = NOW()
        WHERE id = $8
        """,
        req.provider_name,
        pnr,
        req.ticket_number,
        req.final_amount_paid,
        json.dumps(req.traveler_names),
        req.verification_notes,
        req.attachment_url,
        session_id,
    )

    # Audit log
    await record_audit_log(
        session_id=session_id,
        actor_id=user_id,
        event_type="FALLBACK_CONFIRMED",
        source="manual_fallback",
        payload={
            "confirmation_reference": pnr,
            "final_amount_paid": req.final_amount_paid,
            "attachment_url": req.attachment_url,
            "notes": req.verification_notes,
        },
    )

    # Broadcast real-time SSE update
    _broadcast_session_update(
        session_id=session_id,
        user_id=user_id,
        status="CONFIRMED",
        message=f"Manual verification confirmed (PNR: {pnr}, Paid: {req.currency} {req.final_amount_paid:.2f})",
    )

    return await get_booking_session(session_id, user_id)


async def record_audit_log(
    session_id: UUID,
    actor_id: Optional[UUID],
    event_type: str,
    source: str,
    payload: Dict[str, Any],
):
    await execute(
        """
        INSERT INTO flight_booking_audit_logs (
            session_id, actor_id, event_type, source, payload
        )
        VALUES ($1, $2, $3, $4, $5)
        """,
        session_id,
        actor_id,
        event_type,
        source,
        json.dumps(payload),
    )
    from services.notifications.audit_hub_publisher import publish_audit_log_to_hub
    publish_audit_log_to_hub(
        action=event_type,
        entity_type="FlightBookingSession",
        entity_id=str(session_id),
        actor_user_id=actor_id,
        new_value={"source": source, **(payload if isinstance(payload, dict) else {"payload": payload})},
    )


def _broadcast_session_update(session_id: UUID, user_id: UUID, status: str, message: str):
    """Pushes SSE update to active clients using broadcaster."""
    notification = NotificationResponse(
        id=0,
        user_id=str(user_id),
        type="FLIGHT_BOOKING_STATUS",
        title=f"Flight Booking {status}",
        message=message,
        link_url=f"/travel/flights?session={session_id}",
        entity_type="FlightBookingSession",
        entity_id=str(session_id),
        sender_name="Flight Tracker",
        sender_avatar=None,
        attachments=[{"status": status, "session_id": str(session_id)}],
        is_read=True,
        read_at=None,
        created_at=datetime.now(timezone.utc),
    )
    broadcaster.broadcast(notification)


def _format_session_dict(d: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(d.get("itinerary_summary"), str):
        try:
            d["itinerary_summary"] = json.loads(d["itinerary_summary"])
        except Exception:
            pass
    if isinstance(d.get("traveler_names"), str):
        try:
            d["traveler_names"] = json.loads(d["traveler_names"])
        except Exception:
            pass
    return d


MAX_ACTIVITY_PAYLOAD_BYTES = 4096


async def record_activity_events(user_id: UUID, req: FlightActivityBatchRequest) -> Dict[str, int]:
    """Stores a batch of Flight Explorer user actions in one statement (no per-row queries)."""
    now = datetime.now(timezone.utc)
    types, summaries, payloads, times = [], [], [], []
    for ev in req.events:
        payload = json.dumps(ev.payload, default=str)
        if len(payload.encode()) > MAX_ACTIVITY_PAYLOAD_BYTES:
            payload = json.dumps({"truncated": True})
        # Trust the client clock only within a sane window so the timeline stays ordered and honest.
        at = ev.occurred_at
        if at is None or at.tzinfo is None or at > now + timedelta(minutes=5) or at < now - timedelta(days=1):
            at = now
        types.append(re.sub(r"[^A-Z0-9_]", "", ev.event_type.upper())[:60] or "UNKNOWN")
        summaries.append(ev.summary[:300])
        payloads.append(payload)
        times.append(at)
    await execute(
        """
        INSERT INTO flight_activity_events (user_id, explorer_session_id, event_type, summary, payload, occurred_at)
        SELECT $1, $2, t.event_type, t.summary, t.payload::jsonb, t.occurred_at
        FROM unnest($3::text[], $4::text[], $5::text[], $6::timestamptz[])
            AS t(event_type, summary, payload, occurred_at)
        """,
        user_id, req.explorer_session_id, types, summaries, payloads, times,
    )
    return {"recorded": len(types)}


async def get_activity_events(
    user_id: UUID, explorer_session_id: Optional[UUID] = None, limit: int = 100
) -> List[Dict[str, Any]]:
    """Newest-first activity for the user, optionally restricted to one explorer visit."""
    rows = await fetch_all(
        """
        SELECT id, explorer_session_id, event_type, summary, payload, occurred_at
        FROM flight_activity_events
        WHERE user_id = $1 AND ($2::uuid IS NULL OR explorer_session_id = $2)
        ORDER BY occurred_at DESC, id DESC
        LIMIT $3
        """,
        user_id, explorer_session_id, min(max(limit, 1), 500),
    )
    for r in rows:
        if isinstance(r["payload"], str):
            r["payload"] = json.loads(r["payload"])
    return rows
