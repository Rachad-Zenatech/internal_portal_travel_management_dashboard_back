"""
PostgreSQL schema for the Duffel travel booking integration (flights, stays, cars).

Short-lived search data (`duffel_search_sessions`, `duffel_checkouts`) is kept separate from durable
records (`duffel_trips`, `duffel_bookings` and children). Money is stored as NUMERIC(14, 2) and never as float.
Card numbers / CVC are never stored anywhere in this schema.
"""
import logging

from postgresql_db.database import get_pool

logger = logging.getLogger(__name__)

CREATE_DUFFEL_TABLES_SQL = """
-- 1. Trips (optionally linked to an existing travel_events row)
CREATE TABLE IF NOT EXISTS duffel_trips (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
    name VARCHAR(255) NOT NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'active',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_duffel_trips_owner ON duffel_trips(owner_user_id);

-- 2. Traveler associations (portal users or external travelers)
CREATE TABLE IF NOT EXISTS duffel_trip_travelers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    trip_id UUID NOT NULL REFERENCES duffel_trips(id) ON DELETE CASCADE,
    user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    full_name VARCHAR(255) NOT NULL,
    email VARCHAR(255),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_duffel_trip_travelers
    ON duffel_trip_travelers(trip_id, LOWER(COALESCE(email, full_name)));

-- 3. Short-lived search sessions: results are re-servable without re-calling the supplier
CREATE TABLE IF NOT EXISTS duffel_search_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    product_type VARCHAR(20) NOT NULL,
    criteria JSONB NOT NULL DEFAULT '{}'::jsonb,
    results JSONB NOT NULL DEFAULT '[]'::jsonb,
    provider_refs TEXT[] NOT NULL DEFAULT '{}',
    environment VARCHAR(10) NOT NULL DEFAULT 'test',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_duffel_search_sessions_user ON duffel_search_sessions(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_duffel_search_sessions_expiry ON duffel_search_sessions(expires_at);

-- 4. Checkouts: authoritative, server-side supplier quote that a booking attempt is made against
CREATE TABLE IF NOT EXISTS duffel_checkouts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    session_id UUID REFERENCES duffel_search_sessions(id) ON DELETE SET NULL,
    product_type VARCHAR(20) NOT NULL,
    provider_ref TEXT NOT NULL,          -- offer id / rate id the user selected
    quote_ref TEXT,                      -- stay/car quote id (flights: same as offer id)
    total_amount NUMERIC(14, 2) NOT NULL,
    currency VARCHAR(3) NOT NULL,
    payment_type VARCHAR(30),
    summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    conditions JSONB NOT NULL DEFAULT '{}'::jsonb,
    requirements JSONB NOT NULL DEFAULT '{}'::jsonb,
    environment VARCHAR(10) NOT NULL DEFAULT 'test',
    status VARCHAR(20) NOT NULL DEFAULT 'ready',   -- ready | used | expired
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_duffel_checkouts_user ON duffel_checkouts(user_id, created_at DESC);

-- 5. Durable bookings / reservations (reservation, payment and fulfilment states kept separate)
CREATE TABLE IF NOT EXISTS duffel_bookings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    booked_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    trip_id UUID REFERENCES duffel_trips(id) ON DELETE SET NULL,
    product_type VARCHAR(20) NOT NULL,             -- flight | stay | car
    provider VARCHAR(20) NOT NULL DEFAULT 'duffel',
    environment VARCHAR(10) NOT NULL DEFAULT 'test',
    duffel_id TEXT NOT NULL,                       -- ord_ / bok_ / car booking id
    supplier_reference TEXT,                       -- PNR / hotel or car confirmation reference
    title VARCHAR(255) NOT NULL,
    booking_status VARCHAR(30) NOT NULL,           -- confirmed | pending | cancelled | failed
    payment_status VARCHAR(30) NOT NULL DEFAULT 'unknown',     -- paid | awaiting_payment | pay_at_supplier | guarantee | unknown
    fulfillment_status VARCHAR(30) NOT NULL DEFAULT 'unknown', -- ticketed | not_ticketed | n/a | unknown
    payment_type VARCHAR(30),
    total_amount NUMERIC(14, 2) NOT NULL,
    base_amount NUMERIC(14, 2),
    tax_amount NUMERIC(14, 2),
    due_at_supplier_amount NUMERIC(14, 2),
    currency VARCHAR(3) NOT NULL,
    starts_at TIMESTAMPTZ,
    ends_at TIMESTAMPTZ,
    payment_required_by TIMESTAMPTZ,
    cancellable_until TIMESTAMPTZ,
    summary JSONB NOT NULL DEFAULT '{}'::jsonb,       -- app-owned itinerary/product details (product-specific)
    conditions JSONB NOT NULL DEFAULT '{}'::jsonb,
    travelers JSONB NOT NULL DEFAULT '[]'::jsonb,     -- minimal: names / contact email only
    provider_payload JSONB,                            -- raw supplier payload, purged after retention window
    payload_purge_after TIMESTAMPTZ,
    cancelled_at TIMESTAMPTZ,
    last_synced_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_duffel_booking_provider UNIQUE (environment, duffel_id)
);
CREATE INDEX IF NOT EXISTS idx_duffel_bookings_owner ON duffel_bookings(owner_user_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_duffel_bookings_trip ON duffel_bookings(trip_id);
CREATE INDEX IF NOT EXISTS idx_duffel_bookings_status ON duffel_bookings(booking_status, product_type);
CREATE INDEX IF NOT EXISTS idx_duffel_bookings_booker ON duffel_bookings(booked_by_user_id);

-- 6. Booking attempts: durable duplicate-purchase guard + unknown-outcome tracking
CREATE TABLE IF NOT EXISTS duffel_booking_attempts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    checkout_id UUID REFERENCES duffel_checkouts(id) ON DELETE SET NULL,
    product_type VARCHAR(20) NOT NULL,
    kind VARCHAR(20) NOT NULL DEFAULT 'create',     -- create | pay_hold
    idempotency_key VARCHAR(100) NOT NULL,
    owner_user_id UUID,
    trip_id UUID,
    state VARCHAR(20) NOT NULL DEFAULT 'in_progress', -- in_progress | succeeded | failed | unknown | needs_review
    amount NUMERIC(14, 2),
    currency VARCHAR(3),
    provider_ref TEXT,                                -- supplier booking id once known
    provider_request_id TEXT,
    booking_id UUID REFERENCES duffel_bookings(id) ON DELETE SET NULL,
    error_code VARCHAR(100),
    error_message TEXT,
    context JSONB NOT NULL DEFAULT '{}'::jsonb,       -- non-sensitive data needed to finish persisting on reconcile
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ,
    CONSTRAINT uq_duffel_attempt_idem UNIQUE (user_id, idempotency_key)
);
-- A checkout can have at most one live/successful create attempt: blocks double purchase at the DB level
CREATE UNIQUE INDEX IF NOT EXISTS uq_duffel_attempt_checkout_active
    ON duffel_booking_attempts(checkout_id)
    WHERE kind = 'create' AND state IN ('in_progress', 'unknown', 'needs_review', 'succeeded');
CREATE INDEX IF NOT EXISTS idx_duffel_attempts_state ON duffel_booking_attempts(state, created_at);

-- 7. Status history / supplier activity log
CREATE TABLE IF NOT EXISTS duffel_booking_status_history (
    id BIGSERIAL PRIMARY KEY,
    booking_id UUID NOT NULL REFERENCES duffel_bookings(id) ON DELETE CASCADE,
    event_type VARCHAR(50) NOT NULL,
    old_status VARCHAR(30),
    new_status VARCHAR(30),
    source VARCHAR(20) NOT NULL DEFAULT 'app',        -- app | sync | webhook | reconcile
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    actor_user_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_duffel_history_booking ON duffel_booking_status_history(booking_id, created_at);

-- 8. Cancellation / refund records
CREATE TABLE IF NOT EXISTS duffel_cancellations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    booking_id UUID NOT NULL REFERENCES duffel_bookings(id) ON DELETE CASCADE,
    provider_cancellation_id TEXT,
    state VARCHAR(20) NOT NULL DEFAULT 'quoted',      -- quoted | confirmed | failed | expired
    refund_amount NUMERIC(14, 2),
    refund_currency VARCHAR(3),
    refund_to VARCHAR(40),
    penalty_amount NUMERIC(14, 2),
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    error_message TEXT,
    expires_at TIMESTAMPTZ,
    requested_by_user_id UUID,
    confirmed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_duffel_cancellations_booking ON duffel_cancellations(booking_id, created_at DESC);

-- 9. Webhook events: persisted before processing, de-duplicated by supplier event id
CREATE TABLE IF NOT EXISTS duffel_webhook_events (
    id BIGSERIAL PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    event_type VARCHAR(100) NOT NULL,
    live_mode BOOLEAN,
    resource_id TEXT,
    payload JSONB NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'received',   -- received | processed | ignored | failed
    attempts INT NOT NULL DEFAULT 0,
    error TEXT,
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    processed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_duffel_webhook_status ON duffel_webhook_events(status, received_at);
"""


async def setup_duffel_schema():
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(CREATE_DUFFEL_TABLES_SQL)
    logger.info("Duffel integration schema verified")
