"""
Tests for the Duffel travel booking integration. Provider responses are mocked; no network and no database are used.
Run: python -m unittest tests.test_duffel_integration -v
"""
import hashlib
import hmac
import json
import os
import re
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import asyncpg
import httpx
from pydantic import ValidationError

os.environ.setdefault("JWT_SECRET", "x" * 40)

from models.duffel.duffel_model import (  # noqa: E402
    BookRequest, CancelConfirmRequest, CarSearchCriteria, FlightSearchCriteria, StaySearchCriteria, Traveler,
)
from services.duffel import duffel_mapping as dm  # noqa: E402
from services.duffel import duffel_service as svc  # noqa: E402
from services.duffel import duffel_webhook_service as hooks  # noqa: E402
from services.duffel.duffel_client import (  # noqa: E402
    DuffelAPIError, DuffelClient, DuffelConfig, DuffelConfigError, DuffelTimeoutError, validate_config,
    verify_webhook_signature,
)

FUTURE = date.today() + timedelta(days=40)


def cfg(**kw) -> DuffelConfig:
    base = dict(access_token="duffel_test_abc", environment="test", base_url="https://api.duffel.com", api_version="v2",
                webhook_secret="whsec", timeout_seconds=5, max_retries=2, allow_live=False)
    base.update(kw)
    return DuffelConfig(**base)


def sample_offer(total="233.79", expires_in_min=20):
    return {
        "id": "off_1", "total_amount": total, "total_currency": "USD", "base_amount": "200.00", "base_currency": "USD",
        "tax_amount": "33.79", "tax_currency": "USD",
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=expires_in_min)).isoformat(),
        "owner": {"iata_code": "IB", "name": "Iberia"},
        "conditions": {"refund_before_departure": {"allowed": True, "penalty_amount": "40.00", "penalty_currency": "USD"},
                       "change_before_departure": None},
        "payment_requirements": {"requires_instant_payment": False, "payment_required_by": "2026-11-01T13:54:10Z",
                                 "price_guarantee_expires_at": None},
        "passengers": [{"id": "pas_1", "type": "adult"}, {"id": "pas_2", "type": "child", "age": 8}],
        "slices": [{
            "duration": "PT15H20M",
            "segments": [
                {"id": "seg_1", "departing_at": "2026-12-10T22:00:00", "arriving_at": "2026-12-11T06:00:00",
                 "duration": "PT7H", "marketing_carrier_flight_number": "100", "operating_carrier_flight_number": "9100",
                 "marketing_carrier": {"iata_code": "IB", "name": "Iberia"},
                 "operating_carrier": {"iata_code": "XY", "name": "Partner Air"},
                 "origin": {"iata_code": "YYZ", "time_zone": "America/Toronto"},
                 "destination": {"iata_code": "MAD", "time_zone": "Europe/Madrid"}, "origin_terminal": "1",
                 "passengers": [{"cabin_class": "economy", "baggages": [{"type": "checked", "quantity": 1}]}]},
                {"id": "seg_2", "departing_at": "2026-12-11T08:00:00", "arriving_at": "2026-12-11T10:20:00",
                 "duration": "PT2H20M", "marketing_carrier_flight_number": "200", "operating_carrier_flight_number": "200",
                 "marketing_carrier": {"iata_code": "IB", "name": "Iberia"},
                 "operating_carrier": {"iata_code": "IB", "name": "Iberia"},
                 "origin": {"iata_code": "MAD", "time_zone": "Europe/Madrid"},
                 "destination": {"iata_code": "LHR", "time_zone": "Europe/London"},
                 "passengers": [{"cabin_class": "economy", "baggages": []}]},
            ],
        }],
    }


# ---------------------------------------------------------------------------
class TestSearchValidation(unittest.TestCase):
    def test_flight_valid(self):
        c = FlightSearchCriteria(origin="yyz", destination="lhr", departure_date=FUTURE, child_ages=[5])
        self.assertEqual((c.origin, c.destination), ("YYZ", "LHR"))

    def test_flight_rejections(self):
        base = dict(origin="YYZ", destination="LHR", departure_date=FUTURE)
        bad = [
            dict(base, destination="YYZ"),
            dict(base, departure_date=date.today() - timedelta(days=1)),
            dict(base, trip_type="round_trip"),
            dict(base, trip_type="round_trip", return_date=FUTURE - timedelta(days=1)),
            dict(base, child_ages=[1]),
            dict(base, cabin_class="luxury"),
            dict(base, origin="Y1Z"),
            dict(base, return_date=FUTURE),
        ]
        for payload in bad:
            with self.assertRaises(ValidationError, msg=str(payload)):
                FlightSearchCriteria(**payload)

    def test_stay_rules(self):
        loc = {"latitude": -24.38, "longitude": -128.32}
        ok = StaySearchCriteria(location=loc, check_in_date=FUTURE, check_out_date=FUTURE + timedelta(days=2), adults=2)
        self.assertEqual(ok.rooms, 1)
        for kw in (dict(check_out_date=FUTURE), dict(rooms=3, adults=2), dict(child_ages=[18]),
                   dict(check_in_date=date.today() + timedelta(days=400), check_out_date=date.today() + timedelta(days=401))):
            payload = dict(location=loc, check_in_date=FUTURE, check_out_date=FUTURE + timedelta(days=2), adults=2)
            payload.update(kw)
            with self.assertRaises(ValidationError, msg=str(kw)):
                StaySearchCriteria(**payload)

    def test_car_rules(self):
        base = dict(pickup_location={"latitude": 1, "longitude": 2}, pickup_date=FUTURE, pickup_time="10:00",
                    dropoff_date=FUTURE, dropoff_time="15:00", driver_age=30, residence_country_code="gb")
        self.assertEqual(CarSearchCriteria(**base).residence_country_code, "GB")
        for kw in (dict(dropoff_time="09:00"), dict(pickup_time="25:00"), dict(driver_age=17), dict(radius_km=11)):
            with self.assertRaises(ValidationError, msg=str(kw)):
                CarSearchCriteria(**{**base, **kw})


