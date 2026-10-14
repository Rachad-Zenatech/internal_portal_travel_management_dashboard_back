import asyncio
import logging
import os
import sys
from postgresql_db.database import get_pool, create_pool

logger = logging.getLogger(__name__)

UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS travel_vehicles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    vehicle_name VARCHAR(255) NOT NULL,
    make VARCHAR(100) NOT NULL,
    model VARCHAR(100) NOT NULL,
    year INT DEFAULT 2026,
    rental_agency VARCHAR(100) DEFAULT 'Hertz',
    vehicle_class VARCHAR(100) DEFAULT 'Luxury Full-Size SUV',
    license_plate VARCHAR(50),
    confirmation_code VARCHAR(100),
    seating_capacity INT NOT NULL DEFAULT 7,
    cargo_cases_capacity INT DEFAULT 4,
    assigned_event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
    assigned_driver VARCHAR(255) DEFAULT 'Vanessa',
    seat_layout JSONB DEFAULT '[]',
    current_passengers JSONB DEFAULT '[]',
    daily_rate_usd NUMERIC(10, 2) DEFAULT 220.00,
    total_cost_usd NUMERIC(10, 2) DEFAULT 1100.00,
    status VARCHAR(50) DEFAULT 'active_on_road',
    notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_travel_vehicles_event ON travel_vehicles(assigned_event_id);
"""

SEED_DATA_SQL = """
DO $$
DECLARE
    v_event_id UUID;
