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

-- Vehicle Specifications & Rate Benchmarks Catalog
CREATE TABLE IF NOT EXISTS vehicle_spec_catalog (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    make VARCHAR(100) NOT NULL,
    model VARCHAR(100) NOT NULL,
    category VARCHAR(100),
    vehicle_class VARCHAR(100) NOT NULL DEFAULT 'Passenger Vehicle',
    seating_capacity INT NOT NULL DEFAULT 5,
    cargo_cases_capacity INT NOT NULL DEFAULT 4,
    default_daily_rate NUMERIC(10, 2) NOT NULL DEFAULT 150.00,
    rate_range VARCHAR(50) DEFAULT '$120 - $180',
    suggested_rates JSONB DEFAULT '[]',
    is_common_model BOOLEAN DEFAULT FALSE,
    preferred_agency VARCHAR(100) DEFAULT 'National / Hertz',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    CONSTRAINT uq_vehicle_catalog_make_model UNIQUE(make, model)
);
CREATE INDEX IF NOT EXISTS idx_vehicle_catalog_make ON vehicle_spec_catalog(make);
CREATE INDEX IF NOT EXISTS idx_vehicle_catalog_common ON vehicle_spec_catalog(is_common_model);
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
                {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Professional Chauffeur", "type": "driver"}, {"position": "1B (Front)", "occupant": "Available", "type": "available"}]},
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
                {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Chauffeur", "type": "driver"}, {"position": "1B (Front)", "occupant": "Available", "type": "available"}]},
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

VEHICLE_CATALOG_DATA = [
    # 1. Chevrolet
    {
        "make": "Chevrolet",
        "default_daily_rate": 210.00,
        "rate_range": "$140 - $230/day",
        "models": [
            {"model": "Suburban High Country", "seats": 8, "cargo_cases": 6, "vehicle_class": "Full-Size Extended SUV", "daily_rate": 210.00, "agency": "National Emerald Club", "is_common": True},
            {"model": "Suburban Premier / LT", "seats": 8, "cargo_cases": 6, "vehicle_class": "Full-Size Extended SUV", "daily_rate": 195.00, "agency": "Enterprise Plus", "is_common": False},
            {"model": "Tahoe Premier", "seats": 7, "cargo_cases": 4, "vehicle_class": "Full-Size SUV", "daily_rate": 180.00, "agency": "National Emerald Club", "is_common": True},
            {"model": "Tahoe Z71", "seats": 7, "cargo_cases": 4, "vehicle_class": "Full-Size SUV", "daily_rate": 185.00, "agency": "Hertz Gold Plus", "is_common": False},
            {"model": "Express 3500 Passenger Van", "seats": 15, "cargo_cases": 10, "vehicle_class": "15-Passenger Commercial Van", "daily_rate": 230.00, "agency": "Hertz Commercial", "is_common": True},
            {"model": "Express 2500 Passenger Van", "seats": 12, "cargo_cases": 8, "vehicle_class": "12-Passenger Shuttle Van", "daily_rate": 210.00, "agency": "Enterprise Commercial", "is_common": True},
            {"model": "Traverse Premier", "seats": 7, "cargo_cases": 4, "vehicle_class": "Mid-Size 3-Row SUV", "daily_rate": 150.00, "agency": "Avis Preferred", "is_common": False},
            {"model": "Silverado 1500 Crew Cab", "seats": 5, "cargo_cases": 5, "vehicle_class": "Full-Size Crew Cab Truck", "daily_rate": 140.00, "agency": "Enterprise Plus", "is_common": False},
            {"model": "Colorado Crew Cab", "seats": 5, "cargo_cases": 3, "vehicle_class": "Mid-Size Crew Cab Truck", "daily_rate": 125.00, "agency": "Budget", "is_common": False},
            {"model": "Malibu LT", "seats": 5, "cargo_cases": 2, "vehicle_class": "Mid-Size Executive Sedan", "daily_rate": 95.00, "agency": "National", "is_common": False},
        ],
    },
    # 2. Cadillac
    {
        "make": "Cadillac",
        "default_daily_rate": 275.00,
        "rate_range": "$190 - $320/day",
        "models": [
            {"model": "Escalade ESV Premium", "seats": 7, "cargo_cases": 5, "vehicle_class": "Luxury Extended SUV", "daily_rate": 275.00, "agency": "Hertz President's Circle", "is_common": True},
            {"model": "Escalade Luxury", "seats": 7, "cargo_cases": 4, "vehicle_class": "Full-Size Luxury SUV", "daily_rate": 260.00, "agency": "Hertz President's Circle", "is_common": False},
            {"model": "Escalade V-Series", "seats": 7, "cargo_cases": 4, "vehicle_class": "High-Performance Luxury SUV", "daily_rate": 310.00, "agency": "Blacklane Executive", "is_common": False},
            {"model": "XT6 Premium Luxury", "seats": 7, "cargo_cases": 4, "vehicle_class": "Mid-Size Luxury 3-Row SUV", "daily_rate": 195.00, "agency": "National Emerald Club", "is_common": False},
            {"model": "CT5 Luxury Sedan", "seats": 5, "cargo_cases": 2, "vehicle_class": "Executive Sedan", "daily_rate": 135.00, "agency": "Avis Preferred", "is_common": False},
        ],
    },
    # 3. GMC
    {
        "make": "GMC",
        "default_daily_rate": 220.00,
        "rate_range": "$145 - $240/day",
        "models": [
            {"model": "Yukon XL Denali", "seats": 8, "cargo_cases": 6, "vehicle_class": "Full-Size Extended SUV", "daily_rate": 220.00, "agency": "Avis Preferred", "is_common": True},
            {"model": "Yukon Denali", "seats": 7, "cargo_cases": 5, "vehicle_class": "Full-Size SUV", "daily_rate": 210.00, "agency": "National Emerald Club", "is_common": False},
            {"model": "Yukon AT4", "seats": 7, "cargo_cases": 4, "vehicle_class": "Full-Size Rugged SUV", "daily_rate": 200.00, "agency": "Enterprise Plus", "is_common": False},
            {"model": "Savana 3500 Passenger Van", "seats": 15, "cargo_cases": 10, "vehicle_class": "15-Passenger Commercial Van", "daily_rate": 230.00, "agency": "Hertz Commercial", "is_common": False},
            {"model": "Savana 2500 Passenger Van", "seats": 12, "cargo_cases": 8, "vehicle_class": "12-Passenger Shuttle Van", "daily_rate": 210.00, "agency": "Enterprise Commercial", "is_common": False},
            {"model": "Sierra 1500 Crew Cab Denali", "seats": 5, "cargo_cases": 5, "vehicle_class": "Premium Crew Cab Truck", "daily_rate": 160.00, "agency": "National Emerald Club", "is_common": False},
            {"model": "Acadia Denali", "seats": 7, "cargo_cases": 4, "vehicle_class": "Mid-Size 3-Row SUV", "daily_rate": 165.00, "agency": "Avis Preferred", "is_common": False},
        ],
    },
    # 4. Ford
    {
        "make": "Ford",
        "default_daily_rate": 205.00,
        "rate_range": "$135 - $240/day",
        "models": [
            {"model": "Expedition MAX Limited", "seats": 8, "cargo_cases": 6, "vehicle_class": "Full-Size Extended SUV", "daily_rate": 205.00, "agency": "Enterprise Plus", "is_common": True},
            {"model": "Expedition Platinum", "seats": 7, "cargo_cases": 5, "vehicle_class": "Full-Size SUV", "daily_rate": 195.00, "agency": "National Emerald Club", "is_common": False},
            {"model": "Transit 350 XLT Passenger Van", "seats": 15, "cargo_cases": 10, "vehicle_class": "15-Passenger Extended Van", "daily_rate": 240.00, "agency": "Enterprise Commercial", "is_common": True},
            {"model": "Transit 250 Passenger Wagon", "seats": 12, "cargo_cases": 8, "vehicle_class": "12-Passenger Shuttle Van", "daily_rate": 215.00, "agency": "Budget Van Fleet", "is_common": True},
            {"model": "Transit 150 Passenger Wagon", "seats": 10, "cargo_cases": 6, "vehicle_class": "10-Passenger Shuttle Van", "daily_rate": 195.00, "agency": "Avis Commercial", "is_common": False},
            {"model": "Explorer Limited", "seats": 7, "cargo_cases": 4, "vehicle_class": "Mid-Size 3-Row SUV", "daily_rate": 155.00, "agency": "Hertz Gold Plus", "is_common": False},
            {"model": "F-150 SuperCrew Lariat", "seats": 5, "cargo_cases": 5, "vehicle_class": "Full-Size Crew Cab Truck", "daily_rate": 150.00, "agency": "Enterprise Plus", "is_common": False},
            {"model": "F-250 Super Duty Crew Cab", "seats": 5, "cargo_cases": 6, "vehicle_class": "Heavy Duty Crew Cab Truck", "daily_rate": 175.00, "agency": "Enterprise Commercial", "is_common": False},
        ],
    },
    # 5. Lincoln
    {
        "make": "Lincoln",
        "default_daily_rate": 265.00,
        "rate_range": "$185 - $310/day",
        "models": [
            {"model": "Navigator L Reserve", "seats": 7, "cargo_cases": 5, "vehicle_class": "Luxury Extended SUV", "daily_rate": 265.00, "agency": "Sixt Executive", "is_common": True},
            {"model": "Navigator Reserve", "seats": 7, "cargo_cases": 4, "vehicle_class": "Full-Size Luxury SUV", "daily_rate": 250.00, "agency": "Avis President's Club", "is_common": False},
            {"model": "Navigator Black Label", "seats": 7, "cargo_cases": 5, "vehicle_class": "Ultra-Luxury Extended SUV", "daily_rate": 295.00, "agency": "Hertz Dream Cars", "is_common": False},
            {"model": "Aviator Reserve", "seats": 7, "cargo_cases": 3, "vehicle_class": "Mid-Size Luxury 3-Row SUV", "daily_rate": 220.00, "agency": "National Emerald Club", "is_common": False},
        ],
    },
    # 6. Mercedes-Benz
    {
        "make": "Mercedes-Benz",
        "default_daily_rate": 295.00,
        "rate_range": "$200 - $350/day",
        "models": [
            {"model": "Sprinter 2500 Passenger", "seats": 12, "cargo_cases": 8, "vehicle_class": "Luxury Passenger Shuttle", "daily_rate": 320.00, "agency": "Blacklane / Executive Fleet", "is_common": True},
            {"model": "Sprinter 3500 Extended", "seats": 15, "cargo_cases": 10, "vehicle_class": "15-Passenger Executive Shuttle", "daily_rate": 350.00, "agency": "Enterprise Commercial", "is_common": False},
            {"model": "GLS 450 4MATIC", "seats": 7, "cargo_cases": 4, "vehicle_class": "Full-Size Luxury SUV", "daily_rate": 280.00, "agency": "Sixt Luxury", "is_common": False},
            {"model": "GLE 450", "seats": 5, "cargo_cases": 3, "vehicle_class": "Mid-Size Luxury SUV", "daily_rate": 220.00, "agency": "Hertz President's Circle", "is_common": False},
            {"model": "S 580 4MATIC Sedan", "seats": 5, "cargo_cases": 2, "vehicle_class": "Ultra-Luxury Executive Sedan", "daily_rate": 310.00, "agency": "Blacklane Executive", "is_common": False},
            {"model": "Metris Passenger Van", "seats": 8, "cargo_cases": 5, "vehicle_class": "8-Passenger Mid-Size Shuttle", "daily_rate": 210.00, "agency": "Enterprise Commercial", "is_common": False},
        ],
    },
    # 7. Toyota
    {
        "make": "Toyota",
        "default_daily_rate": 165.00,
        "rate_range": "$110 - $210/day",
        "models": [
            {"model": "Sienna Limited AWD Hybrid", "seats": 8, "cargo_cases": 5, "vehicle_class": "Minivan Hybrid", "daily_rate": 165.00, "agency": "National Emerald Club", "is_common": True},
            {"model": "Sienna XLE", "seats": 8, "cargo_cases": 5, "vehicle_class": "Passenger Minivan", "daily_rate": 155.00, "agency": "Enterprise Plus", "is_common": False},
            {"model": "Sequoia Platinum", "seats": 8, "cargo_cases": 5, "vehicle_class": "Full-Size 3-Row SUV", "daily_rate": 195.00, "agency": "Avis Preferred", "is_common": False},
            {"model": "Grand Highlander Platinum", "seats": 8, "cargo_cases": 4, "vehicle_class": "Extended 3-Row SUV", "daily_rate": 170.00, "agency": "Hertz Gold Plus", "is_common": False},
            {"model": "Highlander Hybrid", "seats": 7, "cargo_cases": 3, "vehicle_class": "Mid-Size Hybrid SUV", "daily_rate": 150.00, "agency": "National", "is_common": False},
            {"model": "Tundra CrewMax", "seats": 5, "cargo_cases": 5, "vehicle_class": "Full-Size Crew Cab Truck", "daily_rate": 145.00, "agency": "Enterprise Plus", "is_common": False},
            {"model": "Camry XLE", "seats": 5, "cargo_cases": 2, "vehicle_class": "Mid-Size Executive Sedan", "daily_rate": 95.00, "agency": "Budget", "is_common": False},
        ],
    },
    # 8. Chrysler
    {
        "make": "Chrysler",
        "default_daily_rate": 170.00,
        "rate_range": "$120 - $200/day",
        "models": [
            {"model": "Pacifica Touring L", "seats": 7, "cargo_cases": 5, "vehicle_class": "Passenger Minivan", "daily_rate": 170.00, "agency": "Avis Preferred", "is_common": True},
            {"model": "Pacifica Limited", "seats": 7, "cargo_cases": 5, "vehicle_class": "Luxury Passenger Minivan", "daily_rate": 185.00, "agency": "National Emerald Club", "is_common": False},
            {"model": "Pacifica Hybrid Pinnacle", "seats": 7, "cargo_cases": 4, "vehicle_class": "Luxury Plug-In Hybrid Minivan", "daily_rate": 195.00, "agency": "Enterprise Plus", "is_common": False},
            {"model": "Voyager LX", "seats": 7, "cargo_cases": 4, "vehicle_class": "Fleet Minivan", "daily_rate": 145.00, "agency": "Budget", "is_common": False},
        ],
    },
    # 9. Tesla
    {
        "make": "Tesla",
        "default_daily_rate": 240.00,
        "rate_range": "$160 - $290/day",
        "models": [
            {"model": "Model X Plaid", "seats": 6, "cargo_cases": 3, "vehicle_class": "Electric Luxury SUV", "daily_rate": 290.00, "agency": "Hertz EV Fleet", "is_common": True},
            {"model": "Model X Long Range", "seats": 7, "cargo_cases": 3, "vehicle_class": "Electric Luxury SUV", "daily_rate": 260.00, "agency": "Hertz EV Fleet", "is_common": False},
            {"model": "Model Y Long Range 7-Seat", "seats": 7, "cargo_cases": 3, "vehicle_class": "Compact Electric 3-Row SUV", "daily_rate": 195.00, "agency": "Avis EV", "is_common": False},
            {"model": "Model S Plaid", "seats": 5, "cargo_cases": 2, "vehicle_class": "Electric High-Performance Sedan", "daily_rate": 240.00, "agency": "Sixt EV", "is_common": False},
            {"model": "Cybertruck Cyberbeast", "seats": 5, "cargo_cases": 5, "vehicle_class": "Electric Utility Truck", "daily_rate": 280.00, "agency": "Hertz EV Fleet", "is_common": False},
        ],
    },
    # 10. Audi
    {
        "make": "Audi",
        "default_daily_rate": 240.00,
        "rate_range": "$175 - $290/day",
        "models": [
            {"model": "Q7 Premium Plus", "seats": 7, "cargo_cases": 4, "vehicle_class": "Luxury 3-Row SUV", "daily_rate": 240.00, "agency": "Silvercar by Audi", "is_common": False},
            {"model": "Q8 e-tron", "seats": 5, "cargo_cases": 3, "vehicle_class": "Electric Luxury SUV", "daily_rate": 260.00, "agency": "Silvercar by Audi", "is_common": False},
            {"model": "A8 L Executive", "seats": 5, "cargo_cases": 2, "vehicle_class": "Executive Flagship Sedan", "daily_rate": 290.00, "agency": "National VIP", "is_common": False},
        ],
    },
    # 11. BMW
    {
        "make": "BMW",
        "default_daily_rate": 250.00,
        "rate_range": "$180 - $310/day",
        "models": [
            {"model": "X7 xDrive40i", "seats": 7, "cargo_cases": 4, "vehicle_class": "Full-Size Luxury SUV", "daily_rate": 270.00, "agency": "Sixt Luxury", "is_common": False},
            {"model": "X5 xDrive40i", "seats": 5, "cargo_cases": 3, "vehicle_class": "Mid-Size Luxury SUV", "daily_rate": 220.00, "agency": "Hertz Dream Cars", "is_common": False},
            {"model": "760i xDrive Sedan", "seats": 5, "cargo_cases": 2, "vehicle_class": "Executive Luxury Sedan", "daily_rate": 300.00, "agency": "Blacklane Executive", "is_common": False},
        ],
    },
    # 12. Lexus
    {
        "make": "Lexus",
        "default_daily_rate": 230.00,
        "rate_range": "$165 - $280/day",
        "models": [
            {"model": "LX 600 Ultra Luxury", "seats": 7, "cargo_cases": 4, "vehicle_class": "Full-Size Luxury SUV", "daily_rate": 275.00, "agency": "Avis President's Club", "is_common": False},
            {"model": "TX 350 Luxury", "seats": 7, "cargo_cases": 4, "vehicle_class": "Luxury 3-Row Crossover", "daily_rate": 210.00, "agency": "Hertz President's Circle", "is_common": False},
            {"model": "GX 550 Luxury", "seats": 7, "cargo_cases": 4, "vehicle_class": "Off-Road Luxury SUV", "daily_rate": 230.00, "agency": "National Emerald Club", "is_common": False},
        ],
    },
    # 13. Hyundai
    {
        "make": "Hyundai",
        "default_daily_rate": 150.00,
        "rate_range": "$105 - $180/day",
        "models": [
            {"model": "Palisade Calligraphy", "seats": 8, "cargo_cases": 5, "vehicle_class": "Full-Size 3-Row SUV", "daily_rate": 160.00, "agency": "Enterprise Plus", "is_common": False},
            {"model": "Santa Fe Calligraphy", "seats": 7, "cargo_cases": 3, "vehicle_class": "Mid-Size 3-Row SUV", "daily_rate": 140.00, "agency": "Avis Preferred", "is_common": False},
        ],
    },
    # 14. Kia
    {
        "make": "Kia",
        "default_daily_rate": 155.00,
        "rate_range": "$110 - $185/day",
        "models": [
            {"model": "Telluride SX Prestige", "seats": 8, "cargo_cases": 5, "vehicle_class": "Full-Size 3-Row SUV", "daily_rate": 165.00, "agency": "National Emerald Club", "is_common": False},
            {"model": "Carnival SX Prestige", "seats": 8, "cargo_cases": 6, "vehicle_class": "Multi-Purpose Passenger Vehicle", "daily_rate": 165.00, "agency": "Enterprise Plus", "is_common": False},
        ],
    },
    # 15. Honda
    {
        "make": "Honda",
        "default_daily_rate": 155.00,
        "rate_range": "$110 - $185/day",
        "models": [
            {"model": "Odyssey Elite", "seats": 8, "cargo_cases": 5, "vehicle_class": "Passenger Minivan", "daily_rate": 165.00, "agency": "National Emerald Club", "is_common": False},
            {"model": "Pilot Elite", "seats": 8, "cargo_cases": 4, "vehicle_class": "Mid-Size 3-Row SUV", "daily_rate": 160.00, "agency": "Avis Preferred", "is_common": False},
        ],
    },
    # 16. Jeep
    {
        "make": "Jeep",
        "default_daily_rate": 185.00,
        "rate_range": "$135 - $270/day",
        "models": [
            {"model": "Grand Wagoneer L", "seats": 8, "cargo_cases": 6, "vehicle_class": "Luxury Extended SUV", "daily_rate": 270.00, "agency": "Hertz President's Circle", "is_common": False},
            {"model": "Wagoneer Series III", "seats": 8, "cargo_cases": 5, "vehicle_class": "Full-Size SUV", "daily_rate": 225.00, "agency": "National Emerald Club", "is_common": False},
            {"model": "Grand Cherokee L", "seats": 7, "cargo_cases": 4, "vehicle_class": "Mid-Size 3-Row SUV", "daily_rate": 175.00, "agency": "Enterprise Plus", "is_common": False},
        ],
    },
    # 17. Nissan
    {
        "make": "Nissan",
        "default_daily_rate": 155.00,
        "rate_range": "$110 - $215/day",
        "models": [
            {"model": "Armada Platinum", "seats": 8, "cargo_cases": 5, "vehicle_class": "Full-Size 3-Row SUV", "daily_rate": 170.00, "agency": "Enterprise Plus", "is_common": False},
            {"model": "NV3500 HD Passenger", "seats": 12, "cargo_cases": 8, "vehicle_class": "12-Passenger Van", "daily_rate": 215.00, "agency": "Enterprise Commercial", "is_common": False},
        ],
    },
    # 18. Volvo
    {
        "make": "Volvo",
        "default_daily_rate": 230.00,
        "rate_range": "$160 - $260/day",
        "models": [
            {"model": "XC90 Recharge Plug-In", "seats": 7, "cargo_cases": 3, "vehicle_class": "Luxury 3-Row Hybrid SUV", "daily_rate": 240.00, "agency": "Hertz President's Circle", "is_common": False},
        ],
    },
    # 19. Rivian
    {
        "make": "Rivian",
        "default_daily_rate": 260.00,
        "rate_range": "$190 - $290/day",
        "models": [
            {"model": "R1S Adventure", "seats": 7, "cargo_cases": 4, "vehicle_class": "Electric 3-Row SUV", "daily_rate": 270.00, "agency": "Enterprise Plus", "is_common": False},
            {"model": "R1T Adventure", "seats": 5, "cargo_cases": 5, "vehicle_class": "Electric Utility Truck", "daily_rate": 250.00, "agency": "Enterprise Plus", "is_common": False},
        ],
    },
    # 20. Land Rover
    {
        "make": "Land Rover",
        "default_daily_rate": 280.00,
        "rate_range": "$200 - $350/day",
        "models": [
            {"model": "Range Rover LWB", "seats": 7, "cargo_cases": 4, "vehicle_class": "Ultra-Luxury Extended SUV", "daily_rate": 320.00, "agency": "Sixt Luxury", "is_common": False},
            {"model": "Defender 130", "seats": 8, "cargo_cases": 4, "vehicle_class": "Luxury 8-Seat Off-Road SUV", "daily_rate": 250.00, "agency": "Avis President's Club", "is_common": False},
        ],
    },
]

async def seed_vehicle_catalog_specs(conn):
    """Populates the vehicle_spec_catalog table with benchmark rates, models, and seating capacities."""
    logger.info("Seeding vehicle_spec_catalog table...")
    insert_sql = """
    INSERT INTO vehicle_spec_catalog (
        make, model, category, vehicle_class, seating_capacity,
        cargo_cases_capacity, default_daily_rate, rate_range,
        suggested_rates, is_common_model, preferred_agency, updated_at
    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, NOW())
    ON CONFLICT (make, model) DO UPDATE SET
        category = EXCLUDED.category,
        vehicle_class = EXCLUDED.vehicle_class,
        seating_capacity = EXCLUDED.seating_capacity,
        cargo_cases_capacity = EXCLUDED.cargo_cases_capacity,
        default_daily_rate = EXCLUDED.default_daily_rate,
        rate_range = EXCLUDED.rate_range,
        suggested_rates = EXCLUDED.suggested_rates,
        is_common_model = EXCLUDED.is_common_model,
        preferred_agency = EXCLUDED.preferred_agency,
        updated_at = NOW();
    """
    import json
    for brand in VEHICLE_CATALOG_DATA:
        make = brand["make"]
        def_rate = brand["default_daily_rate"]
        range_str = brand["rate_range"]
        suggested = [
            round(def_rate * 0.8),
            round(def_rate),
            round(def_rate * 1.15),
            round(def_rate * 1.3),
        ]
        for m in brand["models"]:
            await conn.execute(
                insert_sql,
                make,
                m["model"],
                f"{make} Fleet",
                m["vehicle_class"],
                int(m["seats"]),
                int(m["cargo_cases"]),
                float(m["daily_rate"]),
                range_str,
                json.dumps(suggested),
                bool(m.get("is_common", False)),
                m.get("agency", "National Emerald Club"),
            )
    logger.info("Seeded vehicle_spec_catalog specs successfully!")


async def setup_vehicle_library_schema():
    try:
        pool = get_pool()
    except Exception:
        await create_pool()
        pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(UPGRADE_SQL)
        # SEED_DATA_SQL removed: vehicle records must strictly come from actual Navan car bookings
        await seed_vehicle_catalog_specs(conn)
    logger.info("Vehicle Library Schema initialized and seeded successfully!")

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(setup_vehicle_library_schema())

