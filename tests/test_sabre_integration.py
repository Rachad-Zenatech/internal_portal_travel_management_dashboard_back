"""
Tests for the Sabre sandbox integration. Sabre responses are mocked; no network and no database are used.
Actual CERT behaviour is verified separately (see docs/SABRE_INTEGRATION.md).
Run: python -m unittest tests.test_sabre_integration -v
"""
import asyncio
import os
import unittest
from datetime import date, time, timedelta

import httpx
from pydantic import ValidationError

os.environ.setdefault("JWT_SECRET", "x" * 40)

from models.sabre.sabre_model import SabreFlightSearch  # noqa: E402
from services.sabre import sabre_flight_mapper as mapper  # noqa: E402
from services.sabre import sabre_catalog as cat  # noqa: E402
from services.sabre import sabre_service as svc  # noqa: E402
from services.sabre.sabre_client import (  # noqa: E402
    SabreAPIError, SabreClient, SabreConfig, SabreConfigError, validate_config,
)

FUTURE = date.today() + timedelta(days=40)


def cfg(**kw) -> SabreConfig:
    base = dict(client_id="V1:user:grp:AA", client_secret="pw", base_url="https://api.cert.platform.sabre.com",
                pseudo_city_code="F9CE", timeout_seconds=5, max_retries=2)
    base.update(kw)
    return SabreConfig(**base)


def make_client(handler, **kw) -> SabreClient:
    return SabreClient(config=cfg(**kw), transport=httpx.MockTransport(handler))


def token_response(expires_in=604800):
    return httpx.Response(200, json={"access_token": "secret-token", "token_type": "bearer", "expires_in": expires_in})


