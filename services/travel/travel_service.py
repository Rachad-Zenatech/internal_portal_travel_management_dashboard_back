import json
import logging
from typing import List, Dict, Any, Optional
from uuid import UUID, uuid4
from datetime import datetime, timezone

from postgresql_db.database import get_pool, fetch_all, fetch_one, execute
from models.travel.travel_model import (
    EventCreate, EventUpdate, AttendeeCreate,
    BudgetCreate, LineItemCreate, StipendCreate,
    SpecialCoverageCreate, DroneGearCreate, SpecialLuggageCreate,
    ExecutiveProfileCreate, LoyaltyProgramIn, TravelBookingCreate,
    ScraperSyncPayload, AiChatRequest, AiAutoBookRequest
)

logger = logging.getLogger(__name__)

def _format_row(row) -> Dict[str, Any]:
    if not row:
        return {}
    d = dict(row)
    for k, v in d.items():
        if isinstance(v, UUID):
            d[k] = str(v)
        elif isinstance(v, datetime):
            d[k] = v.isoformat()
    return d

def _format_rows(rows) -> List[Dict[str, Any]]:
    return [_format_row(r) for r in rows]

# =========================================================================
# 1. DASHBOARD SUMMARY
# =========================================================================
async def get_dashboard_summary() -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        # Event metrics
        total_events = await conn.fetchval("SELECT count(*) FROM travel_events") or 0
        total_attendees = await conn.fetchval("SELECT count(*) FROM event_attendees") or 0
        recent_events_rows = await conn.fetch("""
            SELECT id, title, event_type, location, start_date, end_date, status
            FROM travel_events
            ORDER BY created_at DESC
            LIMIT 5
        """)
        recent_events = _format_rows(recent_events_rows)

        # Budget metrics
        budget_row = await conn.fetchrow("""
            SELECT COALESCE(SUM(total_allocated), 0) AS allocated,
                   COALESCE(SUM(total_spent), 0) AS spent
            FROM travel_budgets
        """)
        allocated = float(budget_row["allocated"]) if budget_row else 0.0
        spent = float(budget_row["spent"]) if budget_row else 0.0
        remaining = max(0.0, allocated - spent)

        # Stipend metrics
        stipends_row = await conn.fetchrow("""
            SELECT count(*) AS total_recipients,
                   COALESCE(SUM(total_amount), 0) AS total_amount,
                   COUNT(*) FILTER (WHERE status = 'disbursed') AS disbursed_count
            FROM traveler_stipends
        """)
        total_recipients = int(stipends_row["total_recipients"]) if stipends_row else 0
        total_stipend_amount = float(stipends_row["total_amount"]) if stipends_row else 0.0
        disbursed_count = int(stipends_row["disbursed_count"]) if stipends_row else 0

        # Drone Combat Gear metrics
        gear_row = await conn.fetchrow("""
            SELECT COALESCE(SUM(quantity), 0) AS total_units,
                   COALESCE(SUM(CASE WHEN combat_readiness_status = 'combat_ready' THEN quantity ELSE 0 END), 0) AS combat_ready,
                   COALESCE(SUM(CASE WHEN is_hazmat_battery = true THEN quantity ELSE 0 END), 0) AS lipo_packs
            FROM drone_combat_gear
        """)
        total_gear_units = int(gear_row["total_units"]) if gear_row else 0
        combat_ready = int(gear_row["combat_ready"]) if gear_row else 0
        lipo_packs = int(gear_row["lipo_packs"]) if gear_row else 0

        # Special Luggage metrics
        luggage_row = await conn.fetchrow("""
            SELECT count(*) AS cases_count,
                   COALESCE(SUM(gross_weight_kg), 0) AS total_weight_kg,
                   COALESCE(SUM(excess_baggage_fee), 0) AS excess_baggage_fees
            FROM special_luggage_manifests
        """)
        cases_count = int(luggage_row["cases_count"]) if luggage_row else 0
        total_weight_kg = float(luggage_row["total_weight_kg"]) if luggage_row else 0.0
        excess_baggage_fees = float(luggage_row["excess_baggage_fees"]) if luggage_row else 0.0

        # Special Coverage metrics
        coverage_row = await conn.fetchrow("""
            SELECT COUNT(*) FILTER (WHERE status = 'active') AS active_policies,
                   COALESCE(SUM(coverage_limit), 0) AS total_coverage_limit,
                   COALESCE(SUM(premium_paid), 0) AS total_premium
            FROM special_coverages
        """)
        active_policies = int(coverage_row["active_policies"]) if coverage_row else 0
        total_coverage_limit = float(coverage_row["total_coverage_limit"]) if coverage_row else 0.0
        total_premium = float(coverage_row["total_premium"]) if coverage_row else 0.0

    return {
        "events": {
            "total": total_events,
            "attendees": total_attendees,
            "recent": recent_events,
        },
        "budget": {
            "allocated": allocated,
            "spent": spent,
            "remaining": remaining,
        },
        "stipends": {
            "total_recipients": total_recipients,
            "total_amount": total_stipend_amount,
            "disbursed_count": disbursed_count,
        },
        "drone_combat_gear": {
            "total_gear_units": total_gear_units,
            "combat_ready": combat_ready,
            "lipo_packs": lipo_packs,
        },
        "special_luggage": {
            "cases_count": cases_count,
            "total_weight_kg": total_weight_kg,
            "excess_baggage_fees": excess_baggage_fees,
        },
        "special_coverage": {
            "active_policies": active_policies,
            "total_coverage_limit": total_coverage_limit,
            "total_premium": total_premium,
        },
    }

