"""
Unit tests for Navan Travel & Expense API Integration.
Uses mocked responses (does not call live Navan API in automated tests).
"""
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone

import httpx

from services.navan.navan_client import (
    NavanClient,
    NavanConfig,
    NavanAPIError,
    NavanAuthError,
    NavanForbiddenError,
    NavanRateLimitError,
    NavanServerError,
    to_unix_epoch_seconds,
    normalize_booking,
    normalize_expense,
    link_bookings_and_expenses,
    get_group_events,
)


class TestNavanDateConversion(unittest.TestCase):
    """Tests for to_unix_epoch_seconds helper."""

    def test_integer_seconds_passthrough(self):
        sec = 1767225600
        self.assertEqual(to_unix_epoch_seconds(sec), 1767225600)

    def test_millisecond_conversion(self):
        # 1767225600000 ms -> 1767225600 sec
        ms = 1767225600000
        self.assertEqual(to_unix_epoch_seconds(ms), 1767225600)

    def test_datetime_conversion_utc(self):
        dt = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(to_unix_epoch_seconds(dt), 1767225600)

    def test_date_string_start_and_end_of_day(self):
        # 2026-01-01 start of day (00:00:00 UTC)
        start_ts = to_unix_epoch_seconds("2026-01-01", is_end_of_day=False)
        self.assertEqual(start_ts, 1767225600)

        # 2026-01-01 end of day (23:59:59 UTC)
        end_ts = to_unix_epoch_seconds("2026-01-01", is_end_of_day=True)
        self.assertEqual(end_ts, 1767225600 + 86399)

    def test_iso_string_conversion(self):
        iso_str = "2026-09-15T15:57:25.778Z"
        ts = to_unix_epoch_seconds(iso_str)
        self.assertIsInstance(ts, int)
        self.assertGreater(ts, 1767225600)

    def test_invalid_date_raises_error(self):
        with self.assertRaises(ValueError):
            to_unix_epoch_seconds("not-a-valid-date")
        with self.assertRaises(ValueError):
            to_unix_epoch_seconds(None)


class TestNavanTokenManager(unittest.IsolatedAsyncioTestCase):
    """Tests for token acquisition, caching, and refresh."""

    @patch("services.navan.navan_client.httpx.AsyncClient")
    async def test_get_access_token_success_and_cache(self, mock_client_cls):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "access_token": "test-mock-bearer-token-12345",
            "expires_in": 3600,
            "company_uuid": "comp-uuid-99",
            "scope": "bookings:read liquid:read",
        }

        mock_http_client = AsyncMock()
        mock_http_client.post.return_value = mock_resp
        mock_client_cls.return_value.__aenter__.return_value = mock_http_client

        client = NavanClient(client_id="mock_id", client_secret="mock_secret")
        token1 = await client.get_access_token()
        self.assertEqual(token1, "test-mock-bearer-token-12345")
        self.assertEqual(mock_http_client.post.call_count, 1)

        # Second call should use cache without HTTP post
        token2 = await client.get_access_token()
        self.assertEqual(token2, "test-mock-bearer-token-12345")
        self.assertEqual(mock_http_client.post.call_count, 1)

    @patch("services.navan.navan_client.httpx.AsyncClient")
    async def test_token_auth_failure_raises_navan_auth_error(self, mock_client_cls):
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_resp.text = "Invalid client credentials"

        mock_http_client = AsyncMock()
        mock_http_client.post.return_value = mock_resp
        mock_client_cls.return_value.__aenter__.return_value = mock_http_client

        client = NavanClient(client_id="bad_id", client_secret="bad_secret")
        with self.assertRaises(NavanAuthError):
            await client.get_access_token(force_refresh=True)


class TestNavanErrorHandling(unittest.IsolatedAsyncioTestCase):
    """Tests for structured handling of 400, 401, 403, 429, and 500 responses."""

    @patch.object(NavanClient, "get_access_token", new_callable=AsyncMock)
    @patch("services.navan.navan_client.httpx.AsyncClient")
    async def test_401_triggers_single_refresh_and_retry(self, mock_client_cls, mock_get_token):
        mock_get_token.return_value = "token-xyz"

        mock_401 = MagicMock(status_code=401, headers={}, text="Unauthorized")
        mock_200 = MagicMock(status_code=200, headers={}, json=lambda: {"data": []})

        mock_http_client = AsyncMock()
        mock_http_client.request.side_effect = [mock_401, mock_200]
        mock_client_cls.return_value.__aenter__.return_value = mock_http_client

        client = NavanClient(client_id="id", client_secret="secret")
        resp = await client.request("GET", "/v1/bookings", max_retries=1)
        self.assertEqual(resp.status_code, 200)
        # 1st call for attempt 1, 2nd call for force_refresh, 3rd call at start of attempt 2
        self.assertEqual(mock_get_token.call_count, 3)

    @patch.object(NavanClient, "get_access_token", new_callable=AsyncMock)
    @patch("services.navan.navan_client.httpx.AsyncClient")
    async def test_403_raises_forbidden_with_diagnostics(self, mock_client_cls, mock_get_token):
        mock_get_token.return_value = "token-xyz"

        mock_403 = MagicMock(
            status_code=403,
            headers={"x-request-id": "req-403-abc"},
            text='{"error":"Forbidden","message":"Access forbidden. Please contact Navan support."}',
        )
        mock_http_client = AsyncMock()
        mock_http_client.request.return_value = mock_403
        mock_client_cls.return_value.__aenter__.return_value = mock_http_client

        client = NavanClient(client_id="id", client_secret="secret")
        with self.assertRaises(NavanForbiddenError) as ctx:
            await client.request("GET", "/v1/liquid/reports", max_retries=0)

        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(ctx.exception.request_id, "req-403-abc")

    @patch.object(NavanClient, "get_access_token", new_callable=AsyncMock)
    @patch("services.navan.navan_client.httpx.AsyncClient")
    async def test_500_server_error_captures_diagnostics(self, mock_client_cls, mock_get_token):
        mock_get_token.return_value = "token-xyz"

        mock_500 = MagicMock(
            status_code=500,
            headers={"x-request-id": "req-500-err"},
            text='{"statusCode":500,"message":"An unexpected error occurred."}',
        )
        mock_http_client = AsyncMock()
        mock_http_client.request.return_value = mock_500
        mock_client_cls.return_value.__aenter__.return_value = mock_http_client

        client = NavanClient(client_id="id", client_secret="secret")
        with self.assertRaises(NavanServerError) as ctx:
            await client.request("GET", "/v1/bookings", max_retries=0)

        self.assertEqual(ctx.exception.status_code, 500)
        self.assertEqual(ctx.exception.request_id, "req-500-err")


