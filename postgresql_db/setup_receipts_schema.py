"""
PostgreSQL Schema Migration and Seed Data for Travel Receipts with AI Extraction.
Creates the `travel_receipts` table and seeds realistic receipts for active events.
"""
import logging
from postgresql_db.database import get_conn

logger = logging.getLogger(__name__)

CREATE_TRAVEL_RECEIPTS_TABLE = """
CREATE TABLE IF NOT EXISTS travel_receipts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id UUID REFERENCES travel_events(id) ON DELETE SET NULL,
    user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    user_email VARCHAR(255) NOT NULL,
    user_name VARCHAR(255) NOT NULL,
    receipt_number VARCHAR(100),
    merchant_name VARCHAR(255) NOT NULL,
    transaction_date DATE NOT NULL DEFAULT CURRENT_DATE,
    total_amount NUMERIC(12, 2) NOT NULL,
    tax_amount NUMERIC(12, 2) DEFAULT 0.0,
    tip_amount NUMERIC(12, 2) DEFAULT 0.0,
    currency VARCHAR(10) DEFAULT 'USD',
    expense_category VARCHAR(100) NOT NULL DEFAULT 'other',
    payment_method VARCHAR(100) DEFAULT 'Corporate Card',
    line_items JSONB DEFAULT '[]'::jsonb,
    raw_extracted_text TEXT,
    extraction_confidence NUMERIC(5, 2) DEFAULT 95.0,
    extraction_metadata JSONB DEFAULT '{}'::jsonb,
    file_name VARCHAR(255),
    file_type VARCHAR(100),
    file_size_bytes BIGINT DEFAULT 0,
    file_data TEXT,
    status VARCHAR(50) DEFAULT 'pending_approval',
    notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_travel_receipts_event ON travel_receipts(event_id);
CREATE INDEX IF NOT EXISTS idx_travel_receipts_user_email ON travel_receipts(LOWER(user_email));
CREATE INDEX IF NOT EXISTS idx_travel_receipts_status ON travel_receipts(status);
CREATE INDEX IF NOT EXISTS idx_travel_receipts_date ON travel_receipts(transaction_date DESC);
CREATE INDEX IF NOT EXISTS idx_travel_receipts_category ON travel_receipts(expense_category);
"""

