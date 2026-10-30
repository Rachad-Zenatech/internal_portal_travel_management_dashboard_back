"""
Sabre developer "try it out" catalog (57 REST APIs, as listed by the developer portal) and the safe CERT probe that
checks which of them this sandbox account can actually reach.

Probe outcomes (see classify):
  working          200 with data for a real request
  reachable        endpoint answered and rejected/ignored an empty body: access exists, request schema NOT verified
  accepted_no_data request accepted but no data (no cached fares / no offers for the tested request)
  denied           401/403 for this account
  not_found        no service at the tested path(s); the real path/version is unknown
  invalid_request  a real request was rejected as malformed
  rate_limited / upstream_error / not_probed

Newer-version candidates for deprecated APIs are probed separately (`<api>@<version>`). Only routes that answer are
reported; the portal's own version dropdown is the authority on documented versions.
`premium` and `deprecated` are Sabre's own catalog flags. A premium flag means the product is premium in Sabre's
catalog; CERT reachability is not proof of free commercial terms.
"""
from typing import Any, Dict, List, Optional

# key, title, version, category, function, audience, flags, probe, note
# probe = None (not probed) or dict(method, paths=[...], body=None|{}|"bfm"|"shop", exercised=bool)
_G = "GET"
_P = "POST"


def _e(key, title, version, category, function, flags=(), probe=None, note=None, audience="Travel Agency", app=False,
       newer=None, source="catalog"):
    return {"key": key, "title": title, "version": version, "category": category, "function": function,
            "audience": audience, "flags": list(flags), "probe": probe, "note": note, "used_in_app": app,
            "newer": newer or [], "source": source, "doc_version": None}


def _get(*paths):
    return {"method": _G, "paths": list(paths), "body": None, "exercised": True}


def _post(*paths, body=None, exercised=False):
    return {"method": _P, "paths": list(paths), "body": {} if body is None else body, "exercised": exercised}


