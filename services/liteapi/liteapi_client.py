"""
Async HTTP client for LiteAPI (backend-only; the API key never leaves this process).

* Config comes from env (LITEAPI_API_KEY, LITEAPI_ENVIRONMENT, LITEAPI_API_BASE_URL, LITEAPI_BOOKING_BASE_URL,
  LITEAPI_WEBHOOK_SECRET). LITEAPI_SANDBOX_TOKEN is accepted as a fallback for the key in sandbox mode.
* LiteAPI uses two hosts: the data/search host and the booking host (prebook, book, bookings). Pass `booking=True`.
* Sandbox is the default. Live mode is refused unless LITEAPI_ALLOW_LIVE_BOOKINGS=true AND a live key is set.
* Retries (bounded, exponential backoff) apply to GETs and POSTs flagged safe to repeat (searches / prebook).
  Booking creation is never retried automatically.
"""
import asyncio
import hmac
import logging
import os
import random
from dataclasses import dataclass
from typing import Any, Dict, Optional

import httpx

logger = logging.getLogger("liteapi_client")

DEFAULT_API_BASE_URL = "https://api.liteapi.travel/v3.0"
DEFAULT_BOOKING_BASE_URL = "https://book.liteapi.travel/v3.0"


class LiteAPIConfigError(Exception):
    """Configuration is missing or inconsistent."""


