"""
Async HTTP client for the Duffel API (backend-only; the access token never leaves this process).

* Config comes from env (DUFFEL_ACCESS_TOKEN, DUFFEL_ENVIRONMENT, DUFFEL_API_BASE_URL, DUFFEL_API_VERSION,
  DUFFEL_WEBHOOK_SECRET). DUFFEL_SANDBOX_TOKEN is accepted as a fallback for the access token in test mode.
* Test mode is the default. Live mode is refused unless DUFFEL_ALLOW_LIVE_BOOKINGS=true AND a live token is set.
* Retries (bounded, exponential backoff, honours Retry-After) apply to GETs and to POSTs explicitly flagged as
  safe to repeat (searches / quotes). Booking creation is never retried automatically.
"""
import asyncio
import hashlib
import hmac
import logging
import os
import random
from dataclasses import dataclass
from typing import Any, Dict, Optional

import httpx

logger = logging.getLogger("duffel_client")

DEFAULT_BASE_URL = "https://api.duffel.com"
DEFAULT_API_VERSION = "v2"


class DuffelConfigError(Exception):
    """Configuration is missing or inconsistent (e.g. live token while in test mode)."""


class DuffelAPIError(Exception):
    """Supplier returned an error response. `definitive` is True: the request was processed and rejected."""

    def __init__(
        self,
        status: int,
        message: str,
        *,
        code: Optional[str] = None,
        error_type: Optional[str] = None,
        request_id: Optional[str] = None,
        errors: Optional[list] = None,
    ):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.error_type = error_type
        self.request_id = request_id
        self.errors = errors or []

    @property
    def access_required(self) -> bool:
        text = f"{self.message} {self.code or ''}".lower()
        return self.status in (401, 403) and ("not enabled for your account" in text or "contact sales" in text)

    @property
    def outcome_unknown(self) -> bool:
        """5xx on a write: the supplier may or may not have processed the request."""
        return self.status >= 500 or self.status == 408

    def safe_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "code": self.code,
            "type": self.error_type,
            "message": self.message,
            "request_id": self.request_id,
        }


class DuffelTimeoutError(Exception):
    """Network failure/timeout after the request may have reached Duffel: the write outcome is UNKNOWN."""

    def __init__(self, message: str = "Supplier did not respond in time"):
        super().__init__(message)


@dataclass(frozen=True)
class DuffelConfig:
    access_token: str
    environment: str
    base_url: str
    api_version: str
    webhook_secret: str
    timeout_seconds: float
    max_retries: int
    allow_live: bool

    @property
    def is_sandbox(self) -> bool:
        return self.environment != "live"

    @property
    def token_configured(self) -> bool:
        return bool(self.access_token)


def load_config() -> DuffelConfig:
    environment = (os.getenv("DUFFEL_ENVIRONMENT", "test") or "test").strip().lower()
    token = (os.getenv("DUFFEL_ACCESS_TOKEN") or "").strip()
    if not token and environment == "test":
        token = (os.getenv("DUFFEL_SANDBOX_TOKEN") or "").strip()
    return DuffelConfig(
        access_token=token,
        environment=environment,
        base_url=(os.getenv("DUFFEL_API_BASE_URL", DEFAULT_BASE_URL) or DEFAULT_BASE_URL).rstrip("/"),
        api_version=(os.getenv("DUFFEL_API_VERSION", DEFAULT_API_VERSION) or DEFAULT_API_VERSION).strip(),
        webhook_secret=(os.getenv("DUFFEL_WEBHOOK_SECRET") or "").strip(),
        timeout_seconds=float(os.getenv("DUFFEL_TIMEOUT_SECONDS", "45")),
        max_retries=max(0, int(os.getenv("DUFFEL_MAX_RETRIES", "2"))),
        allow_live=os.getenv("DUFFEL_ALLOW_LIVE_BOOKINGS", "false").strip().lower() in {"1", "true", "yes", "on"},
    )


def validate_config(cfg: DuffelConfig) -> None:
    """Raise DuffelConfigError if the config is unusable or the token/environment pair is inconsistent."""
    if cfg.environment not in {"test", "live"}:
        raise DuffelConfigError("DUFFEL_ENVIRONMENT must be 'test' or 'live'")
    if not cfg.access_token:
        raise DuffelConfigError("DUFFEL_ACCESS_TOKEN (or DUFFEL_SANDBOX_TOKEN in test mode) is not configured")
    if cfg.environment == "test" and not cfg.access_token.startswith("duffel_test_"):
        raise DuffelConfigError("DUFFEL_ENVIRONMENT=test requires a token starting with 'duffel_test_'")
    if cfg.environment == "live":
        if not cfg.allow_live:
            raise DuffelConfigError("Live Duffel bookings are disabled (set DUFFEL_ALLOW_LIVE_BOOKINGS=true to enable)")
        if not cfg.access_token.startswith("duffel_live_"):
            raise DuffelConfigError("DUFFEL_ENVIRONMENT=live requires a token starting with 'duffel_live_'")