NOT_PROBED_PAYMENT = "Not probed: handles payments or has side effects."
CATALOG: List[Dict[str, Any]] = [
    _e("ads_event_tracking", "Ad Event Tracking", "v1", "TravelAI", "Search", note="Not probed: writes ad events."),
    _e("aircraft_equipment", "Aircraft Equipment Lookup", "v1", "Utility", "Utility",
       probe=_get("/v1/lists/utilities/aircraft/equipment?aircraftcode=738")),
    _e("airline_alliance", "Airline Alliance Lookup", "v1", "Utility", "Utility",
       probe=_get("/v1/lists/utilities/airlines/alliances")),
    _e("airline_lookup", "Airline Lookup", "v1", "Air", "Utility",
       probe=_get("/v1/lists/utilities/airlines?airlinecode=AC"), app=True),
    _e("airports_at_cities", "Airports at Cities Lookup", "v1", "Air", "Utility",
       probe=_get("/v1/lists/supported/cities/NYC/airports"), app=True),
    _e("alternate_airport_shop", "Alternate Airport Shop", "6.1.0", "Air", "Search", ["premium"],
       note="Not probed: BFM extension, no separate path confirmed.", audience="Airline Carrier, Travel Agency"),
    _e("alternate_date", "Alternate Date", "6.1.0", "Air", "Search", ["premium"],
       note="Not probed: BFM extension, no separate path confirmed.", audience="Airline Carrier, Travel Agency"),
    _e("bfm", "Bargain Finder Max", "v5", "Air", "Search", ["premium"],
       probe={"method": _P, "paths": ["/v5/offers/shop"], "body": "bfm", "exercised": True}, app=True),
    _e("city_pairs", "City Pairs Lookup", "v1", "Air", "Utility",
       probe=_get("/v1/lists/supported/shop/flights/origins-destinations")),
    _e("rail", "Content Services Rail", "v2", "Rail", "Reservation",
       probe=_post("/v2/rail/connections", "/v2/rail/search"), note="Real path unknown."),
    _e("countries", "Countries Lookup", "v1", "Air", "Utility", probe=_get("/v1/lists/supported/countries")),
    _e("custom_response_view", "Custom Response View", "v1", "Utility", "Utility",
       note="Not probed: creates or modifies views."),
    _e("destinations_by_carrier", "Destinations by Carrier", "v1", "Air", "Utility",
       probe=_get("/v1/lists/carriers/destinations?origin=YYZ&airline=AC&departuredate={d0}")),
    _e("flight_check", "Flight Check API", "v1", "Air", "Search", ["agenticReady"],
       probe=_post("/v1/offers/flightcheck"),
       note="Needs offerItemIds from Flight Shop / Shop Lite offers, which returned none on CERT."),
    _e("flight_refresh", "Flight Refresh API", "v1", "Air", "Search", ["agenticReady"],
       probe=_post("/v1/offers/flightrefresh", "/v1/offers/refresh"), note="Real path unknown."),
    _e("flight_search", "Flight Search API", "v1", "Air", "Search", ["premium", "agenticReady"],
       probe=_post("/v1/offers/flightsearch"), note="Inspirational shopping; request schema not verified."),
    _e("flight_shop", "Flight Shop API", "v1", "Air", "Search", ["premium", "agenticReady"],
       probe={"method": _P, "paths": ["/v1/offers/flightshop"], "body": "shop", "exercised": True},
       note="A valid request is accepted but returned no offers on CERT."),
    _e("flight_shop_lite", "Flight Shop Lite API", "v1", "Air", "Search", ["premium", "agenticReady"],
       probe={"method": _P, "paths": ["/v1/offers/flightshoplite"], "body": "shop", "exercised": True},
       note="A valid request is accepted but returned no offers on CERT."),
    _e("fraudcheck", "FraudCheck Orchestration API", "1.0", "Trip Management", "Payment", note=NOT_PROBED_PAYMENT),
    _e("geo_autocomplete", "Geo Autocomplete", "v2", "Geographic", "Utility",
       probe=_get("/v2/geo/autocomplete?query=toronto&category=CITY"), audience="Airline Carrier, Travel Agency"),
    _e("geo_code", "Geo Code", "v4", "Geographic", "Utility", probe=_post("/v4/geo/geocode"),
       audience="Airline Carrier, Travel Agency"),
    _e("geo_search", "Geo Search", "v4", "Geographic", "Utility", probe=_post("/v4/geo/search"),
       audience="Airline Carrier, Travel Agency"),
    _e("carbon_emissions", "Get Carbon Emissions", "1.0", "Air", "Search",
       probe=_post("/v1/emissions", "/v1/air/emissions"), note="Real path unknown.",
       audience="Airline Carrier, Travel Agency"),
    _e("hotel_avail", "Get Hotel Avail", "v4.1", "Hotel", "Search", probe=_post("/v4.1.0/get/hotelavail"),
       note="Answers with a server error for an empty body; a valid request body was not found.",
       newer=[{"version": "v5.0", "probe": _post("/v5/get/hotelavail")}]),
    _e("hotel_chain", "Get Hotel Chain Info", "v1", "Hotel", "Utility", probe=_get("/v1/shop/hotels/chain"),
       note="Real path unknown."),
    _e("hotel_content", "Get Hotel Content", "v4", "Hotel", "Search", probe=_post("/v4.0.0/get/hotelcontent")),
    _e("hotel_descriptive", "Get Hotel Descriptive Info", "v4", "Hotel", "Search",
       probe=_post("/v4.0.0/get/hoteldescriptiveinfo")),
    _e("hotel_details", "Get Hotel Details", "v3", "Hotel", "Search", probe=_post("/v3.0.0/get/hoteldetails"),
       newer=[{"version": "v5.1", "probe": _post("/v5.1.0/get/hoteldetails", "/v5.0.0/get/hoteldetails", "/v5/get/hoteldetails")}]),
    _e("hotel_image", "Get Hotel Image", "v1", "Hotel", "Search", probe=_get("/v1/shop/hotels/image"),
       note="Real path unknown."),
    _e("hotel_lead_rate", "Get Hotel Lead Rate", "v4", "Hotel", "Search", probe=_post("/v4.0.0/get/hotelleadrate"),
       newer=[{"version": "v5", "probe": _post("/v5/get/hotelleadrate")}]),
    _e("hotel_list", "Get Hotel List", "v4.1", "Hotel", "Search", probe=_post("/v4.1.0/get/hotellist")),
    _e("hotel_media", "Get Hotel Media", "v1", "Hotel", "Search", probe=_get("/v1/shop/hotels/media"),
       note="Real path unknown.",
       newer=[{"version": "2.0.0", "probe": _get("/v2.0.0/get/hotelmedia", "/v2.0.0/shop/hotels/media")}]),
    _e("hotel_rate_info", "Get Hotel Rate Info", "v4", "Hotel", "Search", probe=_post("/v4.0.0/get/hotelrateinfo"),
       newer=[{"version": "v5", "probe": _post("/v5/get/hotelrateinfo")}]),
    _e("rbd_for_cabin", "Get Rbd For Cabin", "v1", "Air", "Utility", probe=_get("/v1/cabin/rbd"),
       note="Real path unknown.", audience="Airline Carrier, Travel Agency"),
    _e("hotel_price_check", "Hotel Price Check", "v4", "Hotel", "Pricing", probe=_post("/v4.0.0/hotel/pricecheck"),
       newer=[{"version": "v5", "probe": _post("/v5/hotel/pricecheck")}]),
    _e("lodging_preferencing", "Lodging Retailer – Preferencing API", "1.1", "Hotel", "Search",
       note="Not probed: manages preferencing programs."),
    _e("low_fare_history", "Low Fare History", "v1", "Air", "Intelligence",
       probe=_get("/v1/historical/shop/flights/fares?origin=YYZ&destination=LAS&departuredate={d0}&returndate={d1}")),
    _e("manage_ancillary", "Manage Ancillary", "1.1", "Air", "Reservation", probe=_post("/v1.1/trip/ancillaries"),
       note="Airline-carrier API for PNR reservations; real path unknown.", audience="Airline Carrier"),
    _e("multi_airport_city", "Multi-Airport City Lookup", "v1", "Air", "Utility",
       probe=_get("/v1/lists/supported/cities?country=CA")),
    _e("oauth_token", "OAuth Token Create REST API", "v2", "Session Management", "Utility",
       probe={"method": "TOKEN", "paths": ["/v2/auth/token"], "body": None, "exercised": True}, app=True,
       newer=[{"version": "v3", "probe": _post("/v3/auth/token")}]),
    _e("orchestration_payments", "Orchestration Payments API", "1.0", "Trip Management", "Payment",
       note=NOT_PROBED_PAYMENT, audience="Travel Agency, Airline Carrier"),
    _e("pos_countries", "Point of Sale Country Code Lookup", "v1", "Air", "Utility",
       probe=_get("/v1/lists/supported/pointofsalecountries")),
    _e("response_view", "Response View", "v1", "Air", "Utility", probe=_get("/v1/lists/utilities/views")),
    _e("revalidate", "Revalidate Itinerary", "v5", "Air", "Search", probe=_post("/v5/shop/flights/revalidate"),
       note="Needs a BFM itinerary as input; empty body only proves the route exists."),
    _e("theme_airports", "Theme Airport Lookup", "1.0.0", "Air", "Utility",
       probe=_get("/v1/lists/supported/shop/themes/BEACH")),
    _e("top_destinations", "Top Destinations", "v1", "Air", "Intelligence",
       probe=_get("/v1/lists/top/destinations?origin=YYZ&theme=BEACH&topdestinations=3")),
    _e("seasonality", "Travel Seasonality", "v1", "Air", "Intelligence",
       probe=_get("/v1/historical/flights/YYZ/seasonality")),
    _e("seasonality_airports", "Travel Seasonality Airports Lookup", "v1", "Air", "Utility",
       probe=_get("/v1/lists/supported/historical/seasonality"), note="Real path unknown."),
    _e("theme_lookup", "Travel Theme Lookup", "1.0.0", "Air", "Utility", probe=_get("/v1/lists/supported/shop/themes")),
    _e("advanced_calendar", "Advanced Calendar Search", "4.3.0", "Air", "Search", ["deprecated", "premium"],
       probe=_post("/v4.3.0/shop/calendar", "/v4/shop/calendar"), note="Real path unknown.",
       newer=[{"version": "v4.4.0", "probe": _post("/v4.4.0/shop/calendar")}, {"version": "v5", "probe": _post("/v5/shop/calendar")}]),
    _e("custom_region", "Custom Region", "1.0.0", "Air", "Utility", ["deprecated"],
       probe=_get("/v1/lists/supported/regions"),
       newer=[{"version": "v2", "probe": _get("/v2/lists/supported/regions")}]),
    _e("custom_theme", "Custom Theme", "v1", "Air", "Utility", ["deprecated"],
       probe=_get("/v1/lists/supported/shop/custom/themes"),
       newer=[{"version": "v2", "probe": _get("/v2/lists/supported/shop/custom/themes")}]),
    _e("destination_finder", "Destination Finder", "v2", "Air", "Search", ["deprecated"],
       probe=_get("/v2/shop/flights/fares?origin=YYZ&departuredate={d0}&returndate={d1}"),
       newer=[{"version": "v3", "probe": _get("/v3/shop/flights/fares?origin=YYZ&departuredate={d0}&returndate={d1}")}]),
    _e("flights_to", "Flights To", "v1", "Air", "Search", ["deprecated"],
       probe=_get("/v1/shop/flights/cheapest/fares/LAS"),
       newer=[{"version": "v2", "probe": _get("/v2/shop/flights/cheapest/fares/LAS")}]),
    _e("instaflights", "InstaFlights Search", "v1", "Air", "Search", ["deprecated"],
       probe=_get("/v1/shop/flights?origin=YYZ&destination=LAS&departuredate={d0}&limit=3"),
       newer=[{"version": "v2", "probe": _get("/v2/shop/flights?origin=YYZ&destination=LAS&departuredate={d0}&limit=3")}]),
    _e("lead_price_calendar", "Lead Price Calendar", "v2", "Air", "Search", ["deprecated"],
       probe=_get("/v2/shop/flights/fares?origin=YYZ&destination=LAS&lengthofstay=5"),
       note="Shares /v2/shop/flights/fares with Destination Finder.",
       newer=[{"version": "v3", "probe": _get("/v3/shop/flights/fares?origin=YYZ&destination=LAS&lengthofstay=5")}]),
    _e("low_fare_forecast", "Low Fare Forecast (beta)", "v2", "Air", "Intelligence", ["deprecated"],
       probe=_get("/v2/forecast/flights/fares?origin=YYZ&destination=LAS&departuredate={d0}&returndate={d1}"),
       newer=[{"version": "v3", "probe": _get("/v3/forecast/flights/fares?origin=YYZ&destination=LAS&departuredate={d0}&returndate={d1}")}]),
]