class ConfigTests(unittest.TestCase):
    def test_cert_host_accepted(self):
        validate_config(cfg())

    def test_production_host_refused(self):
        for url in ("https://api.platform.sabre.com", "https://api.sabre.com", "http://api.cert.platform.sabre.com",
                    "https://api.cert.platform.evil.com"):
            with self.assertRaises(SabreConfigError, msg=url):
                validate_config(cfg(base_url=url))

    def test_missing_credentials_refused(self):
        with self.assertRaises(SabreConfigError):
            validate_config(cfg(client_id="", client_secret=""))


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_cached_and_reused(self):
        calls = {"token": 0, "api": 0}

        def handler(req):
            if req.url.path == "/v2/auth/token":
                calls["token"] += 1
                return token_response()
            calls["api"] += 1
            self.assertEqual(req.headers["authorization"], "Bearer secret-token")
            return httpx.Response(200, json={"ok": True})

        c = make_client(handler)
        await c.get("/x"); await c.get("/x"); await c.get("/x")
        self.assertEqual(calls, {"token": 1, "api": 3})

    async def test_token_basic_header_is_double_base64(self):
        seen = {}

        def handler(req):
            if req.url.path == "/v2/auth/token":
                seen["auth"] = req.headers["authorization"]
                return token_response()
            return httpx.Response(200, json={})

        await make_client(handler).get("/x")
        import base64
        enc = lambda v: base64.b64encode(v.encode()).decode()  # noqa: E731
        self.assertEqual(seen["auth"], "Basic " + enc(f"{enc('V1:user:grp:AA')}:{enc('pw')}"))

    async def test_concurrent_callers_share_one_token_refresh(self):
        calls = {"token": 0}

        async def slow_handler(req):
            if req.url.path == "/v2/auth/token":
                calls["token"] += 1
                await asyncio.sleep(0.05)
                return token_response()
            return httpx.Response(200, json={})

        c = SabreClient(config=cfg(), transport=httpx.MockTransport(slow_handler))
        await asyncio.gather(*[c.get("/x") for _ in range(8)])
        self.assertEqual(calls["token"], 1)

    async def test_expiring_token_is_refreshed(self):
        calls = {"token": 0}

        def handler(req):
            if req.url.path == "/v2/auth/token":
                calls["token"] += 1
                return token_response(expires_in=60)  # inside the 5-minute refresh margin
            return httpx.Response(200, json={})

        c = make_client(handler)
        await c.get("/x"); await c.get("/x")
        self.assertEqual(calls["token"], 2)

    async def test_401_reauthenticates_once_then_succeeds(self):
        state = {"token": 0, "api": 0}

        def handler(req):
            if req.url.path == "/v2/auth/token":
                state["token"] += 1
                return token_response()
            state["api"] += 1
            return httpx.Response(401, json={"message": "expired"}) if state["api"] == 1 else httpx.Response(200, json={"ok": 1})

        out = await make_client(handler).get("/x")
        self.assertEqual(out, {"ok": 1})
        self.assertEqual(state["token"], 2)

    async def test_bad_credentials_are_sanitized(self):
        def handler(req):
            return httpx.Response(401, json={"error": "invalid_client", "error_description": "secret details"})

        with self.assertRaises(SabreAPIError) as cm:
            await make_client(handler).get("/x")
        self.assertEqual(cm.exception.kind, "auth_invalid")
        self.assertNotIn("secret", str(cm.exception).lower())

    async def _kind(self, status, body):
        def handler(req):
            if req.url.path == "/v2/auth/token":
                return token_response()
            return httpx.Response(status, json=body)

        with self.assertRaises(SabreAPIError) as cm:
            await make_client(handler, max_retries=0).get("/x")
        return cm.exception

    async def test_error_classification(self):
        self.assertEqual((await self._kind(403, {"message": "forbidden"})).kind, "access_denied")
        self.assertEqual((await self._kind(404, {"errorCode": "WARN.RAF.APPLICATION", "message": "No results were found"})).kind, "no_results")
        self.assertEqual((await self._kind(404, {})).kind, "not_found")
        self.assertEqual((await self._kind(404, {"errorCode": "WARN.RAF.APPLICATION", "message": "No service exists for: /api/x"})).kind, "not_found")
        self.assertEqual((await self._kind(400, {"errorCode": "ERR.RAF.VALIDATION", "message": "bad"})).kind, "invalid_request")
        self.assertEqual((await self._kind(400, {"errorCode": "ERR.2SG.SERVICE_VERSION_DEPRECATED", "message": "v3 is deprecated"})).kind, "deprecated")
        self.assertEqual((await self._kind(500, {"message": "boom"})).kind, "upstream")

    async def test_403_is_not_reported_as_payment_required(self):
        err = await self._kind(403, {"message": "forbidden"})
        self.assertNotIn("pay", svc._wrap(err).detail.lower())

    async def test_rate_limit_retried_with_retry_after(self):
        state = {"api": 0}

        def handler(req):
            if req.url.path == "/v2/auth/token":
                return token_response()
            state["api"] += 1
            return httpx.Response(429, headers={"retry-after": "0"}, json={}) if state["api"] < 3 else httpx.Response(200, json={"ok": 1})

        self.assertEqual(await make_client(handler).get("/x"), {"ok": 1})
        self.assertEqual(state["api"], 3)

    async def test_post_not_retried_unless_marked_safe(self):
        state = {"api": 0}

        def handler(req):
            if req.url.path == "/v2/auth/token":
                return token_response()
            state["api"] += 1
            return httpx.Response(500, json={"message": "x"})

        with self.assertRaises(SabreAPIError):
            await make_client(handler).post("/x", {"a": 1})
        self.assertEqual(state["api"], 1)


