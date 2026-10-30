"""
PostgreSQL Schema Migration and Seed Data for Navan Bookings & Expenses Integration.
Creates `navan_bookings` and `navan_expenses` tables with foreign keys and indexes.
"""
import logging
from postgresql_db.database import get_pool

logger = logging.getLogger(__name__)

CREATE_NAVAN_TABLES_SQL = """
-- 1. Navan Bookings Table
CREATE TABLE IF NOT EXISTS navan_bookings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    uuid VARCHAR(100) UNIQUE NOT NULL,
    booking_id VARCHAR(100),
    booking_type VARCHAR(50) NOT NULL DEFAULT 'FLIGHT',
    booking_status VARCHAR(50) NOT NULL DEFAULT 'CONFIRMED',
    trip_uuid VARCHAR(100),
    trip_name VARCHAR(255),
    event_name VARCHAR(255),
    event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
    booker_name VARCHAR(255),
    booker_email VARCHAR(255),
    traveler_name VARCHAR(255) NOT NULL,
    traveler_email VARCHAR(255) NOT NULL,
    vendor VARCHAR(255),
    airline_route VARCHAR(255),
    origin VARCHAR(100),
    destination VARCHAR(100),
    start_date TIMESTAMP WITH TIME ZONE,
    end_date TIMESTAMP WITH TIME ZONE,
    cabin VARCHAR(100),
    grand_total NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    usd_grand_total NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    currency VARCHAR(10) DEFAULT 'USD',
    tax NUMERIC(10, 2) DEFAULT 0.00,
    out_of_policy BOOLEAN DEFAULT FALSE,
    out_of_policy_violations TEXT,
    approval_status VARCHAR(50) DEFAULT 'APPROVED',
    approver_email VARCHAR(255),
    hotel_name VARCHAR(255),
    car_type VARCHAR(100),
    raw_data JSONB DEFAULT '{}'::jsonb,
    synced_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_navan_bookings_uuid ON navan_bookings(uuid);
CREATE INDEX IF NOT EXISTS idx_navan_bookings_traveler ON navan_bookings(LOWER(traveler_email));
CREATE INDEX IF NOT EXISTS idx_navan_bookings_status ON navan_bookings(booking_status);
CREATE INDEX IF NOT EXISTS idx_navan_bookings_type ON navan_bookings(booking_type);
CREATE INDEX IF NOT EXISTS idx_navan_bookings_event ON navan_bookings(event_id);
CREATE INDEX IF NOT EXISTS idx_navan_bookings_dates ON navan_bookings(start_date, end_date);

-- 2. Navan Expenses (Liquid) Table
CREATE TABLE IF NOT EXISTS navan_expenses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    transaction_id VARCHAR(100) UNIQUE NOT NULL,
    report_id VARCHAR(100),
    user_name VARCHAR(255) NOT NULL,
    user_email VARCHAR(255) NOT NULL,
    merchant_name VARCHAR(255) NOT NULL,
    amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    usd_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    currency VARCHAR(10) DEFAULT 'USD',
    category VARCHAR(100) NOT NULL DEFAULT 'Other',
    payment_method VARCHAR(100) DEFAULT 'Navan Corporate Card',
    status VARCHAR(50) DEFAULT 'APPROVED',
    transaction_date TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    receipt_url TEXT,
    booking_uuid VARCHAR(100),
    event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
    policy_compliant BOOLEAN DEFAULT TRUE,
    policy_violation_reason TEXT,
    approver_name VARCHAR(255),
    approver_email VARCHAR(255),
    raw_data JSONB DEFAULT '{}'::jsonb,
    synced_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_navan_expenses_txn ON navan_expenses(transaction_id);
CREATE INDEX IF NOT EXISTS idx_navan_expenses_user ON navan_expenses(LOWER(user_email));
CREATE INDEX IF NOT EXISTS idx_navan_expenses_status ON navan_expenses(status);
CREATE INDEX IF NOT EXISTS idx_navan_expenses_category ON navan_expenses(category);
CREATE INDEX IF NOT EXISTS idx_navan_expenses_date ON navan_expenses(transaction_date DESC);
CREATE INDEX IF NOT EXISTS idx_navan_expenses_event ON navan_expenses(event_id);

-- 3. Navan Schema Alignment Migrations (Car, Flight, Hotel, Users)
ALTER TABLE travel_vehicles ALTER COLUMN seating_capacity DROP NOT NULL;
ALTER TABLE travel_vehicles ALTER COLUMN make DROP NOT NULL;
ALTER TABLE travel_vehicles ALTER COLUMN model DROP NOT NULL;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS rental_company_name VARCHAR(100);
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS rental_company_logo_url TEXT;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS car_description VARCHAR(255);
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS car_image_url TEXT;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS pickup_time TIMESTAMP WITH TIME ZONE;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS drop_off_time TIMESTAMP WITH TIME ZONE;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS departure_address TEXT;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS arrival_address TEXT;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS automatic BOOLEAN DEFAULT TRUE;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS passengers INT DEFAULT 5;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS bags INT DEFAULT 4;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS mileage VARCHAR(50) DEFAULT 'Unlimited';
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS confirmation_number VARCHAR(100);
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS amount NUMERIC(10, 2) DEFAULT 0.00;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS currency VARCHAR(10) DEFAULT 'USD';
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS service_fee NUMERIC(10, 2) DEFAULT 0.00;
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS booking_id VARCHAR(100);
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS booking_status VARCHAR(50) DEFAULT 'CONFIRMED';
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS employee_id VARCHAR(100);
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS traveler_name VARCHAR(255);
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS traveler_email VARCHAR(255);
ALTER TABLE travel_vehicles ADD COLUMN IF NOT EXISTS raw_navan_data JSONB DEFAULT '{}'::jsonb;

-- Align navan_bookings columns
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS rental_company_name VARCHAR(100);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS rental_company_logo_url TEXT;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS vehicle_name VARCHAR(255);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS car_description VARCHAR(255);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS car_image_url TEXT;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS pickup_time TIMESTAMP WITH TIME ZONE;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS drop_off_time TIMESTAMP WITH TIME ZONE;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS departure_address TEXT;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS arrival_address TEXT;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS automatic BOOLEAN DEFAULT TRUE;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS passengers INT;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS bags INT;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS mileage VARCHAR(50);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS standard_fare NUMERIC(10, 2) DEFAULT 0.00;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS offered_fare NUMERIC(10, 2) DEFAULT 0.00;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS base_fare NUMERIC(10, 2) DEFAULT 0.00;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS fare_tax NUMERIC(10, 2) DEFAULT 0.00;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS flight_number VARCHAR(50);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS airline_code VARCHAR(10);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS confirmation_number VARCHAR(100);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS cabin_class VARCHAR(50);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS departure_airport_code VARCHAR(10);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS arrival_airport_code VARCHAR(10);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS hotel_telephone VARCHAR(50);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS hotel_address TEXT;
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS hotel_room_name VARCHAR(255);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS hotel_city_name VARCHAR(100);
ALTER TABLE navan_bookings ADD COLUMN IF NOT EXISTS employee_id VARCHAR(100);

-- Align users table for Navan Roster & Directory Sync
ALTER TABLE users ADD COLUMN IF NOT EXISTS navan_id VARCHAR(100);
ALTER TABLE users ADD COLUMN IF NOT EXISTS employee_id VARCHAR(100);
ALTER TABLE users ADD COLUMN IF NOT EXISTS phone_number VARCHAR(50);
ALTER TABLE users ADD COLUMN IF NOT EXISTS cost_centre VARCHAR(100);
ALTER TABLE users ADD COLUMN IF NOT EXISTS region VARCHAR(100);
ALTER TABLE users ADD COLUMN IF NOT EXISTS subsidiary VARCHAR(100);
ALTER TABLE users ADD COLUMN IF NOT EXISTS approver_name VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS approver_email VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS manager_name VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS manager_email VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS legal_entity_name VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS company_office VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS policy_level VARCHAR(50);
ALTER TABLE users ADD COLUMN IF NOT EXISTS policy_name VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS vip BOOLEAN DEFAULT FALSE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS navan_synced_at TIMESTAMP WITH TIME ZONE;

-- Align event_attendees table
ALTER TABLE event_attendees ADD COLUMN IF NOT EXISTS employee_id VARCHAR(100);
ALTER TABLE event_attendees ADD COLUMN IF NOT EXISTS department VARCHAR(255);
ALTER TABLE event_attendees ADD COLUMN IF NOT EXISTS vip BOOLEAN DEFAULT FALSE;
ALTER TABLE event_attendees ADD COLUMN IF NOT EXISTS policy_level VARCHAR(50);
ALTER TABLE event_attendees ADD COLUMN IF NOT EXISTS manager_name VARCHAR(255);

-- Align travel_bookings table
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS booking_id VARCHAR(100);
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS booking_status VARCHAR(50);
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS employee_id VARCHAR(100);
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS rental_company_name VARCHAR(100);
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS vehicle_name VARCHAR(255);
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS car_description VARCHAR(255);
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS confirmation_number VARCHAR(100);
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS standard_fare NUMERIC(10, 2) DEFAULT 0.00;
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS offered_fare NUMERIC(10, 2) DEFAULT 0.00;
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS base_fare NUMERIC(10, 2) DEFAULT 0.00;
ALTER TABLE travel_bookings ADD COLUMN IF NOT EXISTS fare_tax NUMERIC(10, 2) DEFAULT 0.00;

-- Geocoded place cache for the dashboard trip globe (NULL coordinates = lookup found nothing)
CREATE TABLE IF NOT EXISTS geocode_cache (
    query TEXT PRIMARY KEY,
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    display_name TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
"""


async def setup_navan_schema():
    """Initializes the Navan bookings and expenses schema."""
    pool = get_pool()
    async with pool.acquire() as conn:
        try:
            await conn.execute(CREATE_NAVAN_TABLES_SQL)
            # Clean up dummy vehicles (e.g. from early template seeds)
            await conn.execute("""
                DELETE FROM travel_vehicles 
                WHERE confirmation_code IN ('HZ-ESC-90812', 'NAT-SUB-4421', 'ENT-SPR-7719')
                   OR (vehicle_name = 'Cadillac Escalade Platinum ESV' AND assigned_driver LIKE '%Vanessa%')
                   OR (vehicle_name = 'Chevrolet Suburban High Country' AND assigned_driver LIKE '%Pat%')
                   OR (vehicle_name = 'Mercedes-Benz Sprinter 2500 Passenger Van' AND assigned_driver LIKE '%Marcus%');
            """)
            logger.info("Navan bookings, vehicles, and users alignment schema verified.")
        except Exception as e:
            logger.exception("Failed to initialize Navan schema: %s", e)
            raise