# APIs named in the sandbox collection document that are not in the try-it-out catalog (source="collection").
# Paths are best-effort guesses where the real route is unknown; the outcome says what actually answered.
_C = {"source": "collection"}
COLLECTION_EXTRAS: List[Dict[str, Any]] = [
    _e("vehicle_avail", "Get Vehicle Availability", "v2", "Car", "Search", probe=_post("/v2.0.0/get/vehavail"),
       note="Answers an empty request; the request schema is not verified.", **_C),
    _e("vehicle_price_check", "Vehicle Price Check", "v1.0.0", "Car", "Pricing",
       probe=_post("/v1.0.0/get/vehpricecheck", "/v1.0.0/vehicle/pricecheck", "/v1.0.0/get/vehiclepricecheck"),
       note="Real path unknown.", **_C),
    _e("booking_management", "Booking Management API", "1.34", "Trip Management", "Reservation",
       probe=_post("/v1/trip/orders/getBooking", body={"confirmationId": "ZZZZZZ"}, exercised=True),
       note="Routes answer and validate (spec v1.34: createBooking, getBooking, modifyBooking, cancelBooking, "
            "checkFlightTickets, fulfillFlightTickets, voidFlightTickets, refundFlightTickets), but Sabre returns "
            "UNAUTHORIZED_ACCESS for this account (a lookup of a booking that cannot exist). Not enabled.", **_C),
    _e("exchange_booking", "Exchange Booking", "1.1.0", "Trip Management", "Reservation",
       probe=_post("/v1.1.0/exchange/booking", "/v1/trip/orders/exchangeBooking"), **_C),
    _e("trip_proposal", "Trip Proposal Services", "1.0.0", "Trip Management", "Reservation",
       probe=_post("/v1/trip/proposals", "/v1.0.0/trip/proposals"), note="Real path unknown.", **_C),
    _e("agency_fulfillment_profile", "Agency Fulfillment Profile Service API", "1.1", "Trip Management", "Utility",
       probe=_get("/v1.1/agency/fulfillment/profiles"), note="Real path unknown.", **_C),
    _e("flight_reshop", "Flight Reshop API", "1.0 beta", "Air", "Search", probe=_post("/v1/offers/flightreshop", "/v1/offers/reshop"),
       note="Real path unknown.", **_C),
    _e("agency_ancillaries", "Agency Ancillaries Service API", "1.0", "Air", "Reservation",
       note="Not probed: no path known and it manages ancillaries on reservations.", **_C),
    _e("get_ancillaries_agency", "Get Ancillaries Agency", "2.3", "Air", "Search",
       probe=_post("/v2.3.0/offers/getancillaries", "/v1/offers/getancillaries"), note="Real path unknown.", **_C),
    _e("get_seats_agency", "Get Seats Agency", "3.0", "Air", "Search",
       probe=_post("/v3.0.0/offers/getseats", "/v1/offers/getseats"),
       note="Answers 401 'Pcc is not present': it needs a PCC-bound credential, not a different entitlement.", **_C),
    _e("cabin_for_rbd", "Get Cabin for RBD", "v1", "Air", "Utility", probe=_get("/v1/cabin/for/rbd", "/v1/cabin?airline=AC&rbd=Y"),
       note="Real path unknown.", **_C),
    _e("leg_detection", "Leg Detection", "v1", "Air", "Utility", probe=_post("/v1/leg/detection"), **_C),
    _e("hotel_search_v2", "Hotel Search", "v2", "Hotel", "Search", probe=_post("/v2.0.0/hotel/search", "/v2/hotel/search"), **_C),
    _e("hotel_content_change", "Get Hotel Content Change", "unverified", "Hotel", "Utility",
       probe=_post("/v1/get/hotelcontentchange", "/v1.0.0/get/hotelcontentchange"), note="Version and path unverified.", **_C),
    _e("hotel_cancel_refund", "Hotel Cancel Refund Details", "1.0", "Hotel", "Reservation",
       probe=_post("/v1.0/hotel/cancelrefunddetails", "/v1.0.0/hotel/cancelrefunddetails"), note="Real path unknown.", **_C),
    _e("lodging_ai_alternates", "Lodging AI Alternate Properties API", "1.0", "Hotel", "Intelligence",
       probe=_post("/v1/lodging/alternateproperties", "/v1/hotel/alternate-properties"), note="Real path unknown.", **_C),
    _e("lodging_ai_crosssell", "Lodging AI Cross-Sell API", "1.2", "Hotel", "Intelligence",
       probe=_post("/v1.2/lodging/crosssell", "/v1/lodging/crosssell"), note="Real path unknown.", **_C),
    _e("property_autocomplete", "Property Name Autocomplete", "v1", "Hotel", "Utility",
       probe=_get("/v1/shop/hotels/autocomplete?query=hil", "/v1/hotel/autocomplete?query=hil"), note="Real path unknown.", **_C),
    _e("polygon_info", "Get Polygon Info", "v1", "Geographic", "Utility", probe=_post("/v1/get/polygoninfo", "/v1/geo/polygoninfo"), **_C),
    _e("mcp_booking_management", "MCP Booking Management API", "beta", "MCP", "Reservation",
       note="Not probed: Model Context Protocol product (different transport); version unverified.", **_C),
    _e("mcp_hotel_search", "MCP Hotel Search API", "beta", "MCP", "Search",
       note="Not probed: Model Context Protocol product (different transport); version unverified.", **_C),
    _e("mcp_hotel_price_check", "MCP Hotel Price Check API", "beta", "MCP", "Pricing",
       note="Not probed: Model Context Protocol product (different transport); version unverified.", **_C),
    _e("mcp_hotel_rates", "MCP Hotel Rates API", "beta", "MCP", "Search",
       note="Not probed: Model Context Protocol product (different transport); version unverified.", **_C),
    _e("mcp_server_pilot", "MCP Server Pilot", "n/a", "MCP", "Utility",
       note="Product collection, not a REST API; not probed.", **_C),
]
CATALOG.extend(COLLECTION_EXTRAS)