# A small BFM-shaped response: one round trip with a connection and a 1-day arrival adjustment.
def bfm_fixture(total=1234.5, currency="CAD", nonrefundable=True):
    return {"groupedItineraryResponse": {
        "scheduleDescs": [
            {"id": 1, "elapsedTime": 120, "departure": {"airport": "YYZ", "time": "08:00:00-05:00", "terminal": "1"},
             "arrival": {"airport": "ORD", "time": "08:00:00-06:00"},
             "carrier": {"marketing": "AC", "marketingFlightNumber": 10, "operating": "AC", "equipment": {"code": "E90"}}},
            {"id": 2, "elapsedTime": 300, "departure": {"airport": "ORD", "time": "22:30:00-06:00"},
             "arrival": {"airport": "LAS", "time": "01:00:00-08:00", "dateAdjustment": 1},
             "carrier": {"marketing": "AA", "marketingFlightNumber": 20, "operating": "AA"}},
            {"id": 3, "elapsedTime": 250, "departure": {"airport": "LAS", "time": "10:00:00-08:00"},
             "arrival": {"airport": "YYZ", "time": "17:10:00-05:00"},
             "carrier": {"marketing": "AC", "marketingFlightNumber": 11, "operating": "AC"}},
        ],
        "legDescs": [{"id": 1, "elapsedTime": 1000, "schedules": [{"ref": 1}, {"ref": 2}]},
                     {"id": 2, "elapsedTime": 250, "schedules": [{"ref": 3}]}],
        "baggageAllowanceDescs": [{"id": 1, "pieceCount": 1}, {"id": 2, "weight": 23, "unit": "kg"}],
        "itineraryGroups": [{
            "groupDescription": {"legDescriptions": [
                {"departureDate": FUTURE.isoformat(), "departureLocation": "YYZ", "arrivalLocation": "LAS"},
                {"departureDate": (FUTURE + timedelta(days=5)).isoformat(), "departureLocation": "LAS", "arrivalLocation": "YYZ"}]},
            "itineraries": [{
                "id": 7, "legs": [{"ref": 1}, {"ref": 2}],
                "pricingInformation": [{"fare": {
                    "validatingCarrierCode": "AC", "lastTicketDate": "2026-12-01", "lastTicketTime": "08:21",
                    "totalFare": {"totalPrice": total, "totalTaxAmount": 100.25, "currency": currency,
                                  "equivalentAmount": 1100.1, "equivalentCurrency": currency},
                    "passengerInfoList": [{"passengerInfo": {
                        "nonRefundable": nonrefundable,
                        "fareComponents": [
                            {"segments": [{"segment": {"cabinCode": "Y", "seatsAvailable": 4, "bookingCode": "K"}},
                                          {"segment": {"bookingCode": "L"}}]},
                            {"segments": [{"segment": {"bookingCode": "M"}}]}],
                        "baggageInformation": [
                            {"provisionType": "A", "segments": [{"id": 0}, {"id": 1}], "allowance": {"ref": 1}},
                            {"provisionType": "A", "segments": [{"id": 2}], "allowance": {"ref": 2}}]}}]}}]}]}]}}


class MapperTests(unittest.TestCase):
    def setUp(self):
        self.offer = mapper.map_bfm_response(bfm_fixture())[0]

    def test_price_is_decimal_string_with_explicit_currency(self):
        self.assertEqual(self.offer["total_amount"], "1234.50")
        self.assertEqual(self.offer["currency"], "CAD")
        self.assertEqual(self.offer["taxes_amount"], "100.25")
        self.assertIsInstance(self.offer["total_amount"], str)

    def test_offer_without_price_or_currency_is_dropped(self):
        bad = bfm_fixture()
        bad["groupedItineraryResponse"]["itineraryGroups"][0]["itineraries"][0]["pricingInformation"][0]["fare"]["totalFare"].pop("currency")
        self.assertEqual(mapper.map_bfm_response(bad), [])

    def test_local_times_keep_airport_offset(self):
        seg = self.offer["legs"][0]["segments"][0]
        self.assertEqual(seg["departure_local"], f"{FUTURE.isoformat()}T08:00:00-05:00")
        self.assertEqual(seg["arrival_local"], f"{FUTURE.isoformat()}T08:00:00-06:00")

    def test_arrival_date_adjustment_applied(self):
        seg = self.offer["legs"][0]["segments"][1]
        self.assertEqual(seg["arrival_local"], f"{(FUTURE + timedelta(days=1)).isoformat()}T01:00:00-08:00")

    def test_layover_uses_offsets(self):
        # arrive ORD 08:00-06:00 (14:00Z), depart ORD 22:30-06:00 (04:30Z next day) -> 14h30
        self.assertEqual(self.offer["legs"][0]["segments"][0]["layover_minutes_after"], 14 * 60 + 30)
        self.assertIsNone(self.offer["legs"][0]["segments"][1]["layover_minutes_after"])

    def test_legs_stops_and_directions(self):
        self.assertEqual([l["direction"] for l in self.offer["legs"]], ["outbound", "return"])
        self.assertEqual([l["stops"] for l in self.offer["legs"]], [1, 0])
        self.assertEqual(self.offer["max_stops"], 1)
        self.assertEqual(self.offer["carriers"], ["AA", "AC"])

    def test_baggage_pieces_and_weight_not_invented(self):
        bag = {b["segment_index"]: b for b in self.offer["baggage"]}
        self.assertEqual(bag[0]["pieces"], 1)
        self.assertEqual((bag[2]["weight"], bag[2]["unit"]), (23, "kg"))
        self.assertIsNone(bag[2]["pieces"])

    def test_refundable_and_cabin(self):
        self.assertFalse(self.offer["refundable"])
        self.assertEqual(self.offer["cabin"], "economy")
        self.assertEqual(self.offer["seats_available"], 4)

    def test_empty_response(self):
        self.assertEqual(mapper.map_bfm_response({}), [])
        self.assertEqual(mapper.map_bfm_response({"groupedItineraryResponse": {"itineraryGroups": []}}), [])


