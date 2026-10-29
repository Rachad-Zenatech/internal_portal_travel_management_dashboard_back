"""
Navan API Integration Client & Service.

Provides:
1. NavanConfig: Environment configuration loader.
2. Structured Exceptions: NavanAPIError, NavanAuthError, NavanForbiddenError,
   NavanRateLimitError, NavanServerError.
3. Safe Date Conversion: Converts dates, datetimes, and strings to integer int64 Unix epoch seconds.
4. NavanClient:
   - OAuth 2.0 client credentials token management with in-memory caching and safe expiration buffer.
   - Resilient HTTP request execution with 401 single-refresh, 429 backoff, and 500 diagnostic capture.
   - Separate fetch_bookings() and fetch_expenses() methods with date filtering, complete pagination,
     deduplication, and raw record preservation.
   - Record normalization and verified identifier linking.
   - Group events reconstruction for accordion viewing.
"""
import os
import time
import logging
import asyncio
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Union

import httpx
from dotenv import load_dotenv

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 1. Structured Exceptions
# ---------------------------------------------------------------------------
class NavanAPIError(Exception):
    """Base exception for Navan API errors."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        request_id: Optional[str] = None,
        timestamp: Optional[str] = None,
        path: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.request_id = request_id
        self.timestamp = timestamp or datetime.now(timezone.utc).isoformat()
        self.path = path
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error": self.__class__.__name__,
            "message": self.message,
            "status_code": self.status_code,
            "request_id": self.request_id,
            "timestamp": self.timestamp,
            "path": self.path,
            "details": self.details,
        }


class NavanAuthError(NavanAPIError):
    """Raised when authentication fails (HTTP 401) and token refresh cannot resolve it."""
    pass


class NavanForbiddenError(NavanAPIError):
    """Raised when access is forbidden (HTTP 403), e.g. scope missing or product not provisioned."""
    pass


class NavanRateLimitError(NavanAPIError):
    """Raised when rate limits are exceeded (HTTP 429) after retry attempts."""
    pass


class NavanServerError(NavanAPIError):
    """Raised when Navan servers return 5xx errors repeatedly."""
    pass


# ---------------------------------------------------------------------------
# 2. Environment & Config
# ---------------------------------------------------------------------------
class NavanConfig:
    """Loads and holds Navan API configuration from environment variables."""

    _last_loaded: float = 0.0

    @classmethod
    def _reload_if_needed(cls):
        now = time.time()
        if now - cls._last_loaded > 30.0:
            load_dotenv(override=True)
            cls._last_loaded = now

    @classmethod
    def get_client_id(cls) -> str:
        cls._reload_if_needed()
        val = os.getenv("NAVAN_CLIENT_ID", "").strip().strip('"').strip("'")
        if ":" in val and "client" in val.lower():
            val = val.split(":", 1)[1].strip()
        return val

    @classmethod
    def get_client_secret(cls) -> str:
        cls._reload_if_needed()
        val = (
            os.getenv("NAVAN_CLIENT_SECRET", "")
            or os.getenv("NAVAN_SECRET_KEY", "")
        ).strip().strip('"').strip("'")
        if ":" in val and ("secret" in val.lower() or "key" in val.lower()):
            val = val.split(":", 1)[1].strip()
        return val

    @classmethod
    def get_base_url(cls) -> str:
        cls._reload_if_needed()
        url = (
            os.getenv("NAVAN_BASE_URL", "")
            or os.getenv("NAVAN_API_BASE", "")
            or "https://api.navan.com"
        ).strip().strip('"').strip("'")
        return url.rstrip("/")

    @classmethod
    def get_token_url(cls) -> str:
        cls._reload_if_needed()
        url = os.getenv("NAVAN_TOKEN_URL", "").strip().strip('"').strip("'")
        return url if url else "https://api.navan.com/ta-auth/oauth/token"

    @classmethod
    def get_expense_endpoint(cls) -> Optional[str]:
        cls._reload_if_needed()
        val = os.getenv("NAVAN_EXPENSE_ENDPOINT", "").strip()
        return val if val else None

    @classmethod
    def get_expense_report_type(cls) -> str:
        cls._reload_if_needed()
        return os.getenv("NAVAN_EXPENSE_REPORT_TYPE", "TRANSACTIONS").strip()


# ---------------------------------------------------------------------------
# 3. Date Conversion Helpers (Strict int64 Unix Epoch Seconds)
# ---------------------------------------------------------------------------
def to_unix_epoch_seconds(val: Any, is_end_of_day: bool = False) -> int:
    """
    Converts various date representations into integer int64 Unix epoch seconds (UTC).
    Navan API requires integer int64 values for date filters. Passing strings causes HTTP 500.

    Supports:
    - int / float (if milliseconds > 1e11, converts to seconds)
    - datetime (assumes UTC if naive)
    - date strings (YYYY-MM-DD) -> sets 00:00:00 or 23:59:59 UTC
    - ISO 8601 strings
    """
    if val is None:
        raise ValueError("Cannot convert None to Unix epoch timestamp")

    if isinstance(val, (int, float)):
        # If timestamp is in milliseconds (e.g. 1767225600000 > 1e11), convert to seconds
        if val > 1e11:
            return int(val // 1000)
        return int(val)

    if isinstance(val, datetime):
        if val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
        return int(val.timestamp())

    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            i_val = int(s)
            if i_val > 1e11:
                return int(i_val // 1000)
            return i_val

        # Handle YYYY-MM-DD
        if len(s) == 10 and s[4] == "-" and s[7] == "-":
            try:
                base_dt = datetime.strptime(s, "%Y-%m-%d")
                if is_end_of_day:
                    dt = base_dt.replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
                else:
                    dt = base_dt.replace(hour=0, minute=0, second=0, tzinfo=timezone.utc)
                return int(dt.timestamp())
            except ValueError:
                pass

        # Handle ISO strings
        try:
            iso_str = s.replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except Exception as e:
            raise ValueError(f"Unable to parse date string '{s}' into Unix timestamp: {e}")

    raise TypeError(f"Unsupported date format for Navan API: {type(val)} ({val})")


# ---------------------------------------------------------------------------
# 4. OAuth 2.0 Client & Resilient HTTP Service
# ---------------------------------------------------------------------------
class NavanClient:
    """
    OAuth 2.0 Token Manager and resilient HTTP client for Navan API.
    - Authenticates via POST to NAVAN_TOKEN_URL with client_credentials.
    - Caches access_token in memory using expires_in minus 300s safety buffer.
    - Automatically refreshes token ONCE when expired or if 401 Unauthorized occurs.
    - Exponential backoff retry logic for 429 Too Many Requests and transient 5xx errors.
    - Captures safe diagnostic details for errors (X-Request-Id, timestamp, sanitized error).
    - Never exposes client secrets or tokens in logs or error messages.
    """

    def __init__(
        self,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        base_url: Optional[str] = None,
        token_url: Optional[str] = None,
        timeout: float = 30.0,
    ):
        self._client_id = client_id
        self._client_secret = client_secret
        self._base_url = base_url
        self._token_url = token_url
        self._timeout = timeout

        # In-memory token cache
        self._access_token: Optional[str] = None
        self._token_expires_at: float = 0.0
        self._company_uuid: Optional[str] = None
        self._scope: Optional[str] = None
        self._lock = asyncio.Lock()

    @property
    def client_id(self) -> str:
        return self._client_id or NavanConfig.get_client_id()

    @property
    def client_secret(self) -> str:
        return self._client_secret or NavanConfig.get_client_secret()

    @property
    def base_url(self) -> str:
        return (self._base_url or NavanConfig.get_base_url()).rstrip("/")

    @property
    def token_url(self) -> str:
        return self._token_url or NavanConfig.get_token_url()

    async def get_access_token(self, force_refresh: bool = False) -> str:
        """
        Retrieves valid access token from cache or exchanges credentials for a new one.
        Caches the token in memory with expires_in minus 300-second safety buffer.
        """
        now = time.time()
        if not force_refresh and self._access_token and now < self._token_expires_at:
            return self._access_token

        async with self._lock:
            # Double check after acquiring lock
            now = time.time()
            if not force_refresh and self._access_token and now < self._token_expires_at:
                return self._access_token

            cid = self.client_id
            csec = self.client_secret
            if not cid or not csec:
                raise NavanAuthError("Navan credentials missing: NAVAN_CLIENT_ID or NAVAN_CLIENT_SECRET is not configured.")

            payload = {
                "grant_type": "client_credentials",
                "client_id": cid,
                "client_secret": csec,
            }
            headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            }

            logger.info("Requesting OAuth2 token from Navan token endpoint.")
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.post(self.token_url, data=payload, headers=headers)
            except Exception as net_err:
                raise NavanAuthError(f"Network error connecting to Navan token endpoint: {net_err}")

            if resp.status_code != 200:
                sanitized_msg = resp.text[:250].replace(csec, "[REDACTED]")
                logger.error("Navan OAuth2 token exchange failed with status %d: %s", resp.status_code, sanitized_msg)
                raise NavanAuthError(
                    f"Navan OAuth2 token exchange failed with status {resp.status_code}",
                    status_code=resp.status_code,
                    details={"response": sanitized_msg},
                )

            try:
                data = resp.json()
            except Exception:
                raise NavanAuthError("Navan OAuth response was not valid JSON.")

            token = data.get("access_token")
            if not token:
                raise NavanAuthError("Navan OAuth response missing access_token.")

            expires_in = int(data.get("expires_in", 43200))
            safety_buffer = 300
            effective_lifetime = max(60, expires_in - safety_buffer)

            self._access_token = token
            self._token_expires_at = time.time() + effective_lifetime
            self._company_uuid = data.get("company_uuid")
            self._scope = data.get("scope")

            logger.info("Acquired Navan OAuth2 token (expires_in=%ds, scope=%s)", expires_in, self._scope)
            return token

    async def request(
        self,
        method: str,
        endpoint_or_url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        max_retries: int = 3,
        backoff_base: float = 1.0,
    ) -> httpx.Response:
        """
        Executes an authenticated HTTP request to Navan with:
        - Bearer token injection
        - Automatic token refresh ONCE on 401 Unauthorized
        - Exponential backoff retry logic for 429 Too Many Requests and transient 5xx errors
        - Clear capture of request ID, timestamp, and sanitized error bodies
        """
        url = (
            endpoint_or_url
            if endpoint_or_url.startswith("http://") or endpoint_or_url.startswith("https://")
            else f"{self.base_url}/{endpoint_or_url.lstrip('/')}"
        )

        req_headers = dict(headers or {})
        req_headers.setdefault("Accept", "application/json")

        attempt = 0
        refreshed_on_401 = False

        while True:
            attempt += 1
            token = await self.get_access_token()
            req_headers["Authorization"] = f"Bearer {token}"

            try:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    resp = await client.request(
                        method=method,
                        url=url,
                        params=params,
                        json=json_data,
                        headers=req_headers,
                    )
            except (httpx.RequestError, httpx.TimeoutException) as req_err:
                if attempt > max_retries:
                    logger.error("Navan network request failed after %d attempts: %s", attempt, req_err)
                    raise NavanAPIError(f"Navan network failure: {req_err}", details={"url": url, "method": method})
                sleep_time = backoff_base * (2 ** (attempt - 1))
                logger.warning("Navan network error '%s'. Backing off for %.2fs...", req_err, sleep_time)
                await asyncio.sleep(sleep_time)
                continue

            req_id = resp.headers.get("x-request-id") or resp.headers.get("request-id")

            # 1. Check for 401 Unauthorized (expired / revoked token) -> Refresh ONCE
            if resp.status_code == 401:
                if not refreshed_on_401:
                    logger.warning("Navan returned 401 Unauthorized. Forcing token refresh and retrying once...")
                    refreshed_on_401 = True
                    await self.get_access_token(force_refresh=True)
                    continue
                else:
                    raise NavanAuthError(
                        "Navan authentication failed after token refresh (401 Unauthorized).",
                        status_code=401,
                        request_id=req_id,
                        path=url,
                    )

            # 2. Check for 403 Forbidden (insufficient scopes or product not provisioned)
            if resp.status_code == 403:
                err_text = resp.text[:300]
                logger.warning("Navan returned 403 Forbidden on %s: %s", url, err_text)
                raise NavanForbiddenError(
                    f"Navan access forbidden (403): {err_text}",
                    status_code=403,
                    request_id=req_id,
                    path=url,
                    details={"response": err_text},
                )

            # 3. Check for 400 Bad Request (parameter format / validation errors)
            if resp.status_code == 400:
                err_text = resp.text[:300]
                logger.error("Navan returned 400 Bad Request on %s: %s", url, err_text)
                raise NavanAPIError(
                    f"Navan Bad Request (400): {err_text}",
                    status_code=400,
                    request_id=req_id,
                    path=url,
                    details={"response": err_text, "params": params},
                )

            # 4. Check for 429 Too Many Requests
            if resp.status_code == 429:
                if attempt > max_retries:
                    raise NavanRateLimitError(
                        "Navan rate limit exceeded (429) after retry attempts.",
                        status_code=429,
                        request_id=req_id,
                        path=url,
                    )
                retry_after_hdr = resp.headers.get("Retry-After")
                sleep_time = float(retry_after_hdr) if (retry_after_hdr and retry_after_hdr.isdigit()) else (backoff_base * (2 ** (attempt - 1)))
                logger.warning("Navan 429 rate limit. Backing off for %.2fs...", sleep_time)
                await asyncio.sleep(sleep_time)
                continue

            # 5. Check for 5xx Server Errors
            if 500 <= resp.status_code <= 599:
                if attempt > max_retries:
                    sanitized_body = resp.text[:400]
                    logger.error(
                        "Navan repeated 5xx error after %d attempts (status=%d, req_id=%s, url=%s): %s",
                        attempt,
                        resp.status_code,
                        req_id,
                        url,
                        sanitized_body,
                    )
                    raise NavanServerError(
                        f"Navan server error ({resp.status_code}): please verify endpoint or date format (int64 seconds required).",
                        status_code=resp.status_code,
                        request_id=req_id,
                        path=url,
                        details={"response": sanitized_body, "params": params},
                    )
                sleep_time = backoff_base * (2 ** (attempt - 1))
                logger.warning("Navan %d server error. Retrying in %.2fs (attempt %d/%d)...", resp.status_code, sleep_time, attempt, max_retries)
                await asyncio.sleep(sleep_time)
                continue

            return resp

    # -----------------------------------------------------------------------
    # 5. Booking Retrieval (GET /v1/bookings)
    # -----------------------------------------------------------------------
    async def fetch_bookings(
        self,
        *,
        trip_uuid: Optional[str] = None,
        booking_uuid: Optional[str] = None,
        start_date_from: Optional[Union[int, float, datetime, str]] = None,
        start_date_to: Optional[Union[int, float, datetime, str]] = None,
        created_from: Optional[Union[int, float, datetime, str]] = None,
        created_to: Optional[Union[int, float, datetime, str]] = None,
        updated_from: Optional[Union[int, float, datetime, str]] = None,
        updated_to: Optional[Union[int, float, datetime, str]] = None,
        page: int = 0,
        size: int = 10,
        fetch_all_pages: bool = False,
        include_transactions: bool = True,
        booking_type: Optional[str] = None,
        booking_status: Optional[str] = None,
        max_pages: int = 50,
    ) -> Dict[str, Any]:
        """
        Retrieves company travel bookings (flights, hotels, car rentals, and trains) from Navan.
        - Scoped trip query: GET /v1/bookings?tripUuid=<tripUuid>&includeTransactions=true pulls all bookings in a trip/group event.
        - Single booking query: GET /v1/bookings?bookingUuid=<bookingUuid>&includeTransactions=true.
        - Date filtering: GET /v1/bookings?createdFrom=<epoch>&createdTo=<epoch>&includeTransactions=true or startDateFrom=<epoch>&startDateTo=<epoch>&includeTransactions=true.
        - Automatically converts date inputs to int64 Unix epoch seconds (UTC).
        - includeTransactions: strictly toggles transaction details (default: true).
        """
        params: Dict[str, Any] = {
            "size": size,
            "includeTransactions": "true" if include_transactions else "false",
        }

        if trip_uuid and str(trip_uuid).strip():
            params["tripUuid"] = str(trip_uuid).strip()
        if booking_uuid and str(booking_uuid).strip():
            params["bookingUuid"] = str(booking_uuid).strip()

        # Determine date range parameters (strictly int64 seconds)
        if start_date_from is not None or start_date_to is not None:
            if start_date_from is not None:
                params["startDateFrom"] = to_unix_epoch_seconds(start_date_from, is_end_of_day=False)
            if start_date_to is not None:
                params["startDateTo"] = to_unix_epoch_seconds(start_date_to, is_end_of_day=True)
        elif created_from is not None or created_to is not None:
            if created_from is not None:
                params["createdFrom"] = to_unix_epoch_seconds(created_from, is_end_of_day=False)
            if created_to is not None:
                params["createdTo"] = to_unix_epoch_seconds(created_to, is_end_of_day=True)
        elif updated_from is not None or updated_to is not None:
            if updated_from is not None:
                params["updatedFrom"] = to_unix_epoch_seconds(updated_from, is_end_of_day=False)
            if updated_to is not None:
                params["updatedTo"] = to_unix_epoch_seconds(updated_to, is_end_of_day=True)
        elif not trip_uuid and not booking_uuid:
            # Fallback default lookback only when broad queries are requested without explicit filters
            t_from = to_unix_epoch_seconds("2026-01-01", is_end_of_day=False)
            t_to = to_unix_epoch_seconds(datetime.now(timezone.utc), is_end_of_day=True)
            params["createdFrom"] = t_from
            params["createdTo"] = t_to

        if booking_type and booking_type.upper() != "ALL":
            params["bookingType"] = booking_type.upper()
        if booking_status and booking_status.upper() != "ALL":
            params["bookingStatus"] = booking_status.upper()

        all_raw_bookings: List[Dict[str, Any]] = []
        seen_ids = set()
        cur_page = page
        cur_cursor: Optional[str] = None
        total_elements: Optional[int] = None
        total_pages: Optional[int] = None

        for page_idx in range(max_pages):
            call_params = dict(params)
            if cur_cursor:
                call_params["cursor"] = cur_cursor
            else:
                call_params["page"] = cur_page

            resp = await self.request("GET", "/v1/bookings", params=call_params)
            body = resp.json()

            items = body.get("data")
            if not isinstance(items, list):
                items = body.get("bookings") or body.get("content") or []

            # Deduplicate by bookingId or uuid or id
            for item in items:
                b_id = str(item.get("bookingId") or item.get("id") or item.get("uuid") or "")
                if b_id and b_id in seen_ids:
                    continue
                if b_id:
                    seen_ids.add(b_id)
                all_raw_bookings.append(item)

            page_meta = body.get("page")
            if isinstance(page_meta, dict):
                total_elements = page_meta.get("totalElements")
                total_pages = page_meta.get("totalPages", 1)
                cur_page_meta = page_meta.get("currentPage", page_meta.get("number", cur_page))
                if not fetch_all_pages or (cur_page_meta + 1) >= total_pages or len(items) == 0:
                    break
                cur_page = cur_page_meta + 1
            else:
                next_cursor = body.get("nextCursor") or body.get("next_cursor")
                if next_cursor:
                    cur_cursor = next_cursor
                else:
                    if not fetch_all_pages or len(items) < size:
                        break
                    cur_page += 1

        # Normalize bookings
        normalized_bookings = [normalize_booking(b) for b in all_raw_bookings]

        return {
            "source": "navan_api",
            "endpoint": "/v1/bookings",
            "count": len(normalized_bookings),
            "total_elements": total_elements or len(normalized_bookings),
            "total_pages": total_pages or 1,
            "page": page,
            "size": size,
            "bookings": normalized_bookings,
        }

    async def fetch_trip_bookings(
        self,
        trip_uuid: str,
        include_transactions: bool = True,
    ) -> Dict[str, Any]:
        """
        Retrieves all bookings tied to a specific group trip or invited trip:
        GET /v1/bookings?tripUuid=<trip-uuid>&includeTransactions=true
        """
        return await self.fetch_bookings(
            trip_uuid=trip_uuid,
            fetch_all_pages=True,
            include_transactions=include_transactions,
        )

    async def fetch_single_booking(
        self,
        booking_uuid: str,
        include_transactions: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """
        Retrieves a single booking by bookingUuid:
        GET /v1/bookings?bookingUuid=<booking-uuid>&includeTransactions=true
        """
        res = await self.fetch_bookings(
            booking_uuid=booking_uuid,
            size=1,
            fetch_all_pages=False,
            include_transactions=include_transactions,
        )
        bookings = res.get("bookings", [])
        return bookings[0] if bookings else None

    # -----------------------------------------------------------------------
    # 6. Expense Retrieval (GET /v1/liquid/reports or configurable)
    # -----------------------------------------------------------------------
    async def fetch_expenses(
        self,
        *,
        from_date: Optional[Union[int, float, datetime, str]] = None,
        to_date: Optional[Union[int, float, datetime, str]] = None,
        page: int = 0,
        size: int = 50,
        fetch_all_pages: bool = False,
        report_type: Optional[str] = None,
        endpoint: Optional[str] = None,
        max_pages: int = 20,
    ) -> Dict[str, Any]:
        """
        Retrieves company expense/transaction data from Navan Liquid API.
        - Supports independent pagination and date filtering.
        - Handles 403 Forbidden with clear diagnostic notice when Liquid is not provisioned.
        - Normalizes expense records while preserving raw_data.
        """
        route = endpoint or NavanConfig.get_expense_endpoint()
        if not route:
            return {
                "source": "navan_api",
                "endpoint": None,
                "status": "disabled",
                "count": 0,
                "expenses": [],
            }
        rep_type = report_type or NavanConfig.get_expense_report_type()

        params: Dict[str, Any] = {
            "reportType": rep_type,
            "page": page,
            "size": size,
        }

        if from_date is not None:
            params["dateFrom"] = to_unix_epoch_seconds(from_date, is_end_of_day=False)
        if to_date is not None:
            params["dateTo"] = to_unix_epoch_seconds(to_date, is_end_of_day=True)

        all_raw_expenses: List[Dict[str, Any]] = []
        cur_page = page

        try:
            for _ in range(max_pages):
                call_params = dict(params)
                call_params["page"] = cur_page

                resp = await self.request("GET", route, params=call_params)
                body = resp.json()

                items = body.get("data")
                if not isinstance(items, list):
                    items = body.get("expenses") or body.get("transactions") or body.get("reports") or []

                all_raw_expenses.extend(items)

                page_meta = body.get("page")
                if isinstance(page_meta, dict):
                    total_pages = page_meta.get("totalPages", 1)
                    if not fetch_all_pages or (cur_page + 1) >= total_pages or len(items) == 0:
                        break
                    cur_page += 1
                else:
                    if not fetch_all_pages or len(items) < size:
                        break
                    cur_page += 1

            normalized_expenses = [normalize_expense(e) for e in all_raw_expenses]
            return {
                "source": "navan_api",
                "endpoint": route,
                "status": "success",
                "count": len(normalized_expenses),
                "expenses": normalized_expenses,
            }

        except NavanForbiddenError as fe:
            logger.info("Navan expense retrieval unprovisioned: %s", fe.message)
            return {
                "source": "navan_api",
                "endpoint": route,
                "status": "forbidden",
                "status_code": 403,
                "count": 0,
                "expenses": [],
                "error": "Liquid Expense API returned 403 Forbidden.",
                "diagnostics": (
                    "The OAuth token includes 'liquid:read' scope, but Liquid Expense management "
                    "is not enabled or provisioned on your Navan company account. "
                    "Please contact Navan Support or your Navan Customer Success Manager to enable "
                    "Navan Liquid Expense API access for this Client ID."
                ),
            }
        except Exception as e:
            logger.error("Failed to fetch Navan expenses: %s", e)
            return {
                "source": "navan_api",
                "endpoint": route,
                "status": "error",
                "count": 0,
                "expenses": [],
                "error": str(e),
            }

    async def get_users(self, page: int = 0, size: int = 100) -> Dict[str, Any]:
        """
        Navan /v1/users is disabled as the OAuth access token is strictly scoped to the Bookings API.
        Returns empty roster without making outbound HTTP calls to prevent 403 Forbidden warnings.
        """
        return {"data": [], "page": {"totalPages": 0, "totalElements": 0}}

    async def fetch_trip_timeline(self, trip_uuid: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves rich trip timeline details from:
        https://app.navan.com/api/admin/trips/timeline?tripUuid={tripUuid}&tripItemMapIncluded=true
        Extracts sampleCarModel, carImageUrl, numPassengers, numBags, automatic, manual, electric.
        Supports admin session cookie / token via NAVAN_SESSION_COOKIE or NAVAN_ADMIN_TOKEN.
        """
        if not trip_uuid:
            return None

        admin_cookie = os.getenv("NAVAN_SESSION_COOKIE") or os.getenv("NAVAN_ADMIN_TOKEN")
        headers = {
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        }
        if admin_cookie:
            if "ta_token=" in admin_cookie or "session=" in admin_cookie or ";" in admin_cookie:
                headers["Cookie"] = admin_cookie
            else:
                headers["Authorization"] = f"Bearer {admin_cookie}"
        else:
            try:
                token = await self.get_access_token()
                headers["Authorization"] = f"Bearer {token}"
            except Exception:
                pass

        url = f"https://app.navan.com/api/admin/trips/timeline?tripUuid={trip_uuid}&tripItemMapIncluded=true"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.get(url, headers=headers)
                if res.status_code == 200:
                    return res.json()
                elif res.status_code == 401:
                    logger.debug(f"Navan timeline endpoint 401 on {url}: Requires admin session cookie.")
                    return None
        except Exception as e:
            logger.debug(f"Navan timeline fetch error: {e}")
            return None
        return None



