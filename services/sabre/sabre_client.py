"""
Async HTTP client for the Sabre REST APIs, CERT (sandbox) environment only.

* Credentials come from env (SABRE_SANDBOX_ID, SABRE_SANDBOX_PASSWORD) and never leave this process or reach logs.
* Token: Sabre v2 client-credentials flow. The Basic value is base64(base64(id) ":" base64(secret)). The token is cached
  until shortly before the expiry Sabre returns, and concurrent callers share one refresh (single-flight lock).
* Only CERT hosts are accepted; a production base URL is refused at config validation.
* Retries (bounded, exponential backoff, honours Retry-After) apply to GETs and POSTs flagged retry_safe (searches).
* Errors are classified so callers can tell unsupported access, invalid requests, expired auth, rate limits and empty
  results apart. A 403 is reported as access denied; it is never assumed to mean payment is required.
"""
import asyncio
import base64
import logging
import os
import random
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import httpx

logger = logging.getLogger("sabre_client")

DEFAULT_BASE_URL = "https://api.cert.platform.sabre.com"
TOKEN_PATH = "/v2/auth/token"
TOKEN_REFRESH_MARGIN_SECONDS = 300


class SabreConfigError(Exception):
    """Configuration is missing or unsafe (e.g. not a CERT host)."""


class SabreAPIError(Exception):
    """Sabre rejected or failed a request. `kind` classifies the failure; `message` is safe to show."""

    def __init__(self, status: int, message: str, *, kind: str, code: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.kind = kind
        self.code = code

    def safe_dict(self) -> Dict[str, Any]:
        return {"status": self.status, "kind": self.kind, "code": self.code, "message": self.message}


class SabreTimeoutError(Exception):
    """Network failure or timeout talking to Sabre."""

    def __init__(self, message: str = "Sabre did not respond in time"):
        super().__init__(message)


@dataclass(frozen=True)
class SabreConfig:
    client_id: str
    client_secret: str
    base_url: str
    pseudo_city_code: str
    timeout_seconds: float
    max_retries: int

    @property
    def credentials_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)


def load_config() -> SabreConfig:
    return SabreConfig(
        client_id=(os.getenv("SABRE_SANDBOX_ID") or "").strip(),
        client_secret=(os.getenv("SABRE_SANDBOX_PASSWORD") or "").strip(),
        base_url=(os.getenv("SABRE_API_BASE_URL", DEFAULT_BASE_URL) or DEFAULT_BASE_URL).rstrip("/"),
        pseudo_city_code=(os.getenv("SABRE_PSEUDO_CITY_CODE", "F9CE") or "F9CE").strip(),
        timeout_seconds=float(os.getenv("SABRE_TIMEOUT_SECONDS", "60")),
        max_retries=max(0, int(os.getenv("SABRE_MAX_RETRIES", "2"))),
    )