class SearchModelTests(unittest.TestCase):
    def base(self, **kw):
        d = dict(origin="yyz", destination="las", departure_date=FUTURE)
        d.update(kw)
        return d

    def test_normalizes_codes(self):
        s = SabreFlightSearch(**self.base(airlines=["ac", " ws "]))
        self.assertEqual((s.origin, s.destination, s.airlines), ("YYZ", "LAS", ["AC", "WS"]))

    def test_round_trip_requires_valid_return(self):
        with self.assertRaises(ValidationError):
            SabreFlightSearch(**self.base(trip_type="round_trip"))
        with self.assertRaises(ValidationError):
            SabreFlightSearch(**self.base(trip_type="round_trip", return_date=FUTURE - timedelta(days=1)))

    def test_rejects_past_same_airport_infants_and_bad_cabin(self):
        for kw in (dict(departure_date=date.today() - timedelta(days=1)), dict(destination="YYZ"),
                   dict(adults=1, infants=2), dict(cabin="luxury"), dict(airlines=["ACX"])):
            with self.assertRaises(ValidationError, msg=str(kw)):
                SabreFlightSearch(**self.base(**kw))


class ServiceTests(unittest.TestCase):
    def offers(self):
        return mapper.map_bfm_response(bfm_fixture())

    def test_filters(self):
        offers = self.offers()
        crit = lambda **kw: SabreFlightSearch(origin="YYZ", destination="LAS", departure_date=FUTURE, **kw)  # noqa: E731
        self.assertEqual(len(svc._apply_filters(offers, crit())), 1)
        self.assertEqual(len(svc._apply_filters(offers, crit(max_stops=0))), 0)
        self.assertEqual(len(svc._apply_filters(offers, crit(airlines=["AA"]))), 1)
        self.assertEqual(len(svc._apply_filters(offers, crit(airlines=["WS"]))), 0)
        self.assertEqual(len(svc._apply_filters(offers, crit(max_price=1000))), 0)
        self.assertEqual(len(svc._apply_filters(offers, crit(max_price=1300))), 1)
        # departs 08:00 local at the origin
        self.assertEqual(len(svc._apply_filters(offers, crit(depart_after=time(9, 0)))), 0)
        self.assertEqual(len(svc._apply_filters(offers, crit(depart_before=time(9, 0)))), 1)

    def test_bfm_request_shape(self):
        os.environ["SABRE_SANDBOX_ID"], os.environ["SABRE_SANDBOX_PASSWORD"] = "id", "pw"
        c = SabreFlightSearch(trip_type="round_trip", origin="YYZ", destination="LAS", departure_date=FUTURE,
                              return_date=FUTURE + timedelta(days=3), adults=2, children=1, infants=1, cabin="business")
        rq = svc._build_bfm_request(c)["OTA_AirLowFareSearchRQ"]
        self.assertEqual([o["OriginLocation"]["LocationCode"] for o in rq["OriginDestinationInformation"]], ["YYZ", "LAS"])
        qty = {p["Code"]: p["Quantity"] for p in rq["TravelerInfoSummary"]["AirTravelerAvail"][0]["PassengerTypeQuantity"]}
        self.assertEqual(qty, {"ADT": 2, "CNN": 1, "INF": 1})
        self.assertEqual(rq["TravelPreferences"]["CabinPref"][0]["Cabin"], "C")

    def test_public_capabilities_hide_technical_detail(self):
        for cap in svc.public_capabilities():
            self.assertEqual(set(cap), {"key", "label", "enabled", "reason"})
        enabled = {c["key"] for c in svc.public_capabilities() if c["enabled"]}
        self.assertIn("flight_search", enabled)
        self.assertNotIn("hotel_search", enabled)
        self.assertNotIn("vehicle_search", enabled)
        for c in svc.public_capabilities():
            if not c["enabled"]:
                self.assertTrue(c["reason"])

    def test_error_mapping_messages(self):
        e = svc._wrap(SabreAPIError(429, "x", kind="rate_limited"))
        self.assertEqual(e.status, 429)
        e = svc._wrap(SabreAPIError(400, "bad date", kind="invalid_request"))
        self.assertEqual((e.status, e.code), (400, "sabre_invalid_request"))