# ---------------------------------------------------------------------------
# 7. Record Normalization Functions (Zero Invention of Fields)
# ---------------------------------------------------------------------------
def normalize_booking(raw: Dict[str, Any]) -> Dict[str, Any]:
    """
    Normalizes a booking record strictly from raw API fields without inventing data.
    Preserves raw_data for complete auditability and troubleshooting.
    """
    booking_id = str(raw.get("bookingId") or raw.get("id") or raw.get("uuid") or "")
    booking_type = str(raw.get("bookingType") or raw.get("type") or "OTHER").upper()
    booking_status = str(raw.get("bookingStatus") or raw.get("status") or "UNKNOWN").upper()

    # Amount extraction
    amount = 0.0
    for field in ("grandTotal", "travelSpend", "netCharge", "totalAmount", "amount", "basePrice"):
        val = raw.get(field)
        if val is not None:
            try:
                amount = round(float(val), 2)
                break
            except (ValueError, TypeError):
                continue

    currency = str(raw.get("currency") or raw.get("currencyCode") or "USD").upper()

    # Traveler details
    traveler_info = _extract_attendees_from_booking(raw)
    traveler = traveler_info[0] if traveler_info else {"name": None, "email": None, "employee_id": None}

    # Event details
    event_name = _extract_event_name(raw)
    event_id = str(raw.get("eventId") or (raw.get("event") or {}).get("id") or "") or None

    # Embedded transactions
    tx_list = raw.get("transactions")
    embedded_transactions = []
    if isinstance(tx_list, list):
        for tx in tx_list:
            if isinstance(tx, dict):
                embedded_transactions.append(normalize_expense(tx, parent_booking_id=booking_id))

    return {
        "booking_id": booking_id,
        "booking_type": booking_type,
        "booking_status": booking_status,
        "event_id": event_id,
        "event_name": event_name,
        "traveler_name": traveler.get("name"),
        "traveler_email": traveler.get("email"),
        "employee_id": traveler.get("employee_id"),
        "confirmation_number": raw.get("confirmationNumber") or raw.get("confirmationCode"),
        "start_date": raw.get("startDate") or raw.get("departureDate") or raw.get("checkInDate"),
        "end_date": raw.get("endDate") or raw.get("returnDate") or raw.get("checkOutDate"),
        "amount": amount,
        "currency": currency,
        "transactions": embedded_transactions,
        "raw_data": raw,
    }