# Latest versions per the sandbox-collection document (third-party summary; compare with the portal listing above).
DOC_VERSIONS: Dict[str, str] = {
    "oauth_token": "v3", "flight_search": "v1", "flight_shop": "v1", "flight_shop_lite": "v1", "flight_check": "v1",
    "aircraft_equipment": "v1", "airline_alliance": "v1", "airline_lookup": "v1", "airports_at_cities": "v1",
    "city_pairs": "v1", "countries": "v1", "destinations_by_carrier": "v1", "carbon_emissions": "1.0",
    "rbd_for_cabin": "v1", "multi_airport_city": "v1", "hotel_avail": "v5.0", "hotel_details": "v5.1",
    "hotel_list": "v4.1", "hotel_price_check": "v5", "hotel_lead_rate": "v5", "hotel_rate_info": "v5",
    "hotel_chain": "v1", "hotel_content": "v4", "hotel_descriptive": "v4", "hotel_image": "v1", "hotel_media": "2.0.0",
    "geo_autocomplete": "v2", "geo_code": "v4", "geo_search": "v4",
}
for _item in CATALOG:
    _item["doc_version"] = DOC_VERSIONS.get(_item["key"]) or (_item["version"] if _item["source"] == "collection" else None)

# Booking-related endpoints that are NOT in the try-it-out catalog. Probed with an empty body only (nothing is created).
BOOKING_PROBES: List[Dict[str, Any]] = [
    {"key": "create_pnr", "title": "Create Passenger Name Record", "version": "v2.4.0",
     "probe": _post("/v2.4.0/passenger/records?mode=create")},
    {"key": "air_ticket", "title": "Issue ticket (legacy)", "version": "v1.2.1", "probe": _post("/v1.2.1/air/ticket")},
    # Booking Management API v1.34 (/v1/trip/orders). Empty bodies only prove the route exists.
    {"key": "bm_create_booking", "title": "Create Booking (route)", "version": "1.34",
     "probe": _post("/v1/trip/orders/createBooking")},
    # A deliberately unbookable segment (carrier ZZ does not exist): it can never create a PNR, but it shows whether
    # Sabre authorizes the account downstream ("PassengerDetailsRQ returned an authorization failure").
    {"key": "bm_create_booking_auth", "title": "Create Booking (authorization check)", "version": "1.34",
     "probe": _post("/v1/trip/orders/createBooking", exercised=True, body="bm_unbookable")},
    {"key": "bm_modify_booking", "title": "Modify Booking", "version": "1.34", "probe": _post("/v1/trip/orders/modifyBooking")},
    {"key": "bm_cancel_booking", "title": "Cancel Booking", "version": "1.34", "probe": _post("/v1/trip/orders/cancelBooking")},
    {"key": "bm_check_tickets", "title": "Check Flight Tickets", "version": "1.34",
     "probe": _post("/v1/trip/orders/checkFlightTickets")},
    {"key": "bm_fulfill_tickets", "title": "Fulfill Flight Tickets", "version": "1.34",
     "probe": _post("/v1/trip/orders/fulfillFlightTickets")},
    {"key": "bm_void_tickets", "title": "Void Flight Tickets", "version": "1.34", "probe": _post("/v1/trip/orders/voidFlightTickets")},
    {"key": "bm_refund_tickets", "title": "Refund Flight Tickets", "version": "1.34",
     "probe": _post("/v1/trip/orders/refundFlightTickets")},
]


