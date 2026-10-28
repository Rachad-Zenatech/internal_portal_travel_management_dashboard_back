import logging
import re
from typing import List, Dict, Any, Optional
import airportsdata

logger = logging.getLogger("airport_service")

# Common country code to full name mapping
COUNTRY_NAMES: Dict[str, str] = {
    "CA": "Canada",
    "US": "United States",
    "GB": "United Kingdom",
    "FR": "France",
    "DE": "Germany",
    "IT": "Italy",
    "ES": "Spain",
    "NL": "Netherlands",
    "IE": "Ireland",
    "CH": "Switzerland",
    "JP": "Japan",
    "KR": "South Korea",
    "CN": "China",
    "HK": "Hong Kong",
    "SG": "Singapore",
    "AE": "United Arab Emirates",
    "AU": "Australia",
    "NZ": "New Zealand",
    "MX": "Mexico",
    "BR": "Brazil",
    "IN": "India",
    "ZA": "South Africa",
    "PT": "Portugal",
    "GR": "Greece",
    "AT": "Austria",
    "BE": "Belgium",
    "DK": "Denmark",
    "SE": "Sweden",
    "NO": "Norway",
    "FI": "Finland",
}

# Major international corporate and commercial hubs
MAJOR_HUBS: List[str] = [
    # Canada
    "YYZ", "YVR", "YUL", "YYC", "YOW", "YHZ", "YEG", "YWG", "YTZ", "YQB", "YYJ", "YLW", "YXE", "YQR", "YYT",
    # United States
    "LAX", "JFK", "SFO", "ORD", "EWR", "LGA", "DFW", "LAS", "MIA", "SEA", "BOS", "ATL", "DEN", "PHX", "MCO", "SAN", "IAD", "DCA", "IAH", "MSP", "DTW",
    # International Hubs
    "LHR", "LGW", "CDG", "ORY", "FRA", "AMS", "DUB", "HND", "NRT", "ICN", "HKG", "SIN", "DXB", "SYD", "MEL",
]
MAJOR_HUBS_SET = set(MAJOR_HUBS)

# Load global airport dataset from airportsdata library
_RAW_AIRPORTS: Dict[str, Dict[str, Any]] = {}
try:
    _RAW_AIRPORTS = airportsdata.load("IATA")
    logger.info(f"Loaded {len(_RAW_AIRPORTS)} airports from airportsdata library")
except Exception as e:
    logger.error(f"Failed to load airportsdata: {e}")


def _format_airport(raw: Dict[str, Any]) -> Dict[str, str]:
    """Formats raw airportsdata entry into application Airport structure."""
    iata = (raw.get("iata") or "").strip().upper()
    country_code = raw.get("country", "")
    country_name = COUNTRY_NAMES.get(country_code, country_code or "Unknown")

    city = raw.get("city") or ""
    # Normalize common metro names
    if iata == "YYZ" and "Toronto" not in city:
        city = "Toronto"
    elif iata == "EWR" and "New York" not in city:
        city = "New York / Newark"

    return {
        "iata": iata,
        "name": raw.get("name") or f"{iata} Airport",
        "city": city,
        "country": country_name,
        "tz": raw.get("tz") or "UTC",
    }