BEGIN
    SELECT id INTO v_event_id FROM travel_events LIMIT 1;

    IF NOT EXISTS (SELECT 1 FROM travel_vehicles WHERE vehicle_name = 'Cadillac Escalade Platinum ESV') THEN
        -- 1. Cadillac Escalade (7 Seats)
        INSERT INTO travel_vehicles (
            vehicle_name, make, model, year, rental_agency, vehicle_class,
            license_plate, confirmation_code, seating_capacity, cargo_cases_capacity,
            assigned_event_id, assigned_driver, seat_layout, current_passengers,
            daily_rate_usd, total_cost_usd, status, notes
        ) VALUES (
            'Cadillac Escalade Platinum ESV', 'Cadillac', 'Escalade ESV', 2026,
            'Hertz (President''s Circle)', 'Executive Luxury SUV', 'NV-VIP-01', 'HZ-ESC-90812',
            7, 5, v_event_id, 'Vanessa (Executive Assistant)',
            '[
                {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Professional Chauffeur", "type": "driver"}, {"position": "1B (Front)", "occupant": "Vanessa (EA)", "type": "staff"}]},
                {"row": 2, "seats": [{"position": "2A (Captain VIP)", "occupant": "CEO (Michael Vance)", "type": "vip"}, {"position": "2B (Captain VIP)", "occupant": "Sajjad (VP Eng)", "type": "vip"}]},
                {"row": 3, "seats": [{"position": "3A", "occupant": "Executive Briefcase Storage", "type": "cargo"}, {"position": "3B", "occupant": "Empty", "type": "available"}, {"position": "3C", "occupant": "Empty", "type": "available"}]}
            ]',
            '["CEO (Michael Vance)", "Sajjad", "Vanessa (EA)"]',
            260.00, 1300.00, 'active_on_road', 'Reserved for CEO & VP Engineering airport shuttle and dinner meetings.'
        );

        -- 2. Chevrolet Suburban High Country (8 Seats)
        INSERT INTO travel_vehicles (
            vehicle_name, make, model, year, rental_agency, vehicle_class,
            license_plate, confirmation_code, seating_capacity, cargo_cases_capacity,
            assigned_event_id, assigned_driver, seat_layout, current_passengers,
            daily_rate_usd, total_cost_usd, status, notes
        ) VALUES (
            'Chevrolet Suburban High Country', 'Chevrolet', 'Suburban', 2026,
            'National (Emerald Club Executive)', 'Full-Size Extended SUV', 'NV-SUB-88', 'NAT-SUB-4421',
            8, 6, v_event_id, 'Pat (Operations)',
            '[
                {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Pat (Operations)", "type": "driver"}, {"position": "1B (Front)", "occupant": "Jim (VP Ops)", "type": "vip"}]},
                {"row": 2, "seats": [{"position": "2A", "occupant": "Simon (VP Hardware)", "type": "vip"}, {"position": "2B", "occupant": "Phil (VP Flight Testing)", "type": "vip"}, {"position": "2C", "occupant": "Linda (VP Partnerships)", "type": "vip"}]},
                {"row": 3, "seats": [{"position": "3A", "occupant": "Sensor Testing Kit Case", "type": "cargo"}, {"position": "3B", "occupant": "Empty", "type": "available"}, {"position": "3C", "occupant": "Empty", "type": "available"}]}
            ]',
            '["Jim (VP Ops)", "Simon", "Phil", "Linda", "Pat"]',
            210.00, 1050.00, 'active_on_road', 'Operations & VP group transit vehicle with high cargo capacity.'
        );

        -- 3. Mercedes-Benz Sprinter 2500 Passenger Van (12 Seats)
        INSERT INTO travel_vehicles (
            vehicle_name, make, model, year, rental_agency, vehicle_class,
            license_plate, confirmation_code, seating_capacity, cargo_cases_capacity,
            assigned_event_id, assigned_driver, seat_layout, current_passengers,
            daily_rate_usd, total_cost_usd, status, notes
        ) VALUES (
            'Mercedes-Benz Sprinter 2500 Passenger Van', 'Mercedes-Benz', 'Sprinter 2500', 2026,
            'Enterprise (Commercial Fleet)', '12-Passenger Executive Shuttle', 'NV-SPR-12', 'ENT-SPR-7719',
            12, 10, v_event_id, 'Marcus Vance (Expedition Coordinator)',
            '[
                {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Marcus Vance", "type": "driver"}, {"position": "1B (Front)", "occupant": "Alex Rivera (Lead Pilot)", "type": "crew"}]},
                {"row": 2, "seats": [{"position": "2A", "occupant": "Elena Rostova (Avionics)", "type": "crew"}, {"position": "2B", "occupant": "David Kim (Telemetry)", "type": "crew"}, {"position": "2C", "occupant": "Empty", "type": "available"}]},
                {"row": 3, "seats": [{"position": "3A", "occupant": "Samir Patel (Battery Tech)", "type": "crew"}, {"position": "3B", "occupant": "Pilot Crew Member 1", "type": "crew"}, {"position": "3C", "occupant": "Pilot Crew Member 2", "type": "crew"}]},
                {"row": 4, "seats": [{"position": "4A", "occupant": "Pelican Case Pelican-01", "type": "cargo"}, {"position": "4B", "occupant": "Pelican Case Pelican-02", "type": "cargo"}, {"position": "4C", "occupant": "Empty", "type": "available"}, {"position": "4D", "occupant": "Empty", "type": "available"}]}
            ]',
            '["Alex Rivera", "Elena Rostova", "Marcus Vance", "David Kim", "Samir Patel"]',
            295.00, 1475.00, 'active_on_road', 'Primary flight crew, technical pilot, and drone technician transit van.'
        );

        -- 4. Ford Transit 350-HD Passenger Wagon (15 Seats)
        INSERT INTO travel_vehicles (
            vehicle_name, make, model, year, rental_agency, vehicle_class,
            license_plate, confirmation_code, seating_capacity, cargo_cases_capacity,
            assigned_event_id, assigned_driver, seat_layout, current_passengers,
            daily_rate_usd, total_cost_usd, status, notes
        ) VALUES (
            'Ford Transit 350-HD Passenger Wagon', 'Ford', 'Transit 350-HD', 2026,
            'Hertz (Commercial)', '15-Passenger High-Roof Shuttle', 'NV-TRN-15', 'HZ-TRN-3301',
            15, 8, v_event_id, 'Central Travel Dept Driver',
            '[
                {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Central Driver", "type": "driver"}, {"position": "1B (Front)", "occupant": "Crew Member", "type": "crew"}]},
                {"row": 2, "seats": [{"position": "2A", "occupant": "Empty", "type": "available"}, {"position": "2B", "occupant": "Empty", "type": "available"}, {"position": "2C", "occupant": "Empty", "type": "available"}]},
                {"row": 3, "seats": [{"position": "3A", "occupant": "Empty", "type": "available"}, {"position": "3B", "occupant": "Empty", "type": "available"}, {"position": "3C", "occupant": "Empty", "type": "available"}]},
                {"row": 4, "seats": [{"position": "4A", "occupant": "Empty", "type": "available"}, {"position": "4B", "occupant": "Empty", "type": "available"}, {"position": "4C", "occupant": "Empty", "type": "available"}]},
                {"row": 5, "seats": [{"position": "5A", "occupant": "Empty", "type": "available"}, {"position": "5B", "occupant": "Empty", "type": "available"}, {"position": "5C", "occupant": "Empty", "type": "available"}, {"position": "5D", "occupant": "Empty", "type": "available"}]}
            ]',
            '[]',
            240.00, 1200.00, 'available', 'High-capacity shuttle on standby for mass crew movements to trade show arena.'
        );

        -- 5. Lincoln Navigator L Black Label (7 Seats)
        INSERT INTO travel_vehicles (
            vehicle_name, make, model, year, rental_agency, vehicle_class,
            license_plate, confirmation_code, seating_capacity, cargo_cases_capacity,
            assigned_event_id, assigned_driver, seat_layout, current_passengers,
            daily_rate_usd, total_cost_usd, status, notes
        ) VALUES (
            'Lincoln Navigator L Black Label', 'Lincoln', 'Navigator L', 2026,
            'Avis (Chairman''s Club)', 'Executive Luxury SUV', 'NV-NAV-07', 'AV-NAV-6022',
            7, 5, v_event_id, 'Chauffeur Service',
            '[
                {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Chauffeur", "type": "driver"}, {"position": "1B (Front)", "occupant": "Security Detail", "type": "staff"}]},
                {"row": 2, "seats": [{"position": "2A (Captain VIP)", "occupant": "Board Director 1", "type": "vip"}, {"position": "2B (Captain VIP)", "occupant": "Board Director 2", "type": "vip"}]},
                {"row": 3, "seats": [{"position": "3A", "occupant": "Empty", "type": "available"}, {"position": "3B", "occupant": "Empty", "type": "available"}, {"position": "3C", "occupant": "Empty", "type": "available"}]}
            ]',
            '["Board Director 1", "Board Director 2"]',
            275.00, 1375.00, 'reserved', 'Reserved for strategic investor & partner airport transfers.'
        );

        -- 6. Tesla Model X Plaid (6 Seats)
        INSERT INTO travel_vehicles (
            vehicle_name, make, model, year, rental_agency, vehicle_class,
            license_plate, confirmation_code, seating_capacity, cargo_cases_capacity,
            assigned_event_id, assigned_driver, seat_layout, current_passengers,
            daily_rate_usd, total_cost_usd, status, notes
        ) VALUES (
            'Tesla Model X Plaid', 'Tesla', 'Model X', 2026,
            'Hertz (Dream Collection)', 'Electric Executive SUV', 'NV-TSL-06', 'HZ-TSL-9118',
            6, 3, v_event_id, 'Vanessa (Executive Assistant)',
            '[
                {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Vanessa (EA)", "type": "driver"}, {"position": "1B (Front)", "occupant": "Empty", "type": "available"}]},
                {"row": 2, "seats": [{"position": "2A (Captain)", "occupant": "CEO (Michael Vance)", "type": "vip"}, {"position": "2B (Captain)", "occupant": "Empty", "type": "available"}]},
                {"row": 3, "seats": [{"position": "3A", "occupant": "Empty", "type": "available"}, {"position": "3B", "occupant": "Empty", "type": "available"}]}
            ]',
            '["CEO (Michael Vance)", "Vanessa (EA)"]',
            230.00, 1150.00, 'reserved', 'Zero-emission executive transport option for urban venue meetings.'
        );
    END IF;
END $$;
"""

async def setup_vehicle_library_schema():
    logger.info("Initializing Vehicle Library Schema on PostgreSQL...")
    await create_pool()
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(UPGRADE_SQL)
        await conn.execute(SEED_DATA_SQL)
    logger.info("Vehicle Library Schema initialized and seeded successfully!")

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(setup_vehicle_library_schema())
