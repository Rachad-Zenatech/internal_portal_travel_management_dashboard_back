import asyncio
import logging
import os
import sys
from postgresql_db.database import get_pool, create_pool

logger = logging.getLogger(__name__)

CREATE_TABLES_SQL = """
-- 1. Flight Searches (Historical or cached search queries)
CREATE TABLE IF NOT EXISTS flight_searches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    trip_type VARCHAR(20) NOT NULL DEFAULT 'one_way',
    origin_airport VARCHAR(10) NOT NULL,
    destination_airport VARCHAR(10) NOT NULL,
    departure_date DATE NOT NULL,
    return_date DATE,
    adults INT NOT NULL DEFAULT 1,
    children INT NOT NULL DEFAULT 0,
    infants INT NOT NULL DEFAULT 0,
    cabin VARCHAR(30) NOT NULL DEFAULT 'economy',
    currency VARCHAR(10) NOT NULL DEFAULT 'CAD',
    search_market VARCHAR(10) NOT NULL DEFAULT 'CA',
    filters JSONB DEFAULT '{}'::jsonb,
    results_count INT DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_flight_searches_user ON flight_searches(user_id);
CREATE INDEX IF NOT EXISTS idx_flight_searches_route ON flight_searches(origin_airport, destination_airport, departure_date);

-- 2. Saved Flight Options (User-saved itineraries to compare or book)
CREATE TABLE IF NOT EXISTS saved_flight_options (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    search_id UUID REFERENCES flight_searches(id) ON DELETE SET NULL,
    trip_type VARCHAR(20) NOT NULL,
    origin_airport VARCHAR(10) NOT NULL,
    destination_airport VARCHAR(10) NOT NULL,
    departure_date DATE NOT NULL,
    return_date DATE,
    airline_name VARCHAR(150) NOT NULL,
    flight_numbers VARCHAR(150) NOT NULL,
    displayed_price NUMERIC(10, 2) NOT NULL,
    currency VARCHAR(10) NOT NULL DEFAULT 'CAD',
    source_url TEXT NOT NULL,
    collected_at TIMESTAMP WITH TIME ZONE NOT NULL,
    itinerary_payload JSONB NOT NULL,
    notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_saved_flights_user ON saved_flight_options(user_id);

-- 3. Flight Booking Sessions (Tracked booking lifecycle with price separation)
CREATE TABLE IF NOT EXISTS flight_booking_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_token VARCHAR(100) UNIQUE NOT NULL,
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    saved_option_id UUID REFERENCES saved_flight_options(id) ON DELETE SET NULL,
    provider_name VARCHAR(100) NOT NULL DEFAULT 'Air Canada',
    booking_url TEXT NOT NULL,
    status VARCHAR(50) NOT NULL DEFAULT 'SELECTED',
    -- Statuses: 'SELECTED', 'BOOKING_LINK_OPENED', 'PENDING_VERIFICATION', 'CONFIRMED', 'CHANGED', 'CANCELLED'
    observed_price NUMERIC(10, 2) NOT NULL,
    provider_price NUMERIC(10, 2),
    final_amount_paid NUMERIC(10, 2),
    currency VARCHAR(10) NOT NULL DEFAULT 'CAD',
    confirmation_reference VARCHAR(100),
    ticket_number VARCHAR(100),
    traveler_names JSONB DEFAULT '[]'::jsonb,
    itinerary_summary JSONB DEFAULT '{}'::jsonb,
    verification_source VARCHAR(50) DEFAULT 'extension', -- 'extension', 'manual_fallback', 'api'
    verification_notes TEXT,
    attachment_url TEXT,
    verified_at TIMESTAMP WITH TIME ZONE,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_booking_sessions_user ON flight_booking_sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_booking_sessions_token ON flight_booking_sessions(session_token);
CREATE INDEX IF NOT EXISTS idx_booking_sessions_status ON flight_booking_sessions(status);

-- Enforce duplicate prevention: No two CONFIRMED bookings can share provider & confirmation reference
CREATE UNIQUE INDEX IF NOT EXISTS uq_confirmed_provider_pnr 
ON flight_booking_sessions (LOWER(provider_name), UPPER(confirmation_reference)) 
WHERE status = 'CONFIRMED' AND confirmation_reference IS NOT NULL AND confirmation_reference != '';

-- 4. Flight Booking Segments (Detailed segment breakdown)
CREATE TABLE IF NOT EXISTS flight_booking_segments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES flight_booking_sessions(id) ON DELETE CASCADE,
    direction VARCHAR(20) NOT NULL DEFAULT 'outbound',
    segment_order INT NOT NULL DEFAULT 1,
    departure_airport VARCHAR(10) NOT NULL,
    arrival_airport VARCHAR(10) NOT NULL,
    departure_time TIMESTAMP WITH TIME ZONE NOT NULL,
    arrival_time TIMESTAMP WITH TIME ZONE NOT NULL,
    marketing_airline VARCHAR(100) NOT NULL,
    operating_airline VARCHAR(100),
    flight_number VARCHAR(50) NOT NULL,
    cabin_class VARCHAR(50) DEFAULT 'economy',
    duration_minutes INT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_booking_segments_session ON flight_booking_segments(session_id);

-- 5. Flight Booking Audit Logs (Full state transitions & telemetry)
CREATE TABLE IF NOT EXISTS flight_booking_audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES flight_booking_sessions(id) ON DELETE CASCADE,
    actor_id UUID REFERENCES users(id) ON DELETE SET NULL,
    event_type VARCHAR(100) NOT NULL,
    source VARCHAR(50) NOT NULL,
    payload JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_flight_audit_session ON flight_booking_audit_logs(session_id);
CREATE INDEX IF NOT EXISTS idx_flight_audit_created ON flight_booking_audit_logs(created_at DESC);

-- 6. Flight Explorer user activity (every step a user takes in the portal, grouped per explorer visit)
CREATE TABLE IF NOT EXISTS flight_activity_events (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    explorer_session_id UUID NOT NULL,
    event_type VARCHAR(60) NOT NULL,
    summary VARCHAR(300) NOT NULL DEFAULT '',
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    occurred_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_flight_activity_user ON flight_activity_events(user_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_flight_activity_visit ON flight_activity_events(explorer_session_id, occurred_at);
"""

NAVIGATION_SQL = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM navigation_items WHERE code = 'FLIGHT_EXPLORER') THEN
        INSERT INTO navigation_items (id, name, code, route_path, parent_code, display_order, icon, is_menu_item, is_active)
        VALUES (gen_random_uuid(), 'Flight Explorer', 'FLIGHT_EXPLORER', '/travel/flights', NULL, 2, 'PlaneTakeoff', TRUE, TRUE);
    END IF;
END $$;
"""

async def setup():
    logger.info("Initializing Flight Explorer schema on PostgreSQL...")
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(CREATE_TABLES_SQL)
        try:
            await conn.execute(NAVIGATION_SQL)
        except Exception as e:
            logger.warning(f"Flight Explorer navigation registration note: {e}")
    logger.info("Flight Explorer schema initialized successfully!")

if __name__ == "__main__":
    async def main():
        await create_pool()
        await setup()
    asyncio.run(main())
