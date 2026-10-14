import asyncio
import logging
import os
import sys
from postgresql_db.database import get_pool, create_pool

logger = logging.getLogger(__name__)

UPGRADE_SQL = """
-- 1. Executive Profiles & Assigned EAs
CREATE TABLE IF NOT EXISTS executive_profiles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(255) NOT NULL,
    email VARCHAR(255) NOT NULL UNIQUE,
    title VARCHAR(255) NOT NULL,
    assigned_ea_name VARCHAR(255) NOT NULL DEFAULT 'Vanessa',
    assigned_ea_email VARCHAR(255) NOT NULL DEFAULT 'vanessa@zenatech.com',
    preferred_airlines VARCHAR(255) DEFAULT 'Air Canada, Delta, United',
    preferred_seat_class VARCHAR(100) DEFAULT 'Business / First (Row 1-3, Aisle)',
    preferred_hotel_chains VARCHAR(255) DEFAULT 'Marriott Bonvoy, Four Seasons, Ritz-Carlton',
    preferred_car_rental VARCHAR(255) DEFAULT 'Hertz President Circle (Full Size SUV / Premium)',
    home_time_zone VARCHAR(50) DEFAULT 'America/Toronto',
    notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_exec_profiles_email ON executive_profiles(email);

-- 2. Loyalty Programs & Frequent Flyer Numbers
CREATE TABLE IF NOT EXISTS loyalty_programs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    executive_id UUID REFERENCES executive_profiles(id) ON DELETE CASCADE,
    program_name VARCHAR(100) NOT NULL,
    account_number VARCHAR(100) NOT NULL,
    tier_status VARCHAR(100) NOT NULL,
    points_balance NUMERIC(12, 0) DEFAULT 0,
    perks_summary TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_loyalty_exec ON loyalty_programs(executive_id);

-- 3. Travel Bookings & Itineraries (Including Air Canada scraper sync)
CREATE TABLE IF NOT EXISTS travel_bookings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    traveler_name VARCHAR(255) NOT NULL,
    traveler_email VARCHAR(255) NOT NULL,
    booked_by_name VARCHAR(255) NOT NULL DEFAULT 'Vanessa',
    booked_by_role VARCHAR(100) DEFAULT 'Executive Assistant',
    booking_reference VARCHAR(100) NOT NULL,
    carrier_airline VARCHAR(100) NOT NULL DEFAULT 'Air Canada',
    flight_numbers VARCHAR(255) NOT NULL,
    hotel_name VARCHAR(255),
    car_rental_details VARCHAR(255),
    origin_city VARCHAR(100) NOT NULL,
    destination_city VARCHAR(100) NOT NULL,
    departure_date TIMESTAMP WITH TIME ZONE NOT NULL,
    return_date TIMESTAMP WITH TIME ZONE NOT NULL,
    seat_assignment VARCHAR(50) DEFAULT '1B (Business)',
    total_cost NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    currency VARCHAR(10) DEFAULT 'USD',
    booking_source VARCHAR(100) DEFAULT 'air_canada_scraper',
    status VARCHAR(50) DEFAULT 'confirmed',
    sync_status VARCHAR(50) DEFAULT 'synced_live',
    has_schedule_conflict BOOLEAN DEFAULT FALSE,
    conflict_details TEXT,
    time_zone_departure VARCHAR(50) DEFAULT 'America/Toronto',
    time_zone_destination VARCHAR(50) DEFAULT 'America/Los_Angeles',
    requires_drone_luggage BOOLEAN DEFAULT FALSE,
    pelican_case_tag VARCHAR(100),
    raw_scraped_data JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_travel_bookings_pnr ON travel_bookings(booking_reference);
CREATE INDEX IF NOT EXISTS idx_travel_bookings_dates ON travel_bookings(departure_date, return_date);

-- 4. Screen Scraper Logs (e.g. Vanessa Air Canada sync)
CREATE TABLE IF NOT EXISTS screen_scraper_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    carrier VARCHAR(100) NOT NULL DEFAULT 'Air Canada',
    booking_reference VARCHAR(100) NOT NULL,
    initiated_by VARCHAR(255) NOT NULL DEFAULT 'Vanessa',
    target_url VARCHAR(500),
    scrape_method VARCHAR(100) DEFAULT 'dom_screen_scrape',
    scraped_payload JSONB,
    status VARCHAR(50) DEFAULT 'success',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- 5. AI Chat Travel Planning Sessions
CREATE TABLE IF NOT EXISTS ai_travel_conversations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    assistant_name VARCHAR(255) NOT NULL DEFAULT 'Vanessa',
    executive_target VARCHAR(255) NOT NULL DEFAULT 'CEO (Michael Vance)',
    destination VARCHAR(255),
    start_date DATE,
    end_date DATE,
    budget_cap NUMERIC(10, 2) DEFAULT 5000.00,
    status VARCHAR(50) DEFAULT 'active',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ai_travel_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id UUID NOT NULL REFERENCES ai_travel_conversations(id) ON DELETE CASCADE,
    sender VARCHAR(50) NOT NULL, -- 'assistant' or 'bot'
    message_text TEXT NOT NULL,
    itinerary_payload JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ai_messages_conv ON ai_travel_messages(conversation_id);
"""