def normalize_expense(raw: Dict[str, Any], parent_booking_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Normalizes an expense/transaction record strictly from raw API fields without inventing data.
    Preserves raw_data for complete auditability and troubleshooting.
    """
    expense_id = str(raw.get("id") or raw.get("transactionId") or raw.get("uuid") or "")
    booking_id = str(raw.get("bookingId") or parent_booking_id or "") or None

    amount = 0.0
    for field in ("totalPrice", "amount", "basePrice", "spend", "netAmount"):
        val = raw.get(field)
        if val is not None:
            try:
                amount = round(float(val), 2)
                break
            except (ValueError, TypeError):
                continue

    currency = "USD"
    meta = raw.get("meta")
    if isinstance(meta, dict) and meta.get("currency"):
        currency = str(meta.get("currency")).upper()
    elif raw.get("currency"):
        currency = str(raw.get("currency")).upper()

    date_str = raw.get("dateCreated") or raw.get("created") or raw.get("transactionDate") or raw.get("date")

    return {
        "expense_id": expense_id,
        "booking_id": booking_id,
        "transaction_type": raw.get("transactionType") or raw.get("ticketType") or "CHARGE",
        "payment_method": raw.get("paymentMethod"),
        "amount": amount,
        "currency": currency,
        "date": date_str,
        "description": raw.get("description"),
        "raw_data": raw,
    }


def link_bookings_and_expenses(
    bookings: List[Dict[str, Any]], expenses: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Associates bookings and expenses ONLY by verified shared identifiers (booking_id).
    Leaves unlinked records explicitly unlinked rather than guessing.
    """
    booking_map = {b["booking_id"]: b for b in bookings if b.get("booking_id")}
    linked_expenses: List[Dict[str, Any]] = []
    unlinked_expenses: List[Dict[str, Any]] = []

    for exp in expenses:
        b_id = exp.get("booking_id")
        if b_id and b_id in booking_map:
            # Verified relationship exists
            linked_expenses.append(exp)
            # Attach to booking's transactions list if not already present
            existing_tx_ids = {t["expense_id"] for t in booking_map[b_id].get("transactions", []) if t.get("expense_id")}
            if exp["expense_id"] not in existing_tx_ids:
                booking_map[b_id].setdefault("transactions", []).append(exp)
        else:
            unlinked_expenses.append(exp)

    return {
        "linked_count": len(linked_expenses),
        "unlinked_count": len(unlinked_expenses),
        "linked_expenses": linked_expenses,
        "unlinked_expenses": unlinked_expenses,
    }


# ---------------------------------------------------------------------------
# 8. Group Events Reconstruction (Accordion Format)
# ---------------------------------------------------------------------------
def _extract_event_name(booking: Dict[str, Any]) -> str:
    """Extracts genuine Event Name from booking using fallback hierarchy."""
    top_name = booking.get("eventName") or booking.get("groupEventName")
    if top_name and str(top_name).strip():
        return str(top_name).strip()

    event_obj = booking.get("event")
    if isinstance(event_obj, dict):
        event_name = event_obj.get("name")
        if event_name and str(event_name).strip():
            return str(event_name).strip()

    custom_fields = booking.get("customFields") or booking.get("custom_fields") or []
    if isinstance(custom_fields, list):
        target_field_names = {"eventName", "Event", "tripPurpose", "Group Event"}
        for f in custom_fields:
            if isinstance(f, dict) and f.get("name") in target_field_names:
                val = f.get("value") or f.get("fieldValue") or f.get("label")
                if val and str(val).strip():
                    return str(val).strip()

    trip_name = booking.get("tripName") or booking.get("reason")
    if trip_name and str(trip_name).strip():
        return str(trip_name).strip()

    return "General Corporate Travel"


def _extract_attendees_from_booking(booking: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extracts travelers from passengerInfo, clientInfo, passengers, or booker."""
    raw_people: List[Dict[str, Any]] = []

    p_info = booking.get("passengerInfo")
    if isinstance(p_info, list):
        raw_people.extend(p_info)
    elif isinstance(p_info, dict):
        raw_people.append(p_info)

    c_info = booking.get("clientInfo")
    if isinstance(c_info, list):
        raw_people.extend(c_info)
    elif isinstance(c_info, dict):
        raw_people.append(c_info)

    passengers = booking.get("passengers")
    if isinstance(passengers, list):
        for p in passengers:
            if isinstance(p, dict):
                person = p.get("person")
                raw_people.append(person if isinstance(person, dict) else p)

    if not raw_people:
        booker = booking.get("booker")
        if isinstance(booker, dict):
            raw_people.append(booker)

    extracted: List[Dict[str, Any]] = []
    for item in raw_people:
        if not isinstance(item, dict):
            continue

        person = item.get("person") if isinstance(item.get("person"), dict) else item
        name = (
            person.get("name")
            or person.get("fullName")
            or f"{person.get('firstName', '')} {person.get('lastName', '')}".strip()
            or ""
        )
        email = person.get("email") or person.get("emailAddress") or ""
        emp_id = (
            person.get("employeeId")
            or person.get("employeedId")
            or person.get("employee_id")
            or person.get("userId")
            or person.get("memberId")
            or None
        )
        if emp_id is not None:
            emp_id = str(emp_id).strip()
            if not emp_id or emp_id.lower() in ("none", "null"):
                emp_id = None

        attendee_type = "EMPLOYEE" if emp_id else "GUEST"

        if name or email or emp_id:
            extracted.append({
                "name": name or (email.split("@")[0].title() if email else "Traveler"),
                "email": email,
                "employee_id": emp_id,
                "type": attendee_type,
            })

    return extracted


def _extract_trip_uuid(booking: Dict[str, Any]) -> Optional[str]:
    """Extracts genuine tripUuid from Navan booking."""
    t_uuids = booking.get("tripUuids")
    if isinstance(t_uuids, list) and t_uuids:
        for u in t_uuids:
            if u and str(u).strip():
                return str(u).strip()
    t_uuid = booking.get("tripUuid") or booking.get("trip_uuid")
    if t_uuid and str(t_uuid).strip():
        return str(t_uuid).strip()
    for f in (booking.get("customFields") or []):
        if isinstance(f, dict) and f.get("name") in ("tripUuid", "trip_uuid", "eventUuid"):
            val = f.get("value")
            if val and str(val).strip():
                return str(val).strip()
    return None


async def get_group_events(
    created_from: Optional[Union[int, float, datetime, str]] = None,
    created_to: Optional[Union[int, float, datetime, str]] = None,
    trip_uuid: Optional[str] = None,
    include_transactions: bool = True,
    client: Optional[NavanClient] = None,
) -> Dict[str, Dict[str, Any]]:
    """
    Reconstructs Group Events and Trips strictly from Navan /v1/bookings API.
    - If trip_uuid is provided: pulls all bookings linked to that trip (GET /v1/bookings?tripUuid=...).
    - Otherwise pulls bookings in date range (GET /v1/bookings?createdFrom=...&createdTo=...).
    - Groups bookings by tripUuid & Event Name, identifying genuine group trips with multiple attendees.
    """
    navan = client or navan_client

    if trip_uuid and str(trip_uuid).strip():
        bookings_res = await navan.fetch_bookings(
            trip_uuid=str(trip_uuid).strip(),
            size=100,
            fetch_all_pages=True,
            include_transactions=include_transactions,
        )
    else:
        now_ts = int(time.time())
        c_from = created_from if created_from is not None else (now_ts - (30 * 24 * 3600))
        c_to = created_to if created_to is not None else now_ts
        c_from_sec = to_unix_epoch_seconds(c_from, is_end_of_day=False)
        c_to_sec = to_unix_epoch_seconds(c_to, is_end_of_day=True)

        bookings_res = await navan.fetch_bookings(
            created_from=c_from_sec,
            created_to=c_to_sec,
            size=100,
            fetch_all_pages=True,
            include_transactions=include_transactions,
        )

    raw_bookings = [b["raw_data"] for b in bookings_res.get("bookings", [])]

    group_events_map: Dict[str, Dict[str, Any]] = {}
    event_attendees_keys: Dict[str, set] = {}

    for raw in raw_bookings:
        event_name = _extract_event_name(raw)
        b_trip_uuid = _extract_trip_uuid(raw)
        group_key = b_trip_uuid or event_name

        if group_key not in group_events_map:
            group_events_map[group_key] = {
                "event_name": event_name,
                "trip_uuid": b_trip_uuid,
                "trip_uuids": [b_trip_uuid] if b_trip_uuid else [],
                "is_group_event": False,
                "trip_type": "individual_trip",
                "total_bookings": 0,
                "total_spend": {},
                "attendees": [],
                "bookings": [],
            }
            event_attendees_keys[group_key] = set()

        event_summary = group_events_map[group_key]
        if b_trip_uuid and b_trip_uuid not in event_summary["trip_uuids"]:
            event_summary["trip_uuids"].append(b_trip_uuid)

        norm = normalize_booking(raw)

        event_summary["bookings"].append({
            "bookingId": norm["booking_id"],
            "bookingType": norm["booking_type"],
            "bookingStatus": norm["booking_status"],
            "employeeId": norm["employee_id"],
            "amount": norm["amount"],
            "currency": norm["currency"],
            "startDate": str(norm["start_date"]) if norm["start_date"] else None,
            "endDate": str(norm["end_date"]) if norm["end_date"] else None,
            "tripUuid": b_trip_uuid,
        })
        event_summary["total_bookings"] += 1

        curr = norm["currency"]
        amt = norm["amount"]
        event_summary["total_spend"][curr] = round(
            event_summary["total_spend"].get(curr, 0.0) + amt, 2
        )

        for attendee in _extract_attendees_from_booking(raw):
            dedup_key = attendee["employee_id"] or attendee["email"] or attendee["name"]
            if dedup_key and dedup_key not in event_attendees_keys[group_key]:
                event_attendees_keys[group_key].add(dedup_key)
                event_summary["attendees"].append(attendee)

        # Identify group travel events: multiple travelers, multiple bookings, or explicit event tag
        has_explicit_event = bool(raw.get("eventName") or raw.get("groupEventName"))
        is_group = len(event_summary["attendees"]) > 1 or event_summary["total_bookings"] > 1 or has_explicit_event
        event_summary["is_group_event"] = is_group
        event_summary["trip_type"] = "group_trip" if is_group else "individual_trip"

    return group_events_map


# Global default client instance
navan_client = NavanClient()