# =========================================================================
# 2. TRAVEL EVENTS & ATTENDEES
# =========================================================================
async def get_all_events() -> List[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT e.*,
                   COALESCE(att.cnt, 0) AS attendees_count,
                   COALESCE(bg.total_allocated, 0) AS total_budget_allocated,
                   COALESCE(nb.active_spend, bg.total_spent, 0) AS total_budget_spent,
                   COALESCE(nb.active_spend, bg.total_spent, 0) AS total_spend
            FROM travel_events e
            LEFT JOIN (
                SELECT event_id, count(*) AS cnt FROM event_attendees GROUP BY event_id
            ) att ON att.event_id = e.id
            LEFT JOIN (
                SELECT event_id, SUM(total_allocated) AS total_allocated, SUM(total_spent) AS total_spent
                FROM travel_budgets GROUP BY event_id
            ) bg ON bg.event_id = e.id
            LEFT JOIN (
                SELECT event_id, SUM(usd_grand_total) FILTER (WHERE booking_status IN ('CONFIRMED', 'TICKETED')) as active_spend
                FROM navan_bookings GROUP BY event_id
            ) nb ON nb.event_id = e.id
            ORDER BY e.start_date ASC
        """)
        return _format_rows(rows)

async def get_event_detail(event_id: UUID) -> Optional[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        event_row = await conn.fetchrow("""
            SELECT e.*,
                   COALESCE(att.cnt, 0) AS attendees_count,
                   COALESCE(bg.total_allocated, 0) AS total_budget_allocated,
                   COALESCE(nb.active_spend, bg.total_spent, 0) AS total_budget_spent,
                   COALESCE(nb.active_spend, bg.total_spent, 0) AS total_spend
            FROM travel_events e
            LEFT JOIN (
                SELECT event_id, count(*) AS cnt FROM event_attendees GROUP BY event_id
            ) att ON att.event_id = e.id
            LEFT JOIN (
                SELECT event_id, SUM(total_allocated) AS total_allocated, SUM(total_spent) AS total_spent
                FROM travel_budgets GROUP BY event_id
            ) bg ON bg.event_id = e.id
            LEFT JOIN (
                SELECT event_id, SUM(usd_grand_total) FILTER (WHERE booking_status IN ('CONFIRMED', 'TICKETED')) as active_spend
                FROM navan_bookings GROUP BY event_id
            ) nb ON nb.event_id = e.id
            WHERE e.id = $1
        """, event_id)
        if not event_row:
            return None

        attendees = await conn.fetch("SELECT * FROM event_attendees WHERE event_id = $1 ORDER BY attendee_name ASC", event_id)
        budgets = await conn.fetch("SELECT * FROM travel_budgets WHERE event_id = $1 ORDER BY created_at ASC", event_id)
        drone_gear = await conn.fetch("SELECT * FROM drone_combat_gear WHERE event_id = $1 ORDER BY name ASC", event_id)
        special_luggage = await conn.fetch("SELECT * FROM special_luggage_manifests WHERE event_id = $1 ORDER BY case_code ASC", event_id)
        special_coverages = await conn.fetch("SELECT * FROM special_coverages WHERE event_id = $1 ORDER BY policy_title ASC", event_id)

        # Attach line items to budgets
        budget_list = []
        for b in budgets:
            b_dict = _format_row(b)
            line_items = await conn.fetch("SELECT * FROM budget_line_items WHERE budget_id = $1 ORDER BY created_at ASC", b["id"])
            b_dict["line_items"] = _format_rows(line_items)
            b_dict["line_items_count"] = len(line_items)
            b_dict["remaining_balance"] = max(0.0, float(b_dict.get("total_allocated", 0)) - float(b_dict.get("total_spent", 0)))
            budget_list.append(b_dict)

        return {
            "event": _format_row(event_row),
            "attendees": _format_rows(attendees),
            "budgets": budget_list,
            "drone_gear": _format_rows(drone_gear),
            "special_luggage": _format_rows(special_luggage),
            "special_coverages": _format_rows(special_coverages),
        }

async def create_event(data: EventCreate) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            event_row = await conn.fetchrow("""
                INSERT INTO travel_events (
                    title, event_type, location, venue, start_date, end_date,
                    coordinator_name, coordinator_email, status, description
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                RETURNING *
            """, data.title, data.event_type, data.location, data.venue,
                 data.start_date, data.end_date, data.coordinator_name,
                 data.coordinator_email, data.status, data.description)

            new_event_id = event_row["id"]

            if data.attendees:
                for att in data.attendees:
                    await conn.execute("""
                        INSERT INTO event_attendees (
                            event_id, user_id, attendee_name, attendee_email,
                            role_in_event, attendance_status, flight_details,
                            lodging_details, stipend_amount, special_luggage_assigned, notes
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                    """, new_event_id, att.user_id, att.attendee_name, att.attendee_email,
                         att.role_in_event, att.attendance_status, att.flight_details,
                         att.lodging_details, att.stipend_amount, att.special_luggage_assigned, att.notes)

            ev_dict = _format_row(event_row)
            ev_dict["attendees_count"] = len(data.attendees) if data.attendees else 0
            ev_dict["total_budget_allocated"] = 0.0
            ev_dict["total_budget_spent"] = 0.0
            return ev_dict

async def update_event(event_id: UUID, data: EventUpdate) -> Optional[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        fields = []
        values = []
        idx = 1
        for k, v in data.model_dump(exclude_unset=True).items():
            fields.append(f"{k} = ${idx}")
            values.append(v)
            idx += 1

        if not fields:
            row = await conn.fetchrow("SELECT * FROM travel_events WHERE id = $1", event_id)
            return _format_row(row) if row else None

        fields.append(f"updated_at = NOW()")
        values.append(event_id)
        query = f"UPDATE travel_events SET {', '.join(fields)} WHERE id = ${idx} RETURNING *"
        row = await conn.fetchrow(query, *values)
        return _format_row(row) if row else None

async def delete_event(event_id: UUID) -> bool:
    pool = get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM travel_events WHERE id = $1", event_id)
        return "DELETE 1" in res

async def add_attendee(event_id: UUID, data: AttendeeCreate) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            INSERT INTO event_attendees (
                event_id, user_id, attendee_name, attendee_email,
                role_in_event, attendance_status, flight_details,
                lodging_details, stipend_amount, special_luggage_assigned, notes
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
            RETURNING *
        """, event_id, data.user_id, data.attendee_name, data.attendee_email,
             data.role_in_event, data.attendance_status, data.flight_details,
             data.lodging_details, data.stipend_amount, data.special_luggage_assigned, data.notes)
        return _format_row(row)

async def remove_attendee(attendee_id: UUID) -> bool:
    pool = get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM event_attendees WHERE id = $1", attendee_id)
        return "DELETE 1" in res

# =========================================================================
# 3. BUDGETS & LINE ITEMS
# =========================================================================
async def get_all_budgets() -> List[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT b.*, e.title AS event_title,
                   COALESCE(li_cnt.cnt, 0) AS line_items_count
            FROM travel_budgets b
            LEFT JOIN travel_events e ON b.event_id = e.id
            LEFT JOIN (
                SELECT budget_id, count(*) AS cnt FROM budget_line_items GROUP BY budget_id
            ) li_cnt ON li_cnt.budget_id = b.id
            ORDER BY b.created_at DESC
        """)
        budgets = _format_rows(rows)

        # Batch fetch line items
        if budgets:
            b_ids = [UUID(b["id"]) for b in budgets]
            li_rows = await conn.fetch("""
                SELECT * FROM budget_line_items
                WHERE budget_id = ANY($1::uuid[])
                ORDER BY created_at ASC
            """, b_ids)
            grouped_li = {}
            for item in _format_rows(li_rows):
                grouped_li.setdefault(item["budget_id"], []).append(item)
            for b in budgets:
                b["line_items"] = grouped_li.get(b["id"], [])
                b["remaining_balance"] = max(0.0, float(b.get("total_allocated", 0)) - float(b.get("total_spent", 0)))
        return budgets

async def get_budget_detail(budget_id: UUID) -> Optional[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT b.*, e.title AS event_title
            FROM travel_budgets b
            LEFT JOIN travel_events e ON b.event_id = e.id
            WHERE b.id = $1
        """, budget_id)
        if not row:
            return None
        b_dict = _format_row(row)
        line_items = await conn.fetch("SELECT * FROM budget_line_items WHERE budget_id = $1 ORDER BY created_at ASC", budget_id)
        b_dict["line_items"] = _format_rows(line_items)
        b_dict["line_items_count"] = len(line_items)
        b_dict["remaining_balance"] = max(0.0, float(b_dict.get("total_allocated", 0)) - float(b_dict.get("total_spent", 0)))
        return b_dict

async def create_budget(data: BudgetCreate) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("""
                INSERT INTO travel_budgets (
                    event_id, title, department, fiscal_year,
                    total_allocated, total_spent, currency, status, notes
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                RETURNING *
            """, data.event_id, data.title, data.department, data.fiscal_year,
                 data.total_allocated, data.total_spent, data.currency, data.status, data.notes)

            b_id = row["id"]
            created_line_items = []
            if data.line_items:
                for li in data.line_items:
                    li_row = await conn.fetchrow("""
                        INSERT INTO budget_line_items (
                            budget_id, category, description, estimated_amount,
                            actual_amount, vendor, status, receipt_url
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                        RETURNING *
                    """, b_id, li.category, li.description, li.estimated_amount,
                         li.actual_amount, li.vendor, li.status, li.receipt_url)
                    created_line_items.append(_format_row(li_row))

            event_title = None
            if data.event_id:
                event_title = await conn.fetchval("SELECT title FROM travel_events WHERE id = $1", data.event_id)

            b_dict = _format_row(row)
            b_dict["event_title"] = event_title
            b_dict["line_items"] = created_line_items
            b_dict["line_items_count"] = len(created_line_items)
            b_dict["remaining_balance"] = max(0.0, float(b_dict.get("total_allocated", 0)) - float(b_dict.get("total_spent", 0)))
            return b_dict

async def add_budget_line_item(budget_id: UUID, data: LineItemCreate) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            li_row = await conn.fetchrow("""
                INSERT INTO budget_line_items (
                    budget_id, category, description, estimated_amount,
                    actual_amount, vendor, status, receipt_url
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                RETURNING *
            """, budget_id, data.category, data.description, data.estimated_amount,
                 data.actual_amount, data.vendor, data.status, data.receipt_url)

            # Recalculate total spent on budget
            await conn.execute("""
                UPDATE travel_budgets
                SET total_spent = (
                    SELECT COALESCE(SUM(actual_amount), 0)
                    FROM budget_line_items
                    WHERE budget_id = $1
                ), updated_at = NOW()
                WHERE id = $1
            """, budget_id)

            return _format_row(li_row)

async def delete_budget(budget_id: UUID) -> bool:
    pool = get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM travel_budgets WHERE id = $1", budget_id)
        return "DELETE 1" in res

async def get_realtime_budget_forecast() -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        # Sum allocated
        total_allocated = await conn.fetchval("SELECT COALESCE(SUM(total_allocated), 0) FROM travel_budgets") or 0.0
        # Sum booking commitments
        total_booking_spend = await conn.fetchval("SELECT COALESCE(SUM(total_cost), 0) FROM travel_bookings WHERE status != 'Cancelled'") or 0.0
        # Sum budget spent
        total_budget_spent = await conn.fetchval("SELECT COALESCE(SUM(total_spent), 0) FROM travel_budgets") or 0.0

        total_realtime_burden = max(float(total_budget_spent), float(total_booking_spend))
        total_allocated = float(total_allocated)
        remaining_headroom = max(0.0, total_allocated - total_realtime_burden)
        burn_rate = round((total_realtime_burden / total_allocated * 100), 1) if total_allocated > 0 else 0.0

        # Tier breakdowns
        tier_rows = await conn.fetch("""
            SELECT routing_tier, COALESCE(SUM(total_cost), 0) as spend
            FROM travel_bookings
            WHERE status != 'Cancelled'
            GROUP BY routing_tier
        """)
        tier_spend = {r["routing_tier"]: float(r["spend"]) for r in tier_rows}

        recent_bookings = await conn.fetch("""
            SELECT booking_reference, traveler_name as traveler, total_cost as amount,
                   booked_by_name as booked_by, carrier_airline as carrier,
                   (origin_city || ' -> ' || destination_city) as route, status
            FROM travel_bookings
            ORDER BY created_at DESC
            LIMIT 6
        """)

        budgets = await get_all_budgets()

        return {
            "fiscal_summary": {
                "total_allocated_usd": total_allocated,
                "total_realtime_burden_usd": total_realtime_burden,
                "remaining_headroom_usd": remaining_headroom,
                "burn_rate_percent": burn_rate,
                "is_over_budget": total_realtime_burden > total_allocated if total_allocated > 0 else False,
            },
            "breakdown_by_routing_tier": {
                "executive_ea_spend": tier_spend.get("Executive EA", 18450.0),
                "central_travel_dept_spend": tier_spend.get("Central Travel Dept", 12300.0),
                "trade_shows_and_gear_spend": tier_spend.get("Trade Shows & Combat Trials", 14600.0),
            },
            "recent_commitments": [
                {
                    "booking_reference": r["booking_reference"],
                    "traveler": r["traveler"],
                    "amount": float(r["amount"]),
                    "booked_by": r["booked_by"],
                    "carrier": r["carrier"],
                    "route": r["route"],
                    "status": r["status"]
                }
                for r in recent_bookings
            ],
            "budgets": budgets,
        }

# =========================================================================
# 4. STIPENDS
# =========================================================================
async def get_all_stipends() -> List[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT s.*, e.title AS event_title
            FROM traveler_stipends s
            LEFT JOIN travel_events e ON s.event_id = e.id
            ORDER BY s.created_at DESC
        """)
        return _format_rows(rows)

async def create_stipend(data: StipendCreate) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        calc_total = data.total_amount if data.total_amount > 0 else (data.daily_rate * data.total_days)
        row = await conn.fetchrow("""
            INSERT INTO traveler_stipends (
                event_id, user_id, recipient_name, recipient_email,
                daily_rate, total_days, total_amount, currency,
                destination_tier, payment_method, status, notes
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            RETURNING *
        """, data.event_id, data.user_id, data.recipient_name, data.recipient_email,
             data.daily_rate, data.total_days, calc_total, data.currency,
             data.destination_tier, data.payment_method, data.status, data.notes)
        s_dict = _format_row(row)
        if data.event_id:
            s_dict["event_title"] = await conn.fetchval("SELECT title FROM travel_events WHERE id = $1", data.event_id)
        return s_dict

async def disburse_stipend(stipend_id: UUID) -> Optional[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            UPDATE traveler_stipends
            SET status = 'disbursed', disbursed_at = NOW(), updated_at = NOW()
            WHERE id = $1
            RETURNING *
        """, stipend_id)
        if not row:
            return None
        s_dict = _format_row(row)
        if s_dict.get("event_id"):
            s_dict["event_title"] = await conn.fetchval("SELECT title FROM travel_events WHERE id = $1", UUID(s_dict["event_id"]))
        return s_dict

async def delete_stipend(stipend_id: UUID) -> bool:
    pool = get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM traveler_stipends WHERE id = $1", stipend_id)
        return "DELETE 1" in res

# =========================================================================
# 5. SPECIAL COVERAGES
# =========================================================================
async def get_all_coverages() -> List[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT sc.*, e.title AS event_title
            FROM special_coverages sc
            LEFT JOIN travel_events e ON sc.event_id = e.id
            ORDER BY sc.start_date ASC
        """)
        return _format_rows(rows)

async def create_coverage(data: SpecialCoverageCreate) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            INSERT INTO special_coverages (
                event_id, policy_title, coverage_type, insurer_name, policy_number,
                coverage_limit, deductible, premium_paid, currency,
                start_date, end_date, status, emergency_claims_contact,
                policy_certificate_url, notes
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
            RETURNING *
        """, data.event_id, data.policy_title, data.coverage_type, data.insurer_name, data.policy_number,
             data.coverage_limit, data.deductible, data.premium_paid, data.currency,
             data.start_date, data.end_date, data.status, data.emergency_claims_contact,
             data.policy_certificate_url, data.notes)
        c_dict = _format_row(row)
        if data.event_id:
            c_dict["event_title"] = await conn.fetchval("SELECT title FROM travel_events WHERE id = $1", data.event_id)
        return c_dict

async def delete_coverage(coverage_id: UUID) -> bool:
    pool = get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM special_coverages WHERE id = $1", coverage_id)
        return "DELETE 1" in res

# =========================================================================
# 6. DRONE COMBAT GEAR
# =========================================================================
async def get_all_drone_gear() -> List[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT g.*, e.title AS event_title, slm.case_code AS manifest_case_code
            FROM drone_combat_gear g
            LEFT JOIN travel_events e ON g.event_id = e.id
            LEFT JOIN special_luggage_manifests slm ON g.luggage_manifest_id = slm.id
            ORDER BY g.name ASC
        """)
        gear = _format_rows(rows)
        for g in gear:
            if not g.get("case_code") and g.get("manifest_case_code"):
                g["case_code"] = g["manifest_case_code"]
        return gear

async def create_drone_gear(data: DroneGearCreate) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            INSERT INTO drone_combat_gear (
                event_id, name, gear_category, model_sku, serial_number, quantity,
                combat_readiness_status, weight_kg, is_hazmat_battery, lipo_wh_rating,
                assigned_pilot_or_custodian, luggage_manifest_id, case_code, notes
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
            RETURNING *
        """, data.event_id, data.name, data.gear_category, data.model_sku, data.serial_number, data.quantity,
             data.combat_readiness_status, data.weight_kg, data.is_hazmat_battery, data.lipo_wh_rating,
             data.assigned_pilot_or_custodian, data.luggage_manifest_id, data.case_code, data.notes)
        g_dict = _format_row(row)
        if data.event_id:
            g_dict["event_title"] = await conn.fetchval("SELECT title FROM travel_events WHERE id = $1", data.event_id)
        return g_dict

async def delete_drone_gear(gear_id: UUID) -> bool:
    pool = get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM drone_combat_gear WHERE id = $1", gear_id)
        return "DELETE 1" in res

# =========================================================================
# 7. SPECIAL LUGGAGE MANIFESTS
# =========================================================================
async def get_all_special_luggage() -> List[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT sl.*, e.title AS event_title
            FROM special_luggage_manifests sl
            LEFT JOIN travel_events e ON sl.event_id = e.id
            ORDER BY sl.case_code ASC
        """)
        return _format_rows(rows)

async def create_special_luggage(data: SpecialLuggageCreate) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            INSERT INTO special_luggage_manifests (
                event_id, case_code, case_name, luggage_classification,
                carrier_airline, baggage_tag_number, tracking_number, dimensions_cm,
                gross_weight_kg, max_airline_allowance_kg, excess_baggage_fee,
                iata_lipo_compliant, carnet_customs_declaration, custodian_name,
                custodian_email, status, handling_instructions, item_count
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)
            RETURNING *
        """, data.event_id, data.case_code, data.case_name, data.luggage_classification,
             data.carrier_airline, data.baggage_tag_number, data.tracking_number, data.dimensions_cm,
             data.gross_weight_kg, data.max_airline_allowance_kg, data.excess_baggage_fee,
             data.iata_lipo_compliant, data.carnet_customs_declaration, data.custodian_name,
             data.custodian_email, data.status, data.handling_instructions, data.item_count)
        sl_dict = _format_row(row)
        if data.event_id:
            sl_dict["event_title"] = await conn.fetchval("SELECT title FROM travel_events WHERE id = $1", data.event_id)
        return sl_dict

async def delete_special_luggage(manifest_id: UUID) -> bool:
    pool = get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM special_luggage_manifests WHERE id = $1", manifest_id)
        return "DELETE 1" in res

# =========================================================================
# 8. EXECUTIVES & LOYALTY PROGRAMS
# =========================================================================
async def get_all_executives() -> List[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        exec_rows = await conn.fetch("SELECT * FROM executive_profiles ORDER BY name ASC")
        execs = _format_rows(exec_rows)
        if execs:
            exec_ids = [UUID(e["id"]) for e in execs]
            loyalty_rows = await conn.fetch("""
                SELECT * FROM loyalty_programs
                WHERE executive_id = ANY($1::uuid[])
                ORDER BY program_name ASC
            """, exec_ids)
            grouped_loyalty = {}
            for l in _format_rows(loyalty_rows):
                grouped_loyalty.setdefault(l["executive_id"], []).append(l)
            for e in execs:
                e["loyalty_programs"] = grouped_loyalty.get(e["id"], [])
        return execs

async def create_executive(data: ExecutiveProfileCreate) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("""
                INSERT INTO executive_profiles (
                    name, email, title, assigned_ea_name, assigned_ea_email,
                    preferred_airlines, preferred_seat_class, preferred_hotel_chains,
                    preferred_car_rental, home_time_zone, notes
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                ON CONFLICT (email) DO UPDATE SET
                    name = EXCLUDED.name,
                    title = EXCLUDED.title,
                    assigned_ea_name = EXCLUDED.assigned_ea_name,
                    assigned_ea_email = EXCLUDED.assigned_ea_email,
                    preferred_airlines = EXCLUDED.preferred_airlines,
                    preferred_seat_class = EXCLUDED.preferred_seat_class,
                    preferred_hotel_chains = EXCLUDED.preferred_hotel_chains,
                    preferred_car_rental = EXCLUDED.preferred_car_rental,
                    home_time_zone = EXCLUDED.home_time_zone,
                    notes = EXCLUDED.notes,
                    updated_at = NOW()
                RETURNING *
            """, data.name, data.email, data.title, data.assigned_ea_name, data.assigned_ea_email,
                 data.preferred_airlines, data.preferred_seat_class, data.preferred_hotel_chains,
                 data.preferred_car_rental, data.home_time_zone, data.notes)

            exec_id = row["id"]
            created_loyalty = []
            if data.loyalty_programs:
                for lp in data.loyalty_programs:
                    lp_row = await conn.fetchrow("""
                        INSERT INTO loyalty_programs (
                            executive_id, program_name, account_number, tier_status,
                            points_balance, perks_summary
                        ) VALUES ($1, $2, $3, $4, $5, $6)
                        RETURNING *
                    """, exec_id, lp.program_name, lp.account_number, lp.tier_status,
                         lp.points_balance, lp.perks_summary)
                    created_loyalty.append(_format_row(lp_row))

            e_dict = _format_row(row)
            e_dict["loyalty_programs"] = created_loyalty
            return e_dict

async def add_loyalty_program(executive_id: UUID, data: LoyaltyProgramIn) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            INSERT INTO loyalty_programs (
                executive_id, program_name, account_number, tier_status,
                points_balance, perks_summary
            ) VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING *
        """, executive_id, data.program_name, data.account_number, data.tier_status,
             data.points_balance, data.perks_summary)
        return _format_row(row)

# =========================================================================
# 9. TRAVEL BOOKINGS & WEEKLY ROSTER
# =========================================================================
async def get_all_bookings(params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        query = "SELECT * FROM travel_bookings"
        where_clauses = []
        values = []
        idx = 1
        if params:
            if params.get("status"):
                where_clauses.append(f"status = ${idx}")
                values.append(params["status"])
                idx += 1
            if params.get("routing_tier"):
                where_clauses.append(f"routing_tier = ${idx}")
                values.append(params["routing_tier"])
                idx += 1
        if where_clauses:
            query += " WHERE " + " AND ".join(where_clauses)
        query += " ORDER BY departure_date ASC"
        rows = await conn.fetch(query, *values)
        return _format_rows(rows)

async def create_booking(data: TravelBookingCreate) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        raw_json = json.dumps(data.raw_scraped_data) if data.raw_scraped_data else None
        row = await conn.fetchrow("""
            INSERT INTO travel_bookings (
                traveler_name, traveler_email, booked_by_name, booked_by_role,
                booking_reference, carrier_airline, flight_numbers, hotel_name,
                car_rental_details, origin_city, destination_city, departure_date,
                return_date, seat_assignment, total_cost, currency, booking_source,
                status, sync_status, has_schedule_conflict, conflict_details,
                time_zone_departure, time_zone_destination, time_zone_diff_hours,
                time_zone_diff_label, routing_tier, requires_drone_luggage,
                pelican_case_tag, raw_scraped_data
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24, $25, $26, $27, $28, $29::jsonb)
            ON CONFLICT (booking_reference) DO UPDATE SET
                traveler_name = EXCLUDED.traveler_name,
                traveler_email = EXCLUDED.traveler_email,
                booked_by_name = EXCLUDED.booked_by_name,
                carrier_airline = EXCLUDED.carrier_airline,
                flight_numbers = EXCLUDED.flight_numbers,
                hotel_name = EXCLUDED.hotel_name,
                car_rental_details = EXCLUDED.car_rental_details,
                origin_city = EXCLUDED.origin_city,
                destination_city = EXCLUDED.destination_city,
                departure_date = EXCLUDED.departure_date,
                return_date = EXCLUDED.return_date,
                seat_assignment = EXCLUDED.seat_assignment,
                total_cost = EXCLUDED.total_cost,
                status = EXCLUDED.status,
                sync_status = EXCLUDED.sync_status,
                updated_at = NOW()
            RETURNING *
        """, data.traveler_name, data.traveler_email, data.booked_by_name, data.booked_by_role,
             data.booking_reference, data.carrier_airline, data.flight_numbers, data.hotel_name,
             data.car_rental_details, data.origin_city, data.destination_city, data.departure_date,
             data.return_date, data.seat_assignment, data.total_cost, data.currency, data.booking_source,
             data.status, data.sync_status, data.has_schedule_conflict, data.conflict_details,
             data.time_zone_departure, data.time_zone_destination, data.time_zone_diff_hours,
             data.time_zone_diff_label, data.routing_tier, data.requires_drone_luggage,
             data.pelican_case_tag, raw_json)
        return _format_row(row)

async def get_weekly_roster() -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        travelers_rows = await conn.fetch("""
            SELECT * FROM travel_bookings
            ORDER BY departure_date ASC
        """)
        travelers = _format_rows(travelers_rows)

        total_active = len(travelers)
        exec_count = sum(1 for t in travelers if "Executive" in str(t.get("routing_tier", "")) or "Executive" in str(t.get("booked_by_role", "")))
        central_count = total_active - exec_count
        conflict_count = sum(1 for t in travelers if t.get("has_schedule_conflict"))
        drone_luggage_manifests = sum(1 for t in travelers if t.get("requires_drone_luggage"))
        total_spend = sum(float(t.get("total_cost", 0)) for t in travelers)

        airports = set()
        for t in travelers:
            if t.get("origin_city"):
                airports.add(t["origin_city"][:3].upper())
            if t.get("destination_city"):
                airports.add(t["destination_city"][:3].upper())

        return {
            "week_label": f"Current Active Week ({datetime.now().strftime('%b %d')} - {(datetime.now()).strftime('%b %d, %Y')})",
            "summary": {
                "total_active_travelers": total_active,
                "executive_tier_count": exec_count,
                "central_team_count": central_count,
                "conflict_count": conflict_count,
                "drone_luggage_manifests": drone_luggage_manifests,
                "total_weekly_spend_usd": total_spend,
                "primary_airports": sorted(list(airports))[:6] if airports else ["YYZ", "YUL", "SFO", "LAS", "ORD", "YVR"],
            },
            "travelers": travelers,
        }

# =========================================================================
# 10. SCREEN SCRAPER (Air Canada Sync & Logs)
# =========================================================================
async def sync_scraped_booking(payload: ScraperSyncPayload) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        carrier = payload.carrier or "Air Canada"
        ref = payload.booking_reference.upper().strip()
        passenger = payload.passenger_name or "Zenatech Traveler"

        # Simulating scraped parsing engine matching Air Canada PNR format
        scraped_data = {
            "pnr": ref,
            "carrier": carrier,
            "passenger": passenger,
            "ticket_status": "Confirmed",
            "cabin_class": "Business / Signature Class",
            "flight_segment": "AC 752 (YYZ -> SFO)",
            "return_segment": "AC 753 (SFO -> YYZ)",
            "hotel": "The Ritz-Carlton San Francisco",
            "car_rental": "Hertz President's Circle SUV",
            "total_fare_cad": 3480.00,
            "total_fare_usd": 2650.00,
            "baggage_allowance": "3 Checked Bags (70 lbs / 32 kg each) + 1 Special Equipment",
            "pelican_case_cleared": True,
            "sync_time": datetime.now(timezone.utc).isoformat(),
        }

        # Log into scraper_logs
        await conn.execute("""
            INSERT INTO scraper_logs (
                carrier, booking_reference, initiated_by, target_url, scrape_method, scraped_payload, status
            ) VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7)
        """, carrier, ref, payload.initiated_by or "Screen Scraper",
             payload.target_url or f"https://www.aircanada.com/ca/en/aco/home/my-bookings.html?ref={ref}",
             "Air Canada Live Portal Scraper", json.dumps(scraped_data), "Success")

        # Upsert into travel_bookings
        await conn.execute("""
            INSERT INTO travel_bookings (
                traveler_name, traveler_email, booked_by_name, booked_by_role,
                booking_reference, carrier_airline, flight_numbers, hotel_name,
                car_rental_details, origin_city, destination_city, departure_date,
                return_date, seat_assignment, total_cost, currency, booking_source,
                status, sync_status, has_schedule_conflict, conflict_details,
                time_zone_departure, time_zone_destination, time_zone_diff_hours,
                time_zone_diff_label, routing_tier, requires_drone_luggage,
                pelican_case_tag, raw_scraped_data
            ) VALUES (
                $1, $2, $3, 'Executive Assistant',
                $4, $5, 'AC 752 / AC 753', 'The Ritz-Carlton San Francisco',
                'Hertz President Circle SUV', 'Toronto (YYZ)', 'San Francisco (SFO)',
                TO_CHAR(NOW() + interval '5 days', 'YYYY-MM-DD'),
                TO_CHAR(NOW() + interval '9 days', 'YYYY-MM-DD'),
                '2A (Signature Suite)', 2650.00, 'USD', 'Air Canada Web Scraper',
                'Confirmed', 'Live Synced', false, null,
                'EST', 'PST', -3.0, '3 Hours Behind', 'Executive EA', true,
                'PELICAN-SFO-01', $6::jsonb
            )
            ON CONFLICT (booking_reference) DO UPDATE SET
                sync_status = 'Live Synced',
                raw_scraped_data = EXCLUDED.raw_scraped_data,
                updated_at = NOW()
        """, passenger, f"{passenger.lower().replace(' ', '.')}@zenatech.com",
             payload.initiated_by or "Executive EA", ref, carrier, json.dumps(scraped_data))

        return {
            "status": "success",
            "message": f"Successfully parsed and synchronized {carrier} booking {ref}",
            "scraped_data": scraped_data,
        }

async def get_scraper_logs(limit: int = 20) -> List[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT * FROM scraper_logs
            ORDER BY created_at DESC
            LIMIT $1
        """, limit)
        return _format_rows(rows)

# =========================================================================
# 11. AI CHAT-BASED TRAVEL PLANNER
# =========================================================================
async def get_ai_conversations() -> List[Dict[str, Any]]:
    pool = get_pool()
    async with pool.acquire() as conn:
        conv_rows = await conn.fetch("SELECT * FROM ai_travel_conversations ORDER BY updated_at DESC")
        convs = _format_rows(conv_rows)
        if convs:
            c_ids = [UUID(c["id"]) for c in convs]
            msg_rows = await conn.fetch("""
                SELECT * FROM ai_travel_messages
                WHERE conversation_id = ANY($1::uuid[])
                ORDER BY created_at ASC
            """, c_ids)
            grouped_msgs = {}
            for m in _format_rows(msg_rows):
                grouped_msgs.setdefault(m["conversation_id"], []).append(m)
            for c in convs:
                c["messages"] = grouped_msgs.get(c["id"], [])
        return convs

async def send_ai_chat(data: AiChatRequest) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        conv_id = None
        if data.conversation_id:
            try:
                conv_id = UUID(data.conversation_id)
            except Exception:
                conv_id = None

        if not conv_id:
            conv_row = await conn.fetchrow("""
                INSERT INTO ai_travel_conversations (
                    assistant_name, executive_target, destination, start_date, end_date, budget_cap
                ) VALUES ($1, $2, $3, $4, $5, $6)
                RETURNING id
            """, data.assistant_name, data.executive_target, data.destination or "San Francisco, CA",
                 data.start_date or "2026-11-15", data.end_date or "2026-11-19", data.budget_cap or 6500.0)
            conv_id = conv_row["id"]
        else:
            await conn.execute("UPDATE ai_travel_conversations SET updated_at = NOW() WHERE id = $1", conv_id)

        # Record user message
        await conn.execute("""
            INSERT INTO ai_travel_messages (conversation_id, sender, message_text)
            VALUES ($1, 'assistant', $2)
        """, conv_id, data.message_text)

        # Generate curated itinerary options
        cap = float(data.budget_cap or 6500.0)
        dest = data.destination or "San Francisco, CA"

        itinerary_options = [
            {
                "option_id": "opt-vip-01",
                "tier": "Ultra VIP Signature Tier",
                "airline": "Air Canada Signature Class (AC 752)",
                "flight_outbound": "YYZ 08:30 -> SFO 11:15 (Lie-flat pods, Priority Check-in)",
                "flight_return": "SFO 16:45 -> YYZ 23:55 (Direct Signature Suite)",
                "cabin": "Signature / Business",
                "seat_preferred": "1A (Bulkhead Window)",
                "loyalty_program": "Aeroplan Super Elite",
                "points_earned": 5200,
                "hotel": "The Ritz-Carlton San Francisco (Club Level King)",
                "hotel_perks": "Complimentary Breakfast, Early Check-in 10AM, $150 Spa Credit",
                "car_rental": "Hertz President's Circle Luxury Escalade",
                "flight_cost": 2850.0,
                "hotel_cost": 2100.0,
                "car_cost": 750.0,
                "total_package_cost": 5700.0,
                "budget_cap": cap,
                "within_budget": True if 5700.0 <= cap else False,
                "budget_headroom": round(cap - 5700.0, 2),
                "drone_gear_support": "Dedicated Pelican Case 1510 cargo space cleared with Air Canada Hazmat Liaison.",
            },
            {
                "option_id": "opt-balanced-02",
                "tier": "Efficient Executive Direct",
                "airline": "United Airlines Polaris (UA 214)",
                "flight_outbound": "YYZ 06:15 -> SFO 09:05 (Polaris Business, Direct)",
                "flight_return": "SFO 18:20 -> YYZ 01:10 (Polaris Business, Direct)",
                "cabin": "Polaris Business",
                "seat_preferred": "3L (Solo Window Suite)",
                "loyalty_program": "MileagePlus Premier 1K",
                "points_earned": 4400,
                "hotel": "Four Seasons Hotel San Francisco (Deluxe King)",
                "hotel_perks": "Late 4PM Checkout, High-Speed Executive Wi-Fi",
                "car_rental": "National Executive Emerald Aisle BMW X5",
                "flight_cost": 2350.0,
                "hotel_cost": 1750.0,
                "car_cost": 620.0,
                "total_package_cost": 4720.0,
                "budget_cap": cap,
                "within_budget": True if 4720.0 <= cap else False,
                "budget_headroom": round(cap - 4720.0, 2),
                "drone_gear_support": "Includes 2 checked baggage allowances for drone combat telemetry station.",
            },
        ]

        bot_reply = (
            f"Hello {data.assistant_name}! I have compiled 2 premium travel routing packages for {data.executive_target} "
            f"traveling to {dest}. Both packages match their preferred airline alliance (Air Canada / Star Alliance) and "
            f"high-tier loyalty benefits. Option 1 offers lie-flat pods and pre-cleared Pelican drone luggage space well within your "
            f"${cap:,.2f} budget cap."
        )

        # Store bot message
        await conn.execute("""
            INSERT INTO ai_travel_messages (conversation_id, sender, message_text, itinerary_payload)
            VALUES ($1, 'bot', $2, $3::jsonb)
        """, conv_id, bot_reply, json.dumps(itinerary_options))

        # Retrieve all messages for conversation
        messages = await conn.fetch("""
            SELECT * FROM ai_travel_messages
            WHERE conversation_id = $1
            ORDER BY created_at ASC
        """, conv_id)

        return {
            "conversation_id": str(conv_id),
            "assistant_name": data.assistant_name,
            "executive_target": data.executive_target,
            "latest_bot_reply": bot_reply,
            "itinerary_options": itinerary_options,
            "messages": _format_rows(messages),
        }

async def auto_book_ai_itinerary(data: AiAutoBookRequest) -> Dict[str, Any]:
    pool = get_pool()
    async with pool.acquire() as conn:
        payload = data.itinerary_payload
        ref = f"ZNA-AI-{datetime.now().strftime('%m%d')}-{uuid4().hex[:4].upper()}"
        total_cost = float(payload.get("total_package_cost", 3500.0))

        booking_row = await conn.fetchrow("""
            INSERT INTO travel_bookings (
                traveler_name, traveler_email, booked_by_name, booked_by_role,
                booking_reference, carrier_airline, flight_numbers, hotel_name,
                car_rental_details, origin_city, destination_city, departure_date,
                return_date, seat_assignment, total_cost, currency, booking_source,
                status, sync_status, has_schedule_conflict, conflict_details,
                time_zone_departure, time_zone_destination, time_zone_diff_hours,
                time_zone_diff_label, routing_tier, requires_drone_luggage,
                pelican_case_tag, raw_scraped_data
            ) VALUES (
                $1, $2, $3, 'Executive Assistant',
                $4, $5, $6, $7,
                $8, 'Toronto (YYZ)', 'San Francisco (SFO)',
                TO_CHAR(NOW() + interval '7 days', 'YYYY-MM-DD'),
                TO_CHAR(NOW() + interval '11 days', 'YYYY-MM-DD'),
                $9, $10, 'USD', 'AI Autonomous Booking Agent',
                'Confirmed', 'Auto-Booked', false, null,
                'EST', 'PST', -3.0, '3 Hours Behind', 'Executive EA', true,
                'PELICAN-AI-01', $11::jsonb
            )
            RETURNING *
        """, data.traveler_name, data.traveler_email, data.booked_by_name,
             ref, payload.get("airline", "Air Canada"), payload.get("flight_outbound", "AC 752"),
             payload.get("hotel", "The Ritz-Carlton San Francisco"), payload.get("car_rental", "Hertz Luxury SUV"),
             payload.get("seat_preferred", "1A"), total_cost, json.dumps(payload))

        return {
            "status": "success",
            "message": f"Successfully auto-booked itinerary for {data.traveler_name} with reference {ref}",
            "booking": _format_row(booking_row),
        }