class TestProviderMapping(unittest.TestCase):
    def test_flight_offer(self):
        o = dm.map_flight_offer(sample_offer())
        s = o["slices"][0]
        self.assertEqual(o["total"], {"amount": "233.79", "currency": "USD"})
        self.assertEqual(o["passenger_count"], 2)
        self.assertEqual(o["average_per_passenger"]["amount"], "116.90")  # derived, labelled average
        self.assertEqual(s["stops"], 1)
        self.assertEqual(s["connections"][0]["layover_minutes"], 120)
        self.assertEqual(s["arrival_day_offset"], 1)
        self.assertEqual(s["duration_minutes"], 15 * 60 + 20)
        first = s["segments"][0]
        self.assertEqual(first["flight_number"], "IB100")
        self.assertEqual(first["operating_flight_number"], "XY9100")  # operating carrier surfaced when different
        self.assertEqual(first["operating_carrier"]["name"], "Partner Air")
        self.assertIsNone(s["segments"][1]["operating_carrier"])
        self.assertEqual(first["baggages"], [{"type": "checked", "quantity": 1}])
        self.assertIsNone(o["conditions"]["change_before_departure"])  # missing data is not invented
        self.assertEqual(o["conditions"]["refund_before_departure"]["penalty"], {"amount": "40.00", "currency": "USD"})
        self.assertEqual(o["airlines"], ["Iberia", "Partner Air"])

    def test_car_rate_and_quote(self):
        r = dm.map_car_rate({
            "id": "rae_1", "payment_type": "prepaid", "total_amount": "94.62", "total_currency": "GBP",
            "base_amount": "88.50", "base_currency": "GBP", "supplier": {"name": "Duffel Test Drive"},
            "car": {"name": "X", "max_passengers": 5, "baggage": {"large": 3, "small": 2}, "images": [{"url": "u"}]},
            "pickup_location": {"name": "P", "additional_information": [{"title": "t", "text": "x"}]},
        })
        self.assertEqual(r["total"], {"amount": "94.62", "currency": "GBP"})
        self.assertEqual(r["car"]["image_url"], "u")
        self.assertNotIn("or_similar", r["car"])  # never invented
        q = dm.map_car_quote({"id": "caq_1", "total_amount": "101.34", "total_currency": "GBP",
                              "conditions": [{"title": "Cancellation Policy", "text": "Free up to 24h"}]})
        self.assertEqual(q["conditions"][0]["title"], "Cancellation Policy")

    def test_stay_from_price_vs_quote(self):
        res = dm.map_stay_search_result({"id": "srr_1", "cheapest_rate_total_amount": "120.00",
                                         "cheapest_rate_currency": "GBP", "accommodation": {"id": "acc_1", "name": "H"}})
        self.assertEqual(res["from_price"]["kind"], "from")
        quote = dm.map_stay_quote({
            "id": "quo_1", "total_amount": "130.00", "total_currency": "GBP", "due_at_accommodation_amount": "10.00",
            "due_at_accommodation_currency": "GBP",
            "accommodation": {"rooms": [{"rates": [{"id": "rat_1", "total_amount": "130.00", "total_currency": "GBP",
                                                    "payment_type": "prepaid", "expires_at": "2099-01-01T00:00:00Z",
                                                    "cancellation_timeline": [{"before": "2099-01-01T00:00:00Z",
                                                                               "refund_amount": "130.00", "currency": "GBP"}]}]}]},
        })
        self.assertEqual(quote["kind"], "quote")
        self.assertEqual(quote["due_at_accommodation"]["amount"], "10.00")

    def test_stay_refund_now(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        tl = [{"before": "2026-12-05T00:00:00Z", "refund_amount": "100.00", "currency": "GBP"},
              {"before": "2026-12-09T00:00:00Z", "refund_amount": "50.00", "currency": "GBP"}]
        self.assertEqual(dm.stay_refund_now(tl, now)["refund"]["amount"], "100.00")
        self.assertEqual(dm.stay_refund_now(tl, datetime(2026, 12, 6, tzinfo=timezone.utc))["refund"]["amount"], "50.00")
        late = dm.stay_refund_now(tl, datetime(2026, 12, 20, tzinfo=timezone.utc))
        self.assertIsNone(late["refund"])
        self.assertTrue(late["known"])

    def test_normalize_order_states(self):
        order = {"id": "ord_1", "booking_reference": "ABC123", "total_amount": "10.50", "total_currency": "USD",
                 "type": "hold", "payment_status": {"awaiting_payment": True, "paid_at": None,
                                                    "payment_required_by": "2099-01-01T00:00:00Z"},
                 "documents": [], "cancelled_at": None, "slices": []}
        n = dm.normalize_order(order)
        self.assertEqual((n["booking_status"], n["payment_status"], n["fulfillment_status"]),
                         ("confirmed", "awaiting_payment", "not_ticketed"))  # reservation/payment/ticketing are separate
        self.assertEqual(n["total_amount"], Decimal("10.50"))
        order.update(cancelled_at="2026-01-01T00:00:00Z", payment_status={"paid_at": "2026-01-01T00:00:00Z"},
                     documents=[{"type": "electronic_ticket"}])
        n = dm.normalize_order(order)
        self.assertEqual((n["booking_status"], n["payment_status"], n["fulfillment_status"]),
                         ("cancelled", "paid", "ticketed"))

    def test_money_is_decimal_safe(self):
        self.assertEqual(dm.to_decimal("0.1") + dm.to_decimal("0.2"), Decimal("0.3"))
        self.assertTrue(dm.same_money("10.0", "usd", "10.00", "USD"))
        self.assertFalse(dm.same_money("10.00", "USD", "10.00", "CAD"))


class TestClientAndConfig(unittest.IsolatedAsyncioTestCase):
    def test_token_environment_consistency(self):
        validate_config(cfg())
        with self.assertRaises(DuffelConfigError):
            validate_config(cfg(access_token=""))
        with self.assertRaises(DuffelConfigError):
            validate_config(cfg(access_token="duffel_live_zzz"))  # live token in test env
        with self.assertRaises(DuffelConfigError):
            validate_config(cfg(environment="live", access_token="duffel_live_zzz"))  # live disabled by default
        with self.assertRaises(DuffelConfigError):
            validate_config(cfg(environment="live", access_token="duffel_test_zzz", allow_live=True))
        validate_config(cfg(environment="live", access_token="duffel_live_zzz", allow_live=True))

    def test_webhook_signature(self):
        body = b'{"id":"wev_1","type":"order.updated"}'
        ts = "1616202842"
        sig = hmac.new(b"whsec", ts.encode() + b"." + body, hashlib.sha256).hexdigest()
        self.assertTrue(verify_webhook_signature(body, f"t={ts},v1={sig}", "whsec"))
        self.assertFalse(verify_webhook_signature(body + b" ", f"t={ts},v1={sig}", "whsec"))   # tampered body
        self.assertFalse(verify_webhook_signature(body, f"t={ts},v1={sig}", "other"))           # wrong secret
        self.assertFalse(verify_webhook_signature(body, "garbage", "whsec"))
        self.assertFalse(verify_webhook_signature(body, None, "whsec"))
        self.assertFalse(verify_webhook_signature(body, f"t={ts},v1={sig}", ""))                # no secret configured

    async def test_headers_retries_and_error_parsing(self):
        calls = []

        def handler(request: httpx.Request):
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(503, json={"errors": [{"message": "busy"}]})
            return httpx.Response(200, json={"data": {"ok": True}})

        c = DuffelClient(cfg(), transport=httpx.MockTransport(handler))
        with patch("services.duffel.duffel_client.asyncio.sleep", new=AsyncMock()):
            out = await c.get("/places/suggestions", {"query": "lon"})
        self.assertEqual(out["data"]["ok"], True)
        self.assertEqual(len(calls), 2)  # GET retried
        h = calls[0].headers
        self.assertEqual(h["duffel-version"], "v2")
        self.assertEqual(h["authorization"], "Bearer duffel_test_abc")
        await c.aclose()

    async def test_post_is_not_retried_and_error_details_kept(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(422, json={"errors": [{"type": "validation_error", "code": "price_changed",
                                                         "message": "nope"}], "meta": {"request_id": "req_9"}})

        c = DuffelClient(cfg(), transport=httpx.MockTransport(handler))
        with self.assertRaises(DuffelAPIError) as ctx:
            await c.post("/air/orders", {"x": 1})
        self.assertEqual((ctx.exception.code, ctx.exception.request_id, ctx.exception.status), ("price_changed", "req_9", 422))
        self.assertEqual(json.loads(calls[0].content), {"data": {"x": 1}})
        self.assertEqual(len(calls), 1)
        await c.aclose()

    async def test_write_timeout_is_distinct_unknown_outcome(self):
        def handler(request):
            raise httpx.ReadTimeout("slow")

        c = DuffelClient(cfg(), transport=httpx.MockTransport(handler))
        with self.assertRaises(DuffelTimeoutError):
            await c.post("/air/orders", {"x": 1}, retry_safe=False)
        await c.aclose()

    async def test_access_required_detection(self):
        def handler(request):
            return httpx.Response(403, text="This feature is not enabled for your account. Please contact sales to get access")

        c = DuffelClient(cfg(), transport=httpx.MockTransport(handler))
        with self.assertRaises(DuffelAPIError) as ctx:
            await c.post("/stays/search", {})
        self.assertTrue(ctx.exception.access_required)
        await c.aclose()


# ---------------------------------------------------------------------------
class FakeDB:
    """Tiny in-memory stand-in for the data layer used by duffel_service (routes by SQL fragments)."""

    def __init__(self):
        self.checkouts, self.attempts, self.bookings, self.cancellations = {}, {}, {}, {}

    @staticmethod
    def sql(s):
        return " ".join(s.split())

    async def fetch_one(self, sql, *a):
        s = self.sql(sql)
        if s.startswith("SELECT * FROM duffel_checkouts WHERE id"):
            return self.checkouts.get(str(a[0]))
        if "FROM duffel_booking_attempts WHERE user_id = $1 AND idempotency_key" in s:
            return next((x for x in self.attempts.values() if str(x["user_id"]) == str(a[0]) and x["idempotency_key"] == a[1]), None)
        if "FROM duffel_booking_attempts WHERE checkout_id = $1 AND kind = 'create'" in s:
            return next((x for x in self.attempts.values() if str(x["checkout_id"]) == str(a[0])
                         and x["state"] in ("in_progress", "unknown", "needs_review", "succeeded")), None)
        if s.startswith("INSERT INTO duffel_booking_attempts"):
            live = [x for x in self.attempts.values() if str(x["checkout_id"]) == str(a[2])
                    and x["state"] in ("in_progress", "unknown", "needs_review", "succeeded")]
            if live:
                raise asyncpg.UniqueViolationError("dup")
            row = dict(id=a[0], user_id=a[1], checkout_id=a[2], product_type=a[3], idempotency_key=a[4], owner_user_id=a[5],
                       trip_id=a[6], state="in_progress", amount=a[7], currency=a[8], kind="create", booking_id=None,
                       error_code=None, error_message=None, provider_ref=None, created_at=datetime.now(timezone.utc))
            self.attempts[str(a[0])] = row
            return {"id": a[0]}
        if s.startswith("UPDATE duffel_checkouts SET total_amount"):
            c = self.checkouts[str(a[0])]
            c.update(total_amount=a[1], currency=a[2], quote_ref=a[3], summary=a[4], conditions=a[5], payment_type=a[6], expires_at=a[7])
            return c
        if s.startswith("SELECT * FROM duffel_bookings WHERE id"):
            return self.bookings.get(str(a[0]))
        if s.startswith("SELECT * FROM duffel_cancellations") or "FROM duffel_cancellations WHERE booking_id=$1 AND state='quoted'" in s:
            return next((c for c in self.cancellations.values() if c["state"] == "quoted"), None)
        if s.startswith("INSERT INTO duffel_cancellations"):
            row = dict(id=uuid4(), booking_id=a[0], provider_cancellation_id=a[1], state="quoted", refund_amount=a[2],
                       refund_currency=a[3], refund_to=a[4], expires_at=a[6])
            self.cancellations[str(row["id"])] = row
            return row
        raise AssertionError(f"unhandled fetch_one: {s[:120]}")

    async def fetch_val(self, sql, *a):
        s = self.sql(sql)
        if s.startswith("UPDATE duffel_booking_attempts SET state=$2"):
            at = self.attempts[str(a[0])]
            at.update(state=a[1], error_code=a[2], error_message=a[3])
            if a[5]:
                at["provider_ref"] = a[5]
            return 1
        if s.startswith("UPDATE duffel_checkouts SET status='expired'"):
            self.checkouts[str(a[0])]["status"] = "expired"
            return 1
        if s.startswith("UPDATE duffel_cancellations SET state='failed'"):
            self.cancellations[str(a[0])]["state"] = "failed"
            return 1
        if s.startswith("UPDATE duffel_cancellations SET state=$2"):
            self.cancellations[str(a[0])]["state"] = a[1]
            return 1
        if s.startswith("INSERT INTO duffel_booking_status_history"):
            return 1
        if s.startswith("SELECT 1 FROM users"):
            return 1
        raise AssertionError(f"unhandled fetch_val: {s[:120]}")


class ServiceTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = FakeDB()
        self.user = uuid4()
        self.env = patch.dict(os.environ, {"DUFFEL_SANDBOX_TOKEN": "duffel_test_abc", "DUFFEL_ENVIRONMENT": "test"})
        self.env.start()
        self.client = AsyncMock()
        self.patches = [
            patch.object(svc, "fetch_one", self.db.fetch_one), patch.object(svc, "fetch_val", self.db.fetch_val),
            patch.object(svc, "duffel_client", self.client),
            patch.object(svc, "has_admin_action", AsyncMock(return_value=False)),
            patch.object(svc, "notify_booking", AsyncMock()),
        ]
        for p in self.patches:
            p.start()
        self.persist = patch.object(svc, "_persist_booking", AsyncMock(
            return_value={"id": str(uuid4()), "title": "Flight", "product_type": "flight", "duffel_id": "ord_1",
                          "total": {"amount": "233.79", "currency": "USD"}, "environment": "test",
                          "owner_user_id": str(self.user), "booked_by_user_id": str(self.user), "supplier_reference": "ABC"}))
        self.persist_mock = self.persist.start()
        self.audit = patch("services.shared.core.audit_service.log_audit_event", AsyncMock())
        self.audit.start()

    def tearDown(self):
        for p in (*self.patches, self.persist, self.audit, self.env):
            p.stop()

    def add_checkout(self, user=None, product="flight", total="233.79", expires_in=20, status="ready"):
        cid = uuid4()
        self.db.checkouts[str(cid)] = dict(
            id=cid, user_id=user or self.user, session_id=uuid4(), product_type=product, provider_ref="off_1",
            quote_ref="off_1", total_amount=Decimal(total), currency="USD", payment_type=None, summary="{}", conditions="{}",
            requirements=json.dumps({"passengers": [{"id": "pas_1", "type": "adult"}, {"id": "pas_2", "type": "child"}],
                                     "payment_requirements": {"requires_instant_payment": False}}),
            environment="test", status=status, expires_at=datetime.now(timezone.utc) + timedelta(minutes=expires_in))
        return cid

    def req(self, cid, key="key-0000001", total="233.79", **kw):
        pax = [Traveler(passenger_id=p, title="mr", given_name="A", family_name="B", born_on=date(1990, 1, 1), gender="m",
                        email="a@b.co", phone_number="+14165550100") for p in ("pas_1", "pas_2")]
        return BookRequest(checkout_id=cid, idempotency_key=key, accepted_total=total, accepted_currency="USD",
                           travelers=kw.pop("travelers", pax), confirmed=kw.pop("confirmed", True), **kw)

    def supplier_offer(self, total="233.79", **kw):
        self.client.get.return_value = {"data": sample_offer(total, **kw)}


class TestPriceChangeAndExpiry(ServiceTestCase):
    async def test_price_change_requires_reacceptance_and_blocks_purchase(self):
        cid = self.add_checkout()
        self.supplier_offer("250.00")  # supplier now charges more than the user accepted
        res = await svc.book(self.user, self.req(cid))
        self.assertEqual(res["status"], "price_changed")
        self.assertEqual(res["current"], {"amount": "250.00", "currency": "USD"})
        self.client.post.assert_not_called()                      # nothing purchased
        self.assertEqual(self.db.attempts, {})
        self.assertEqual(self.db.checkouts[str(cid)]["total_amount"], Decimal("250.00"))  # authoritative price stored
        # user accepts the new price -> purchase proceeds at the SUPPLIER total
        self.client.post.return_value = {"data": {"id": "ord_1", "type": "instant", "slices": [], "total_amount": "250.00",
                                                  "total_currency": "USD"}}
        res = await svc.book(self.user, self.req(cid, key="key-0000002", total="250.00"))
        self.assertEqual(res["status"], "booked")
        sent = self.client.post.call_args.args[1]
        self.assertEqual(sent["payments"][0]["amount"], "250.00")

    async def test_client_submitted_price_is_never_authoritative(self):
        cid = self.add_checkout()
        self.supplier_offer("233.79")
        res = await svc.book(self.user, self.req(cid, total="1.00"))  # tampered low price
        self.assertEqual(res["status"], "price_changed")
        self.client.post.assert_not_called()

    async def test_expired_offer_detected(self):
        cid = self.add_checkout()
        self.supplier_offer(expires_in_min=-5)
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc.book(self.user, self.req(cid))
        self.assertEqual((ctx.exception.status, ctx.exception.code), (410, "offer_expired"))
        self.client.post.assert_not_called()

    async def test_expired_checkout_and_quote(self):
        cid = self.add_checkout(expires_in=-1)
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc.book(self.user, self.req(cid))
        self.assertEqual(ctx.exception.status, 410)
        self.assertEqual(self.db.checkouts[str(cid)]["status"], "expired")
        # supplier-side expiry of a stay quote
        self.client.post.return_value = {"data": {"id": "quo_1", "total_amount": "1.00", "total_currency": "GBP",
                                                  "accommodation": {"rooms": [{"rates": [{"id": "r", "expires_at": "2000-01-01T00:00:00Z"}]}]}}}
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc._revalidate("stay", "rat_1")
        self.assertEqual(ctx.exception.code, "quote_expired")

    async def test_confirmation_required(self):
        cid = self.add_checkout()
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc.book(self.user, self.req(cid, confirmed=False))
        self.assertEqual(ctx.exception.code, "confirmation_required")


class TestOwnershipAndDelegation(ServiceTestCase):
    async def test_cannot_book_another_users_checkout(self):
        cid = self.add_checkout(user=uuid4())
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc.book(self.user, self.req(cid))
        self.assertEqual(ctx.exception.status, 404)

    async def test_on_behalf_requires_permission(self):
        cid = self.add_checkout()
        self.supplier_offer()
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc.book(self.user, self.req(cid, on_behalf_of_user_id=uuid4()))
        self.assertEqual(ctx.exception.status, 403)
        with patch.object(svc, "has_admin_action", AsyncMock(return_value=True)):
            self.client.post.return_value = {"data": {"id": "ord_1", "slices": [], "total_amount": "233.79", "total_currency": "USD"}}
            res = await svc.book(self.user, self.req(cid, on_behalf_of_user_id=uuid4()))
        self.assertEqual(res["status"], "booked")

    async def test_booking_access_rules(self):
        row = {"owner_user_id": self.user, "booked_by_user_id": uuid4()}
        await svc._assert_can_access(self.user, row)                       # owner
        await svc._assert_can_access(row["booked_by_user_id"], row)        # authorised booker
        with self.assertRaises(svc.DuffelServiceError) as ctx:             # stranger
            await svc._assert_can_access(uuid4(), row)
        self.assertEqual(ctx.exception.status, 404)
        with patch.object(svc, "has_admin_action", AsyncMock(return_value=True)):
            await svc._assert_can_access(uuid4(), row)                     # admin permission

    async def test_selection_must_belong_to_users_search_session(self):
        sid = uuid4()
        sess = dict(id=sid, user_id=uuid4(), product_type="flight", provider_refs=["off_1"],
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=5))

        async def fetch_one(sql, *a):
            return sess

        with patch.object(svc, "fetch_one", fetch_one):
            with self.assertRaises(svc.DuffelServiceError) as ctx:        # someone else's session
                await svc._owned_session(self.user, sid, "flight", "off_1")
            self.assertEqual(ctx.exception.status, 404)
            sess["user_id"] = self.user
            with self.assertRaises(svc.DuffelServiceError) as ctx:        # offer id not in that session
                await svc._owned_session(self.user, sid, "flight", "off_999")
            self.assertEqual(ctx.exception.code, "not_in_session")
            self.assertEqual((await svc._owned_session(self.user, sid, "flight", "off_1"))["id"], sid)

    async def test_traveler_validation(self):
        cid = self.add_checkout()
        self.supplier_offer()
        one = [Traveler(passenger_id="pas_1", given_name="A", family_name="B")]
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc.book(self.user, self.req(cid, travelers=one))
        self.assertEqual(ctx.exception.code, "invalid_travelers")
        self.client.post.assert_not_called()


class TestDuplicatePreventionAndUnknownOutcome(ServiceTestCase):
    async def test_successful_booking_is_one_purchase_and_replay_is_safe(self):
        cid = self.add_checkout()
        self.supplier_offer()
        self.client.post.return_value = {"data": {"id": "ord_1", "slices": [], "total_amount": "233.79", "total_currency": "USD"}}
        first = await svc.book(self.user, self.req(cid))
        self.assertEqual(first["status"], "booked")
        self.assertEqual(self.client.post.call_count, 1)
        body = self.client.post.call_args.args[1]
        self.assertIn("attempt_id", body["metadata"])
        self.assertNotIn("@", json.dumps(body["metadata"]))              # no PII in supplier metadata
        # double click with the same key, and a brand-new key for the same checkout: neither buys again
        self.db.attempts[next(iter(self.db.attempts))].update(state="succeeded", booking_id=uuid4())
        with patch.object(svc, "_booking_view_by_id", AsyncMock(return_value={"id": "b"})):
            again = await svc.book(self.user, self.req(cid))
            other_key = await svc.book(self.user, self.req(cid, key="different-key-1"))
        self.assertTrue(again["replayed"] and other_key["replayed"])
        self.assertEqual(self.client.post.call_count, 1)

    async def test_timeout_marks_unknown_and_blocks_rebuy(self):
        cid = self.add_checkout()
        self.supplier_offer()
        self.client.post.side_effect = DuffelTimeoutError()
        res = await svc.book(self.user, self.req(cid))
        self.assertEqual(res["status"], "pending_verification")
        attempt = next(iter(self.db.attempts.values()))
        self.assertEqual(attempt["state"], "unknown")
        # user clicks again with a fresh key -> no second supplier purchase
        self.client.post.reset_mock()
        res2 = await svc.book(self.user, self.req(cid, key="another-key-22"))
        self.assertEqual(res2["status"], "pending_verification")
        self.client.post.assert_not_called()

    async def test_supplier_5xx_is_unknown_but_4xx_is_definitive_and_retryable(self):
        cid = self.add_checkout()
        self.supplier_offer()
        self.client.post.side_effect = DuffelAPIError(500, "boom", request_id="r1")
        res = await svc.book(self.user, self.req(cid))
        self.assertEqual(res["status"], "pending_verification")
        # separate checkout with a definitive rejection -> attempt failed, a new attempt is allowed
        cid2 = self.add_checkout()
        self.client.post.side_effect = DuffelAPIError(422, "declined", code="payment_declined")
        with self.assertRaises(svc.DuffelServiceError):
            await svc.book(self.user, self.req(cid2, key="key-for-second"))
        failed = [a for a in self.db.attempts.values() if str(a["checkout_id"]) == str(cid2)][0]
        self.assertEqual(failed["state"], "failed")
        self.client.post.side_effect = None
        self.client.post.return_value = {"data": {"id": "ord_2", "slices": [], "total_amount": "233.79", "total_currency": "USD"}}
        res = await svc.book(self.user, self.req(cid2, key="key-for-third1"))
        self.assertEqual(res["status"], "booked")

    async def test_local_save_failure_after_purchase_does_not_cause_rebuy(self):
        cid = self.add_checkout()
        self.supplier_offer()
        self.client.post.return_value = {"data": {"id": "ord_77", "slices": [], "total_amount": "233.79", "total_currency": "USD"}}
        self.persist_mock.side_effect = RuntimeError("db down")
        res = await svc.book(self.user, self.req(cid))
        self.assertEqual(res["status"], "pending_verification")
        attempt = next(iter(self.db.attempts.values()))
        self.assertEqual((attempt["state"], attempt["provider_ref"]), ("unknown", "ord_77"))  # reference durably recorded
        self.client.post.reset_mock()
        res2 = await svc.book(self.user, self.req(cid, key="retry-key-0001"))
        self.assertEqual(res2["status"], "pending_verification")
        self.client.post.assert_not_called()


class TestReconciliation(unittest.IsolatedAsyncioTestCase):
    def attempt(self, **kw):
        base = dict(id=uuid4(), kind="create", product_type="flight", provider_ref=None, context=json.dumps({"environment": "test"}),
                    created_at=datetime.now(timezone.utc) - timedelta(minutes=30), booking_id=None, state="unknown")
        base.update(kw)
        return base

    async def run_with(self, attempt, supplier_items=None, remote=None):
        persist = AsyncMock(return_value={"id": "b1", "title": "Flight"})
        marks = AsyncMock()
        with patch.object(hooks.svc, "_persist_booking", persist), patch.object(hooks.svc, "_mark_attempt", marks), \
                patch.object(hooks.svc, "notify_booking", AsyncMock()), \
                patch.object(hooks.svc, "fetch_remote", AsyncMock(return_value=remote)), \
                patch.object(hooks, "fetch_one", AsyncMock(return_value=None)), patch.object(hooks, "fetch_val", AsyncMock()), \
                patch.object(hooks.duffel_client, "get", AsyncMock(return_value={"data": supplier_items or []})):
            out = await hooks._reconcile_attempt(attempt)
        return out, persist, marks

    async def test_unknown_attempt_that_actually_succeeded_is_recovered(self):
        a = self.attempt()
        order = {"id": "ord_5", "metadata": {"attempt_id": str(a["id"])}, "total_amount": "1.00", "total_currency": "USD",
                 "slices": [], "created_at": datetime.now(timezone.utc).isoformat()}
        out, persist, _ = await self.run_with(a, supplier_items=[order])
        self.assertEqual(out, "resolved")
        persist.assert_awaited_once()

    async def test_recovery_from_stored_provider_reference(self):
        a = self.attempt(provider_ref="ord_9")
        out, persist, _ = await self.run_with(a, remote={"id": "ord_9", "slices": [], "total_amount": "1", "total_currency": "USD"})
        self.assertEqual(out, "resolved")
        persist.assert_awaited_once()

    async def test_not_found_is_only_confirmed_failed_after_grace_period(self):
        out, persist, marks = await self.run_with(self.attempt(), supplier_items=[])
        self.assertEqual(out, "failed_confirmed")
        self.assertEqual(marks.await_args.args[1], "failed")
        persist.assert_not_awaited()
        out, _, marks = await self.run_with(self.attempt(created_at=datetime.now(timezone.utc) - timedelta(minutes=2)), supplier_items=[])
        self.assertEqual(out, "pending")
        marks.assert_not_awaited()

    async def test_cars_without_list_endpoint_wait_then_need_review(self):
        out, _, _ = await self.run_with(self.attempt(product_type="car"))
        self.assertEqual(out, "pending")
        out, _, marks = await self.run_with(self.attempt(product_type="car", created_at=datetime.now(timezone.utc) - timedelta(hours=30)))
        self.assertEqual(out, "needs_review")


class TestCancellation(ServiceTestCase):
    def add_booking(self, product="flight", status="confirmed"):
        bid = uuid4()
        self.db.bookings[str(bid)] = dict(
            id=bid, owner_user_id=self.user, booked_by_user_id=self.user, product_type=product, duffel_id="ord_1",
            booking_status=status, payment_status="paid", fulfillment_status="ticketed", conditions="{}", summary="{}",
            currency="USD", total_amount=Decimal("100"), supplier_reference="R", last_synced_at=None)
        return bid

    async def test_flight_cancellation_quote_then_confirm_success(self):
        bid = self.add_booking()
        self.client.post.return_value = {"data": {"id": "ore_1", "refund_amount": "80.00", "refund_currency": "USD",
                                                  "refund_to": "balance", "expires_at": "2099-01-01T00:00:00Z"}}
        quote = await svc.quote_cancellation(self.user, bid)
        self.assertEqual(quote["refund"], {"amount": "80.00", "currency": "USD"})
        self.assertEqual(quote["refund_to"], "balance")
        self.assertTrue(quote["requires_confirmation"])
        self.client.post.reset_mock()
        cancelled_view = {"booking_status": "cancelled", "title": "t"}
        with patch.object(svc, "sync_booking_row", AsyncMock(return_value=(cancelled_view, True))):
            with self.assertRaises(svc.DuffelServiceError):                 # no explicit confirmation
                await svc.confirm_cancellation(self.user, bid, CancelConfirmRequest(accepted_refund="80.00", confirmed=False))
            with self.assertRaises(svc.DuffelServiceError) as ctx:           # refund differs from what user saw
                await svc.confirm_cancellation(self.user, bid, CancelConfirmRequest(accepted_refund="10.00", confirmed=True))
            self.assertEqual(ctx.exception.code, "refund_mismatch")
            res = await svc.confirm_cancellation(self.user, bid, CancelConfirmRequest(accepted_refund="80.00", confirmed=True))
        self.assertEqual(res["status"], "cancelled")
        self.assertEqual(self.client.post.call_args.args[0], "/air/order_cancellations/ore_1/actions/confirm")

    async def test_cancellation_failure_leaves_booking_untouched(self):
        bid = self.add_booking()
        self.client.post.return_value = {"data": {"id": "ore_1", "refund_amount": "0.00", "refund_currency": "USD",
                                                  "refund_to": "balance", "expires_at": "2099-01-01T00:00:00Z"}}
        await svc.quote_cancellation(self.user, bid)
        self.client.post.side_effect = DuffelAPIError(422, "cannot cancel", code="order_not_cancellable")
        with patch.object(svc, "_log_history", AsyncMock()), patch.object(svc, "sync_booking_row", AsyncMock()) as sync:
            with self.assertRaises(svc.DuffelServiceError) as ctx:
                await svc.confirm_cancellation(self.user, bid, CancelConfirmRequest(accepted_refund="0.00", confirmed=True))
        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(next(iter(self.db.cancellations.values()))["state"], "failed")
        sync.assert_not_awaited()  # (outcome was definitive; no state change to refresh)

    async def test_already_cancelled_and_stranger_rejected(self):
        bid = self.add_booking(status="cancelled")
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc.quote_cancellation(self.user, bid)
        self.assertEqual(ctx.exception.code, "already_cancelled")
        bid2 = self.add_booking()
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc.quote_cancellation(uuid4(), bid2)
        self.assertEqual(ctx.exception.status, 404)

    async def test_car_quote_shows_terms_without_inventing_refund(self):
        bid = self.add_booking(product="car")
        res = await svc.quote_cancellation(self.user, bid)
        self.assertIsNone(res["refund"])
        self.assertIsNone(res["penalty"])
        self.client.post.assert_not_called()


class TestWebhooks(unittest.IsolatedAsyncioTestCase):
    def signed(self, payload, secret="whsec"):
        body = json.dumps(payload).encode()
        ts = "1700000000"
        return body, f"t={ts},v1=" + hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()

    async def test_rejects_bad_or_missing_signature_without_persisting(self):
        body, sig = self.signed({"id": "wev_1", "type": "order.updated"})
        fetch_one = AsyncMock()
        with patch.dict(os.environ, {"DUFFEL_SANDBOX_TOKEN": "duffel_test_a", "DUFFEL_WEBHOOK_SECRET": "whsec"}), \
                patch.object(hooks, "fetch_one", fetch_one):
            for bad in (None, "t=1,v1=abc", sig.replace("v1=", "v1=0")):
                with self.assertRaises(hooks.WebhookError) as ctx:
                    await hooks.handle_webhook(body, bad)
                self.assertEqual(ctx.exception.status, 401)
            fetch_one.assert_not_awaited()
        with patch.dict(os.environ, {"DUFFEL_WEBHOOK_SECRET": ""}):
            with self.assertRaises(hooks.WebhookError) as ctx:
                await hooks.handle_webhook(body, sig)
            self.assertEqual(ctx.exception.status, 503)

    async def test_persisted_before_processing_and_duplicates_deduped(self):
        body, sig = self.signed({"id": "wev_1", "type": "order.updated", "live_mode": False,
                                 "data": {"object": {"id": "ord_1"}}})
        order = []

        async def fetch_one(sql, *a):
            order.append("insert" if "INSERT INTO duffel_webhook_events" in sql else "select")
            if "INSERT INTO duffel_webhook_events" in sql:
                return {"id": 1} if len(order) == 1 else None            # second delivery hits ON CONFLICT
            return {"status": "processed"}

        process = AsyncMock(return_value="processed")
        with patch.dict(os.environ, {"DUFFEL_SANDBOX_TOKEN": "duffel_test_a", "DUFFEL_WEBHOOK_SECRET": "whsec"}), \
                patch.object(hooks, "fetch_one", fetch_one), patch.object(hooks, "process_event", process):
            first = await hooks.handle_webhook(body, sig)
            second = await hooks.handle_webhook(body, sig)
        self.assertEqual(first["status"], "processed")
        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(order[0], "insert")        # persisted first
        process.assert_awaited_once()               # duplicate not processed again

    async def test_processing_failure_returns_error_so_duffel_retries(self):
        body, sig = self.signed({"id": "wev_2", "type": "order.updated", "data": {"object": {"id": "ord_1"}}})
        with patch.dict(os.environ, {"DUFFEL_SANDBOX_TOKEN": "duffel_test_a", "DUFFEL_WEBHOOK_SECRET": "whsec"}), \
                patch.object(hooks, "fetch_one", AsyncMock(return_value={"id": 1})), patch.object(hooks, "fetch_val", AsyncMock()), \
                patch.object(hooks, "process_event", AsyncMock(side_effect=RuntimeError("boom"))):
            with self.assertRaises(hooks.WebhookError) as ctx:
                await hooks.handle_webhook(body, sig)
        self.assertEqual(ctx.exception.status, 500)

    async def test_event_uses_authoritative_state_and_notifies_after_update(self):
        ev = {"event_id": "wev_3", "event_type": "order.updated",
              "payload": {"id": "wev_3", "live_mode": False, "data": {"object": {"id": "ord_1"}}}}
        row = {"id": uuid4(), "duffel_id": "ord_1"}
        calls = []

        async def sync(r, source, actor):
            calls.append("sync")
            return {"booking_status": "cancelled", "title": "T"}, True

        async def notify(*a, **k):
            calls.append("notify")

        async def fetch_one(sql, *a):
            return ev if "FROM duffel_webhook_events" in sql else row

        with patch.dict(os.environ, {"DUFFEL_SANDBOX_TOKEN": "duffel_test_a"}), patch.object(hooks, "fetch_one", fetch_one), \
                patch.object(hooks, "fetch_val", AsyncMock()), patch.object(hooks.svc, "sync_booking_row", sync), \
                patch.object(hooks.svc, "notify_booking", notify):
            self.assertEqual(await hooks.process_event("wev_3"), "processed")
        self.assertEqual(calls, ["sync", "notify"])

    async def test_live_event_ignored_in_test_environment(self):
        ev = {"event_id": "wev_4", "event_type": "order.updated", "payload": {"id": "wev_4", "live_mode": True, "data": {}}}
        fv = AsyncMock()
        with patch.dict(os.environ, {"DUFFEL_SANDBOX_TOKEN": "duffel_test_a"}), \
                patch.object(hooks, "fetch_one", AsyncMock(return_value=ev)), patch.object(hooks, "fetch_val", fv):
            self.assertEqual(await hooks.process_event("wev_4"), "ignored")


class TestPendingSupplierConfirmation(ServiceTestCase):
    async def test_message_only_response_is_unknown_not_booked(self):
        """Duffel answers uncertain bookings with HTTP 200/202 + a message and no booking id; the webhook decides."""
        cid = self.add_checkout()
        self.supplier_offer()
        self.client.post.return_value = {"data": {"message": "The booking is pending confirmation. A webhook will follow."}}
        res = await svc.book(self.user, self.req(cid))
        self.assertEqual(res["status"], "pending_verification")
        self.assertEqual(next(iter(self.db.attempts.values()))["state"], "unknown")
        self.persist_mock.assert_not_awaited()
        self.client.post.reset_mock()
        self.assertEqual((await svc.book(self.user, self.req(cid, key="other-key-0003")))["status"], "pending_verification")
        self.client.post.assert_not_called()

    def test_card_only_rates_are_gated(self):
        ok, note = svc._payment_supported("car", {"payment_type": "prepaid"})
        self.assertFalse(ok)
        self.assertIn("card", note)
        self.assertFalse(svc._payment_supported("car", {"payment_type": "guarantee"})[0])
        self.assertTrue(svc._payment_supported("car", {"payment_type": "postpaid"})[0])
        self.assertTrue(svc._payment_supported("flight", {"payment_type": None})[0])
        self.assertFalse(svc._payment_supported("stay", {"payment_type": "prepaid", "summary": {"rate": {"available_payment_methods": ["card"]}}})[0])
        self.assertTrue(svc._payment_supported("stay", {"payment_type": "prepaid", "summary": {"rate": {"available_payment_methods": ["balance", "card"]}}})[0])

    async def test_unsupported_payment_blocks_booking_before_any_attempt(self):
        cid = self.add_checkout(product="car")
        self.db.checkouts[str(cid)]["requirements"] = json.dumps({"payment_supported": False, "payment_note": "card needed"})
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc.book(self.user, self.req(cid))
        self.assertEqual(ctx.exception.code, "payment_method_unsupported")
        self.assertEqual(self.db.attempts, {})

    async def test_webhook_completes_pending_attempt_and_fails_rejected_one(self):
        aid = uuid4()
        attempt = {"id": aid, "product_type": "car", "provider_ref": None, "context": json.dumps({"environment": "test"})}
        persist = AsyncMock(return_value={"id": "b", "title": "Car"})
        marks = AsyncMock()
        remote = {"id": "cbk_1", "status": "confirmed", "reference": "R1", "total_amount": "10", "total_currency": "GBP"}
        with patch.object(hooks.svc, "fetch_remote", AsyncMock(return_value=remote)), patch.object(hooks.svc, "_persist_booking", persist),                 patch.object(hooks.svc, "_mark_attempt", marks), patch.object(hooks.svc, "notify_booking", AsyncMock()),                 patch.object(hooks, "fetch_one", AsyncMock(return_value=None)):
            out = await hooks._resolve_attempt_from_event(attempt, {"id": "cbk_1", "metadata": {"attempt_id": str(aid)}}, "cars_booking.confirmed")
            self.assertEqual(out, "attempt completed")
            persist.assert_awaited_once()
            out = await hooks._resolve_attempt_from_event(attempt, {"id": "cbk_1"}, "cars_booking.failed")
            self.assertEqual(out, "attempt marked failed")
            self.assertEqual(marks.await_args.args[1], "failed")
            persist.assert_awaited_once()  # no booking created for the failure


class TestSqlParameterTyping(unittest.TestCase):
    def test_reused_parameters_are_cast_consistently(self):
        """Regression: `state=$2` plus `$2 IN (...)` made Postgres reject the statement (AmbiguousParameterError)."""
        import inspect
        src = inspect.getsource(svc)
        self.assertIn("CASE WHEN $2::varchar IN ('failed','succeeded')", src)
        self.assertIn("state=$2::varchar, confirmed_at=CASE WHEN $2::varchar='confirmed'", src)

    def test_friendly_supplier_message_for_dob_mismatch(self):
        err = svc._supplier_error(DuffelAPIError(422, "x", code="born_on_does_not_match"))
        self.assertIn("date of birth", err.detail)
        self.assertEqual(err.status, 422)


class TestDirectory(ServiceTestCase):
    def test_merge_prefers_graph_detail_and_keeps_portal_id(self):
        portal = [{"id": uuid4(), "email": "Ann@Corp.com", "full_name": "Ann P", "department": "Ops", "job_title": None}]
        graph = [{"id": "oid1", "displayName": "Ann Peters", "givenName": "Ann", "surname": "Peters", "mail": "ann@corp.com",
                  "jobTitle": "Pilot", "mobilePhone": "+1 416 555 0100", "businessPhones": ["+1 416 555 0111"],
                  "officeLocation": "Toronto", "accountEnabled": True},
                 {"id": "oid2", "displayName": "Bob", "userPrincipalName": "bob@corp.com"}]
        out = svc.merge_directory(portal, graph)
        ann = next(u for u in out if u["email"] == "ann@corp.com")
        self.assertTrue(ann["in_portal"] and ann["in_graph"])
        self.assertEqual((ann["given_name"], ann["job_title"], ann["department"], ann["office_location"]),
                         ("Ann", "Pilot", "Ops", "Toronto"))
        self.assertEqual(ann["business_phones"], ["+1 416 555 0111"])
        bob = next(u for u in out if u["email"] == "bob@corp.com")
        self.assertIsNone(bob["portal_user_id"])      # Graph-only person: can be a traveler, not a booking owner
        self.assertIsNone(bob["mobile_phone"])        # missing data is not invented

    async def test_directory_requires_on_behalf_permission(self):
        with self.assertRaises(svc.DuffelServiceError) as ctx:
            await svc.search_directory(self.user, "ann")
        self.assertEqual(ctx.exception.status, 403)


class TestLocationLookup(unittest.IsolatedAsyncioTestCase):
    async def test_airport_suggestions_carry_country_code(self):
        res = await svc.search_locations("toronto")
        self.assertTrue(res)
        pearson = next(r for r in res if "(YYZ)" in r["label"])
        self.assertEqual(pearson["country_code"], "CA")
        london = await svc.search_locations("heathrow")
        self.assertEqual(next(r for r in london if "(LHR)" in r["label"])["country_code"], "GB")


class TestSchemaSanity(unittest.TestCase):
    def test_no_card_data_columns_and_money_is_numeric(self):
        from postgresql_db.schemas.setup_duffel_schema import CREATE_DUFFEL_TABLES_SQL as sql
        low = sql.lower()
        for forbidden in ("card_number", "cvc", "cvv", "pan "):
            self.assertNotIn(forbidden, low)
        self.assertNotRegex(low, r"(amount|total)\w*\s+(double|float|real)")
        self.assertIn("uq_duffel_attempt_checkout_active", low)  # DB-level duplicate-purchase guard


class SandboxTestOfferTests(unittest.TestCase):
    @staticmethod
    def offer(iata, dep="2026-12-14T10:03:00", arr="2026-12-14T11:47:00", dur=284, price="250.00"):
        seg = {"departing_at": dep, "arriving_at": arr, "duration_minutes": dur}
        return {"owner": {"iata_code": iata}, "slices": [{"departing_at": dep, "arriving_at": arr, "segments": [seg]}],
                "total": {"amount": price}}

    def test_flag_test_offers(self):
        offers = [
            self.offer("ZZ", price="241.00"),                       # Duffel Airways, the documented test airline
            self.offer("AA", price="238.00"),                       # lookalike: identical timing to the ZZ offer
            self.offer("AC", dep="2026-12-14T20:40:00", arr="2026-12-14T22:47:00", dur=307, price="350.00"),
            self.offer("AC", dep="2026-12-14T09:15:00", arr="2026-12-14T11:22:00", dur=307, price="420.00"),
        ]
        out = dm.flag_test_offers(offers)
        self.assertEqual([o["is_test_offer"] for o in out], [True, True, False, False])

    def test_no_zz_offer_means_nothing_is_flagged(self):
        offers = [self.offer("AA"), self.offer("BA")]  # live-style response: same timing but no test airline present
        self.assertEqual([o["is_test_offer"] for o in dm.flag_test_offers(offers)], [False, False])

    def test_different_segments_with_same_endpoints_are_not_flagged(self):
        zz = self.offer("ZZ")
        other = self.offer("AA", dur=290)  # same departure/arrival text but a different segment duration
        self.assertEqual([o["is_test_offer"] for o in dm.flag_test_offers([zz, other])], [True, False])


if __name__ == "__main__":
    unittest.main()
