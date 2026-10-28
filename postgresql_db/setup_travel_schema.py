import asyncio
import logging
import os
import sys
from postgresql_db.database import get_pool, create_pool

logger = logging.getLogger(__name__)

CREATE_TABLES_SQL = """
-- 1. Travel Events
CREATE TABLE IF NOT EXISTS travel_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title VARCHAR(255) NOT NULL,
    event_type VARCHAR(100) NOT NULL DEFAULT 'drone_combat',
    location VARCHAR(255) NOT NULL,
    venue VARCHAR(255),
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    coordinator_name VARCHAR(255),
    coordinator_email VARCHAR(255),
    status VARCHAR(50) DEFAULT 'planning',
    description TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_travel_events_dates ON travel_events(start_date, end_date);
CREATE INDEX IF NOT EXISTS idx_travel_events_status ON travel_events(status);

-- 2. Event Attendees ("Who is going")
CREATE TABLE IF NOT EXISTS event_attendees (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id UUID NOT NULL REFERENCES travel_events(id) ON DELETE CASCADE,
    user_id UUID,
    attendee_name VARCHAR(255) NOT NULL,
    attendee_email VARCHAR(255) NOT NULL,
    role_in_event VARCHAR(100) NOT NULL DEFAULT 'Lead Drone Pilot',
    attendance_status VARCHAR(50) DEFAULT 'confirmed',
    flight_details VARCHAR(255),
    lodging_details VARCHAR(255),
    stipend_amount NUMERIC(10, 2) DEFAULT 0.00,
    special_luggage_assigned VARCHAR(255),
    notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_event_attendees_event ON event_attendees(event_id);
CREATE INDEX IF NOT EXISTS idx_event_attendees_email ON event_attendees(attendee_email);

-- 3. Travel Budgets ("Budgeting")
CREATE TABLE IF NOT EXISTS travel_budgets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id UUID REFERENCES travel_events(id) ON DELETE CASCADE,
    title VARCHAR(255) NOT NULL,
    department VARCHAR(100) DEFAULT 'Aviation & Robotics',
    fiscal_year VARCHAR(20) DEFAULT '2026',
    total_allocated NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    total_spent NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    currency VARCHAR(10) DEFAULT 'USD',
    status VARCHAR(50) DEFAULT 'approved',
    notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_travel_budgets_event ON travel_budgets(event_id);

-- 4. Budget Line Items
CREATE TABLE IF NOT EXISTS budget_line_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    budget_id UUID NOT NULL REFERENCES travel_budgets(id) ON DELETE CASCADE,
    category VARCHAR(100) NOT NULL,
    description VARCHAR(255) NOT NULL,
    estimated_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    actual_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    vendor VARCHAR(255),
    status VARCHAR(50) DEFAULT 'planned',
    receipt_url TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_budget_line_items_budget ON budget_line_items(budget_id);

-- 5. Traveler Stipends ("User stiphen for who")
CREATE TABLE IF NOT EXISTS traveler_stipends (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
    user_id UUID,
    recipient_name VARCHAR(255) NOT NULL,
    recipient_email VARCHAR(255) NOT NULL,
    daily_rate NUMERIC(10, 2) NOT NULL DEFAULT 75.00,
    total_days INT NOT NULL DEFAULT 1,
    total_amount NUMERIC(10, 2) NOT NULL DEFAULT 75.00,
    currency VARCHAR(10) DEFAULT 'USD',
    destination_tier VARCHAR(50) DEFAULT 'Tier 1 - High Cost Metro',
    payment_method VARCHAR(50) DEFAULT 'direct_deposit',
    status VARCHAR(50) DEFAULT 'approved',
    disbursed_at TIMESTAMP WITH TIME ZONE,
    notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_traveler_stipends_event ON traveler_stipends(event_id);
CREATE INDEX IF NOT EXISTS idx_traveler_stipends_recipient ON traveler_stipends(recipient_email);

-- 6. Special Coverage & Insurance ("Special civerage")
CREATE TABLE IF NOT EXISTS travel_special_coverages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
    policy_title VARCHAR(255) NOT NULL,
    coverage_type VARCHAR(100) NOT NULL DEFAULT 'play_fight_arena_liability',
    insurer_name VARCHAR(255) NOT NULL DEFAULT 'SkyGuard Aero Underwriters',
    policy_number VARCHAR(100) NOT NULL,
    coverage_limit NUMERIC(12, 2) NOT NULL DEFAULT 100000.00,
    deductible NUMERIC(10, 2) NOT NULL DEFAULT 500.00,
    premium_paid NUMERIC(10, 2) NOT NULL DEFAULT 1200.00,
    currency VARCHAR(10) DEFAULT 'USD',
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    status VARCHAR(50) DEFAULT 'active',
    emergency_claims_contact VARCHAR(255),
    policy_certificate_url TEXT,
    notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_special_coverages_event ON travel_special_coverages(event_id);

-- 7. Special Luggage Manifests ("Special luggage")
CREATE TABLE IF NOT EXISTS special_luggage_manifests (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
    case_code VARCHAR(100) UNIQUE NOT NULL,
    case_name VARCHAR(255) NOT NULL,
    luggage_classification VARCHAR(100) NOT NULL DEFAULT 'oversized_hard_case',
    carrier_airline VARCHAR(100) DEFAULT 'Delta Air Lines',
    baggage_tag_number VARCHAR(100),
    tracking_number VARCHAR(100),
    dimensions_cm VARCHAR(50) DEFAULT '75 x 48 x 32',
    gross_weight_kg NUMERIC(6, 2) NOT NULL DEFAULT 22.5,
    max_airline_allowance_kg NUMERIC(6, 2) DEFAULT 23.0,
    excess_baggage_fee NUMERIC(10, 2) DEFAULT 0.00,
    iata_lipo_compliant BOOLEAN DEFAULT TRUE,
    carnet_customs_declaration VARCHAR(100),
    custodian_name VARCHAR(255) NOT NULL,
    custodian_email VARCHAR(255),
    status VARCHAR(50) DEFAULT 'packed',
    handling_instructions TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_special_luggage_event ON special_luggage_manifests(event_id);

-- 8. Drone Combat Gear ("Stuff for play fight for drones")
CREATE TABLE IF NOT EXISTS drone_combat_gear (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
    name VARCHAR(255) NOT NULL,
    gear_category VARCHAR(100) NOT NULL DEFAULT 'combat_drone',
    model_sku VARCHAR(100),
    serial_number VARCHAR(100),
    quantity INT NOT NULL DEFAULT 1,
    combat_readiness_status VARCHAR(50) DEFAULT 'combat_ready',
    weight_kg NUMERIC(6, 2) DEFAULT 0.85,
    is_hazmat_battery BOOLEAN DEFAULT FALSE,
    lipo_wh_rating NUMERIC(6, 2) DEFAULT 0.0,
    assigned_pilot_or_custodian VARCHAR(255),
    luggage_manifest_id UUID REFERENCES special_luggage_manifests(id) ON DELETE SET NULL,
    notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_drone_gear_event ON drone_combat_gear(event_id);
CREATE INDEX IF NOT EXISTS idx_drone_gear_manifest ON drone_combat_gear(luggage_manifest_id);
"""