SAMPLE_RECEIPTS = [
    {
        "id": "11111111-2222-3333-4444-555555555501",
        "receipt_number": "DAL-77821-E",
        "merchant_name": "Delta Air Lines",
        "transaction_date": "2026-10-12",
        "total_amount": 742.80,
        "tax_amount": 58.20,
        "tip_amount": 0.0,
        "currency": "USD",
        "expense_category": "flight",
        "payment_method": "Corporate Amex #4012",
        "user_name": "Alex Rivera",
        "user_email": "alex.rivera@zenatech.com",
        "status": "approved",
        "extraction_confidence": 98.5,
        "file_name": "delta_flight_slc_las.pdf",
        "file_type": "application/pdf",
        "notes": "Direct flight with oversize baggage allowance for carbon fiber drone cases.",
        "line_items": [
            {"description": "Roundtrip Flight (SLC - LAS) Main Cabin", "quantity": 1, "unit_price": 592.80, "amount": 592.80},
            {"description": "Oversize Cargo / Pelican Case Drone Bay Check", "quantity": 1, "unit_price": 150.00, "amount": 150.00}
        ],
        "extraction_metadata": {
            "flight_number": "DL 1482",
            "origin": "SLC",
            "destination": "LAS",
            "seat": "14A",
            "e_ticket_number": "006-2498192014"
        },
        "raw_extracted_text": "DELTA AIR LINES ELECTRONIC TICKET RECEIPT\nPASSENGER: RIVERA/ALEX\nFLIGHT: DL 1482 SLC TO LAS\nBASE FARE: $550.00\nTAXES & CARRIER FEES: $58.20\nBAGGAGE (PELICAN DRONE CASE): $150.00\nTOTAL AMOUNT: $742.80 USD\nPAYMENT: AMEX ****4012"
    },
    {
        "id": "11111111-2222-3333-4444-555555555502",
        "receipt_number": "BEL-992144",
        "merchant_name": "Bellagio Resort & Casino",
        "transaction_date": "2026-10-13",
        "total_amount": 1284.50,
        "tax_amount": 166.98,
        "tip_amount": 0.0,
        "currency": "USD",
        "expense_category": "lodging",
        "payment_method": "Corporate Amex #4012",
        "user_name": "Alex Rivera",
        "user_email": "alex.rivera@zenatech.com",
        "status": "pending_approval",
        "extraction_confidence": 96.0,
        "file_name": "bellagio_folio_oct13.jpg",
        "file_type": "image/jpeg",
        "notes": "3 nights hotel accommodation during drone expo.",
        "line_items": [
            {"description": "Deluxe King Tower Room (3 Nights @ $340)", "quantity": 3, "unit_price": 340.00, "amount": 1020.00},
            {"description": "Resort Amenities Fee & High Speed Wi-Fi", "quantity": 3, "unit_price": 45.00, "amount": 135.00},
            {"description": "Clark County Room Tax & Tourism Surcharge", "quantity": 1, "unit_price": 129.50, "amount": 129.50}
        ],
        "extraction_metadata": {
            "room_number": "Tower 2408",
            "check_in": "2026-10-12",
            "check_out": "2026-10-15",
            "confirmation": "BEL-882941"
        },
        "raw_extracted_text": "BELLAGIO LAS VEGAS - GUEST FOLIO\nGUEST: ALEX RIVERA\nROOM: 2408\nOCT 12 ROOM CHARGE $340.00\nOCT 13 ROOM CHARGE $340.00\nOCT 14 ROOM CHARGE $340.00\nRESORT FEES (3X $45): $135.00\nTAX: $129.50\nTOTAL CHARGES: $1,284.50 USD\nBALANCE DUE: $0.00"
    },
    {
        "id": "11111111-2222-3333-4444-555555555503",
        "receipt_number": "UBR-449102",
        "merchant_name": "Uber Technologies",
        "transaction_date": "2026-10-14",
        "total_amount": 68.45,
        "tax_amount": 4.25,
        "tip_amount": 10.00,
        "currency": "USD",
        "expense_category": "ground_transport",
        "payment_method": "Personal Visa (Reimbursable)",
        "user_name": "Elena Rostova",
        "user_email": "elena.rostova@zenatech.com",
        "status": "reimbursed",
        "extraction_confidence": 99.0,
        "file_name": "uber_airport_to_hotel.pdf",
        "file_type": "application/pdf",
        "notes": "Airport pickup for backup avionics pilot with drone toolkits.",
        "line_items": [
            {"description": "Uber XL Ride (Harry Reid LAS -> Bellagio)", "quantity": 1, "unit_price": 54.20, "amount": 54.20},
            {"description": "Airport Surcharge & Local Tax", "quantity": 1, "unit_price": 4.25, "amount": 4.25},
            {"description": "Driver Tip (Heavy Equipment Assist)", "quantity": 1, "unit_price": 10.00, "amount": 10.00}
        ],
        "extraction_metadata": {
            "driver_name": "Hector G.",
            "pickup": "Terminal 3 LAS Airport",
            "dropoff": "Bellagio Main Valet",
            "distance_miles": "3.8 mi"
        },
        "raw_extracted_text": "UBER TRIP RECEIPT\nPASSENGER: ELENA ROSTOVA\nDATE: OCT 14, 2026 8:15 AM\nTRIP FARE: $54.20\nAIRPORT CONCESSION FEE: $4.25\nTIP: $10.00\nTOTAL: $68.45 USD\nPAID BY: VISA ****8821"
    },
    {
        "id": "11111111-2222-3333-4444-555555555504",
        "receipt_number": "GFPV-88124",
        "merchant_name": "GetFPV Combat Drone Supplies",
        "transaction_date": "2026-10-14",
        "total_amount": 489.20,
        "tax_amount": 39.14,
        "tip_amount": 0.0,
        "currency": "USD",
        "expense_category": "drone_gear_cargo",
        "payment_method": "Corporate Amex #4012",
        "user_name": "Tariq Chen",
        "user_email": "tariq.chen@zenatech.com",
        "status": "approved",
        "extraction_confidence": 97.0,
        "file_name": "getfpv_replacement_props_batteries.jpg",
        "file_type": "image/jpeg",
        "notes": "Emergency replacement carbon fiber propellers and ESC modules for round 1 dogfight.",
        "line_items": [
            {"description": "Carbon-Fiber 7-Inch Reinforced Combat Propellers (4-Pack)", "quantity": 3, "unit_price": 45.00, "amount": 135.00},
            {"description": "6S 5000mAh High-Discharge LiPo Batteries (120C)", "quantity": 2, "unit_price": 115.00, "amount": 230.00},
            {"description": "Titanium Motor Arm Replacement Braces", "quantity": 2, "unit_price": 42.53, "amount": 85.06}
        ],
        "extraction_metadata": {
            "order_number": "GFPV-88124",
            "shipping_method": "Same-Day Courier to Sphere Arena Paddock",
            "auth_code": "AUTH-77319"
        },
        "raw_extracted_text": "GETFPV DRONE RACING & COMBAT SUPPLIES\nINVOICE: GFPV-88124\nDATE: 14-OCT-2026\n3X CF 7IN PROPS @ $45.00 = $135.00\n2X 6S 5000MAH LIPO @ $115.00 = $230.00\n2X TITANIUM BRACES @ $42.53 = $85.06\nSUBTOTAL: $450.06\nSALES TAX (8.375%): $39.14\nTOTAL: $489.20 USD"
    },
    {
        "id": "11111111-2222-3333-4444-555555555505",
        "receipt_number": "SPG-2026-9041",
        "merchant_name": "Spago by Wolfgang Puck",
        "transaction_date": "2026-10-14",
        "total_amount": 845.00,
        "tax_amount": 67.60,
        "tip_amount": 150.00,
        "currency": "USD",
        "expense_category": "meals_entertainment",
        "payment_method": "Corporate Amex #4012",
        "user_name": "Michael Vance (CEO)",
        "user_email": "ceo@zenatech.com",
        "status": "approved",
        "extraction_confidence": 98.0,
        "file_name": "spago_luncheon_receipt.jpg",
        "file_type": "image/jpeg",
        "notes": "Investor presentation luncheon for aerial defense & drone league sponsors.",
        "line_items": [
            {"description": "4-Course Executive Luncheon Tasting Menu (4 Guests)", "quantity": 4, "unit_price": 140.00, "amount": 560.00},
            {"description": "Artisanal Beverages & Mineral Waters", "quantity": 1, "unit_price": 67.40, "amount": 67.40},
            {"description": "NV State & Clark County Dining Tax", "quantity": 1, "unit_price": 67.60, "amount": 67.60},
            {"description": "Service Gratuity (20%)", "quantity": 1, "unit_price": 150.00, "amount": 150.00}
        ],
        "extraction_metadata": {
            "server": "Antoine M.",
            "table": "Patio 12 - Bellagio Fountains",
            "guests": 4
        },
        "raw_extracted_text": "SPAGO BY WOLFGANG PUCK\nBELLAGIO OVERLOOK - LAS VEGAS\nTABLE: P12 GUESTS: 4\nLUNCHEON TASTING MENU (4X $140.00): $560.00\nBEVERAGES: $67.40\nFOOD & BEVERAGE: $627.40\nTAX: $67.60\nGRATUITY: $150.00\nTOTAL: $845.00 USD\nCARD: AMEX ****4012"
    }
]

