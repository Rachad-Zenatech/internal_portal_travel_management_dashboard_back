"""
PostgreSQL schema for the Sabre sandbox integration (search + internal drafts only).

`sabre_trip_drafts` is the legacy drafts table (no longer used by the app). It deliberately has no reservation, payment or ticket columns and a
CHECK pinning status to 'draft': a saved selection can never become a confirmed booking in this table. Sandbox quotes
live only here, so they never enter the spending or confirmed-booking tables. Money is NUMERIC(14, 2).
"""
import logging

from postgresql_db.database import get_pool

logger = logging.getLogger(__name__)

CREATE_SABRE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS sabre_search_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    product_type VARCHAR(20) NOT NULL DEFAULT 'flight',
    criteria JSONB NOT NULL DEFAULT '{}'::jsonb,
    results JSONB NOT NULL DEFAULT '[]'::jsonb,
    sandbox BOOLEAN NOT NULL DEFAULT TRUE,
    searched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sabre_search_user ON sabre_search_sessions(user_id, searched_at DESC);
CREATE INDEX IF NOT EXISTS idx_sabre_search_expiry ON sabre_search_sessions(expires_at);

CREATE TABLE IF NOT EXISTS sabre_trip_drafts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title VARCHAR(255) NOT NULL,
    traveler_name VARCHAR(255) NOT NULL,
    product_type VARCHAR(20) NOT NULL DEFAULT 'flight',
    status VARCHAR(20) NOT NULL DEFAULT 'draft' CHECK (status = 'draft'),
    quoted_amount NUMERIC(14, 2) NOT NULL,
    currency VARCHAR(3) NOT NULL,
    selection JSONB NOT NULL,                              -- normalized itinerary details
    provider_refs JSONB NOT NULL DEFAULT '{}'::jsonb,      -- Sabre itinerary id, validating carrier, ticketing deadline
    searched_at TIMESTAMPTZ NOT NULL,
    offer_expires_at TIMESTAMPTZ,
    sandbox BOOLEAN NOT NULL DEFAULT TRUE,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_sabre_drafts_owner ON sabre_trip_drafts(owner_user_id, created_at DESC);

-- Bookings made through Sabre's Booking Management API (createBooking = a held PNR; never ticketed here).
-- The row is written BEFORE the supplier call so a double submit or an ambiguous outcome cannot create a second booking.
CREATE TABLE IF NOT EXISTS sabre_bookings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    session_id UUID NOT NULL,
    offer_id TEXT NOT NULL,
    confirmation_id TEXT,                                   -- PNR locator once Sabre confirms
    status VARCHAR(20) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'confirmed', 'failed', 'unknown', 'cancelled')),
    title VARCHAR(255) NOT NULL,
    quoted_amount NUMERIC(14, 2) NOT NULL,
    currency VARCHAR(3) NOT NULL,
    selection JSONB NOT NULL,
    travelers JSONB NOT NULL DEFAULT '[]'::jsonb,
    contact JSONB NOT NULL DEFAULT '{}'::jsonb,
    provider_refs JSONB NOT NULL DEFAULT '{}'::jsonb,
    booking_snapshot JSONB,
    error_code VARCHAR(60),
    error_message TEXT,
    ticketed BOOLEAN NOT NULL DEFAULT FALSE,
    sandbox BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    cancelled_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_sabre_booking_offer_active
    ON sabre_bookings(owner_user_id, session_id, offer_id) WHERE status IN ('pending', 'confirmed', 'unknown');
CREATE UNIQUE INDEX IF NOT EXISTS uq_sabre_booking_pnr
    ON sabre_bookings(confirmation_id) WHERE confirmation_id IS NOT NULL AND status <> 'failed';
CREATE INDEX IF NOT EXISTS idx_sabre_bookings_owner ON sabre_bookings(owner_user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS sabre_probe_runs (
    id BIGSERIAL PRIMARY KEY,
    checked_by UUID REFERENCES users(id) ON DELETE SET NULL,
    checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    results JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_sabre_probe_runs_at ON sabre_probe_runs(checked_at DESC);
"""


async def setup_sabre_schema():
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(CREATE_SABRE_TABLES_SQL)
    logger.info("Sabre integration schema verified")