SEED_DATA_SQL = """
DO $$
DECLARE
    v_ceo_id UUID;
    v_sajjad_id UUID;
    v_jim_id UUID;
    v_simon_id UUID;
    v_phil_id UUID;
    v_linda_id UUID;
    v_conv_id UUID;
BEGIN
    -- Check if CEO profile already seeded
    IF NOT EXISTS (SELECT 1 FROM executive_profiles WHERE email = 'ceo@zenatech.com') THEN
        -- 1. Insert Executive Profiles
        INSERT INTO executive_profiles (
            name, email, title, assigned_ea_name, assigned_ea_email,
            preferred_airlines, preferred_seat_class, preferred_hotel_chains, preferred_car_rental, home_time_zone, notes
        ) VALUES (
            'CEO (Michael Vance)', 'ceo@zenatech.com', 'Chief Executive Officer',
            'Vanessa', 'vanessa@zenatech.com',
            'Air Canada, Delta Airlines', 'Business Class (Row 1-2, Aisle 1D or 2D)',
            'Four Seasons, Ritz-Carlton, Marriott Bonvoy Luxury', 'Hertz President Circle - Escalade / Tahoe SUV',
            'America/Toronto', 'Prefers direct morning departures. Strict non-smoking floors. High-floor corner suites.'
        ) RETURNING id INTO v_ceo_id;

        INSERT INTO executive_profiles (
            name, email, title, assigned_ea_name, assigned_ea_email,
            preferred_airlines, preferred_seat_class, preferred_hotel_chains, preferred_car_rental, home_time_zone, notes
        ) VALUES (
            'Sajjad', 'sajjad@zenatech.com', 'VP Engineering & Autonomous Systems',
            'Vanessa', 'vanessa@zenatech.com',
            'Air Canada, United Airlines', 'Premium Economy / Business (Window)',
            'Marriott Bonvoy, Westin', 'National Emerald Executive',
            'America/Toronto', 'Frequently travels with engineering laptop hardware and sensor test kits.'
        ) RETURNING id INTO v_sajjad_id;

        INSERT INTO executive_profiles (
            name, email, title, assigned_ea_name, assigned_ea_email,
            preferred_airlines, preferred_seat_class, preferred_hotel_chains, preferred_car_rental, home_time_zone, notes
        ) VALUES (
            'Jim', 'jim@zenatech.com', 'VP Operations & Infrastructure',
            'Pat', 'pat@zenatech.com',
            'Delta, Air Canada', 'Aisle Seat (Row 3-5)',
            'Hilton Honors, Hyatt Regency', 'Hertz Gold Plus',
            'America/Chicago', 'Oversees field stations, trade show booths, and equipment transit.'
        ) RETURNING id INTO v_jim_id;

        INSERT INTO executive_profiles (
            name, email, title, assigned_ea_name, assigned_ea_email,
            preferred_airlines, preferred_seat_class, preferred_hotel_chains, preferred_car_rental, home_time_zone, notes
        ) VALUES (
            'Simon', 'simon@zenatech.com', 'VP Corporate Development & Finance',
            'Vanessa', 'vanessa@zenatech.com',
            'Air Canada, British Airways', 'Business Class',
            'Marriott Bonvoy, Fairmont', 'Avis Preferred',
            'America/Toronto', 'Strict adherence to quarterly capital budgets and investor meetings.'
        ) RETURNING id INTO v_simon_id;

        INSERT INTO executive_profiles (
            name, email, title, assigned_ea_name, assigned_ea_email,
            preferred_airlines, preferred_seat_class, preferred_hotel_chains, preferred_car_rental, home_time_zone, notes
        ) VALUES (
            'Phil', 'phil@zenatech.com', 'Head of Drone Hardware & Production',
            'Pat', 'pat@zenatech.com',
            'United, Air Canada', 'Exit Row / Economy Plus',
            'Marriott Bonvoy, Courtyard', 'Enterprise Rent-A-Car (Cargo Van / SUV)',
            'America/Los_Angeles', 'Coordinates drone Pelican cases, customs ATA carnets, and battery transports.'
        ) RETURNING id INTO v_phil_id;

        INSERT INTO executive_profiles (
            name, email, title, assigned_ea_name, assigned_ea_email,
            preferred_airlines, preferred_seat_class, preferred_hotel_chains, preferred_car_rental, home_time_zone, notes
        ) VALUES (
            'Linda', 'linda@zenatech.com', 'VP Global Marketing & Events',
            'Pat', 'pat@zenatech.com',
            'Air Canada, American Airlines', 'Business Class',
            'Marriott Bonvoy, W Hotels', 'Hertz President Circle',
            'America/New_York', 'Leads trade show booths, VIP dinners, and international media expos.'
        ) RETURNING id INTO v_linda_id;

        -- 2. Insert Loyalty Programs
        INSERT INTO loyalty_programs (executive_id, program_name, account_number, tier_status, points_balance, perks_summary)
        VALUES
        (v_ceo_id, 'Air Canada Aeroplan', 'AC-9812-7401-MV', 'Super Elite 100K', 485000, 'Priority Maple Leaf Lounge, Concierge Service, Unlimited Complimentary Upgrades, 3x Free 32kg Checked Bags'),
        (v_ceo_id, 'Marriott Bonvoy', 'MB-7719-8204-CEO', 'Titanium Elite', 320000, '4 PM Late Checkout, Guaranteed Suite Night Awards, 75% Bonus Points'),
        (v_ceo_id, 'Hertz Gold Plus Rewards', 'HZ-PRES-00192', 'President Circle', 45000, 'Guaranteed Vehicle Upgrades, Skip Counter directly to vehicle, Dedicated customer phone line'),
        (v_sajjad_id, 'Air Canada Aeroplan', 'AC-4419-8802-SJ', '75K Select', 215000, 'Priority check-in, Maple Leaf lounge access, eUpgrades'),
        (v_jim_id, 'Delta SkyMiles', 'DL-3301-4992-JM', 'Diamond Medallion', 380000, 'SkyClub Executive Access, Global Upgrade Certificates, Clear Plus membership'),
        (v_simon_id, 'Air Canada Aeroplan', 'AC-5590-1123-SM', 'Super Elite 100K', 310000, 'Worldwide Star Alliance Gold lounges, Priority boarding zone 1');

        -- 3. Insert Travel Bookings (including 20-30 weekly traveler representation)
        INSERT INTO travel_bookings (
            traveler_name, traveler_email, booked_by_name, booked_by_role, booking_reference,
            carrier_airline, flight_numbers, hotel_name, car_rental_details,
            origin_city, destination_city, departure_date, return_date,
            seat_assignment, total_cost, currency, booking_source, status, sync_status,
            time_zone_departure, time_zone_destination, requires_drone_luggage, pelican_case_tag
        ) VALUES
        -- CEO Trip booked via Air Canada screen scrape by Vanessa
        ('Rachad Quintyne', 'rachad.quintyne@zenatech.com', 'Vanessa', 'Executive Assistant', 'AC-849205',
         'Air Canada', 'AC 185 (YYZ -> LAS) Direct', 'Bellagio Luxury Suite 208', 'Hertz President Circle - Suburban',
         'Toronto (YYZ)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '6 days',
         '2B (Business)', 1850.00, 'USD', 'air_canada_scraper', 'confirmed', 'synced_live',
         'America/Toronto', 'America/Los_Angeles', TRUE, 'PELICAN-AIR-COMBAT-01'),

        ('Alvin Tsang', 'alvin.tsang@zenatech.com', 'Vanessa', 'Executive Assistant', 'AC-849206',
         'Air Canada', 'AC 185 (YYZ -> LAS) Direct', 'Bellagio Luxury Suite 209', 'Hertz President Circle - Escalade',
         'Toronto (YYZ)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '6 days',
         '2C (Business)', 1850.00, 'USD', 'air_canada_scraper', 'confirmed', 'synced_live',
         'America/Toronto', 'America/Los_Angeles', TRUE, 'PELICAN-AIR-COMBAT-02'),

        ('CEO (Michael Vance)', 'ceo@zenatech.com', 'Vanessa', 'Executive Assistant to CEO', 'AC-849201',
         'Air Canada', 'AC 185 (YYZ -> LAS) Direct', 'Bellagio Luxury Suite 204', 'Hertz President Circle - Escalade',
         'Toronto (YYZ)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '6 days',
         '1D (Business)', 2450.00, 'USD', 'air_canada_scraper', 'confirmed', 'synced_live',
         'America/Toronto', 'America/Los_Angeles', FALSE, NULL),

        -- Sajjad (VP Engineering)
        ('Sajjad', 'sajjad@zenatech.com', 'Vanessa', 'Executive Assistant', 'AC-849202',
         'Air Canada', 'AC 185 (YYZ -> LAS) Direct', 'Bellagio Deluxe Twin 206', 'Shared Executive Van',
         'Toronto (YYZ)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '6 days',
         '2D (Business)', 1890.00, 'USD', 'ai_assistant', 'confirmed', 'synced_live',
         'America/Toronto', 'America/Los_Angeles', TRUE, 'PELICAN-AIR-COMBAT-01'),

        -- Jim (VP Operations)
        ('Jim', 'jim@zenatech.com', 'Pat', 'Central Travel Dept', 'DL-773190',
         'Delta Air Lines', 'DL 1042 (ORD -> LAS)', 'Bellagio Deluxe Twin 206', 'Hertz Full Size SUV',
         'Chicago (ORD)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '6 days',
         '3B (Comfort+)', 1120.00, 'USD', 'central_travel_dept', 'confirmed', 'synced_live',
         'America/Chicago', 'America/Los_Angeles', TRUE, 'ARENA-PITS-CRATE-01'),

        -- Simon (VP Finance)
        ('Simon', 'simon@zenatech.com', 'Vanessa', 'Executive Assistant', 'AC-849203',
         'Air Canada', 'AC 185 (YYZ -> LAS)', 'Bellagio Standard 210', 'Taxi / Rideshare Voucher',
         'Toronto (YYZ)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '5 days',
         '3A (Business)', 1850.00, 'USD', 'air_canada_scraper', 'confirmed', 'synced_live',
         'America/Toronto', 'America/Los_Angeles', FALSE, NULL),

        -- Phil (Drone Hardware)
        ('Phil', 'phil@zenatech.com', 'Pat', 'Central Travel Dept', 'UA-994102',
         'United Airlines', 'UA 412 (SFO -> LAS)', 'Excalibur Arena Hotel', 'Enterprise Cargo Van',
         'San Francisco (SFO)', 'Las Vegas (LAS)', NOW() + INTERVAL '1 day', NOW() + INTERVAL '7 days',
         '12C (Economy Plus)', 680.00, 'USD', 'central_travel_dept', 'confirmed', 'synced_live',
         'America/Los_Angeles', 'America/Los_Angeles', TRUE, 'LIPO-VAULT-HAZMAT-01'),

        -- Linda (Marketing & Events)
        ('Linda', 'linda@zenatech.com', 'Pat', 'Central Travel Dept', 'AC-849204',
         'Air Canada', 'AC 714 (LGA -> YYZ) / AC 185 (YYZ -> LAS)', 'W Las Vegas Studio Suite', 'Hertz Sedan',
         'New York (LGA)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '7 days',
         '2A (Business)', 1640.00, 'USD', 'air_canada_scraper', 'confirmed', 'synced_live',
         'America/New_York', 'America/Los_Angeles', FALSE, NULL),

        -- Central Travel Team & Engineering Crew (Weekly 20-30 scale batch)
        ('Alex Rivera (Lead Pilot)', 'alex.rivera@zenatech.com', 'Pat', 'Central Travel Dept', 'DL-881021',
         'Delta Air Lines', 'DL 1420 (JFK -> LAS)', 'Bellagio Twin 204', 'Shared Crew Van',
         'New York (JFK)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '7 days',
         '14A', 780.00, 'USD', 'central_travel_dept', 'confirmed', 'synced_live',
         'America/New_York', 'America/Los_Angeles', TRUE, 'PELICAN-AIR-COMBAT-01'),

        ('Elena Rostova (Avionics)', 'elena.rostova@zenatech.com', 'Pat', 'Central Travel Dept', 'DL-881022',
         'Delta Air Lines', 'DL 1420 (JFK -> LAS)', 'Bellagio Twin 206', 'Shared Crew Van',
         'New York (JFK)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '7 days',
         '14B', 780.00, 'USD', 'central_travel_dept', 'confirmed', 'synced_live',
         'America/New_York', 'America/Los_Angeles', TRUE, 'LIPO-VAULT-HAZMAT-01'),

        ('Tariq Al-Mansoor (Safety)', 'tariq.mansoor@zenatech.com', 'Pat', 'Central Travel Dept', 'UA-552011',
         'United Airlines', 'UA 884 (ORD -> LAS)', 'Bellagio Twin 206', 'Shared Crew Van',
         'Chicago (ORD)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '7 days',
         '16C', 640.00, 'USD', 'central_travel_dept', 'confirmed', 'synced_live',
         'America/Chicago', 'America/Los_Angeles', TRUE, 'ARENA-PITS-CRATE-01'),

        ('Samantha Drake (Tactician)', 'sam.drake@zenatech.com', 'Pat', 'Central Travel Dept', 'UA-552012',
         'United Airlines', 'UA 884 (ORD -> LAS)', 'Bellagio Room 210', 'Shared Crew Van',
         'Chicago (ORD)', 'Las Vegas (LAS)', NOW() + INTERVAL '2 days', NOW() + INTERVAL '7 days',
         '16D', 640.00, 'USD', 'central_travel_dept', 'confirmed', 'synced_live',
         'America/Chicago', 'America/Los_Angeles', FALSE, NULL),

        ('Kenji Sato (Telemetry)', 'kenji.sato@zenatech.com', 'Pat', 'Central Travel Dept', 'AC-849210',
         'Air Canada', 'AC 185 (YYZ -> LAS)', 'Hampton Inn Convention Center', 'Shared Crew Van',
         'Toronto (YYZ)', 'Las Vegas (LAS)', NOW() + INTERVAL '3 days', NOW() + INTERVAL '7 days',
         '18F', 810.00, 'USD', 'central_travel_dept', 'confirmed', 'synced_live',
         'America/Toronto', 'America/Los_Angeles', FALSE, NULL),

        ('David Miller (FPV Tech)', 'david.miller@zenatech.com', 'Pat', 'Central Travel Dept', 'AC-849211',
         'Air Canada', 'AC 185 (YYZ -> LAS)', 'Hampton Inn Convention Center', 'Shared Crew Van',
         'Toronto (YYZ)', 'Las Vegas (LAS)', NOW() + INTERVAL '3 days', NOW() + INTERVAL '7 days',
         '19A', 810.00, 'USD', 'central_travel_dept', 'confirmed', 'synced_live',
         'America/Toronto', 'America/Los_Angeles', FALSE, NULL),

        ('Maya Lin (Field Reporter)', 'maya.lin@zenatech.com', 'Pat', 'Central Travel Dept', 'DL-881023',
         'Delta Air Lines', 'DL 1420 (JFK -> LAS)', 'Hampton Inn Convention Center', 'Shared Crew Van',
         'New York (JFK)', 'Las Vegas (LAS)', NOW() + INTERVAL '3 days', NOW() + INTERVAL '7 days',
         '21C', 690.00, 'USD', 'central_travel_dept', 'confirmed', 'synced_live',
         'America/New_York', 'America/Los_Angeles', FALSE, NULL);

        -- 4. Screen Scraper Ingestion Log (Vanessa scraping Air Canada)
        INSERT INTO screen_scraper_logs (
            carrier, booking_reference, initiated_by, target_url, scrape_method, scraped_payload, status
        ) VALUES (
            'Air Canada', 'AC-849201', 'Vanessa', 'https://www.aircanada.com/my-bookings/AC-849201', 'dom_screen_scrape',
            '{
                "pnr": "AC-849201",
                "passenger": "Michael Vance",
                "loyalty_number": "AC-9812-7401-MV",
                "tier": "Super Elite 100K",
                "flights": [
                    {"flight": "AC 185", "from": "YYZ", "to": "LAS", "departure": "08:15 EST", "seat": "1D", "cabin": "Business"}
                ],
                "baggage_tags": ["AC-014992-01", "AC-014992-02"],
                "total_fare_cad": 3310.50,
                "total_fare_usd": 2450.00,
                "seat_perks": "Maple Leaf Lounge access, Priority Baggage, Signature Suite Dining"
            }'::jsonb,
            'success'
        );

        -- 5. Seed an active AI Travel Conversation between Vanessa and the AI Travel Agent
        INSERT INTO ai_travel_conversations (
            assistant_name, executive_target, destination, start_date, end_date, budget_cap, status
        ) VALUES (
            'Vanessa', 'CEO (Michael Vance)', 'Las Vegas, NV', CURRENT_DATE + INTERVAL '2 days', CURRENT_DATE + INTERVAL '6 days', 5000.00, 'active'
        ) RETURNING id INTO v_conv_id;

        INSERT INTO ai_travel_messages (conversation_id, sender, message_text, itinerary_payload)
        VALUES
        (v_conv_id, 'assistant', 'Vanessa: Plan CEO Michael Vance trip to Las Vegas for the International Drone Combat Expo. He prefers morning Air Canada business class direct flight, stays at Bellagio or Four Seasons near the Sphere, and needs a full-size SUV reserved with Hertz President Circle.', NULL),
        (v_conv_id, 'bot', 'I have analyzed Michael Vance''s VIP preferences, calendar, and real-time Air Canada schedules. 

✓ Super Elite 100K Aeroplan loyalty perks applied (Complimentary upgrade to Business Class, Maple Leaf Lounge & Concierge).
✓ No calendar conflicts found on Tuesday morning.
✓ Real-time budget impact: $3,850.00 against the $5,000.00 executive envelope.

Here are the selected premium options:',
        '{
            "recommended_flight": {
                "airline": "Air Canada",
                "flight_number": "AC 185",
                "departure": "08:15 AM YYZ (Toronto)",
                "arrival": "10:30 AM LAS (Las Vegas)",
                "duration": "5h 15m",
                "cabin": "Signature Class / Business (Row 1D)",
                "price": 2450.00,
                "aeroplan_points_earned": 3200
            },
            "recommended_hotel": {
                "hotel": "Bellagio Las Vegas - Fountain View Luxury Suite",
                "location": "Near Sphere & Arena Pavilion",
                "check_in": "Day 1 (2:00 PM)",
                "check_out": "Day 5 (12:00 PM)",
                "nightly_rate": 420.00,
                "total_cost": 1680.00,
                "bonvoy_tier": "Titanium Elite guaranteed late checkout"
            },
            "recommended_car": {
                "agency": "Hertz",
                "tier": "President''s Circle",
                "vehicle": "Cadillac Escalade / Lincoln Navigator (Full Size SUV)",
                "total_cost": 480.00
            },
            "conflict_check": {
                "status": "clear",
                "message": "CEO schedule is clear from Oct 27 08:00 through Oct 31 18:00"
            }
        }'::jsonb);
    END IF;
END $$;
"""

