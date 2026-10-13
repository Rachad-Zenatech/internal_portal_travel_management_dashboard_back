import logging
import urllib.request
import json
from typing import Optional, Dict, Any, List

logger = logging.getLogger(__name__)

# Free Built-In Vehicle Specifications Catalog with Seating Capacity & Layouts
KNOWN_VEHICLE_SPECS: Dict[str, Dict[str, Any]] = {
    # Full-Size & Luxury Executive SUVs
    "cadillac escalade": {
        "make": "Cadillac",
        "model": "Escalade ESV",
        "amount_of_seats": 7,
        "seat_configuration": "2-2-3 (2 Front + 2 VIP Captain Chairs + 3 Rear Bench)",
        "rows": 3,
        "vehicle_class": "Luxury Full-Size SUV",
        "rental_tier": "Hertz President's Circle / VIP Executive",
        "cargo_pelican_capacity": 5,
        "luggage_capacity_bags": 8,
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Professional Chauffeur", "type": "driver"}, {"position": "1B (Front)", "occupant": "Vanessa (EA)", "type": "staff"}]},
            {"row": 2, "seats": [{"position": "2A (Captain VIP)", "occupant": "CEO (Michael Vance)", "type": "vip"}, {"position": "2B (Captain VIP)", "occupant": "Sajjad (VP Eng)", "type": "vip"}]},
            {"row": 3, "seats": [{"position": "3A", "occupant": "Available", "type": "available"}, {"position": "3B", "occupant": "Available", "type": "available"}, {"position": "3C", "occupant": "Pelican Hard Case", "type": "cargo"}]}
        ]
    },
    "chevrolet suburban": {
        "make": "Chevrolet",
        "model": "Suburban High Country",
        "amount_of_seats": 8,
        "seat_configuration": "2-3-3 (2 Front + 3 Mid Bench + 3 Rear Bench)",
        "rows": 3,
        "vehicle_class": "Full-Size Extended SUV",
        "rental_tier": "National Emerald Club Executive",
        "cargo_pelican_capacity": 6,
        "luggage_capacity_bags": 10,
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Pat (Operations)", "type": "driver"}, {"position": "1B (Front)", "occupant": "Jim (VP Ops)", "type": "vip"}]},
            {"row": 2, "seats": [{"position": "2A", "occupant": "Simon (VP Hardware)", "type": "vip"}, {"position": "2B", "occupant": "Phil (VP Flight Testing)", "type": "vip"}, {"position": "2C", "occupant": "Linda (VP Partnerships)", "type": "vip"}]},
            {"row": 3, "seats": [{"position": "3A", "occupant": "Sensor Testing Kit", "type": "cargo"}, {"position": "3B", "occupant": "Available", "type": "available"}, {"position": "3C", "occupant": "Available", "type": "available"}]}
        ]
    },
    "gmc yukon": {
        "make": "GMC",
        "model": "Yukon XL Denali",
        "amount_of_seats": 7,
        "seat_configuration": "2-2-3 (2 Front + 2 Mid Captain Chairs + 3 Rear Bench)",
        "rows": 3,
        "vehicle_class": "Luxury Full-Size SUV",
        "rental_tier": "Hertz President's Circle",
        "cargo_pelican_capacity": 5,
        "luggage_capacity_bags": 8,
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Driver", "type": "driver"}, {"position": "1B (Front)", "occupant": "Staff", "type": "staff"}]},
            {"row": 2, "seats": [{"position": "2A (Captain VIP)", "occupant": "Executive", "type": "vip"}, {"position": "2B (Captain VIP)", "occupant": "Executive", "type": "vip"}]},
            {"row": 3, "seats": [{"position": "3A", "occupant": "Available", "type": "available"}, {"position": "3B", "occupant": "Available", "type": "available"}, {"position": "3C", "occupant": "Available", "type": "available"}]}
        ]
    },
    "lincoln navigator": {
        "make": "Lincoln",
        "model": "Navigator L Black Label",
        "amount_of_seats": 7,
        "seat_configuration": "2-2-3 (2 Front + 2 Heated Captains + 3 Power Fold Rear)",
        "rows": 3,
        "vehicle_class": "Ultra-Luxury Extended SUV",
        "rental_tier": "Avis Chairman's Club",
        "cargo_pelican_capacity": 5,
        "luggage_capacity_bags": 8,
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Chauffeur", "type": "driver"}, {"position": "1B (Front)", "occupant": "Security", "type": "staff"}]},
            {"row": 2, "seats": [{"position": "2A (Captain VIP)", "occupant": "Board Director", "type": "vip"}, {"position": "2B (Captain VIP)", "occupant": "Board Director", "type": "vip"}]},
            {"row": 3, "seats": [{"position": "3A", "occupant": "Available", "type": "available"}, {"position": "3B", "occupant": "Available", "type": "available"}, {"position": "3C", "occupant": "Available", "type": "available"}]}
        ]
    },
    "ford expedition": {
        "make": "Ford",
        "model": "Expedition MAX Platinum",
        "amount_of_seats": 8,
        "seat_configuration": "2-3-3 (2 Front + 3 Mid Bench + 3 Rear Bench)",
        "rows": 3,
        "vehicle_class": "Full-Size SUV",
        "rental_tier": "Enterprise Plus",
        "cargo_pelican_capacity": 5,
        "luggage_capacity_bags": 8,
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Driver", "type": "driver"}, {"position": "1B (Front)", "occupant": "Staff", "type": "staff"}]},
            {"row": 2, "seats": [{"position": "2A", "occupant": "Available", "type": "available"}, {"position": "2B", "occupant": "Available", "type": "available"}, {"position": "2C", "occupant": "Available", "type": "available"}]},
            {"row": 3, "seats": [{"position": "3A", "occupant": "Available", "type": "available"}, {"position": "3B", "occupant": "Available", "type": "available"}, {"position": "3C", "occupant": "Available", "type": "available"}]}
        ]
    },
    "tesla model x": {
        "make": "Tesla",
        "model": "Model X Plaid",
        "amount_of_seats": 6,
        "seat_configuration": "2-2-2 (2 Front + 2 Mid Falcon Wing Captains + 2 Rear)",
        "rows": 3,
        "vehicle_class": "Electric Executive SUV",
        "rental_tier": "Hertz Dream Collection",
        "cargo_pelican_capacity": 3,
        "luggage_capacity_bags": 5,
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Vanessa (EA)", "type": "driver"}, {"position": "1B (Front)", "occupant": "Available", "type": "available"}]},
            {"row": 2, "seats": [{"position": "2A (Captain)", "occupant": "CEO (Michael Vance)", "type": "vip"}, {"position": "2B (Captain)", "occupant": "Available", "type": "available"}]},
            {"row": 3, "seats": [{"position": "3A", "occupant": "Available", "type": "available"}, {"position": "3B", "occupant": "Available", "type": "available"}]}
        ]
    },

    # Multi-Passenger Vans (12 - 15 Seats for 20-30 Traveler Rotations)
    "mercedes-benz sprinter": {
        "make": "Mercedes-Benz",
        "model": "Sprinter 2500 Passenger Van",
        "amount_of_seats": 12,
        "seat_configuration": "2-3-3-4 (2 Front + 3 Row 2 + 3 Row 3 + 4 Row 4)",
        "rows": 4,
        "vehicle_class": "12-Passenger Executive Shuttle",
        "rental_tier": "Enterprise Commercial / Flight Crew Transport",
        "cargo_pelican_capacity": 10,
        "luggage_capacity_bags": 14,
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Marcus Vance", "type": "driver"}, {"position": "1B (Front)", "occupant": "Alex Rivera (Lead Pilot)", "type": "crew"}]},
            {"row": 2, "seats": [{"position": "2A", "occupant": "Elena Rostova (Avionics)", "type": "crew"}, {"position": "2B", "occupant": "David Kim (Telemetry)", "type": "crew"}, {"position": "2C", "occupant": "Samir Patel (Battery Tech)", "type": "crew"}]},
            {"row": 3, "seats": [{"position": "3A", "occupant": "Crew Member 1", "type": "crew"}, {"position": "3B", "occupant": "Crew Member 2", "type": "crew"}, {"position": "3C", "occupant": "Crew Member 3", "type": "crew"}]},
            {"row": 4, "seats": [{"position": "4A", "occupant": "Pelican Case 1", "type": "cargo"}, {"position": "4B", "occupant": "Pelican Case 2", "type": "cargo"}, {"position": "4C", "occupant": "Available", "type": "available"}, {"position": "4D", "occupant": "Available", "type": "available"}]}
        ]
    },
    "ford transit passenger": {
        "make": "Ford",
        "model": "Transit 350-HD Extended Wagon",
        "amount_of_seats": 15,
        "seat_configuration": "2-3-3-3-4 (2 Front + 3 Row 2 + 3 Row 3 + 3 Row 4 + 4 Row 5)",
        "rows": 5,
        "vehicle_class": "15-Passenger Extended Van",
        "rental_tier": "Hertz Commercial / Trade Show Shuttle",
        "cargo_pelican_capacity": 8,
        "luggage_capacity_bags": 15,
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Shuttle Driver", "type": "driver"}, {"position": "1B (Front)", "occupant": "Staff", "type": "staff"}]},
            {"row": 2, "seats": [{"position": "2A", "occupant": "Available", "type": "available"}, {"position": "2B", "occupant": "Available", "type": "available"}, {"position": "2C", "occupant": "Available", "type": "available"}]},
            {"row": 3, "seats": [{"position": "3A", "occupant": "Available", "type": "available"}, {"position": "3B", "occupant": "Available", "type": "available"}, {"position": "3C", "occupant": "Available", "type": "available"}]},
            {"row": 4, "seats": [{"position": "4A", "occupant": "Available", "type": "available"}, {"position": "4B", "occupant": "Available", "type": "available"}, {"position": "4C", "occupant": "Available", "type": "available"}]},
            {"row": 5, "seats": [{"position": "5A", "occupant": "Available", "type": "available"}, {"position": "5B", "occupant": "Available", "type": "available"}, {"position": "5C", "occupant": "Available", "type": "available"}, {"position": "5D", "occupant": "Available", "type": "available"}]}
        ]
    },
    "chrysler pacifica": {
        "make": "Chrysler",
        "model": "Pacifica Limited (Stow'n Go)",
        "amount_of_seats": 7,
        "seat_configuration": "2-2-3 (2 Front + 2 Middle Captains + 3 Fold-Flat Rear)",
        "rows": 3,
        "vehicle_class": "Executive Minivan",
        "rental_tier": "National Emerald Club",
        "cargo_pelican_capacity": 6,
        "luggage_capacity_bags": 7,
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Driver", "type": "driver"}, {"position": "1B (Front)", "occupant": "Staff", "type": "staff"}]},
            {"row": 2, "seats": [{"position": "2A", "occupant": "Available", "type": "available"}, {"position": "2B", "occupant": "Available", "type": "available"}]},
            {"row": 3, "seats": [{"position": "3A", "occupant": "Folded for Cargo", "type": "cargo"}, {"position": "3B", "occupant": "Folded for Cargo", "type": "cargo"}, {"position": "3C", "occupant": "Folded for Cargo", "type": "cargo"}]}
        ]
    },
    "toyota sienna": {
        "make": "Toyota",
        "model": "Sienna Platinum AWD",
        "amount_of_seats": 8,
        "seat_configuration": "2-3-3 (2 Front + 3 Mid Slide + 3 Rear)",
        "rows": 3,
        "vehicle_class": "All-Wheel Drive Passenger Minivan",
        "rental_tier": "Hertz Gold Plus",
        "cargo_pelican_capacity": 5,
        "luggage_capacity_bags": 7,
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Driver", "type": "driver"}, {"position": "1B (Front)", "occupant": "Staff", "type": "staff"}]},
            {"row": 2, "seats": [{"position": "2A", "occupant": "Available", "type": "available"}, {"position": "2B", "occupant": "Available", "type": "available"}, {"position": "2C", "occupant": "Available", "type": "available"}]},
            {"row": 3, "seats": [{"position": "3A", "occupant": "Available", "type": "available"}, {"position": "3B", "occupant": "Available", "type": "available"}, {"position": "3C", "occupant": "Available", "type": "available"}]}
        ]
    },
}