class TestNavanPaginationAndDeduplication(unittest.IsolatedAsyncioTestCase):
    """Tests for paginated booking retrieval without dropping or duplicating records."""

    @patch.object(NavanClient, "request", new_callable=AsyncMock)
    async def test_fetch_all_pages_and_deduplication(self, mock_request):
        page0_body = {
            "data": [
                {"bookingId": "B101", "bookingType": "FLIGHT", "grandTotal": 400.0, "eventName": "Tech Summit"},
                {"bookingId": "B102", "bookingType": "HOTEL", "grandTotal": 250.0, "eventName": "Tech Summit"},
            ],
            "page": {"currentPage": 0, "totalPages": 2, "pageSize": 2, "totalElements": 3},
        }
        page1_body = {
            "data": [
                {"bookingId": "B102", "bookingType": "HOTEL", "grandTotal": 250.0, "eventName": "Tech Summit"},  # duplicate
                {"bookingId": "B103", "bookingType": "CAR", "grandTotal": 150.0, "eventName": "Tech Summit"},
            ],
            "page": {"currentPage": 1, "totalPages": 2, "pageSize": 2, "totalElements": 3},
        }

        mock_resp0 = MagicMock(status_code=200, json=lambda: page0_body)
        mock_resp1 = MagicMock(status_code=200, json=lambda: page1_body)
        mock_request.side_effect = [mock_resp0, mock_resp1]

        client = NavanClient(client_id="id", client_secret="secret")
        res = await client.fetch_bookings(
            created_from=1767225600,
            created_to=1792713599,
            size=2,
            fetch_all_pages=True,
        )

        self.assertEqual(res["count"], 3)  # Deduplicated from 4 items to 3 unique IDs
        b_ids = [b["booking_id"] for b in res["bookings"]]
        self.assertEqual(b_ids, ["B101", "B102", "B103"])
        self.assertIn("raw_data", res["bookings"][0])


class TestNavanNormalizationAndLinking(unittest.TestCase):
    """Tests for record normalization and verified identifier linking."""

    def test_normalize_booking(self):
        raw = {
            "bookingId": "B-999",
            "bookingType": "FLIGHT",
            "bookingStatus": "CONFIRMED",
            "grandTotal": 542.50,
            "currency": "USD",
            "startDate": "2026-09-15T12:00:00Z",
            "endDate": "2026-09-20T18:00:00Z",
            "passengers": [{"person": {"name": "Jane Doe", "email": "jane@example.com", "employeeId": "EMP-42"}}],
            "eventName": "Annual Leadership Summit",
            "transactions": [
                {"id": "TX-1", "totalPrice": 542.50, "transactionType": "CHARGE", "paymentMethod": "VISA 4242"}
            ],
        }

        norm = normalize_booking(raw)
        self.assertEqual(norm["booking_id"], "B-999")
        self.assertEqual(norm["booking_type"], "FLIGHT")
        self.assertEqual(norm["traveler_name"], "Jane Doe")
        self.assertEqual(norm["traveler_email"], "jane@example.com")
        self.assertEqual(norm["employee_id"], "EMP-42")
        self.assertEqual(norm["amount"], 542.50)
        self.assertEqual(len(norm["transactions"]), 1)
        self.assertEqual(norm["transactions"][0]["expense_id"], "TX-1")

    def test_link_bookings_and_expenses_verified_only(self):
        bookings = [
            {"booking_id": "B-1", "transactions": []},
            {"booking_id": "B-2", "transactions": []},
        ]
        expenses = [
            {"expense_id": "E-1", "booking_id": "B-1", "amount": 100.0},
            {"expense_id": "E-2", "booking_id": "B-99", "amount": 50.0},  # unlinked (no matching booking)
            {"expense_id": "E-3", "booking_id": None, "amount": 25.0},   # unlinked
        ]

        linked_res = link_bookings_and_expenses(bookings, expenses)
        self.assertEqual(linked_res["linked_count"], 1)
        self.assertEqual(linked_res["unlinked_count"], 2)
        self.assertEqual(linked_res["linked_expenses"][0]["expense_id"], "E-1")
        self.assertEqual(len(bookings[0]["transactions"]), 1)


if __name__ == "__main__":
    unittest.main()
