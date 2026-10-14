from typing import List, Dict, Any

AIRPORTS_DATA: List[Dict[str, str]] = [
    {"iata": "YYZ", "name": "Toronto Pearson International Airport", "city": "Toronto", "country": "Canada", "tz": "America/Toronto"},
    {"iata": "YVR", "name": "Vancouver International Airport", "city": "Vancouver", "country": "Canada", "tz": "America/Vancouver"},
    {"iata": "YUL", "name": "Montréal-Trudeau International Airport", "city": "Montreal", "country": "Canada", "tz": "America/Montreal"},
    {"iata": "YYC", "name": "Calgary International Airport", "city": "Calgary", "country": "Canada", "tz": "America/Edmonton"},
    {"iata": "YEG", "name": "Edmonton International Airport", "city": "Edmonton", "country": "Canada", "tz": "America/Edmonton"},
    {"iata": "YOW", "name": "Ottawa Macdonald-Cartier International Airport", "city": "Ottawa", "country": "Canada", "tz": "America/Toronto"},
    {"iata": "YHZ", "name": "Halifax Stanfield International Airport", "city": "Halifax", "country": "Canada", "tz": "America/Halifax"},
    {"iata": "YWG", "name": "Winnipeg James Armstrong Richardson International", "city": "Winnipeg", "country": "Canada", "tz": "America/Winnipeg"},
    {"iata": "YTZ", "name": "Billy Bishop Toronto City Airport", "city": "Toronto", "country": "Canada", "tz": "America/Toronto"},
    {"iata": "YYJ", "name": "Victoria International Airport", "city": "Victoria", "country": "Canada", "tz": "America/Vancouver"},
    {"iata": "YLW", "name": "Kelowna International Airport", "city": "Kelowna", "country": "Canada", "tz": "America/Vancouver"},
    {"iata": "YQB", "name": "Québec City Jean Lesage International Airport", "city": "Quebec City", "country": "Canada", "tz": "America/Montreal"},
    {"iata": "YXE", "name": "Saskatoon John G. Diefenbaker International", "city": "Saskatoon", "country": "Canada", "tz": "America/Regina"},
    {"iata": "YQR", "name": "Regina International Airport", "city": "Regina", "country": "Canada", "tz": "America/Regina"},
    {"iata": "YYT", "name": "St. John's International Airport", "city": "St. John's", "country": "Canada", "tz": "America/St_Johns"},
    
    # United States
    {"iata": "JFK", "name": "John F. Kennedy International Airport", "city": "New York", "country": "United States", "tz": "America/New_York"},
    {"iata": "EWR", "name": "Newark Liberty International Airport", "city": "Newark", "country": "United States", "tz": "America/New_York"},
    {"iata": "LGA", "name": "LaGuardia Airport", "city": "New York", "country": "United States", "tz": "America/New_York"},
    {"iata": "LAX", "name": "Los Angeles International Airport", "city": "Los Angeles", "country": "United States", "tz": "America/Los_Angeles"},
    {"iata": "SFO", "name": "San Francisco International Airport", "city": "San Francisco", "country": "United States", "tz": "America/Los_Angeles"},
    {"iata": "ORD", "name": "O'Hare International Airport", "city": "Chicago", "country": "United States", "tz": "America/Chicago"},
    {"iata": "MIA", "name": "Miami International Airport", "city": "Miami", "country": "United States", "tz": "America/New_York"},
    {"iata": "DFW", "name": "Dallas/Fort Worth International Airport", "city": "Dallas", "country": "United States", "tz": "America/Chicago"},
    {"iata": "SEA", "name": "Seattle-Tacoma International Airport", "city": "Seattle", "country": "United States", "tz": "America/Los_Angeles"},
    {"iata": "BOS", "name": "Logan International Airport", "city": "Boston", "country": "United States", "tz": "America/New_York"},
    {"iata": "LAS", "name": "Harry Reid International Airport", "city": "Las Vegas", "country": "United States", "tz": "America/Los_Angeles"},
    {"iata": "ATL", "name": "Hartsfield-Jackson Atlanta International Airport", "city": "Atlanta", "country": "United States", "tz": "America/New_York"},
    {"iata": "DEN", "name": "Denver International Airport", "city": "Denver", "country": "United States", "tz": "America/Denver"},
    {"iata": "PHX", "name": "Phoenix Sky Harbor International Airport", "city": "Phoenix", "country": "United States", "tz": "America/Phoenix"},
    {"iata": "MCO", "name": "Orlando International Airport", "city": "Orlando", "country": "United States", "tz": "America/New_York"},
    {"iata": "SAN", "name": "San Diego International Airport", "city": "San Diego", "country": "United States", "tz": "America/Los_Angeles"},
    {"iata": "IAD", "name": "Washington Dulles International Airport", "city": "Washington D.C.", "country": "United States", "tz": "America/New_York"},

    # International Hubs
    {"iata": "LHR", "name": "Heathrow Airport", "city": "London", "country": "United Kingdom", "tz": "Europe/London"},
    {"iata": "LGW", "name": "Gatwick Airport", "city": "London", "country": "United Kingdom", "tz": "Europe/London"},
    {"iata": "CDG", "name": "Charles de Gaulle Airport", "city": "Paris", "country": "France", "tz": "Europe/Paris"},
    {"iata": "FRA", "name": "Frankfurt Airport", "city": "Frankfurt", "country": "Germany", "tz": "Europe/Berlin"},
    {"iata": "AMS", "name": "Amsterdam Airport Schiphol", "city": "Amsterdam", "country": "Netherlands", "tz": "Europe/Amsterdam"},
    {"iata": "DUB", "name": "Dublin Airport", "city": "Dublin", "country": "Ireland", "tz": "Europe/Dublin"},
    {"iata": "HND", "name": "Tokyo Haneda Airport", "city": "Tokyo", "country": "Japan", "tz": "Asia/Tokyo"},
    {"iata": "NRT", "name": "Narita International Airport", "city": "Tokyo", "country": "Japan", "tz": "Asia/Tokyo"},
    {"iata": "ICN", "name": "Incheon International Airport", "city": "Seoul", "country": "South Korea", "tz": "Asia/Seoul"},
    {"iata": "HKG", "name": "Hong Kong International Airport", "city": "Hong Kong", "country": "Hong Kong", "tz": "Asia/Hong_Kong"},
    {"iata": "SIN", "name": "Singapore Changi Airport", "city": "Singapore", "country": "Singapore", "tz": "Asia/Singapore"},
    {"iata": "DXB", "name": "Dubai International Airport", "city": "Dubai", "country": "United Arab Emirates", "tz": "Asia/Dubai"},
    {"iata": "SYD", "name": "Sydney Kingsford Smith Airport", "city": "Sydney", "country": "Australia", "tz": "Australia/Sydney"},
    {"iata": "MEL", "name": "Melbourne Airport", "city": "Melbourne", "country": "Australia", "tz": "Australia/Melbourne"},
]

def search_airports(query: str, limit: int = 15) -> List[Dict[str, str]]:
    q = (query or "").strip().lower()
    if not q:
        return AIRPORTS_DATA[:limit]
    
    # Exact code match first
    exact_code = [a for a in AIRPORTS_DATA if a["iata"].lower() == q]
    
    # Prefix code matches
    prefix_code = [a for a in AIRPORTS_DATA if a["iata"].lower().startswith(q) and a not in exact_code]
    
    # Name, city, country matches
    other_matches = [
        a for a in AIRPORTS_DATA
        if (q in a["city"].lower() or q in a["name"].lower() or q in a["country"].lower())
        and a not in exact_code and a not in prefix_code
    ]
    
    results = exact_code + prefix_code + other_matches
    return results[:limit]

def get_airport_by_code(code: str) -> Dict[str, str]:
    c = (code or "").strip().upper()
    for a in AIRPORTS_DATA:
        if a["iata"] == c:
            return a
    return {"iata": c, "name": f"{c} Airport", "city": c, "country": "Unknown", "tz": "UTC"}