def search_airports(query: str, limit: int = 20) -> List[Dict[str, str]]:
    """
    Searches worldwide airports from airportsdata library.
    Prioritizes:
    1. Exact IATA shortcode matches
    2. Prefix IATA shortcode matches (with major hubs ranked first)
    3. Word-boundary matches on city and name
    4. Substring matches
    """
    q = (query or "").strip().lower()

    # Empty query: return default corporate hubs in preferred order
    if not q:
        results = []
        for code in MAJOR_HUBS:
            if code in _RAW_AIRPORTS:
                results.append(_format_airport(_RAW_AIRPORTS[code]))
                if len(results) >= limit:
                    break
        return results

    # 1. Exact IATA code match
    exact_code = [_RAW_AIRPORTS[k] for k in _RAW_AIRPORTS if k.lower() == q]

    # 2. Prefix IATA code match
    prefix_code = [
        _RAW_AIRPORTS[k] for k in _RAW_AIRPORTS
        if k.lower().startswith(q) and k.lower() != q
    ]
    prefix_code.sort(key=lambda r: (0 if r.get("iata") in MAJOR_HUBS_SET else 1, r.get("iata", "")))

    seen_iata = {r.get("iata") for r in (exact_code + prefix_code) if r.get("iata")}

    # 3. Word-boundary matches on city
    pattern = re.compile(r"\b" + re.escape(q), re.IGNORECASE)
    wb_city = []
    for k, raw in _RAW_AIRPORTS.items():
        if raw.get("iata") not in seen_iata and raw.get("city"):
            if pattern.search(raw["city"]):
                wb_city.append(raw)
                seen_iata.add(raw["iata"])
    wb_city.sort(key=lambda r: (0 if r.get("iata") in MAJOR_HUBS_SET else 1, r.get("name", "")))

    # 4. Word-boundary matches on airport name
    wb_name = []
    for k, raw in _RAW_AIRPORTS.items():
        if raw.get("iata") not in seen_iata and raw.get("name"):
            if pattern.search(raw["name"]):
                wb_name.append(raw)
                seen_iata.add(raw["iata"])
    wb_name.sort(key=lambda r: (0 if r.get("iata") in MAJOR_HUBS_SET else 1, r.get("name", "")))

    # 5. General substring matches on city, name, or country
    sub_matches = []
    for k, raw in _RAW_AIRPORTS.items():
        if raw.get("iata") not in seen_iata:
            c_name = COUNTRY_NAMES.get(raw.get("country", ""), "")
            if (
                q in raw.get("city", "").lower()
                or q in raw.get("name", "").lower()
                or q in c_name.lower()
            ):
                sub_matches.append(raw)
                seen_iata.add(raw["iata"])
                if len(sub_matches) >= 50:
                    break
    sub_matches.sort(key=lambda r: (0 if r.get("iata") in MAJOR_HUBS_SET else 1, r.get("name", "")))

    combined = exact_code + prefix_code + wb_city + wb_name + sub_matches
    return [_format_airport(r) for r in combined[:limit]]


def get_airport_by_code(code: str) -> Dict[str, str]:
    """Retrieves airport details by 3-letter IATA shortcode."""
    c = (code or "").strip().upper()
    if c in _RAW_AIRPORTS:
        return _format_airport(_RAW_AIRPORTS[c])
    return {
        "iata": c,
        "name": f"{c} Airport",
        "city": c,
        "country": "Unknown",
        "tz": "UTC",
    }


def clean_car_location(addr: Optional[str], code: Optional[str], fallback_loc: Optional[str]) -> str:
    """
    Cleans and standardizes raw Navan car pickup/dropoff locations.
    Transforms raw GDS airport codes like 'PHX-PHOENIX' into 'Phoenix Sky Harbor International Airport (PHX)',
    and off-airport facility locations like 'APOPKA-2184 E SEMORAN BLVD' into '2184 E Semoran Blvd, Apopka, United States'.
    """
    addr_str = (addr or "").strip()
    code_str = (code or "").strip().upper()
    fallback = (fallback_loc or "").strip()

    airport_code = code_str if code_str in _RAW_AIRPORTS else None

    sub_addr = addr_str
    if "-" in addr_str:
        p_split = addr_str.split("-", 1)
        prefix = p_split[0].strip().upper()
        sub_addr = p_split[1].strip()
        if not airport_code and prefix in _RAW_AIRPORTS:
            airport_code = prefix

    if airport_code and airport_code in _RAW_AIRPORTS:
        ap = _RAW_AIRPORTS[airport_code]
        ap_name = ap.get("name") or f"{airport_code} Airport"
        has_digits = any(c.isdigit() for c in sub_addr)
        if not has_digits:
            return f"{ap_name} ({airport_code})"
        else:
            return f"{sub_addr.title()}, {fallback}" if fallback else sub_addr.title()

    if sub_addr:
        has_digits = any(c.isdigit() for c in sub_addr)
        if has_digits:
            return f"{sub_addr.title()}, {fallback}" if fallback else sub_addr.title()
        if fallback and sub_addr.lower() not in fallback.lower():
            return f"{sub_addr.title()} ({fallback})"
        return fallback or sub_addr.title()

    return fallback or code_str or addr_str
