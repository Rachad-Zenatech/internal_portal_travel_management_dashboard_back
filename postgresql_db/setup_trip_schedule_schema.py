import asyncio
import logging
import os
import sys
from postgresql_db.database import get_pool, create_pool

logger = logging.getLogger(__name__)

UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS event_schedule_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id UUID NOT NULL REFERENCES travel_events(id) ON DELETE CASCADE,
    schedule_date DATE NOT NULL,
    start_time VARCHAR(20) NOT NULL,
    end_time VARCHAR(20),
    title VARCHAR(255) NOT NULL,
    activity_type VARCHAR(50) DEFAULT 'meeting',
    meeting_spot VARCHAR(255) NOT NULL,
    meeting_spot_instructions TEXT,
    assigned_vehicle_name VARCHAR(100),
    target_audience VARCHAR(100) DEFAULT 'All Attendees',
    coordinator_name VARCHAR(100) DEFAULT 'Captain Marcus Vance',
    notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_event_schedule_event_date ON event_schedule_items(event_id, schedule_date);
"""

SEED_DATA_SQL = """
DO $$
DECLARE
    v_event_id UUID;
BEGIN
    SELECT id INTO v_event_id FROM travel_events WHERE title ILIKE '%drone%' LIMIT 1;
    IF v_event_id IS NULL THEN
        SELECT id INTO v_event_id FROM travel_events LIMIT 1;
    END IF;

    IF v_event_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM event_schedule_items WHERE event_id = v_event_id) THEN
        -- 1. Today's Morning Gathering & Shuttle
        INSERT INTO event_schedule_items (
            event_id, schedule_date, start_time, end_time, title, activity_type,
            meeting_spot, meeting_spot_instructions, assigned_vehicle_name, target_audience, coordinator_name, notes
        ) VALUES (
            v_event_id, CURRENT_DATE, '08:00 AM', '08:45 AM',
            'Morning Team Briefing & Ground Transport Departure', 'transport',
            'Bellagio Hotel Main Lobby (Grand Chandelier)',
            'Assemble near concierge desk. Mercedes Sprinter Shuttle #1 and Chevy Suburban #2 parked outside at Bay 3.',
            'Mercedes-Benz Sprinter 2500 & Suburban', 'All Attendees', 'Vanessa & Marcus Vance',
            'Ensure all LiPo battery bags and Pelican cases are tagged before loading.'
        );

        -- 2. Today's Arena Pit Setup
        INSERT INTO event_schedule_items (
            event_id, schedule_date, start_time, end_time, title, activity_type,
            meeting_spot, meeting_spot_instructions, assigned_vehicle_name, target_audience, coordinator_name, notes
        ) VALUES (
            v_event_id, CURRENT_DATE, '09:30 AM', '12:00 PM',
            'Drone Combat Arena Check-in & Frequency Scan', 'flight_test',
            'Sphere Expo Arena - South Gate / Pit Bay 4',
            'Report to Pit Officer Tariq. Present telemetry frequencies for official 5.8GHz spectrum licensing.',
            'Ford Transit 350-HD', 'Flight Crew & Engineers', 'Alex Rivera & Tariq',
            'Mandatory Kevlar safety goggles required inside the dogfight net enclosure.'
        );

        -- 3. Today's VIP Executive Luncheon
        INSERT INTO event_schedule_items (
            event_id, schedule_date, start_time, end_time, title, activity_type,
            meeting_spot, meeting_spot_instructions, assigned_vehicle_name, target_audience, coordinator_name, notes
        ) VALUES (
            v_event_id, CURRENT_DATE, '01:00 PM', '02:30 PM',
            'Executive Investor Luncheon & Autonomous Demo', 'meeting',
            'Spago by Wolfgang Puck (Bellagio Overlook)',
            'Private dining terrace. Chauffeur pickup at VIP Valet.',
            'Cadillac Escalade Platinum ESV', 'CEO & Executive Leadership', 'Vanessa (EA)',
            'Michael Vance hosting defense partner delegates.'
        );

        -- 4. Today's Exhibition Dogfight Match
        INSERT INTO event_schedule_items (
            event_id, schedule_date, start_time, end_time, title, activity_type,
            meeting_spot, meeting_spot_instructions, assigned_vehicle_name, target_audience, coordinator_name, notes
        ) VALUES (
            v_event_id, CURRENT_DATE, '04:00 PM', '06:00 PM',
            'Live Tournament Play-Fight: Round 1 Dogfights', 'dogfight',
            'Main Arena Dogfight Pavilion (Center Net)',
            'Pilot station alpha. Alex Rivera & Samantha Drake piloting Zenatech Falcon-X combat drones.',
            'Mercedes-Benz Sprinter 2500', 'All Attendees & Spectators', 'Captain Marcus Vance',
            'Live stream recording on YouTube and company portal.'
        );

        -- 5. Tomorrow's Early Telemetry Calibration
        INSERT INTO event_schedule_items (
            event_id, schedule_date, start_time, end_time, title, activity_type,
            meeting_spot, meeting_spot_instructions, assigned_vehicle_name, target_audience, coordinator_name, notes
        ) VALUES (
            v_event_id, CURRENT_DATE + INTERVAL '1 day', '08:30 AM', '10:00 AM',
            'Avionics Diagnostic & Sensor Calibration', 'flight_test',
            'Sphere Arena West Tech Paddock - Bench 12',
            'Elena Rostova leading battery health analysis and antenna gain calibration.',
            'Ford Transit 350-HD', 'Avionics & Telemetry Crew', 'Elena Rostova',
            'Bring backup flight controllers and spare carbon fiber props.'
        );

        -- 6. Tomorrow's Afternoon Dogfight Finals
        INSERT INTO event_schedule_items (
            event_id, schedule_date, start_time, end_time, title, activity_type,
            meeting_spot, meeting_spot_instructions, assigned_vehicle_name, target_audience, coordinator_name, notes
        ) VALUES (
            v_event_id, CURRENT_DATE + INTERVAL '1 day', '02:00 PM', '05:00 PM',
            'Championship Finals: High-Speed Aerial Combat', 'dogfight',
            'Main Arena Dome - Flight Cage 1',
            'Competitors arrive 30 mins prior to heat 1. VIP seating in Box 204.',
            'Chevy Suburban & Sprinter Shuttle', 'All Attendees', 'Captain Marcus Vance',
            'Trophy ceremony and prize distribution immediately following.'
        );

        -- 7. Tomorrow's Celebration Dinner
        INSERT INTO event_schedule_items (
            event_id, schedule_date, start_time, end_time, title, activity_type,
            meeting_spot, meeting_spot_instructions, assigned_vehicle_name, target_audience, coordinator_name, notes
        ) VALUES (
            v_event_id, CURRENT_DATE + INTERVAL '1 day', '07:30 PM', '10:00 PM',
            'Zenatech Team Celebration Dinner & Wrap-up', 'dinner',
            'CUT by Wolfgang Puck - Venetian Grand Canal',
            'Shuttle departure from Bellagio North Entrance at 07:00 PM sharp.',
            'Cadillac Escalade ESV & Sprinter Shuttle', 'All Attendees', 'Vanessa & Michael Vance',
            'Company-hosted celebration for flight team and executive delegates.'
        );
    END IF;
END $$;
"""


async def setup_trip_schedule_schema():
    try:
        pool = get_pool()
    except Exception:
        logger.info("Initializing pool for trip schedule schema setup...")
        pool = await create_pool()

    async with pool.acquire() as conn:
        logger.info("Creating event_schedule_items table...")
        await conn.execute(UPGRADE_SQL)
        logger.info("Seeding initial schedule items and meeting spots...")
        await conn.execute(SEED_DATA_SQL)
        logger.info("Trip Schedule and Meeting Spots schema initialized successfully!")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(setup_trip_schedule_schema())