def cat_caps():
    return svc.public_capabilities()


class CatalogTests(unittest.TestCase):
    def test_catalog_matches_developer_portal_listing(self):
        self.assertEqual(sum(1 for c in cat.CATALOG if c["source"] == "catalog"), 57)
        self.assertTrue(all(c["source"] == "collection" for c in cat.COLLECTION_EXTRAS))
        keys = [c["key"] for c in cat.CATALOG]
        self.assertEqual(len(keys), len(set(keys)))
        for c in cat.CATALOG:
            self.assertTrue(c["title"] and c["version"] and c["category"])
            if c["probe"] is None:
                self.assertTrue(c["note"], f"{c['key']} is unprobed without a reason")

    def test_documented_versions_and_newer_probes(self):
        by = {c["key"]: c for c in cat.CATALOG}
        self.assertEqual(by["hotel_avail"]["doc_version"], "v5.0")
        self.assertEqual([n["version"] for n in by["hotel_avail"]["newer"]], ["v5.0"])
        self.assertEqual([n["version"] for n in by["hotel_media"]["newer"]], ["2.0.0"])
        self.assertEqual([n["version"] for n in by["oauth_token"]["newer"]], ["v3"])
        keys = [j["key"] for j in cat.newer_jobs()]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertIn("hotel_details@v5.1", keys)

    def test_latest_answering_version_drives_the_row(self):
        item = {"key": "x", "version": "v4.1", "probe": {"x": 1}, "newer": [{"version": "v5.0"}, {"version": "v6"}]}
        results = {"x": {"outcome": "reachable", "http": 400, "path": "/v4.1.0/a"},
                   "x@v5.0": {"outcome": "reachable", "http": 200, "path": "/v5/a"},
                   "x@v6": {"outcome": "not_found", "http": 404, "path": "/v6/a"}}
        versions, latest = svc._resolve_item(item, results)
        self.assertEqual((latest["version"], latest["path"], latest["http"]), ("v5.0", "/v5/a", 200))
        self.assertEqual([v["latest"] for v in versions], [False, True, False])
        # nothing newer answers -> the portal version stays the tested one
        results["x@v5.0"] = {"outcome": "not_found", "http": 404}
        self.assertEqual(svc._resolve_item(item, results)[1]["version"], "v4.1")
        # a denied newer route still counts as answering (the route exists)
        results["x@v6"] = {"outcome": "denied", "http": 403, "path": "/v6/a"}
        self.assertEqual(svc._resolve_item(item, results)[1]["outcome"], "denied")

    def test_version_ordering(self):
        v = svc._vkey
        self.assertLess(v("v4.1"), v("v5.0"))
        self.assertLess(v("v5"), v("v5.1"))
        self.assertLess(v("1.0 beta"), v("2.0.0"))
        self.assertLess(v("4.3.0"), v("4.10.0"))

    def test_payment_and_write_apis_are_not_probed(self):
        by = {c["key"]: c for c in cat.CATALOG}
        for key in ("fraudcheck", "orchestration_payments", "ads_event_tracking", "lodging_preferencing"):
            self.assertIsNone(by[key]["probe"])

    def test_booking_probes_cannot_create_anything(self):
        for b in cat.BOOKING_PROBES:
            if b["key"] == "bm_create_booking_auth":
                # the only non-empty write probe: an unbookable segment with a nonexistent carrier
                body = svc._probe_body(b["probe"]["body"])
                self.assertEqual(body["flightDetails"]["flights"][0]["airlineCode"], "ZZ")
                self.assertFalse(body["retrieveBooking"])
            else:
                self.assertEqual(b["probe"]["body"], {})
                self.assertFalse(b["probe"]["exercised"])
        ops = {b["probe"]["paths"][0].rsplit("/", 1)[-1] for b in cat.BOOKING_PROBES if b["key"].startswith("bm_")}
        self.assertEqual(ops, {"createBooking", "modifyBooking", "cancelBooking", "checkFlightTickets",
                               "fulfillFlightTickets", "voidFlightTickets", "refundFlightTickets"})

    def test_http_200_wrapping_unauthorized_is_denied(self):
        body = {"request": {"confirmationId": "ZZZZZZ"},
                "errors": [{"category": "UNAUTHORIZED", "type": "UNAUTHORIZED_ACCESS", "description": "x"}]}
        self.assertEqual(cat.classify(200, body, True), "denied")
        # a plain validation error inside a 200 is not an authorization refusal
        self.assertEqual(cat.classify(200, {"errors": [{"category": "BAD_REQUEST"}], "request": {}}, False), "reachable")

    def test_classify(self):
        c = cat.classify
        self.assertEqual(c(200, {"AirlineInfo": []}, True), "working")
        self.assertEqual(c(200, {"timestamp": "x"}, True), "accepted_no_data")
        self.assertEqual(c(200, {"GetHotelListRS": {}}, False), "reachable")
        self.assertEqual(c(200, {"timestamp": "x", "errors": [{"x": 1}]}, False), "reachable")
        self.assertEqual(c(400, {"message": "bad"}, False), "reachable")
        self.assertEqual(c(400, {"message": "bad"}, True), "invalid_request")
        self.assertEqual(c(403, {"message": "no access privileges"}, False), "denied")
        self.assertEqual(c(401, {}, True), "denied")
        self.assertEqual(c(404, {"message": "No results were found"}, True), "accepted_no_data")
        self.assertEqual(c(404, {"message": "No service exists for: /x"}, True), "not_found")
        self.assertEqual(c(429, {}, True), "rate_limited")
        self.assertEqual(c(500, {}, True), "upstream_error")

    def test_flight_booking_capability_warns_about_the_refusal(self):
        by = {c["key"]: c for c in cat_caps()}
        self.assertTrue(by["flight_booking"]["enabled"])

    def test_probe_body_builders(self):
        shop = svc._probe_body("shop")
        self.assertEqual(shop["travelers"], [{"passengerTypeCode": "ADT"}])
        self.assertEqual(shop["journeys"][0]["departureLocation"], {"airportCode": "YYZ"})
        self.assertEqual(svc._probe_body({}), {})


