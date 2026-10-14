import asyncio
import os
import sys
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))
from postgresql_db.database import create_pool, close_pool, get_pool

async def setup():
    await create_pool()
    pool = get_pool()
    async with pool.acquire() as conn:
        print("Creating Travel Management schema tables...")
        await conn.execute("""
            -- 1. Travel Events
            CREATE TABLE IF NOT EXISTS travel_events (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                title VARCHAR(255) NOT NULL,
                event_type VARCHAR(100) NOT NULL,
                location VARCHAR(255) NOT NULL,
                venue VARCHAR(255),
                start_date VARCHAR(50) NOT NULL,
                end_date VARCHAR(50) NOT NULL,
                coordinator_name VARCHAR(255),
                coordinator_email VARCHAR(255),
                status VARCHAR(50) DEFAULT 'planning',
                description TEXT,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );

            -- 2. Event Attendees
            CREATE TABLE IF NOT EXISTS event_attendees (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                event_id UUID NOT NULL REFERENCES travel_events(id) ON DELETE CASCADE,
                user_id UUID REFERENCES users(id) ON DELETE SET NULL,
                attendee_name VARCHAR(255) NOT NULL,
                attendee_email VARCHAR(255) NOT NULL,
                role_in_event VARCHAR(100) NOT NULL,
                attendance_status VARCHAR(50) DEFAULT 'confirmed',
                flight_details TEXT,
                lodging_details TEXT,
                stipend_amount NUMERIC(12,2) DEFAULT 0,
                special_luggage_assigned TEXT,
                notes TEXT,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_attendees_event_id ON event_attendees(event_id);

            -- 3. Travel Budgets
            CREATE TABLE IF NOT EXISTS travel_budgets (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
                title VARCHAR(255) NOT NULL,
                department VARCHAR(100) NOT NULL,
                fiscal_year VARCHAR(50) NOT NULL,
                total_allocated NUMERIC(12,2) DEFAULT 0,
                total_spent NUMERIC(12,2) DEFAULT 0,
                currency VARCHAR(10) DEFAULT 'USD',
                status VARCHAR(50) DEFAULT 'draft',
                notes TEXT,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_budgets_event_id ON travel_budgets(event_id);

            -- 4. Budget Line Items
            CREATE TABLE IF NOT EXISTS budget_line_items (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                budget_id UUID NOT NULL REFERENCES travel_budgets(id) ON DELETE CASCADE,
                category VARCHAR(100) NOT NULL,
                description TEXT NOT NULL,
                estimated_amount NUMERIC(12,2) DEFAULT 0,
                actual_amount NUMERIC(12,2) DEFAULT 0,
                vendor VARCHAR(255),
                status VARCHAR(50) DEFAULT 'planned',
                receipt_url TEXT,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_line_items_budget_id ON budget_line_items(budget_id);

            -- 5. Traveler Stipends
            CREATE TABLE IF NOT EXISTS traveler_stipends (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
                user_id UUID REFERENCES users(id) ON DELETE SET NULL,
                recipient_name VARCHAR(255) NOT NULL,
                recipient_email VARCHAR(255) NOT NULL,
                daily_rate NUMERIC(10,2) DEFAULT 0,
                total_days INT DEFAULT 1,
                total_amount NUMERIC(12,2) DEFAULT 0,
                currency VARCHAR(10) DEFAULT 'USD',
                destination_tier VARCHAR(50) DEFAULT 'Tier 1',
                payment_method VARCHAR(50) DEFAULT 'Direct Deposit',
                status VARCHAR(50) DEFAULT 'pending',
                disbursed_at TIMESTAMP WITH TIME ZONE,
                notes TEXT,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_stipends_event_id ON traveler_stipends(event_id);

            -- 6. Special Coverage & Policies
            CREATE TABLE IF NOT EXISTS special_coverages (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
                policy_title VARCHAR(255) NOT NULL,
                coverage_type VARCHAR(100) NOT NULL,
                insurer_name VARCHAR(255) NOT NULL,
                policy_number VARCHAR(100) NOT NULL,
                coverage_limit NUMERIC(14,2) DEFAULT 0,
                deductible NUMERIC(12,2) DEFAULT 0,
                premium_paid NUMERIC(12,2) DEFAULT 0,
                currency VARCHAR(10) DEFAULT 'USD',
                start_date VARCHAR(50) NOT NULL,
                end_date VARCHAR(50) NOT NULL,
                status VARCHAR(50) DEFAULT 'active',
                emergency_claims_contact TEXT,
                policy_certificate_url TEXT,
                notes TEXT,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_coverages_event_id ON special_coverages(event_id);

            -- 7. Drone Combat Gear
            CREATE TABLE IF NOT EXISTS drone_combat_gear (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
                name VARCHAR(255) NOT NULL,
                gear_category VARCHAR(100) NOT NULL,
                model_sku VARCHAR(100),
                serial_number VARCHAR(100),
                quantity INT DEFAULT 1,
                combat_readiness_status VARCHAR(50) DEFAULT 'combat_ready',
                weight_kg NUMERIC(8,2) DEFAULT 0,
                is_hazmat_battery BOOLEAN DEFAULT FALSE,
                lipo_wh_rating NUMERIC(8,2) DEFAULT 0,
                assigned_pilot_or_custodian VARCHAR(255),
                luggage_manifest_id UUID,
                case_code VARCHAR(100),
                notes TEXT,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_drone_gear_event_id ON drone_combat_gear(event_id);

            -- 8. Special Luggage Manifests
            CREATE TABLE IF NOT EXISTS special_luggage_manifests (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
                case_code VARCHAR(100) NOT NULL,
                case_name VARCHAR(255) NOT NULL,
                luggage_classification VARCHAR(100) NOT NULL,
                carrier_airline VARCHAR(100),
                baggage_tag_number VARCHAR(100),
                tracking_number VARCHAR(100),
                dimensions_cm VARCHAR(100),
                gross_weight_kg NUMERIC(8,2) DEFAULT 0,
                max_airline_allowance_kg NUMERIC(8,2) DEFAULT 23,
                excess_baggage_fee NUMERIC(10,2) DEFAULT 0,
                iata_lipo_compliant BOOLEAN DEFAULT TRUE,
                carnet_customs_declaration VARCHAR(255),
                custodian_name VARCHAR(255) NOT NULL,
                custodian_email VARCHAR(255),
                status VARCHAR(50) DEFAULT 'packed',
                handling_instructions TEXT,
                item_count INT DEFAULT 1,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_luggage_event_id ON special_luggage_manifests(event_id);

            -- 9. Executive Profiles
            CREATE TABLE IF NOT EXISTS executive_profiles (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                name VARCHAR(255) NOT NULL,
                email VARCHAR(255) NOT NULL UNIQUE,
                title VARCHAR(255) NOT NULL,
                assigned_ea_name VARCHAR(255) NOT NULL,
                assigned_ea_email VARCHAR(255) NOT NULL,
                preferred_airlines TEXT,
                preferred_seat_class VARCHAR(100),
                preferred_hotel_chains TEXT,
                preferred_car_rental VARCHAR(100),
                home_time_zone VARCHAR(100),
                notes TEXT,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );

            -- 10. Loyalty Programs
            CREATE TABLE IF NOT EXISTS loyalty_programs (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                executive_id UUID NOT NULL REFERENCES executive_profiles(id) ON DELETE CASCADE,
                program_name VARCHAR(255) NOT NULL,
                account_number VARCHAR(100) NOT NULL,
                tier_status VARCHAR(100) NOT NULL,
                points_balance INT DEFAULT 0,
                perks_summary TEXT,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_loyalty_executive_id ON loyalty_programs(executive_id);

            -- 11. Travel Bookings
            CREATE TABLE IF NOT EXISTS travel_bookings (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                traveler_name VARCHAR(255) NOT NULL,
                traveler_email VARCHAR(255) NOT NULL,
                booked_by_name VARCHAR(255) NOT NULL,
                booked_by_role VARCHAR(100) NOT NULL,
                booking_reference VARCHAR(100) NOT NULL UNIQUE,
                carrier_airline VARCHAR(100) NOT NULL,
                flight_numbers VARCHAR(255) NOT NULL,
                hotel_name VARCHAR(255),
                car_rental_details TEXT,
                origin_city VARCHAR(100) NOT NULL,
                destination_city VARCHAR(100) NOT NULL,
                departure_date VARCHAR(50) NOT NULL,
                return_date VARCHAR(50) NOT NULL,
                seat_assignment VARCHAR(50),
                total_cost NUMERIC(12,2) DEFAULT 0,
                currency VARCHAR(10) DEFAULT 'USD',
                booking_source VARCHAR(100) DEFAULT 'EA Portal',
                status VARCHAR(50) DEFAULT 'Confirmed',
                sync_status VARCHAR(50) DEFAULT 'Live',
                has_schedule_conflict BOOLEAN DEFAULT FALSE,
                conflict_details TEXT,
                time_zone_departure VARCHAR(100) DEFAULT 'EST',
                time_zone_destination VARCHAR(100) DEFAULT 'PST',
                time_zone_diff_hours NUMERIC(5,2) DEFAULT 0,
                time_zone_diff_label VARCHAR(50),
                routing_tier VARCHAR(100) DEFAULT 'Executive EA',
                requires_drone_luggage BOOLEAN DEFAULT FALSE,
                pelican_case_tag VARCHAR(100),
                raw_scraped_data JSONB,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_bookings_ref ON travel_bookings(booking_reference);

            -- 12. Scraper Logs
            CREATE TABLE IF NOT EXISTS scraper_logs (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                carrier VARCHAR(100) NOT NULL,
                booking_reference VARCHAR(100) NOT NULL,
                initiated_by VARCHAR(255) NOT NULL,
                target_url TEXT,
                scrape_method VARCHAR(100) DEFAULT 'Air Canada HTML Parser',
                scraped_payload JSONB,
                status VARCHAR(50) DEFAULT 'Success',
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );

            -- 13. AI Travel Conversations
            CREATE TABLE IF NOT EXISTS ai_travel_conversations (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                assistant_name VARCHAR(255) NOT NULL,
                executive_target VARCHAR(255) NOT NULL,
                destination VARCHAR(255),
                start_date VARCHAR(50),
                end_date VARCHAR(50),
                budget_cap NUMERIC(12,2) DEFAULT 0,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );

            -- 14. AI Travel Messages
            CREATE TABLE IF NOT EXISTS ai_travel_messages (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                conversation_id UUID NOT NULL REFERENCES ai_travel_conversations(id) ON DELETE CASCADE,
                sender VARCHAR(50) NOT NULL,
                message_text TEXT NOT NULL,
                itinerary_payload JSONB,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_ai_messages_conv ON ai_travel_messages(conversation_id);
        """)

        # Check if seed data exists
        event_count = await conn.fetchval("SELECT count(*) FROM travel_events")
        if event_count == 0:
            print("Seeding initial Travel Management data...")

            # Seed Events
            ev1_id = await conn.fetchval("""
                INSERT INTO travel_events (title, event_type, location, venue, start_date, end_date, coordinator_name, coordinator_email, status, description)
                VALUES ('Global Tech Expo 2026', 'trade_show', 'Las Vegas, NV', 'Las Vegas Convention Center', '2026-11-10', '2026-11-15', 'Sarah Jenkins', 'sarah.jenkins@zenatech.com', 'confirmed', 'Annual enterprise tech conference showcasing next-generation AI and autonomous flight solutions.')
                RETURNING id
            """)
            ev2_id = await conn.fetchval("""
                INSERT INTO travel_events (title, event_type, location, venue, start_date, end_date, coordinator_name, coordinator_email, status, description)
                VALUES ('Desert Falcon Drone Combat Trials', 'drone_combat', 'Moab, UT', 'Desert Proving Grounds', '2026-11-20', '2026-11-24', 'Capt. Marcus Reed', 'marcus.reed@zenatech.com', 'confirmed', 'Autonomous tactical drone test series, flight obstacle course, and telemetry assessment.')
                RETURNING id
            """)
            ev3_id = await conn.fetchval("""
                INSERT INTO travel_events (title, event_type, location, venue, start_date, end_date, coordinator_name, coordinator_email, status, description)
                VALUES ('Zenatech Leadership Winter Summit', 'executive_summit', 'Banff, AB', 'Fairmont Banff Springs', '2026-12-05', '2026-12-09', 'Elena Rostova', 'elena.rostova@zenatech.com', 'planning', 'Q4 Executive strategy alignment and 2027 fiscal planning summit.')
                RETURNING id
            """)

            # Seed Attendees for ev1 and ev2
            await conn.execute("""
                INSERT INTO event_attendees (event_id, attendee_name, attendee_email, role_in_event, attendance_status, flight_details, lodging_details, stipend_amount, special_luggage_assigned, notes)
                VALUES
                ($1, 'Alvin Tsang', 'alvin.tsang@zenatech.com', 'Technical Lead', 'confirmed', 'AC 1845 YYZ-LAS', 'Venetian Resort Tower Room', 450.00, 'PELICAN-01', 'Bringing primary diagnostic rig'),
                ($1, 'Michael Vance', 'michael.vance@zenatech.com', 'Keynote Speaker / CEO', 'confirmed', 'AC 1845 YYZ-LAS (Business)', 'Venetian Executive Suite', 750.00, NULL, 'VIP arrival escort requested'),
                ($2, 'Capt. Marcus Reed', 'marcus.reed@zenatech.com', 'Lead Flight Commander', 'confirmed', 'UA 204 Salt Lake City + 4x4 Ground Transport', 'Moab Field Camp Lodge', 600.00, 'PELICAN-02, PELICAN-03', 'Radio license verification confirmed'),
                ($2, 'Elena Rostova', 'elena.rostova@zenatech.com', 'Avionics Engineer', 'confirmed', 'UA 204 Salt Lake City', 'Moab Field Camp Lodge', 500.00, 'BATTERY-CRATE-01', 'LiPo battery transport escort')
            """, ev1_id, ev2_id)

            # Seed Budgets
            b1_id = await conn.fetchval("""
                INSERT INTO travel_budgets (event_id, title, department, fiscal_year, total_allocated, total_spent, currency, status, notes)
                VALUES ($1, 'Global Tech Expo 2026 Delegation Budget', 'Enterprise Engineering', '2026', 45000.00, 18500.00, 'USD', 'approved', 'Allocated for executive and core tech engineering team')
                RETURNING id
            """, ev1_id)
            b2_id = await conn.fetchval("""
                INSERT INTO travel_budgets (event_id, title, department, fiscal_year, total_allocated, total_spent, currency, status, notes)
                VALUES ($1, 'Drone Combat Field Trials Budget', 'Aviation & Robotics', '2026', 32000.00, 12450.00, 'USD', 'approved', 'Includes hazardous battery freight, site fees, and spare carbon fiber props')
                RETURNING id
            """, ev2_id)

            # Seed Line Items
            await conn.execute("""
                INSERT INTO budget_line_items (budget_id, category, description, estimated_amount, actual_amount, vendor, status, receipt_url)
                VALUES
                ($1, 'Flights', 'Round-trip Air Canada Business and Economy flights', 15000.00, 12400.00, 'Air Canada', 'paid', NULL),
                ($1, 'Lodging', 'Venetian Hotel 5 nights group reservation', 12000.00, 6100.00, 'Venetian Resorts', 'committed', NULL),
                ($1, 'User Stipends', 'Per-diem meals and transit stipends for 6 delegates', 4500.00, 0.00, 'Zenatech Payroll', 'planned', NULL),
                ($2, 'Special Luggage & Freight', 'Air freight for tactical drone pelican crates', 6500.00, 5200.00, 'FedEx Cargo Aviation', 'paid', NULL),
                ($2, 'Play-Fight Equipment & Parts', 'Spare rotors, LiPo 6S batteries, telemetry radios', 8000.00, 7250.00, 'Zenatech Avionics Supply', 'paid', NULL)
            """, b1_id, b2_id)

            # Seed Stipends
            await conn.execute("""
                INSERT INTO traveler_stipends (event_id, recipient_name, recipient_email, daily_rate, total_days, total_amount, currency, destination_tier, payment_method, status, disbursed_at, notes)
                VALUES
                ($1, 'Alvin Tsang', 'alvin.tsang@zenatech.com', 90.00, 5, 450.00, 'USD', 'Tier 1 - Major Metro', 'Direct Deposit', 'disbursed', now(), 'Pre-trip advance approved'),
                ($1, 'Sarah Jenkins', 'sarah.jenkins@zenatech.com', 90.00, 5, 450.00, 'USD', 'Tier 1 - Major Metro', 'Direct Deposit', 'approved', NULL, 'Pending disbursement schedule'),
                ($2, 'Capt. Marcus Reed', 'marcus.reed@zenatech.com', 120.00, 5, 600.00, 'USD', 'Tier 2 - Remote Field', 'Corporate Card', 'disbursed', now(), 'Field operations rate')
            """, ev1_id, ev2_id)

            # Seed Special Coverages
            await conn.execute("""
                INSERT INTO special_coverages (event_id, policy_title, coverage_type, insurer_name, policy_number, coverage_limit, deductible, premium_paid, currency, start_date, end_date, status, emergency_claims_contact, notes)
                VALUES
                ($1, 'Global Executive Travel & Emergency Evacuation', 'International Medical & Evac', 'Allianz Global Assistance', 'ALZ-9948201', 1000000.00, 250.00, 1850.00, 'USD', '2026-11-08', '2026-11-17', 'active', '+1-800-555-9011 (24/7 Global Hotline)', 'Covers all delegation members and emergency medical extraction'),
                ($2, 'Tactical UAV Experimental Flight Liability', 'Aviation Hull & Third-Party Liability', 'Chubb Aerospace Underwriters', 'CHB-DRONE-4412', 5000000.00, 5000.00, 4200.00, 'USD', '2026-11-18', '2026-11-26', 'active', '+1-888-248-2233', 'Special field trials rider for drone aerial collision and ground damage')
            """, ev1_id, ev2_id)

            # Seed Drone Combat Gear
            await conn.execute("""
                INSERT INTO drone_combat_gear (event_id, name, gear_category, model_sku, serial_number, quantity, combat_readiness_status, weight_kg, is_hazmat_battery, lipo_wh_rating, assigned_pilot_or_custodian, case_code, notes)
                VALUES
                ($1, 'Falcon-X Tactical Interceptor Drone', 'Autonomous Airframe', 'ZENA-FX-04', 'SN-FX04-88912', 2, 'combat_ready', 4.50, FALSE, 0.00, 'Capt. Marcus Reed', 'PELICAN-01', 'Equipped with visual tracking and lidar gimbal'),
                ($1, 'Titan 6S High-C LiPo Flight Battery Pack', 'Power & Batteries', 'BATT-6S-8500', 'BAT-6S-00192', 6, 'combat_ready', 8.20, TRUE, 188.70, 'Elena Rostova', 'BATTERY-CRATE-01', 'IATA compliant fireproof containment case with pressure relief valve'),
                ($1, 'Long-Range UHF Telemetry Ground Station', 'Radio & Ground Control', 'GCS-UHF-900', 'GCS-900-2201', 1, 'combat_ready', 6.00, FALSE, 0.00, 'Alvin Tsang', 'PELICAN-02', 'Dual antenna diversity array with ruggedized field laptop')
            """, ev2_id)

            # Seed Special Luggage
            await conn.execute("""
                INSERT INTO special_luggage_manifests (event_id, case_code, case_name, luggage_classification, carrier_airline, baggage_tag_number, tracking_number, dimensions_cm, gross_weight_kg, max_airline_allowance_kg, excess_baggage_fee, iata_lipo_compliant, carnet_customs_declaration, custodian_name, custodian_email, status, handling_instructions, item_count)
                VALUES
                ($1, 'PELICAN-01', 'Pelican Air 1615 Avionics Case', 'Critical Avionics / Fragile', 'Air Canada', 'AC-889120', 'TRK-99014522', '76 x 48 x 32', 21.50, 23.00, 0.00, TRUE, 'ATA-CARNET-CA-99812', 'Alvin Tsang', 'alvin.tsang@zenatech.com', 'delivered_at_venue', 'Do not drop; keep upright; climate controlled compartment only', 3),
                ($2, 'BATTERY-CRATE-01', 'Zarges Hazardous Battery Flight Crate', 'Class 9 Dangerous Goods (Li-Ion)', 'FedEx Aviation', 'FX-DG-11294', 'FX-900148821', '60 x 40 x 30', 14.80, 20.00, 150.00, TRUE, 'CARNET-HAZMAT-092', 'Elena Rostova', 'elena.rostova@zenatech.com', 'in_transit', 'Must accompany certified LiPo dangerous goods shipper declaration', 6)
            """, ev1_id, ev2_id)

            # Seed Executive Profiles & Loyalty Programs
            exec1_id = await conn.fetchval("""
                INSERT INTO executive_profiles (name, email, title, assigned_ea_name, assigned_ea_email, preferred_airlines, preferred_seat_class, preferred_hotel_chains, preferred_car_rental, home_time_zone, notes)
                VALUES ('Michael Vance', 'michael.vance@zenatech.com', 'Chief Executive Officer', 'Vanessa Sterling', 'vanessa.sterling@zenatech.com', 'Air Canada, United Airlines, Emirates', 'Business / First', 'Four Seasons, Ritz-Carlton, Fairmont', 'Hertz President Circle', 'America/Toronto', 'Strict preference for forward aisle seats; requires car rental pre-delivered to FBO')
                RETURNING id
            """)
            exec2_id = await conn.fetchval("""
                INSERT INTO executive_profiles (name, email, title, assigned_ea_name, assigned_ea_email, preferred_airlines, preferred_seat_class, preferred_hotel_chains, preferred_car_rental, home_time_zone, notes)
                VALUES ('Dr. Aris Thorne', 'aris.thorne@zenatech.com', 'Chief Technology Officer', 'David Lin', 'david.lin@zenatech.com', 'Air Canada, Lufthansa, Delta', 'Business', 'Marriott Bonvoy Luxury, Hyatt Regency', 'National Executive Elite', 'America/New_York', 'Prefers quiet floor rooms away from elevators')
                RETURNING id
            """)

            await conn.execute("""
                INSERT INTO loyalty_programs (executive_id, program_name, account_number, tier_status, points_balance, perks_summary)
                VALUES
                ($1, 'Air Canada Aeroplan', 'AC-Super75-99120', 'Super Elite 100K', 428500, 'Unlimited Maple Leaf Lounge, concierge service, complimentary upgrades'),
                ($1, 'Marriott Bonvoy', 'MB-Titanium-40192', 'Titanium Elite', 845000, '48-hour room guarantee, suite night awards, executive lounge access'),
                ($2, 'United MileagePlus', 'UA-1K-77291', 'Premier 1K', 215000, 'Pre-boarding, clear membership, plus points for upgrades')
            """, exec1_id, exec2_id)

            # Seed Travel Bookings (20+ travelers weekly matrix)
            await conn.execute("""
                INSERT INTO travel_bookings (traveler_name, traveler_email, booked_by_name, booked_by_role, booking_reference, carrier_airline, flight_numbers, hotel_name, car_rental_details, origin_city, destination_city, departure_date, return_date, seat_assignment, total_cost, currency, booking_source, status, sync_status, has_schedule_conflict, conflict_details, time_zone_departure, time_zone_destination, time_zone_diff_hours, time_zone_diff_label, routing_tier, requires_drone_luggage, pelican_case_tag)
                VALUES
                ('Michael Vance', 'michael.vance@zenatech.com', 'Vanessa Sterling', 'Executive Assistant', 'AC-908144', 'Air Canada', 'AC 1845 / AC 1846', 'Venetian Resort Las Vegas', 'Hertz Tesla Model S', 'Toronto (YYZ)', 'Las Vegas (LAS)', '2026-11-10', '2026-11-15', '1A (Business)', 2850.00, 'USD', 'Air Canada Scraper Sync', 'Confirmed', 'Live', FALSE, NULL, 'EST', 'PST', -3.0, '3h behind', 'Executive EA', FALSE, NULL),
                ('Alvin Tsang', 'alvin.tsang@zenatech.com', 'Alvin Tsang', 'Process Automation Lead', 'AC-881902', 'Air Canada', 'AC 792 / AC 793', 'Fairmont Banff Springs', 'Enterprise SUV', 'Toronto (YYZ)', 'Calgary (YYC)', '2026-11-12', '2026-11-16', '12C (Preferred)', 1120.00, 'USD', 'Direct Portal', 'Confirmed', 'Live', FALSE, NULL, 'EST', 'MST', -2.0, '2h behind', 'Central Travel Dept', TRUE, 'PELICAN-01'),
                ('Dr. Aris Thorne', 'aris.thorne@zenatech.com', 'David Lin', 'Executive Assistant', 'UA-554109', 'United Airlines', 'UA 441 / UA 442', 'Moab Field Camp Lodge', 'Hertz 4x4 Jeep Rubicon', 'New York (JFK)', 'Salt Lake City (SLC)', '2026-11-20', '2026-11-24', '2B (First)', 3200.00, 'USD', 'United Corporate Direct', 'Confirmed', 'Live', FALSE, NULL, 'EST', 'MST', -2.0, '2h behind', 'Executive EA', TRUE, 'PELICAN-02'),
                ('Capt. Marcus Reed', 'marcus.reed@zenatech.com', 'Central Travel Admin', 'Travel Dept Lead', 'DL-332918', 'Delta Air Lines', 'DL 1204 / DL 1205', 'Desert Vista Inn', 'National Truck', 'Dallas (DFW)', 'Moab (CNY)', '2026-11-20', '2026-11-24', '14A (Comfort+)', 890.00, 'USD', 'Amex GBT', 'Confirmed', 'Live', FALSE, NULL, 'CST', 'MST', -1.0, '1h behind', 'Trade Shows & Gear', TRUE, 'PELICAN-03'),
                ('Elena Rostova', 'elena.rostova@zenatech.com', 'Central Travel Admin', 'Travel Dept Lead', 'DL-332919', 'Delta Air Lines', 'DL 1204 / DL 1205', 'Desert Vista Inn', NULL, 'Dallas (DFW)', 'Moab (CNY)', '2026-11-20', '2026-11-24', '14B (Comfort+)', 890.00, 'USD', 'Amex GBT', 'Confirmed', 'Live', FALSE, NULL, 'CST', 'MST', -1.0, '1h behind', 'Trade Shows & Gear', TRUE, 'BATTERY-CRATE-01'),
                ('Sarah Jenkins', 'sarah.jenkins@zenatech.com', 'Central Travel Admin', 'Travel Dept Lead', 'AC-441829', 'Air Canada', 'AC 1845 / AC 1846', 'Venetian Resort Las Vegas', NULL, 'Toronto (YYZ)', 'Las Vegas (LAS)', '2026-11-10', '2026-11-15', '16D (Economy)', 680.00, 'USD', 'Direct Portal', 'Confirmed', 'Live', FALSE, NULL, 'EST', 'PST', -3.0, '3h behind', 'Central Travel Dept', FALSE, NULL),
                ('James Kowalski', 'james.kowalski@zenatech.com', 'Central Travel Admin', 'Travel Dept Lead', 'WS-771822', 'WestJet', 'WS 140 / WS 141', 'Hyatt Regency Vancouver', 'Budget Sedan', 'Calgary (YYC)', 'Vancouver (YVR)', '2026-11-14', '2026-11-17', '8F', 450.00, 'USD', 'Direct Portal', 'Confirmed', 'Live', FALSE, NULL, 'MST', 'PST', -1.0, '1h behind', 'Central Travel Dept', FALSE, NULL),
                ('Rachel Green', 'rachel.green@zenatech.com', 'Central Travel Admin', 'Travel Dept Lead', 'AA-991024', 'American Airlines', 'AA 2201 / AA 2202', 'Omni Austin Hotel', 'Avis Sedan', 'Chicago (ORD)', 'Austin (AUS)', '2026-11-15', '2026-11-18', '11C', 540.00, 'USD', 'Direct Portal', 'Confirmed', 'Live', FALSE, NULL, 'CST', 'CST', 0.0, 'Same timezone', 'Central Travel Dept', FALSE, NULL)
            """)

            # Seed Scraper Log
            await conn.execute("""
                INSERT INTO scraper_logs (carrier, booking_reference, initiated_by, target_url, scrape_method, status)
                VALUES ('Air Canada', 'AC-908144', 'Vanessa Sterling (EA)', 'https://www.aircanada.com/en-ca/view-booking?ref=AC-908144', 'Air Canada HTML Parser', 'Success')
            """)

            print("Travel Management data seeding completed!")

async def main():
    await setup()
    await close_pool()

if __name__ == "__main__":
    asyncio.run(main())