async def seed_all_executives_and_staff(conn):
    """Ensures all company executives, engineers, assistants, and operations personnel exist in PostgreSQL."""
    staff_members = [
        ("Michael Vance (CEO)", "ceo@zenatech.com", "Chief Executive Officer", "Vanessa", "vanessa@zenatech.com", "Air Canada, Delta", "Business Class (Row 1-2, Aisle)", "Four Seasons, Ritz-Carlton", "Hertz President's Circle Escalade SUV", "America/Toronto", "CEO corporate travel profile"),
        ("Vanessa (Executive Assistant)", "vanessa@zenatech.com", "Executive Assistant to CEO", "Vanessa", "vanessa@zenatech.com", "Air Canada, Delta", "Comfort+ / Business", "Marriott Bonvoy", "National Emerald Club", "America/Toronto", "Primary EA managing executive travel and itineraries"),
        ("Rachad Quintyne (Lead Architect)", "rachad.quintyne@zenatech.com", "Lead Architect & Principal Systems Engineer", "Vanessa", "vanessa@zenatech.com", "Air Canada, United", "Business / Premium Economy", "Marriott Bonvoy, Westin", "Hertz President's Circle - Suburban", "America/Toronto", "Lead Architect for enterprise platforms and drone fleet telemetry"),
        ("Alvin Tsang (Engineering Lead)", "alvin.tsang@zenatech.com", "Engineering Lead", "Vanessa", "vanessa@zenatech.com", "Air Canada, Delta", "Premium Economy", "Marriott Bonvoy", "Enterprise Plus", "America/Toronto", "Flight control systems and payload avionics lead"),
        ("Sajjad (VP Engineering)", "sajjad@zenatech.com", "VP Engineering & Autonomous Systems", "Vanessa", "vanessa@zenatech.com", "Air Canada, United Airlines", "Premium Economy / Business", "Marriott Bonvoy, Westin", "National Emerald Executive", "America/Toronto", "VP Engineering overseeing autonomous systems"),
        ("Jim (VP Operations)", "jim@zenatech.com", "VP Operations & Infrastructure", "Pat", "pat@zenatech.com", "Delta, Air Canada", "Aisle Seat (Row 3-5)", "Hilton Honors, Hyatt Regency", "Hertz Gold Plus", "America/Chicago", "Oversees field operations, test facilities, and ground logistics"),
        ("Simon (VP Hardware)", "simon@zenatech.com", "VP Corporate Development & Finance", "Vanessa", "vanessa@zenatech.com", "Air Canada, British Airways", "Business Class", "Marriott Bonvoy, Fairmont", "Avis Preferred", "America/Toronto", "Corporate development, finance, and capital allocations"),
        ("Phil (VP Flight Testing)", "phil@zenatech.com", "Head of Drone Hardware & Production", "Pat", "pat@zenatech.com", "United, Air Canada", "Exit Row / Economy Plus", "Marriott Bonvoy, Courtyard", "Enterprise Rent-A-Car (Cargo Van / SUV)", "America/Los_Angeles", "Flight testing director, customs ATA carnets, and battery transports"),
        ("Linda (VP Partnerships)", "linda@zenatech.com", "VP Global Marketing & Events", "Pat", "pat@zenatech.com", "Air Canada, American Airlines", "Business Class", "Marriott Bonvoy, W Hotels", "Hertz President Circle", "America/New_York", "Global marketing, partnerships, and media relations"),
        ("Marcus Vance (Ops Chauffeur)", "marcus@zenatech.com", "Operations Chauffeur & Logistics Lead", "Pat", "pat@zenatech.com", "Southwest, Delta", "Standard", "Holiday Inn Express", "Enterprise Commercial Van Fleet", "America/Toronto", "Lead operations chauffeur and equipment transport coordinator"),
        ("Pat (Operations)", "pat@zenatech.com", "Central Operations & Fleet Dispatch", "Pat", "pat@zenatech.com", "Delta, United", "Main Cabin", "Hilton Garden Inn", "National Emerald Club", "America/Chicago", "Central dispatch coordinator for vehicle transport and trip logistics"),
    ]

    sql = """
    INSERT INTO executive_profiles (
        name, email, title, assigned_ea_name, assigned_ea_email,
        preferred_airlines, preferred_seat_class, preferred_hotel_chains,
        preferred_car_rental, home_time_zone, notes, updated_at
    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, NOW())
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
        updated_at = NOW();
    """
    for m in staff_members:
        await conn.execute(sql, *m)
    logger.info("Seeded all company executive and staff profiles in PostgreSQL successfully!")


async def setup_executive_and_ai_schema():
    logger.info("Initializing Executive, AI Travel Planner & Air Canada Scraper Schema on PostgreSQL...")
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(UPGRADE_SQL)
        await conn.execute(SEED_DATA_SQL)
        await seed_all_executives_and_staff(conn)
    logger.info("Executive, AI Travel Planner & Scraper schema initialized successfully!")

if __name__ == "__main__":
    async def main():
        await create_pool()
        await setup_executive_and_ai_schema()
    asyncio.run(main())