def verify_webhook_signature(raw_body: bytes, header_value: Optional[str], secret: str) -> bool:
    """
    Duffel signs `{timestamp}.{raw_body}` with HMAC-SHA256 keyed by the webhook secret (hex, lowercase) and sends
    `X-Duffel-Signature: t=<timestamp>,v1=<signature>`.
    """
    if not secret or not header_value:
        return False
    parts: Dict[str, str] = {}
    for chunk in header_value.split(","):
        if "=" in chunk:
            k, v = chunk.split("=", 1)
            parts[k.strip()] = v.strip()
    timestamp, provided = parts.get("t"), parts.get("v1")
    if not timestamp or not provided:
        return False
    signed = timestamp.encode() + b"." + raw_body
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided.lower())


class DuffelClient:
    def __init__(self, config: Optional[DuffelConfig] = None, transport: Optional[httpx.AsyncBaseTransport] = None):
        self._config_override = config
        self._transport = transport
        self._http: Optional[httpx.AsyncClient] = None

    @property
    def config(self) -> DuffelConfig:
        return self._config_override or load_config()

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            cfg = self.config
            self._http = httpx.AsyncClient(
                base_url=cfg.base_url,
                timeout=httpx.Timeout(cfg.timeout_seconds, connect=10.0),
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                transport=self._transport,
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()

    def _headers(self, cfg: DuffelConfig, idempotency_key: Optional[str]) -> Dict[str, str]:
        headers = {
            "Authorization": f"Bearer {cfg.access_token}",
            "Duffel-Version": cfg.api_version,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Accept-Encoding": "gzip",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    @staticmethod
    def _parse_error(resp: httpx.Response) -> DuffelAPIError:
        request_id = resp.headers.get("x-request-id")
        try:
            body = resp.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            errors = body.get("errors") or []
            first = errors[0] if errors else {}
            meta = body.get("meta") or {}
            return DuffelAPIError(
                resp.status_code,
                first.get("message") or first.get("title") or f"Duffel API error {resp.status_code}",
                code=first.get("code"),
                error_type=first.get("type"),
                request_id=meta.get("request_id") or request_id,
                errors=[
                    {k: e.get(k) for k in ("type", "code", "title", "message", "documentation_url")}
                    for e in errors
                    if isinstance(e, dict)
                ],
            )
        text = (resp.text or "").strip()[:300]
        return DuffelAPIError(resp.status_code, text or f"Duffel API error {resp.status_code}", request_id=request_id)

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        retry_safe: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Perform a request and return the decoded JSON body (the full envelope, incl. `data`/`meta`).
        `json` is wrapped under a top-level `data` key as the Duffel API requires.
        """
        cfg = self.config
        validate_config(cfg)
        method = method.upper()
        retryable = retry_safe if retry_safe is not None else method == "GET"
        attempts = (cfg.max_retries + 1) if retryable else 1
        payload = {"data": json} if json is not None else None
        last_exc: Optional[Exception] = None

        for attempt in range(attempts):
            try:
                resp = await self._client().request(
                    method, path, json=payload, params=params, headers=self._headers(cfg, idempotency_key)
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(self._backoff(attempt, None))
                    continue
                logger.warning("Duffel %s %s transport failure: %s", method, path, type(exc).__name__)
                raise DuffelTimeoutError() from exc

            if resp.status_code < 400:
                return resp.json() if resp.content else {}

            err = self._parse_error(resp)
            if attempt + 1 < attempts and (resp.status_code == 429 or resp.status_code >= 500):
                await asyncio.sleep(self._backoff(attempt, resp.headers.get("retry-after")))
                continue
            logger.warning(
                "Duffel %s %s -> %s code=%s request_id=%s", method, path, err.status, err.code, err.request_id
            )
            raise err

        raise DuffelTimeoutError() from last_exc  # pragma: no cover

    @staticmethod
    def _backoff(attempt: int, retry_after: Optional[str]) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 15.0)
            except ValueError:
                pass
        return min(0.5 * (2 ** attempt) + random.uniform(0, 0.25), 8.0)

    # Convenience wrappers -------------------------------------------------
    async def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return await self.request("GET", path, params=params)

    async def post(
        self,
        path: str,
        data: Optional[Dict[str, Any]] = None,
        *,
        params: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        retry_safe: bool = False,
    ) -> Dict[str, Any]:
        return await self.request(
            "POST", path, json=data if data is not None else {}, params=params,
            idempotency_key=idempotency_key, retry_safe=retry_safe,
        )


duffel_client = DuffelClient()