async def setup_receipts_schema():
    """Run table creation and seed data for travel receipts."""
    async with get_conn() as conn:
        logger.info("Setting up travel receipts table...")
        await conn.execute(CREATE_TRAVEL_RECEIPTS_TABLE)

        # Check if table already has rows
        cnt = await conn.fetchval("SELECT count(*) FROM travel_receipts;")
        if cnt == 0:
            logger.info("Seeding initial sample travel receipts with AI extractions...")
            # Retrieve active event id if exists
            active_event_id = await conn.fetchval("SELECT id FROM travel_events LIMIT 1;")

            from datetime import date
            import json
            for r in SAMPLE_RECEIPTS:
                await conn.execute(
                    """
                    INSERT INTO travel_receipts (
                        id, event_id, user_email, user_name, receipt_number,
                        merchant_name, transaction_date, total_amount, tax_amount,
                        tip_amount, currency, expense_category, payment_method,
                        line_items, raw_extracted_text, extraction_confidence,
                        extraction_metadata, file_name, file_type, status, notes
                    ) VALUES (
                        $1::uuid, $2, $3, $4, $5,
                        $6, $7, $8, $9,
                        $10, $11, $12, $13,
                        $14::jsonb, $15, $16,
                        $17::jsonb, $18, $19, $20, $21
                    ) ON CONFLICT (id) DO NOTHING;
                    """,
                    r["id"],
                    active_event_id,
                    r["user_email"],
                    r["user_name"],
                    r["receipt_number"],
                    r["merchant_name"],
                    date.fromisoformat(r["transaction_date"]),
                    r["total_amount"],
                    r["tax_amount"],
                    r["tip_amount"],
                    r["currency"],
                    r["expense_category"],
                    r["payment_method"],
                    json.dumps(r["line_items"]),
                    r["raw_extracted_text"],
                    r["extraction_confidence"],
                    json.dumps(r["extraction_metadata"]),
                    r["file_name"],
                    r["file_type"],
                    r["status"],
                    r["notes"]
                )
            logger.info("Seeded 5 initial travel receipts successfully.")
        else:
            logger.info(f"travel_receipts table already contains {cnt} receipts.")

if __name__ == "__main__":
    import asyncio
    from postgresql_db.database import create_pool
    async def main():
        await create_pool()
        await setup_receipts_schema()
        print("Setup completed successfully.")
    asyncio.run(main())