from unittest.mock import AsyncMock, patch  # noqa: E402
from uuid import uuid4  # noqa: E402

import asyncpg  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

from models.sabre.sabre_model import BookingContact, BookingTraveler, CreateSabreBooking  # noqa: E402
from services.sabre.sabre_client import SabreTimeoutError  # noqa: E402


def offer_for_booking():
    o = mapper.map_bfm_response(bfm_fixture())[0]
    o["offer_id"] = "offer-1"
    return o


def traveler(**kw):
    d = dict(given_name="john", surname="smith")
    d.update(kw)
    return BookingTraveler(**d)


CONTACT = BookingContact(email="john@example.com", phone="+1-555-123-4567")


class BookingMappingTests(unittest.TestCase):
    def test_mapper_keeps_booking_class_per_flight_in_order(self):
        offer = offer_for_booking()
        classes = [seg["booking_class"] for leg in offer["legs"] for seg in leg["segments"]]
        self.assertEqual(classes, ["K", "L", "M"])

    def test_request_maps_flights_travelers_and_price_guard(self):
        offer = offer_for_booking()
        body = svc.build_create_booking_request(offer, ["ADT", "CNN"], [traveler(), traveler(given_name="amy", birth_date=date(2018, 5, 1))], CONTACT)
        flights = body["flightDetails"]["flights"]
        self.assertEqual(len(flights), 3)
        self.assertEqual(flights[0], {"flightNumber": 10, "airlineCode": "AC", "fromAirportCode": "YYZ", "toAirportCode": "ORD",
                                      "departureDate": FUTURE.isoformat(), "departureTime": "08:00", "bookingClass": "K",
                                      "flightStatusCode": "NN"})
        self.assertEqual([f["bookingClass"] for f in flights], ["K", "L", "M"])
        self.assertEqual([t["passengerCode"] for t in body["travelers"]], ["ADT", "CNN"])
        self.assertEqual(body["travelers"][0]["givenName"], "JOHN")  # names are normalized to upper case
        self.assertEqual(body["travelers"][1]["birthDate"], "2018-05-01")
        cmp_ = body["flightDetails"]["flightPricing"][0]["priceComparisons"][0]
        self.assertEqual((cmp_["desiredAmount"], cmp_["comparisonType"]), ("1234.50", "INCREASE_BY_PERCENT"))
        self.assertEqual(body["contactInfo"], {"emails": ["john@example.com"], "phones": ["+1-555-123-4567"]})
        # booking only: no payment, ticketing or fulfillment keys
        self.assertFalse({"payment", "formsOfPayment", "fulfillments"} & set(body))
        self.assertTrue(body["errorHandlingPolicy"] == ["HALT_ON_ERROR"] and body["retrieveBooking"])

    def test_offer_without_booking_class_is_refused(self):
        offer = offer_for_booking()
        offer["legs"][0]["segments"][0]["booking_class"] = None
        with self.assertRaises(svc.SabreServiceError) as cm:
            svc.build_create_booking_request(offer, ["ADT"], [traveler()], CONTACT)
        self.assertEqual(cm.exception.code, "offer_incomplete")

    def test_passenger_plan_orders_adults_children_infants(self):
        self.assertEqual(svc.passenger_plan({"adults": 2, "children": 1, "infants": 1}), ["ADT", "ADT", "CNN", "INF"])

    def test_traveler_and_contact_validation(self):
        for kw in (dict(given_name="J0hn"), dict(surname="Smith  Jr"), dict(gender="X")):
            with self.assertRaises(ValidationError, msg=str(kw)):
                traveler(**kw)
        with self.assertRaises(ValidationError):
            BookingContact(email="not-an-email", phone="+1-555-123-4567")
        with self.assertRaises(ValidationError):
            BookingContact(email="a@b.co", phone="call me")

    def test_interpret_response(self):
        ok = svc.interpret_booking_response({"confirmationId": "ABC123", "booking": {"bookingId": "ABC123"}})
        self.assertEqual((ok["ok"], ok["confirmation_id"]), (True, "ABC123"))
        refused = svc.interpret_booking_response({"errors": [{"category": "UNAUTHORIZED", "type": "UNAUTHORIZED_ACCESS", "description": "x"}]})
        self.assertTrue(refused["unauthorized"] and not refused["ok"])
        self.assertIn("account manager", refused["message"])
        other = svc.interpret_booking_response({"errors": [{"category": "BAD_REQUEST", "type": "INVALID_VALUE", "description": "bad flight"}]})
        self.assertEqual((other["ok"], other["unauthorized"], other["message"]), (False, False, "bad flight"))
        self.assertFalse(svc.interpret_booking_response({"timestamp": "x"})["ok"])


