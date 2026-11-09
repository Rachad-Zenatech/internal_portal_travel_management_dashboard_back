"""
ACRISS Standard Rental Fleet Classification Service.
Provides deterministic resolution from rental company vendor and Navan carType classifications
into official ACRISS standards, exemplar make/model, seating capacity, luggage specifications,
and dynamic seat layouts.
"""

import logging
from typing import Optional, Dict, Any
from services.shared.reference.vehicle_specs_library import generate_dynamic_seat_layout

logger = logging.getLogger(__name__)

# Standardized ACRISS fleet matrix
ACRISS_FLEET_STANDARDS: Dict[str, Dict[str, Any]] = {
    "STANDARD": {
        "acriss_code": "SCAR",
        "vehicle_class": "Standard Sedan",
        "seats": 5,
        "bags": 3,
        "cargo_cases": 3,
        "vendors": {
            "BUDGET": {"make": "Volkswagen", "model": "Jetta (or similar)"},
            "AVIS": {"make": "Volkswagen", "model": "Jetta (or similar)"},
            "HERTZ": {"make": "Chevrolet", "model": "Malibu (or similar)"},
            "NATIONAL": {"make": "Volkswagen", "model": "Jetta (or similar)"},
            "ENTERPRISE": {"make": "Volkswagen", "model": "Jetta (or similar)"},
            "THRIFTY": {"make": "Ford", "model": "Fusion (or similar)"},
            "ALAMO": {"make": "Volkswagen", "model": "Jetta (or similar)"},
            "SIXT": {"make": "BMW", "model": "2-Series Gran Coupe (or similar)"},
        },
        "default": {"make": "Volkswagen", "model": "Jetta (or similar)"},
    },
    "FULL_SIZE": {
        "acriss_code": "FCAR",
        "vehicle_class": "Full-Size Sedan",
        "seats": 5,
        "bags": 4,
        "cargo_cases": 3,
        "vendors": {
            "BUDGET": {"make": "Chevrolet", "model": "Malibu (or similar)"},
            "AVIS": {"make": "Toyota", "model": "Camry (or similar)"},
            "HERTZ": {"make": "Chevrolet", "model": "Malibu (or similar)"},
            "NATIONAL": {"make": "Toyota", "model": "Camry (or similar)"},
            "ENTERPRISE": {"make": "Nissan", "model": "Altima (or similar)"},
            "THRIFTY": {"make": "Chevrolet", "model": "Malibu (or similar)"},
            "ALAMO": {"make": "Toyota", "model": "Camry (or similar)"},
            "SIXT": {"make": "BMW", "model": "3-Series (or similar)"},
        },
        "default": {"make": "Chevrolet", "model": "Malibu (or similar)"},
    },
    "INTERMEDIATE": {
        "acriss_code": "ICAR",
        "vehicle_class": "Intermediate Sedan",
        "seats": 5,
        "bags": 3,
        "cargo_cases": 2,
        "vendors": {
            "BUDGET": {"make": "Hyundai", "model": "Elantra (or similar)"},
            "AVIS": {"make": "Toyota", "model": "Corolla (or similar)"},
            "HERTZ": {"make": "Nissan", "model": "Sentra (or similar)"},
            "NATIONAL": {"make": "Toyota", "model": "Corolla (or similar)"},
            "ENTERPRISE": {"make": "Hyundai", "model": "Elantra (or similar)"},
            "THRIFTY": {"make": "Nissan", "model": "Sentra (or similar)"},
            "ALAMO": {"make": "Toyota", "model": "Corolla (or similar)"},
        },
        "default": {"make": "Toyota", "model": "Corolla (or similar)"},
    },
    "COMPACT": {
        "acriss_code": "CCAR",
        "vehicle_class": "Compact Sedan",
        "seats": 5,
        "bags": 2,
        "cargo_cases": 2,
        "vendors": {
            "BUDGET": {"make": "Nissan", "model": "Versa (or similar)"},
            "AVIS": {"make": "Kia", "model": "Forte (or similar)"},
            "HERTZ": {"make": "Ford", "model": "Focus (or similar)"},
            "NATIONAL": {"make": "Nissan", "model": "Versa (or similar)"},
            "ENTERPRISE": {"make": "Nissan", "model": "Versa (or similar)"},
            "THRIFTY": {"make": "Nissan", "model": "Versa (or similar)"},
        },
        "default": {"make": "Nissan", "model": "Versa (or similar)"},
    },
    "ECONOMY": {
        "acriss_code": "ECAR",
        "vehicle_class": "Economy Hatchback",
        "seats": 5,
        "bags": 2,
        "cargo_cases": 2,
        "vendors": {
            "BUDGET": {"make": "Mitsubishi", "model": "Mirage (or similar)"},
            "AVIS": {"make": "Kia", "model": "Rio (or similar)"},
            "HERTZ": {"make": "Chevrolet", "model": "Spark (or similar)"},
            "NATIONAL": {"make": "Mitsubishi", "model": "Mirage (or similar)"},
            "THRIFTY": {"make": "Kia", "model": "Rio (or similar)"},
            "ENTERPRISE": {"make": "Mitsubishi", "model": "Mirage (or similar)"},
        },
        "default": {"make": "Mitsubishi", "model": "Mirage (or similar)"},
    },
    "MINI": {
        "acriss_code": "MCAR",
        "vehicle_class": "Mini Economy",
        "seats": 4,
        "bags": 1,
        "cargo_cases": 1,
        "vendors": {
            "BUDGET": {"make": "Fiat", "model": "500 (or similar)"},
            "AVIS": {"make": "Fiat", "model": "500 (or similar)"},
            "SIXT": {"make": "Mini", "model": "Cooper (or similar)"},
        },
        "default": {"make": "Fiat", "model": "500 (or similar)"},
    },
    "SUV": {
        "acriss_code": "SFAR",
        "vehicle_class": "Standard SUV",
        "seats": 5,
        "bags": 4,
        "cargo_cases": 4,
        "vendors": {
            "BUDGET": {"make": "Ford", "model": "Explorer (or similar)"},
            "AVIS": {"make": "Jeep", "model": "Grand Cherokee (or similar)"},
            "HERTZ": {"make": "Ford", "model": "Explorer (or similar)"},
            "NATIONAL": {"make": "Toyota", "model": "4Runner (or similar)"},
            "ENTERPRISE": {"make": "Ford", "model": "Explorer (or similar)"},
        },
        "default": {"make": "Ford", "model": "Explorer (or similar)"},
    },
    "INTERMEDIATE_SUV": {
        "acriss_code": "IFAR",
        "vehicle_class": "Mid-Size SUV",
        "seats": 5,
        "bags": 3,
        "cargo_cases": 3,
        "vendors": {
            "BUDGET": {"make": "Toyota", "model": "RAV4 (or similar)"},
            "AVIS": {"make": "Ford", "model": "Escape (or similar)"},
            "HERTZ": {"make": "Nissan", "model": "Rogue (or similar)"},
            "NATIONAL": {"make": "Toyota", "model": "RAV4 (or similar)"},
            "ENTERPRISE": {"make": "Toyota", "model": "RAV4 (or similar)"},
        },
        "default": {"make": "Toyota", "model": "RAV4 (or similar)"},
    },
    "LARGE_SUV": {
        "acriss_code": "FFAR",
        "vehicle_class": "Full-Size SUV",
        "seats": 7,
        "bags": 5,
        "cargo_cases": 5,
        "vendors": {
            "BUDGET": {"make": "Chevrolet", "model": "Tahoe (or similar)"},
            "AVIS": {"make": "GMC", "model": "Yukon (or similar)"},
            "HERTZ": {"make": "Chevrolet", "model": "Tahoe (or similar)"},
            "NATIONAL": {"make": "Ford", "model": "Expedition (or similar)"},
            "ENTERPRISE": {"make": "Chevrolet", "model": "Tahoe (or similar)"},
        },
        "default": {"make": "Chevrolet", "model": "Tahoe (or similar)"},
    },
    "PREMIUM_SUV": {
        "acriss_code": "PFAR",
        "vehicle_class": "Premium Luxury SUV",
        "seats": 7,
        "bags": 5,
        "cargo_cases": 5,
        "vendors": {
            "BUDGET": {"make": "Lincoln", "model": "Navigator (or similar)"},
            "AVIS": {"make": "Cadillac", "model": "Escalade (or similar)"},
            "HERTZ": {"make": "Cadillac", "model": "Escalade (or similar)"},
            "NATIONAL": {"make": "Lincoln", "model": "Navigator (or similar)"},
            "SIXT": {"make": "BMW", "model": "X7 (or similar)"},
        },
        "default": {"make": "Cadillac", "model": "Escalade (or similar)"},
    },
    "MINI_VAN": {
        "acriss_code": "MVAR",
        "vehicle_class": "Passenger Minivan",
        "seats": 7,
        "bags": 5,
        "cargo_cases": 5,
        "vendors": {
            "BUDGET": {"make": "Chrysler", "model": "Pacifica (or similar)"},
            "AVIS": {"make": "Chrysler", "model": "Pacifica (or similar)"},
            "HERTZ": {"make": "Dodge", "model": "Grand Caravan (or similar)"},
            "NATIONAL": {"make": "Toyota", "model": "Sienna (or similar)"},
            "ENTERPRISE": {"make": "Chrysler", "model": "Pacifica (or similar)"},
        },
        "default": {"make": "Chrysler", "model": "Pacifica (or similar)"},
    },
    "VAN": {
        "acriss_code": "FVAR",
        "vehicle_class": "12-Passenger Shuttle Van",
        "seats": 12,
        "bags": 8,
        "cargo_cases": 8,
        "vendors": {
            "BUDGET": {"make": "Ford", "model": "Transit 250 (or similar)"},
            "AVIS": {"make": "Ford", "model": "Transit 350 (or similar)"},
            "HERTZ": {"make": "GMC", "model": "Savana 3500 (or similar)"},
            "ENTERPRISE": {"make": "Ford", "model": "Transit 350 (or similar)"},
        },
        "default": {"make": "Ford", "model": "Transit 250 (or similar)"},
    },
    "PREMIUM": {
        "acriss_code": "PCAR",
        "vehicle_class": "Premium Sedan",
        "seats": 5,
        "bags": 3,
        "cargo_cases": 3,
        "vendors": {
            "BUDGET": {"make": "Chrysler", "model": "300 (or similar)"},
            "AVIS": {"make": "Nissan", "model": "Maxima (or similar)"},
            "HERTZ": {"make": "Cadillac", "model": "CT5 (or similar)"},
            "NATIONAL": {"make": "Chrysler", "model": "300 (or similar)"},
        },
        "default": {"make": "Chrysler", "model": "300 (or similar)"},
    },
    "LUXURY": {
        "acriss_code": "LCAR",
        "vehicle_class": "Luxury Sedan",
        "seats": 5,
        "bags": 3,
        "cargo_cases": 3,
        "vendors": {
            "BUDGET": {"make": "Cadillac", "model": "CT5 (or similar)"},
            "AVIS": {"make": "Audi", "model": "A6 (or similar)"},
            "HERTZ": {"make": "BMW", "model": "5-Series (or similar)"},
            "NATIONAL": {"make": "Audi", "model": "A6 (or similar)"},
            "SIXT": {"make": "Mercedes-Benz", "model": "E-Class (or similar)"},
        },
        "default": {"make": "Cadillac", "model": "CT5 (or similar)"},
    },
}