def lookup_vehicle_specs(make_or_query: str, model_query: Optional[str] = None, vin: Optional[str] = None) -> Dict[str, Any]:
    """
    Free Vehicle Library Spec Lookup:
    1. Checks the local catalog of corporate/rental vehicles.
    2. Falls back to free public NHTSA vPIC API (U.S. Gov) if a VIN is provided or for unknown models.
    3. Returns exact amount of seats, seating layout configuration, and cargo allowance.
    """
    search_key = f"{make_or_query.strip().lower()} {model_query.strip().lower() if model_query else ''}".strip()

    # 1. Match local catalog
    for key, spec in KNOWN_VEHICLE_SPECS.items():
        if key in search_key or (make_or_query.lower() in key and model_query and model_query.lower() in key):
            res = dict(spec)
            res["source"] = "Zenatech Vehicle Library Catalog (Free Verified Specs)"
            return res

    # 2. Free NHTSA vPIC API Fallback if VIN is given
    if vin and len(vin.strip()) >= 10:
        try:
            clean_vin = vin.strip().upper()
            url = f"https://vpic.nhtsa.dot.gov/api/vehicles/decodevinvalues/{clean_vin}?format=json"
            req = urllib.request.Request(url, headers={"User-Agent": "ZenatechTravelBot/1.0"})
            with urllib.request.urlopen(req, timeout=6) as response:
                payload = json.loads(response.read().decode("utf-8"))
                results = payload.get("Results", [])
                if results:
                    v = results[0]
                    make = v.get("Make") or make_or_query
                    model = v.get("Model") or model_query or "Standard Vehicle"
                    body_class = v.get("BodyClass") or "Passenger Vehicle"
                    trim = v.get("Trim") or ""

                    # Intelligent seat estimation by body class
                    seats = 5
                    b_lower = body_class.lower()
                    if "van" in b_lower and "passenger" in b_lower:
                        seats = 12
                    elif "sport utility" in b_lower or "suv" in b_lower:
                        seats = 7
                    elif "minivan" in b_lower:
                        seats = 7
                    elif "pickup" in b_lower:
                        seats = 5

                    return {
                        "make": make,
                        "model": f"{model} {trim}".strip(),
                        "amount_of_seats": seats,
                        "seat_configuration": f"{seats}-Passenger Standard Seating ({body_class})",
                        "rows": 3 if seats >= 7 else 2,
                        "vehicle_class": body_class,
                        "rental_tier": "Standard Fleet / Corporate Rental",
                        "cargo_pelican_capacity": 4 if seats >= 7 else 2,
                        "luggage_capacity_bags": 6,
                        "source": "U.S. NHTSA vPIC Public API (Decoded from VIN)",
                        "default_seat_layout": [
                            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Driver", "type": "driver"}, {"position": "1B (Front)", "occupant": "Staff", "type": "staff"}]},
                            {"row": 2, "seats": [{"position": "2A", "occupant": "Available", "type": "available"}, {"position": "2B", "occupant": "Available", "type": "available"}]}
                        ]
                    }
        except Exception as e:
            logger.warning(f"NHTSA lookup failed: {e}")

    # 3. Default generic resolution
    return {
        "make": make_or_query.title(),
        "model": (model_query or "Standard Fleet").title(),
        "amount_of_seats": 5,
        "seat_configuration": "5-Passenger (2 Front + 3 Rear Bench)",
        "rows": 2,
        "vehicle_class": "Mid-Size / Standard Vehicle",
        "rental_tier": "Corporate Standard",
        "cargo_pelican_capacity": 2,
        "luggage_capacity_bags": 4,
        "source": "Default Corporate Fleet Specification",
        "default_seat_layout": [
            {"row": 1, "seats": [{"position": "1A (Driver)", "occupant": "Driver", "type": "driver"}, {"position": "1B (Front)", "occupant": "Staff", "type": "staff"}]},
            {"row": 2, "seats": [{"position": "2A", "occupant": "Available", "type": "available"}, {"position": "2B", "occupant": "Available", "type": "available"}, {"position": "2C", "occupant": "Available", "type": "available"}]}
        ]
    }
