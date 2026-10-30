"""
PostgreSQL schema for the LiteAPI hotel booking integration.

Short-lived search/checkout data is kept separate from durable booking records. Money is NUMERIC(14, 2), never float.
Card data is never stored. Reservation, payment and cancellation states live in separate columns.
"""
import logging

from postgresql_db.database import get_pool

logger = logging.getLogger(__name__)

CREATE_LITEAPI_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS liteapi_search_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    product_type VARCHAR(20) NOT NULL DEFAULT 'hotel',
    criteria JSONB NOT NULL DEFAULT '{}'::jsonb,
    results JSONB NOT NULL DEFAULT '[]'::jsonb,
    environment VARCHAR(10) NOT NULL DEFAULT 'sandbox',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_liteapi_search_user ON liteapi_search_sessions(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS liteapi_checkouts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    session_id UUID REFERENCES liteapi_search_sessions(id) ON DELETE SET NULL,
    offer_id TEXT NOT NULL,
    prebook_id TEXT NOT NULL,
    hotel_id TEXT,
    total_amount NUMERIC(14, 2) NOT NULL,
    currency VARCHAR(3) NOT NULL,
    price_changed BOOLEAN NOT NULL DEFAULT FALSE,
    summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    conditions JSONB NOT NULL DEFAULT '{}'::jsonb,
    environment VARCHAR(10) NOT NULL DEFAULT 'sandbox',
    status VARCHAR(20) NOT NULL DEFAULT 'ready',   -- ready | used | expired
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_liteapi_checkouts_user ON liteapi_checkouts(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS liteapi_bookings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    booked_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    product_type VARCHAR(20) NOT NULL DEFAULT 'hotel',
    environment VARCHAR(10) NOT NULL DEFAULT 'sandbox',
    liteapi_booking_id TEXT NOT NULL,
    supplier_reference TEXT,
    title VARCHAR(255) NOT NULL,
    booking_status VARCHAR(30) NOT NULL,           -- confirmed | pending | cancelled | failed
    payment_status VARCHAR(30) NOT NULL DEFAULT 'unknown',
    cancellation_status VARCHAR(30) NOT NULL DEFAULT 'none',
    total_amount NUMERIC(14, 2) NOT NULL,
    currency VARCHAR(3) NOT NULL,
    starts_at TIMESTAMPTZ,
    ends_at TIMESTAMPTZ,
    cancellable_until TIMESTAMPTZ,
    summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    conditions JSONB NOT NULL DEFAULT '{}'::jsonb,
    travelers JSONB NOT NULL DEFAULT '[]'::jsonb,
    provider_payload JSONB,
    cancelled_at TIMESTAMPTZ,
    last_synced_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_liteapi_booking_provider UNIQUE (environment, liteapi_booking_id)
);
CREATE INDEX IF NOT EXISTS idx_liteapi_bookings_owner ON liteapi_bookings(owner_user_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_liteapi_bookings_status ON liteapi_bookings(booking_status);

-- Durable duplicate-purchase guard + unknown-outcome tracking. client_reference is sent to LiteAPI as clientReference.
CREATE TABLE IF NOT EXISTS liteapi_booking_attempts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    checkout_id UUID REFERENCES liteapi_checkouts(id) ON DELETE SET NULL,
    client_reference VARCHAR(100) NOT NULL,
    owner_user_id UUID,
    state VARCHAR(20) NOT NULL DEFAULT 'in_progress', -- in_progress | succeeded | failed | unknown | needs_review
    amount NUMERIC(14, 2),
    currency VARCHAR(3),
    provider_ref TEXT,
    booking_id UUID REFERENCES liteapi_bookings(id) ON DELETE SET NULL,
    error_code VARCHAR(100),
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ,
    CONSTRAINT uq_liteapi_attempt_ref UNIQUE (client_reference)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_liteapi_attempt_checkout_active
    ON liteapi_booking_attempts(checkout_id)
    WHERE state IN ('in_progress', 'unknown', 'needs_review', 'succeeded');
CREATE INDEX IF NOT EXISTS idx_liteapi_attempts_state ON liteapi_booking_attempts(state, created_at);

CREATE TABLE IF NOT EXISTS liteapi_booking_status_history (
    id BIGSERIAL PRIMARY KEY,
    booking_id UUID NOT NULL REFERENCES liteapi_bookings(id) ON DELETE CASCADE,
    event_type VARCHAR(50) NOT NULL,
    old_status VARCHAR(30),
    new_status VARCHAR(30),
    source VARCHAR(20) NOT NULL DEFAULT 'app',
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    actor_user_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_liteapi_history_booking ON liteapi_booking_status_history(booking_id, created_at);

CREATE TABLE IF NOT EXISTS liteapi_webhook_events (
    id BIGSERIAL PRIMARY KEY,
    event_key TEXT NOT NULL UNIQUE,
    event_type VARCHAR(100) NOT NULL,
    resource_id TEXT,
    payload JSONB NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'received',   -- received | processed | ignored | failed
    error TEXT,
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    processed_at TIMESTAMPTZ
);
"""


async def setup_liteapi_schema():
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(CREATE_LITEAPI_TABLES_SQL)
    logger.info("LiteAPI integration schema verified")