def validate_config(cfg: SabreConfig) -> None:
    if not cfg.credentials_configured:
        raise SabreConfigError("SABRE_SANDBOX_ID / SABRE_SANDBOX_PASSWORD are not configured")
    parsed = urlparse(cfg.base_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or "cert" not in host or not host.endswith("sabre.com"):
        raise SabreConfigError("Only the Sabre CERT (sandbox) environment is allowed")


def _classify(status: int, body: Any, text: str) -> SabreAPIError:
    code = message = None
    if isinstance(body, dict):
        code = body.get("errorCode") or body.get("error")
        message = body.get("message") or body.get("error_description")
    message = str(message or text or f"Sabre error {status}")[:300]
    lowered = f"{code or ''} {message}".lower()
    if status == 429:
        kind = "rate_limited"
    elif status == 401:
        kind = "auth_invalid"
    elif status == 403:
        kind = "access_denied"
    elif "deprecated" in lowered:
        kind = "deprecated"
    elif status == 404 and "no results" in lowered:
        kind = "no_results"
    elif status == 404:
        kind = "not_found"
    elif status in (400, 422):
        kind = "invalid_request"
    elif status >= 500:
        kind = "upstream"
    else:
        kind = "error"
    return SabreAPIError(status, message, kind=kind, code=str(code) if code else None)


class SabreClient:
    def __init__(self, config: Optional[SabreConfig] = None, transport: Optional[httpx.AsyncBaseTransport] = None):
        self._config_override = config
        self._transport = transport
        self._http: Optional[httpx.AsyncClient] = None
        self._token: Optional[str] = None
        self._token_expires_at: float = 0.0
        self._lock = asyncio.Lock()

    @property
    def config(self) -> SabreConfig:
        return self._config_override or load_config()

    @property
    def token_expires_at(self) -> Optional[float]:
        return self._token_expires_at if self._token else None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(self.config.timeout_seconds, connect=10.0),
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                transport=self._transport,
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()

    def invalidate_token(self) -> None:
        self._token = None
        self._token_expires_at = 0.0

    async def _get_token(self, cfg: SabreConfig) -> str:
        if self._token and time.time() < self._token_expires_at - TOKEN_REFRESH_MARGIN_SECONDS:
            return self._token
        async with self._lock:  # one refresh for any number of concurrent callers
            if self._token and time.time() < self._token_expires_at - TOKEN_REFRESH_MARGIN_SECONDS:
                return self._token
            enc = lambda v: base64.b64encode(v.encode()).decode()  # noqa: E731
            basic = enc(f"{enc(cfg.client_id)}:{enc(cfg.client_secret)}")
            try:
                resp = await self._client().post(
                    cfg.base_url + TOKEN_PATH,
                    headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
                    data={"grant_type": "client_credentials"},
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise SabreTimeoutError("Could not reach Sabre authentication") from exc
            if resp.status_code != 200:
                logger.warning("Sabre token request failed: HTTP %s", resp.status_code)
                raise SabreAPIError(resp.status_code, "Sabre rejected the sandbox credentials", kind="auth_invalid")
            body = resp.json()
            self._token = body["access_token"]
            self._token_expires_at = time.time() + float(body.get("expires_in", 3600))
            return self._token

    async def get_token(self) -> str:
        cfg = self.config
        validate_config(cfg)
        return await self._get_token(cfg)

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        retry_safe: Optional[bool] = None,
    ) -> Dict[str, Any]:
        cfg = self.config
        validate_config(cfg)
        method = method.upper()
        retryable = retry_safe if retry_safe is not None else method == "GET"
        attempts = (cfg.max_retries + 1) if retryable else 1
        refreshed = False
        last_exc: Optional[Exception] = None

        for attempt in range(attempts + 1):  # +1 allows a single re-auth without consuming a retry
            token = await self._get_token(cfg)
            try:
                resp = await self._client().request(
                    method, cfg.base_url + path, json=json, params=params,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                             "Content-Type": "application/json"},
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(self._backoff(attempt, None))
                    continue
                logger.warning("Sabre %s %s transport failure: %s", method, path, type(exc).__name__)
                raise SabreTimeoutError() from exc

            if resp.status_code < 400:
                return resp.json() if resp.content else {}

            if resp.status_code == 401 and not refreshed:
                refreshed = True
                self.invalidate_token()
                continue

            try:
                body = resp.json()
            except ValueError:
                body = None
            err = _classify(resp.status_code, body, (resp.text or "")[:300])
            if attempt + 1 < attempts and err.kind in ("rate_limited", "upstream"):
                await asyncio.sleep(self._backoff(attempt, resp.headers.get("retry-after")))
                continue
            logger.warning("Sabre %s %s -> %s kind=%s code=%s", method, path, err.status, err.kind, err.code)
            raise err

        raise SabreTimeoutError() from last_exc  # pragma: no cover

    @staticmethod
    def _backoff(attempt: int, retry_after: Optional[str]) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 15.0)
            except ValueError:
                pass
        return min(0.5 * (2 ** attempt) + random.uniform(0, 0.25), 8.0)

    async def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return await self.request("GET", path, params=params)

    async def post(self, path: str, data: Dict[str, Any], *, retry_safe: bool = False) -> Dict[str, Any]:
        return await self.request("POST", path, json=data, retry_safe=retry_safe)


sabre_client = SabreClient()