SEED_DATA_SQL = """
DO $$
DECLARE
    v_event_id UUID;
    v_budget_id UUID;
    v_luggage_id UUID;
BEGIN
    -- Check if seed event exists
    IF NOT EXISTS (SELECT 1 FROM travel_events WHERE title = '2026 International Drone Combat League & Play-Fight Expo') THEN
        -- Insert Event
        INSERT INTO travel_events (
            title, event_type, location, venue, start_date, end_date,
            coordinator_name, coordinator_email, status, description
        ) VALUES (
            '2026 International Drone Combat League & Play-Fight Expo',
            'drone_combat',
            'Las Vegas, Nevada',
            'Sphere Expo Arena & Drone Dogfight Pavilion',
            CURRENT_DATE + INTERVAL '14 days',
            CURRENT_DATE + INTERVAL '19 days',
            'Captain Marcus Vance',
            'marcus.vance@zenatech.com',
            'confirmed',
            'Championship play-fight event featuring armored FPV combat drones, tactical arena dogfights, telemetry demonstrations, and special aerial obstacle challenges.'
        ) RETURNING id INTO v_event_id;

        -- Insert Attendees ("Who is going")
        INSERT INTO event_attendees (
            event_id, attendee_name, attendee_email, role_in_event, attendance_status,
            flight_details, lodging_details, stipend_amount, special_luggage_assigned, notes
        ) VALUES
        (v_event_id, 'Alex Rivera', 'alex.rivera@zenatech.com', 'Lead Combat Pilot', 'confirmed', 'Delta DL 1420 (JFK -> LAS)', 'Bellagio Luxury Suite 204', 450.00, 'PELICAN-AIR-COMBAT-01', 'Primary tournament dogfight pilot. Top seed.'),
        (v_event_id, 'Elena Rostova', 'elena.rostova@zenatech.com', 'Avionics & Telemetry Engineer', 'confirmed', 'Delta DL 1420 (JFK -> LAS)', 'Bellagio Deluxe Twin 206', 450.00, 'LIPO-VAULT-HAZMAT-01', 'Manages 5.8GHz telemetry and Rapid Lipo recharge station.'),
        (v_event_id, 'Tariq Al-Mansoor', 'tariq.mansoor@zenatech.com', 'Pit Safety Officer & Arena Marshal', 'confirmed', 'United UA 884 (ORD -> LAS)', 'Bellagio Deluxe Twin 206', 450.00, 'ARENA-PITS-CRATE-01', 'Oversees Kevlar safety enclosure and emergency kill switch.'),
        (v_event_id, 'Rachad Quintyne', 'rachad.quintyne@zenatech.com', 'Junior Process Automation Engineer', 'confirmed', 'Air Canada AC 185 (YYZ -> LAS) Direct', 'Bellagio Luxury Suite 208', 450.00, 'PELICAN-AIR-COMBAT-01', 'Automation engineer & expedition participant.'),
        (v_event_id, 'Alvin Tsang', 'alvin.tsang@zenatech.com', 'Junior Process Automation Engineer', 'confirmed', 'Air Canada AC 185 (YYZ -> LAS) Direct', 'Bellagio Luxury Suite 209', 450.00, 'PELICAN-AIR-COMBAT-02', 'Automation engineer & expedition participant.');

        -- Insert Budget
        INSERT INTO travel_budgets (
            event_id, title, department, fiscal_year, total_allocated, total_spent, currency, status, notes
        ) VALUES (
            v_event_id,
            'Las Vegas Drone Combat & Play-Fight Expedition Budget',
            'Aviation & Drone Defense',
            '2026',
            24500.00,
            11850.00,
            'USD',
            'approved',
            'Covers flights, 5-night lodging, pilot per diems/stipends, air-cargo overweight fees for Pelican luggage, and high-risk arena insurance.'
        ) RETURNING id INTO v_budget_id;

        -- Insert Budget Line Items
        INSERT INTO budget_line_items (
            budget_id, category, description, estimated_amount, actual_amount, vendor, status
        ) VALUES
        (v_budget_id, 'Flights', 'Round-trip airfare for 4 flight crew & pilots', 3800.00, 3620.00, 'Delta & United Airlines', 'paid'),
        (v_budget_id, 'Lodging', 'Bellagio Las Vegas 5 nights (3 rooms)', 4500.00, 4200.00, 'MGM Resorts Bellagio', 'paid'),
        (v_budget_id, 'User Stipends', 'Daily per-diem stipends for 4 pilots & engineers ($75/day)', 1800.00, 1800.00, 'Direct Deposit Disbursement', 'paid'),
        (v_budget_id, 'Special Luggage & Freight', 'Oversized Pelican hard cases & hazmat LiPo air baggage', 1600.00, 950.00, 'Delta Cargo Operations', 'paid'),
        (v_budget_id, 'Special Coverage & Insurance', 'Drone Dogfight High-Risk Arena & Spectator Shield Policy', 1800.00, 1280.00, 'SkyGuard Aero Underwriters', 'paid'),
        (v_budget_id, 'Play-Fight Equipment & Parts', 'Armored carbon prop sets, spare ESCs, Kevlar mesh & laser hit sensors', 3200.00, 0.00, 'TorqDrone Dynamics', 'planned'),
        (v_budget_id, 'Ground Transport & Car Rental', 'Cargo Van for Pelican cases transport from LAS airport', 1200.00, 0.00, 'Hertz Commercial Vehicles', 'planned');

        -- Insert Traveler Stipends ("user stiphen for who")
        INSERT INTO traveler_stipends (
            event_id, recipient_name, recipient_email, daily_rate, total_days, total_amount,
            destination_tier, payment_method, status, disbursed_at, notes
        ) VALUES
        (v_event_id, 'Alex Rivera', 'alex.rivera@zenatech.com', 90.00, 5, 450.00, 'Tier 1 - High Cost Metro', 'direct_deposit', 'disbursed', NOW() - INTERVAL '1 day', 'Lead Pilot per-diem stipend disbursed via Payroll Direct Deposit.'),
        (v_event_id, 'Elena Rostova', 'elena.rostova@zenatech.com', 90.00, 5, 450.00, 'Tier 1 - High Cost Metro', 'direct_deposit', 'disbursed', NOW() - INTERVAL '1 day', 'Avionics engineer food and local incidental allowance.'),
        (v_event_id, 'Tariq Al-Mansoor', 'tariq.mansoor@zenatech.com', 90.00, 5, 450.00, 'Tier 1 - High Cost Metro', 'direct_deposit', 'disbursed', NOW() - INTERVAL '1 day', 'Pit safety marshal stipend.'),
        (v_event_id, 'Samantha Drake', 'sam.drake@zenatech.com', 75.00, 5, 375.00, 'Tier 1 - High Cost Metro', 'corporate_card', 'approved', NULL, 'Backup pilot incidental stipend authorized on Corporate Amex.'),
        (v_event_id, 'Rachad Quintyne', 'rachad.quintyne@zenatech.com', 90.00, 5, 450.00, 'Tier 1 - High Cost Metro', 'direct_deposit', 'disbursed', NOW() - INTERVAL '1 day', 'Lead Architect per-diem stipend disbursed via Payroll Direct Deposit.'),
        (v_event_id, 'Alvin Tsang', 'alvin.tsang@zenatech.com', 90.00, 5, 450.00, 'Tier 1 - High Cost Metro', 'direct_deposit', 'disbursed', NOW() - INTERVAL '1 day', 'Engineering Lead per-diem stipend disbursed via Payroll Direct Deposit.');

        -- Insert Special Coverage ("special civerage")
        INSERT INTO travel_special_coverages (
            event_id, policy_title, coverage_type, insurer_name, policy_number,
            coverage_limit, deductible, premium_paid, currency, start_date, end_date,
            status, emergency_claims_contact, notes
        ) VALUES
        (v_event_id, 'Specialized Aerial Combat & Arena Play-Fight Shield', 'play_fight_arena_liability', 'SkyGuard Aero Underwriters', 'SG-AERO-2026-9042', 250000.00, 750.00, 1280.00, 'USD', CURRENT_DATE + INTERVAL '13 days', CURRENT_DATE + INTERVAL '20 days', 'active', '+1 (800) 555-0199 (SkyGuard 24/7 Rapid Response)', 'Comprehensive third-party liability and spectator blast-shield warranty for high-speed drone dogfights.'),
        (v_event_id, 'In-Transit LiPo Battery & Avionics Cargo Hazmat Endorsement', 'lipo_hazmat_in_transit', 'Global Transit Mutual', 'GTM-CARGO-77314', 75000.00, 250.00, 480.00, 'USD', CURRENT_DATE + INTERVAL '12 days', CURRENT_DATE + INTERVAL '21 days', 'active', '+1 (888) 427-4667 (Global Cargo Hotline)', 'Full replacement guarantee for Lithium-Polymer flight packs and precision telemetry transmitters during air travel and customs.');

        -- Insert Special Luggage Manifests ("special luggage")
        INSERT INTO special_luggage_manifests (
            event_id, case_code, case_name, luggage_classification, carrier_airline,
            baggage_tag_number, tracking_number, dimensions_cm, gross_weight_kg,
            max_airline_allowance_kg, excess_baggage_fee, iata_lipo_compliant,
            carnet_customs_declaration, custodian_name, custodian_email, status, handling_instructions
        ) VALUES
        (v_event_id, 'PELICAN-AIR-COMBAT-01', 'Pelican Air 1615 - Combat Drones Alpha & Beta', 'oversized_hard_case', 'Delta Air Lines', 'DL-BAG-899120', '1Z999AA1012345678', '75 x 48 x 32', 21.8, 23.0, 0.00, TRUE, 'US-CARNET-2026-8812', 'Alex Rivera', 'alex.rivera@zenatech.com', 'packed', 'FRAGILE AVIONICS: Contains 2x high-torque combat drones. Do not invert or compress.'),
        (v_event_id, 'LIPO-VAULT-HAZMAT-01', 'ZenaVault Fireproof LiPo Flight Battery Chest', 'lipo_fireproof_vault', 'Delta Air Lines', 'DL-HAZ-441029', '1Z999AA1012345679', '52 x 36 x 24', 16.5, 23.0, 75.00, TRUE, 'IATA-DGR-SECTION-II-LIPO', 'Elena Rostova', 'elena.rostova@zenatech.com', 'packed', 'HAZARDOUS MATERIAL: 12x 6S 4500mAh 100C LiPo cells discharged to 3.82V storage voltage. Certified flame-retardant ballistic foam.'),
        (v_event_id, 'ARENA-PITS-CRATE-01', 'Heavy Duty Arena Maintenance & Netting Crate', 'arena_hardware_crate', 'Delta Air Lines', 'DL-BAG-899125', '1Z999AA1012345680', '85 x 55 x 40', 27.4, 23.0, 150.00, TRUE, 'US-CARNET-2026-8813', 'Tariq Al-Mansoor', 'tariq.mansoor@zenatech.com', 'packed', 'OVERWEIGHT: 27.4 kg. Includes soldering stations, Kevlar safety nets, replacement carbon arms, and antenna masts.');

        SELECT id INTO v_luggage_id FROM special_luggage_manifests WHERE case_code = 'PELICAN-AIR-COMBAT-01' LIMIT 1;

        -- Insert Drone Combat Gear ("stuff for play fight for drones")
        INSERT INTO drone_combat_gear (
            event_id, name, gear_category, model_sku, serial_number, quantity,
            combat_readiness_status, weight_kg, is_hazmat_battery, lipo_wh_rating,
            assigned_pilot_or_custodian, luggage_manifest_id, notes
        ) VALUES
        (v_event_id, 'Titan-X Armored Combat Quad V3', 'combat_drone', 'TX-COMBAT-5INCH', 'SN-DRN-2026-001', 1, 'combat_ready', 0.85, FALSE, 0.0, 'Alex Rivera', v_luggage_id, 'Equipped with titanium ram-guard and carbon ducted prop protectors.'),
        (v_event_id, 'Viper-Strike Play-Fight Dogfight Interceptor', 'combat_drone', 'VS-FIGHTER-6INCH', 'SN-DRN-2026-002', 1, 'combat_ready', 0.92, FALSE, 0.0, 'Alex Rivera', v_luggage_id, 'Agile dogfight drone with real-time infrared laser scoring sensor.'),
        (v_event_id, 'DJI Goggles 3 Ultra HD FPV Headsets', 'fpv_equipment', 'DJI-GOG3-COMBAT', 'SN-FPV-99014', 2, 'combat_ready', 0.42, FALSE, 0.0, 'Elena Rostova', v_luggage_id, 'Ultra low-latency video feed receiver for pilots.'),
        (v_event_id, '6S 4500mAh 120C High-Discharge LiPo Batteries', 'lipo_battery_bank', 'BAT-6S-4500-120C', 'BATCH-LIPO-2026-08', 12, 'combat_ready', 0.65, TRUE, 99.9, 'Elena Rostova', NULL, 'Flight packs compliant with FAA/IATA sub-100Wh carry-on regulations.'),
        (v_event_id, 'Arena High-Tension Kevlar Safety Netting (15x15m)', 'arena_protective_gear', 'NET-KEVLAR-HVY', 'NET-SN-440', 1, 'combat_ready', 12.0, FALSE, 0.0, 'Tariq Al-Mansoor', NULL, 'Separates spectators from combat dogfight arena perimeter.'),
        (v_event_id, 'Laser-Tag Combat Hit-Detection Target Ribbons', 'hit_sensor_combat_kit', 'SENS-HIT-IR-V2', 'SN-HIT-010', 4, 'combat_ready', 0.15, FALSE, 0.0, 'Samantha Drake', NULL, 'Mounted on drones to track hits and disable propulsion when eliminated.');
    END IF;
END $$;
"""