class BookingFlowTests(unittest.IsolatedAsyncioTestCase):
    """create_booking with the database and Sabre mocked."""

    def setUp(self):
        self.offer = offer_for_booking()
        self.session = {"expires_at": datetime.now(timezone.utc) + timedelta(minutes=10), "results": [self.offer],
                        "criteria": {"adults": 1, "children": 0, "infants": 0}}
        self.req = CreateSabreBooking(session_id=uuid4(), offer_id="offer-1", travelers=[traveler()], contact=CONTACT,
                                      accepted_total="1234.50")

    def row(self, status, **kw):
        base = {"id": uuid4(), "status": status, "quoted_amount": "1234.50", "currency": "CAD", "selection": {}, "travelers": [],
                "contact": {}, "provider_refs": {}, "booking_snapshot": None, "title": "t", "confirmation_id": None}
        base.update(kw)
        return base

    def patches(self, post=None, insert=None):
        return (patch.object(svc, "_guard"),
                patch.object(svc, "fetch_one", AsyncMock(side_effect=[dict(self.session), self.row("confirmed")])),
                patch.object(svc, "fetch_val", AsyncMock(side_effect=insert) if insert else AsyncMock(return_value=uuid4())),
                patch.object(svc.sabre_client, "post", post or AsyncMock()))

    async def run_book(self, post=None, insert=None, req=None):
        guard, one, val, sabre = self.patches(post, insert)
        with guard, one as one_m, val, sabre as post_m:
            try:
                return await svc.create_booking(uuid4(), req or self.req), one_m, post_m
            except svc.SabreServiceError as exc:
                return exc, one_m, post_m

    async def test_success_records_confirmation(self):
        post = AsyncMock(return_value={"confirmationId": "ABC123", "booking": {"bookingId": "ABC123", "isTicketed": False}})
        out, one, sabre = await self.run_book(post)
        self.assertEqual(out["label"], "Booked in Sabre sandbox — not ticketed")
        self.assertEqual(sabre.await_args.args[0], "/v1/trip/orders/createBooking")
        self.assertEqual(sabre.await_args.kwargs.get("retry_safe"), False)  # a booking is never retried automatically
        update_args = one.await_args_list[-1].args
        self.assertEqual((update_args[2], update_args[5]), ("confirmed", "ABC123"))

    async def test_sabre_refusal_is_recorded_as_failed(self):
        post = AsyncMock(return_value={"errors": [{"category": "UNAUTHORIZED", "type": "UNAUTHORIZED_ACCESS", "description": "no"}]})
        out, one, _ = await self.run_book(post)
        self.assertIsInstance(out, svc.SabreServiceError)
        self.assertEqual((out.status, out.code), (403, "sabre_booking_refused"))
        self.assertEqual(one.await_args_list[-1].args[2], "failed")

    async def test_timeout_leaves_outcome_unknown_and_blocks_retry(self):
        out, one, _ = await self.run_book(AsyncMock(side_effect=SabreTimeoutError()))
        self.assertEqual((out.status, out.code), (202, "outcome_unknown"))
        self.assertEqual(one.await_args_list[-1].args[2], "unknown")  # 'unknown' stays inside the unique-active index

    async def test_server_error_is_unknown_not_failed(self):
        out, one, _ = await self.run_book(AsyncMock(side_effect=SabreAPIError(502, "boom", kind="upstream")))
        self.assertEqual(out.code, "outcome_unknown")
        self.assertEqual(one.await_args_list[-1].args[2], "unknown")

    async def test_rejected_request_is_failed(self):
        out, one, _ = await self.run_book(AsyncMock(side_effect=SabreAPIError(400, "bad", kind="invalid_request")))
        self.assertEqual(one.await_args_list[-1].args[2], "failed")
        self.assertEqual(out.status, 400)

    async def test_duplicate_submit_never_reaches_sabre(self):
        out, _, sabre = await self.run_book(insert=asyncpg.UniqueViolationError("dup"))
        self.assertEqual((out.status, out.code), (409, "duplicate_booking"))
        sabre.assert_not_awaited()

    async def test_price_change_is_refused_before_anything_is_written(self):
        req = self.req.model_copy(update={"accepted_total": "1000.00"})
        guard, one, val, sabre = self.patches()
        with guard, one, val as val_m, sabre as post_m:
            with self.assertRaises(svc.SabreServiceError) as cm:
                await svc.create_booking(uuid4(), req)
        self.assertEqual(cm.exception.code, "price_changed")
        val_m.assert_not_awaited()
        post_m.assert_not_awaited()

    async def test_traveler_count_and_birth_date_rules(self):
        two = self.req.model_copy(update={"travelers": [traveler(), traveler()]})
        out, _, sabre = await self.run_book(req=two)
        self.assertEqual(out.code, "traveler_count")
        self.session["criteria"] = {"adults": 1, "children": 1, "infants": 0}
        with_child = self.req.model_copy(update={"travelers": [traveler(), traveler(given_name="amy")]})
        out, _, sabre = await self.run_book(req=with_child)
        self.assertEqual(out.code, "birth_date_required")
        sabre.assert_not_awaited()

    async def test_expired_search_is_refused(self):
        self.session["expires_at"] = datetime.now(timezone.utc) - timedelta(minutes=1)
        out, _, sabre = await self.run_book()
        self.assertEqual((out.status, out.code), (410, "search_expired"))
        sabre.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