class LiteAPIError(Exception):
    """Supplier returned an error response: the request was processed and rejected."""

    def __init__(self, status: int, message: str, *, code: Optional[str] = None, request_id: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.request_id = request_id

    @property
    def outcome_unknown(self) -> bool:
        return self.status >= 500 or self.status == 408

    def safe_dict(self) -> Dict[str, Any]:
        return {"status": self.status, "code": self.code, "message": self.message, "request_id": self.request_id}


class LiteAPITimeoutError(Exception):
    """Network failure/timeout after the request may have reached LiteAPI: the write outcome is UNKNOWN."""

    def __init__(self, message: str = "Supplier did not respond in time"):
        super().__init__(message)


@dataclass(frozen=True)
class LiteAPIConfig:
    api_key: str
    environment: str
    api_base_url: str
    booking_base_url: str
    webhook_secret: str
    timeout_seconds: float
    max_retries: int
    allow_live: bool

    @property
    def is_sandbox(self) -> bool:
        return self.environment != "live"

    @property
    def token_configured(self) -> bool:
        return bool(self.api_key)


def _flag(name: str) -> bool:
    return os.getenv(name, "false").strip().lower() in {"1", "true", "yes", "on"}


def load_config() -> LiteAPIConfig:
    environment = (os.getenv("LITEAPI_ENVIRONMENT", "sandbox") or "sandbox").strip().lower()
    key = (os.getenv("LITEAPI_API_KEY") or "").strip()
    if not key and environment == "sandbox":
        key = (os.getenv("LITEAPI_SANDBOX_TOKEN") or "").strip()
    return LiteAPIConfig(
        api_key=key,
        environment=environment,
        api_base_url=(os.getenv("LITEAPI_API_BASE_URL", DEFAULT_API_BASE_URL) or DEFAULT_API_BASE_URL).rstrip("/"),
        booking_base_url=(
            os.getenv("LITEAPI_BOOKING_BASE_URL", DEFAULT_BOOKING_BASE_URL) or DEFAULT_BOOKING_BASE_URL
        ).rstrip("/"),
        webhook_secret=(os.getenv("LITEAPI_WEBHOOK_SECRET") or "").strip(),
        timeout_seconds=float(os.getenv("LITEAPI_TIMEOUT_SECONDS", "45")),
        max_retries=max(0, int(os.getenv("LITEAPI_MAX_RETRIES", "2"))),
        allow_live=_flag("LITEAPI_ALLOW_LIVE_BOOKINGS"),
    )


def validate_config(cfg: LiteAPIConfig) -> None:
    if cfg.environment not in {"sandbox", "live"}:
        raise LiteAPIConfigError("LITEAPI_ENVIRONMENT must be 'sandbox' or 'live'")
    if not cfg.api_key:
        raise LiteAPIConfigError("LITEAPI_API_KEY (or LITEAPI_SANDBOX_TOKEN in sandbox mode) is not configured")
    if cfg.environment == "live" and not cfg.allow_live:
        raise LiteAPIConfigError("Live LiteAPI bookings are disabled (set LITEAPI_ALLOW_LIVE_BOOKINGS=true to enable)")


def verify_webhook_secret(header_value: Optional[str], secret: str) -> bool:
    """LiteAPI sends the optional shared secret as-is in the `authorization` header (no HMAC scheme)."""
    if not secret or not header_value:
        return False
    return hmac.compare_digest(header_value.strip().encode(), secret.encode())


class LiteAPIClient:
    def __init__(self, config: Optional[LiteAPIConfig] = None, transport: Optional[httpx.AsyncBaseTransport] = None):
        self._config_override = config
        self._transport = transport
        self._http: Optional[httpx.AsyncClient] = None

    @property
    def config(self) -> LiteAPIConfig:
        return self._config_override or load_config()

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            cfg = self.config
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(cfg.timeout_seconds, connect=10.0),
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                transport=self._transport,
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()

    @staticmethod
    def _parse_error(resp: httpx.Response) -> LiteAPIError:
        request_id = resp.headers.get("x-request-id")
        try:
            body = resp.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                message = err.get("description") or err.get("message") or f"LiteAPI error {resp.status_code}"
                code = err.get("code")
            else:
                message = body.get("message") or (err if isinstance(err, str) else None) or f"LiteAPI error {resp.status_code}"
                code = body.get("code")
            return LiteAPIError(resp.status_code, str(message), code=str(code) if code is not None else None,
                                request_id=request_id)
        text = (resp.text or "").strip()[:300]
        return LiteAPIError(resp.status_code, text or f"LiteAPI error {resp.status_code}", request_id=request_id)

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        booking: bool = False,
        retry_safe: Optional[bool] = None,
    ) -> Dict[str, Any]:
        cfg = self.config
        validate_config(cfg)
        method = method.upper()
        url = f"{cfg.booking_base_url if booking else cfg.api_base_url}/{path.lstrip('/')}"
        headers = {"X-API-Key": cfg.api_key, "Accept": "application/json", "Content-Type": "application/json"}
        retryable = retry_safe if retry_safe is not None else method == "GET"
        attempts = (cfg.max_retries + 1) if retryable else 1
        last_exc: Optional[Exception] = None

        for attempt in range(attempts):
            try:
                resp = await self._client().request(method, url, json=json, params=params, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(self._backoff(attempt, None))
                    continue
                logger.warning("LiteAPI %s %s transport failure: %s", method, path, type(exc).__name__)
                raise LiteAPITimeoutError() from exc

            if resp.status_code < 400:
                return resp.json() if resp.content else {}

            err = self._parse_error(resp)
            if attempt + 1 < attempts and (resp.status_code == 429 or resp.status_code >= 500):
                await asyncio.sleep(self._backoff(attempt, resp.headers.get("retry-after")))
                continue
            logger.warning("LiteAPI %s %s -> %s code=%s request_id=%s", method, path, err.status, err.code, err.request_id)
            raise err

        raise LiteAPITimeoutError() from last_exc  # pragma: no cover

    @staticmethod
    def _backoff(attempt: int, retry_after: Optional[str]) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 15.0)
            except ValueError:
                pass
        return min(0.5 * (2 ** attempt) + random.uniform(0, 0.25), 8.0)

    async def get(self, path: str, params: Optional[Dict[str, Any]] = None, *, booking: bool = False) -> Dict[str, Any]:
        return await self.request("GET", path, params=params, booking=booking)

    async def post(
        self, path: str, data: Optional[Dict[str, Any]] = None, *, booking: bool = False, retry_safe: bool = False
    ) -> Dict[str, Any]:
        return await self.request("POST", path, json=data if data is not None else {}, booking=booking,
                                  retry_safe=retry_safe)

    async def put(self, path: str, data: Optional[Dict[str, Any]] = None, *, booking: bool = False) -> Dict[str, Any]:
        return await self.request("PUT", path, json=data, booking=booking, retry_safe=False)


liteapi_client = LiteAPIClient()