NAVIGATION_SQL = """
-- Ensure Travel Navigation Items exist in the portal navigation bar
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM navigation_items WHERE code = 'travel_dashboard') THEN
        INSERT INTO navigation_items (id, name, code, route_path, parent_code, display_order, icon, is_menu_item, is_active)
        VALUES (gen_random_uuid(), 'Travel Dashboard', 'travel_dashboard', '/travel', NULL, 1, 'Plane', TRUE, TRUE);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM navigation_items WHERE code = 'travel_events') THEN
        INSERT INTO navigation_items (id, name, code, route_path, parent_code, display_order, icon, is_menu_item, is_active)
        VALUES (gen_random_uuid(), 'Events & Roster', 'travel_events', '/travel/events', NULL, 2, 'Calendar', TRUE, TRUE);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM navigation_items WHERE code = 'travel_budgeting') THEN
        INSERT INTO navigation_items (id, name, code, route_path, parent_code, display_order, icon, is_menu_item, is_active)
        VALUES (gen_random_uuid(), 'Trip Budgeting', 'travel_budgeting', '/travel/budgets', NULL, 3, 'DollarSign', TRUE, TRUE);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM navigation_items WHERE code = 'travel_stipends') THEN
        INSERT INTO navigation_items (id, name, code, route_path, parent_code, display_order, icon, is_menu_item, is_active)
        VALUES (gen_random_uuid(), 'User Stipends', 'travel_stipends', '/travel/stipends', NULL, 4, 'Wallet', TRUE, TRUE);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM navigation_items WHERE code = 'drone_gear_coverage') THEN
        INSERT INTO navigation_items (id, name, code, route_path, parent_code, display_order, icon, is_menu_item, is_active)
        VALUES (gen_random_uuid(), 'Drone Combat & Luggage', 'drone_gear_coverage', '/travel/drone-cargo', NULL, 5, 'Crosshair', TRUE, TRUE);
    END IF;
END $$;
"""