def resolve_acriss_vehicle(vendor: Optional[str], car_type: Optional[str]) -> Dict[str, Any]:
    """
    Deterministically resolves a rental company vendor and carType classification
    into official ACRISS standards, exemplar make/model, seating capacity, and dynamic seat layout.
    """
    raw_type = (car_type or "").strip().upper().replace(" ", "_").replace("-", "_")
    type_aliases = {
        "MIDSIZE": "INTERMEDIATE",
        "MID_SIZE": "INTERMEDIATE",
        "STANDARD_SEDAN": "STANDARD",
        "FULLSIZE": "FULL_SIZE",
        "FULLSIZE_SEDAN": "FULL_SIZE",
        "MINIVAN": "MINI_VAN",
        "PASSENGER_VAN": "VAN",
        "12_PASSENGER_VAN": "VAN",
        "15_PASSENGER_VAN": "VAN",
        "MIDSIZE_SUV": "INTERMEDIATE_SUV",
        "STANDARD_SUV": "SUV",
        "COMPACT_SUV": "INTERMEDIATE_SUV",
        "FULLSIZE_SUV": "LARGE_SUV",
        "LUXURY_SUV": "PREMIUM_SUV",
    }
    normalized_type = type_aliases.get(raw_type, raw_type)
    if normalized_type not in ACRISS_FLEET_STANDARDS:
        if "SUV" in normalized_type:
            normalized_type = "SUV"
        elif "VAN" in normalized_type:
            normalized_type = "MINI_VAN"
        else:
            normalized_type = "STANDARD"

    std = ACRISS_FLEET_STANDARDS[normalized_type]

    # Vendor normalization
    v_clean = (vendor or "").strip()
    if not v_clean or "no vehicle" in v_clean.lower() or "payment not made" in v_clean.lower():
        v_clean = "Car Rental Agency"

    vendor_key = "DEFAULT"
    v_upper = v_clean.upper()
    for k in std["vendors"].keys():
        if k in v_upper:
            vendor_key = k
            break

    exemplar = std["vendors"].get(vendor_key, std["default"])
    vehicle_name = f"{v_clean} · {std['vehicle_class']} ({exemplar['make']} {exemplar['model']})"
    seat_layout = generate_dynamic_seat_layout(amount_of_seats=std["seats"], vehicle_class=std["vehicle_class"])

    return {
        "acriss_code": std["acriss_code"],
        "vehicle_class": std["vehicle_class"],
        "make": exemplar["make"],
        "model": exemplar["model"],
        "vehicle_name": vehicle_name,
        "seats": std["seats"],
        "bags": std["bags"],
        "cargo_cases": std["cargo_cases"],
        "seat_layout": seat_layout,
        "rental_agency": v_clean,
    }