def classify(status: int, body: Any, exercised: bool, method: str = "GET") -> str:
    text = ""
    if isinstance(body, dict):
        text = " ".join(str(body.get(k, "")) for k in ("message", "description", "errorCode", "error")).lower()
    if status == 200 and isinstance(body, dict):
        # Sabre sometimes wraps an authorization refusal in an HTTP 200 body.
        if any(isinstance(e, dict) and (e.get("category") == "UNAUTHORIZED" or e.get("type") == "UNAUTHORIZED_ACCESS")
               for e in (body.get("errors") or [])):
            return "denied"
    if status == 200:
        if isinstance(body, dict):
            top = {k for k in body if k not in ("timestamp", "responseHeader")}
            if not top:
                return "accepted_no_data"
            errs = body.get("errors")
            if errs and len(top) == 1:  # HTTP 200 wrapping an error (e.g. missing mandatory data)
                return "reachable"
        return "working" if exercised else "reachable"
    if status in (401, 403):
        return "denied"
    if status == 404:
        return "accepted_no_data" if "no results" in text else "not_found"
    if status == 405:
        return "not_found"
    if status == 429:
        return "rate_limited"
    if status in (400, 422):
        return "invalid_request" if exercised else "reachable"
    if status >= 500:
        return "upstream_error"
    return "not_found"


def newer_jobs() -> List[Dict[str, Any]]:
    """Probe jobs for candidate newer versions of deprecated APIs (keyed `<api>@<version>`)."""
    return [{"key": f"{c['key']}@{n['version']}", "probe": n["probe"]} for c in CATALOG for n in c["newer"]]


def summarize(results: Dict[str, Dict[str, Any]]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for item in CATALOG:
        outcome = (results.get(item["key"]) or {}).get("outcome") or ("not_probed" if not item["probe"] else "unchecked")
        out[outcome] = out.get(outcome, 0) + 1
    return out