async def setup():
    logger.info("Initializing Travel Management Schema on PostgreSQL...")
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(CREATE_TABLES_SQL)
        await conn.execute("""
            ALTER TABLE travel_events
            ADD COLUMN IF NOT EXISTS default_daily_stipend NUMERIC(10,2) DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS default_stipend_days INTEGER DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS stipend_approval_status VARCHAR(50) DEFAULT 'none',
            ADD COLUMN IF NOT EXISTS stipend_tier VARCHAR(100) DEFAULT 'Tier 1 - High Cost Metro',
            ADD COLUMN IF NOT EXISTS stipend_payment_method VARCHAR(100) DEFAULT 'direct_deposit',
            ADD COLUMN IF NOT EXISTS navan_event_id VARCHAR(100),
            ADD COLUMN IF NOT EXISTS is_group_event BOOLEAN DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS invited_count INTEGER,
            ADD COLUMN IF NOT EXISTS booked_count INTEGER,
            ADD COLUMN IF NOT EXISTS estimated_budget NUMERIC(12,2),
            ADD COLUMN IF NOT EXISTS navan_raw JSONB;

            ALTER TABLE traveler_stipends
            ADD COLUMN IF NOT EXISTS is_custom_override BOOLEAN DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS approved_by VARCHAR(255) DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS approved_at TIMESTAMP WITH TIME ZONE DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS rejection_reason TEXT DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS pending_daily_rate NUMERIC(10,2) DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS pending_total_days INTEGER DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS pending_total_amount NUMERIC(10,2) DEFAULT NULL,
            ADD COLUMN IF NOT EXISTS pending_notes TEXT DEFAULT NULL;
        """)
        # Dummy SEED_DATA_SQL removed: only real data from Navan is used.
        try:
            await conn.execute(NAVIGATION_SQL)
        except Exception as e:
            logger.warning(f"Navigation registration notice: {e}")
    logger.info("Travel Management Schema initialized successfully!")

if __name__ == "__main__":
    async def main():
        await create_pool()
        await setup()
    asyncio.run(main())
