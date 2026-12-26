"""Client for the Lotte Castle smart home web API (smarthome.lottecastle.co.kr).

This module has no Home Assistant imports so it can be tested on its own.

Login flow (OAuth2 authorization code, as done by the site's login page):
1. GET  /api/oauth2/authorize            -> login page, hidden #state / #aptCode
2. GET  /common/public-key               -> RSA-2048 public key (base64 DER)
3. POST /api/v1/common/user/login        -> {redirect_uri, state, code} or {ErrorCode}
   identify / password are sent as "ENCv1:" + base64(RSA PKCS#1 v1.5)
4. GET  redirect_uri?state=..&code=..    -> sets front_access_token (JWT, 1 h)
5. POST /api/v1/condition/meter          -> monthly usage, "Authorization: Bearer"
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
import logging
import math
import re
import secrets
import string
import time
from typing import Any
from urllib.parse import urlencode, urljoin

import aiohttp
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_der_public_key
from yarl import URL

from .const import AdditionalMeter

_LOGGER = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://smarthome.lottecastle.co.kr"
CLIENT_ID = "72230357-8b5a-4a18-b98e-8924e1a731a1"
APP_PACKAGE = "com.lottecon.homenet"
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14; SM-S936N; wv) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Version/4.0 Chrome/131.0.0.0 Mobile Safari/537.36"
)
ACCESS_COOKIE = "front_access_token"

# Renew the access token this long before its JWT expiry.
TOKEN_MARGIN = timedelta(minutes=5)
# Never start a password login more often than this, whatever happens.
MIN_LOGIN_INTERVAL = 600.0
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)

ERROR_LOGIN_LIMIT = -99
ERROR_LOGIN_FAILED = -98


class LotteCastleError(Exception):
    """Base error."""


class LotteCastleConnectionError(LotteCastleError):
    """Network error or unexpected HTTP status."""


class LotteCastleApiError(LotteCastleError):
    """The site answered, but not with what we expected."""


class LotteCastleAuthError(LotteCastleError):
    """Login refused or the token was rejected right after a fresh login."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class LotteCastleLoginLimitError(LotteCastleAuthError):
    """The site locked logins for this account (ErrorCode -99)."""


@dataclass(frozen=True, slots=True)
class MonthlyUsage:
    """One month of the usage history."""

    month: int
    usage: float
    average: float


@dataclass(frozen=True, slots=True)
class MeterReading:
    """Monthly usage as returned by GetMeterContents."""

    month_usage: float
    average_usage: float
    month: int | None
    rank: str | None
    history: tuple[MonthlyUsage, ...]
    transaction_id: str | None


def encrypt_v1(public_key_b64: str, text: str) -> str:
    """Encrypt like the site's JSEncrypt call: RSA PKCS#1 v1.5, base64, "ENCv1:"."""
    key = load_der_public_key(base64.b64decode(public_key_b64))
    if not isinstance(key, RSAPublicKey):
        raise LotteCastleApiError("public key is not RSA")
    cipher = key.encrypt(text.encode("utf-8"), padding.PKCS1v15())
    return "ENCv1:" + base64.b64encode(cipher).decode("ascii")


def jwt_expiry(token: str) -> datetime | None:
    """Return the exp claim of a JWT, or None if it is not a readable JWT."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return datetime.fromtimestamp(int(claims["exp"]), UTC)
    except (IndexError, ValueError, KeyError, TypeError):
        return None


def _hidden_input(html: str, input_id: str) -> str | None:
    tag = re.search(
        rf"<input[^>]*\bid=[\"']{re.escape(input_id)}[\"'][^>]*>", html, re.I
    )
    if not tag:
        return None
    value = re.search(r"\bvalue=[\"']([^\"']*)[\"']", tag.group(0), re.I)
    return value.group(1) if value and value.group(1) else None


def _to_float(value: Any, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as err:
        raise LotteCastleApiError(f"{field} is not a number") from err
    if not math.isfinite(number):
        raise LotteCastleApiError(f"{field} is not finite")
    return number


def parse_meter(payload: Any) -> MeterReading:
    """Parse the /api/v1/condition/meter response."""
    try:
        envelope = payload["Envelope"]
        body = envelope["Body"]
    except (KeyError, TypeError) as err:
        raise LotteCastleApiError("meter response has no Envelope.Body") from err

    if not isinstance(body, dict):
        raise LotteCastleApiError("meter Body is not an object")

    code = str(body.get("ErrorCode", "0")).strip()
    if code != "0":
        raise LotteCastleApiError(
            f"meter ErrorCode {code}: {body.get('ErrorMessage') or ''}".strip()
        )

    usage = body.get("Usage")
    if usage is not None and not isinstance(usage, list):
        raise LotteCastleApiError("meter Usage is not an array")
    history: list[MonthlyUsage] = []
    for item in usage or []:
        try:
            month = int(item["Period"])
            if not 1 <= month <= 12:
                raise ValueError("month out of range")
            history.append(
                MonthlyUsage(
                    month=month,
                    usage=_to_float(item["Amount"], "Amount"),
                    average=_to_float(item["AverageUsage"], "AverageUsage"),
                )
            )
        except (KeyError, TypeError, ValueError, OverflowError) as err:
            raise LotteCastleApiError("meter Usage item is malformed") from err

    header = envelope.get("Header") or {}
    if not isinstance(header, dict):
        raise LotteCastleApiError("meter Header is not an object")
    rank = body.get("Rank")
    return MeterReading(
        month_usage=_to_float(body.get("MonthUsage"), "MonthUsage"),
        average_usage=_to_float(body.get("AverageUsage"), "AverageUsage"),
        month=history[0].month if history else None,
        rank=str(rank) if rank not in (None, "") else None,
        history=tuple(history),
        transaction_id=header.get("TransactionID"),
    )


class LotteCastleClient:
    """Logs in when needed and reads the electricity meter."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        apt_code: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        min_login_interval: float = MIN_LOGIN_INTERVAL,
        monotonic: Callable[[], float] = time.monotonic,
        utcnow: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._apt_code = apt_code
        self._base = base_url.rstrip("/")
        self._min_login_interval = min_login_interval
        self._monotonic = monotonic
        self._utcnow = utcnow
        self._token: str | None = None
        self._token_expiry: datetime | None = None
        self._last_login: float | None = None
        self._lock = asyncio.Lock()
        # Counters for diagnostics: shows whether renewal works without logins.
        self.stats: dict[str, Any] = {
            "password_logins": 0,
            "cookie_renewals": 0,
            "last_login": None,
            "last_cookie_renewal": None,
        }

    @property
    def token_expiry(self) -> datetime | None:
        """Expiry of the current access token (None if unknown or no token)."""
        return self._token_expiry

    def _url(self, path: str) -> str:
        return urljoin(self._base + "/", path.lstrip("/"))

    def _headers(self, referer: str, *, ajax: bool = True) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept-Language": "ko-KR,ko;q=0.9",
            "Origin": self._base,
            "Referer": referer,
        }
        if ajax:
            headers["REQ_AJAX"] = "true"
            headers["X-Requested-With"] = APP_PACKAGE
        return headers

    def _token_fresh(self) -> bool:
        if not self._token:
            return False
        if self._token_expiry is None:
            return True  # not a JWT: use it until the site rejects it
        return self._utcnow() + TOKEN_MARGIN < self._token_expiry

    def _set_token(self, token: str) -> None:
        self._token = token
        self._token_expiry = jwt_expiry(token)

    def _cookie(self, name: str) -> str | None:
        morsel = self._session.cookie_jar.filter_cookies(URL(self._base)).get(name)
        return morsel.value if morsel and morsel.value else None

    async def async_get_meter(self) -> MeterReading:
        """Return the current electricity reading, logging in only if needed."""
        async with self._lock:
            if not self._token_fresh():
                await self._async_renew_token()
            status, payload = await self._async_meter_request()
            if status in (401, 403):
                # The token was refused although it looked valid: log in once.
                self._token = None
                await self._async_login()
                status, payload = await self._async_meter_request()
            return self._parse_or_raise(status, payload)

    async def async_get_additional_meter(self, meter: AdditionalMeter) -> MeterReading:
        """Read another meter with the token acquired by the electricity request."""
        async with self._lock:
            status, payload = await self._async_meter_request(meter)
            if status in (401, 403):
                raise LotteCastleApiError("additional meter request refused")
            return self._parse_or_raise(status, payload)

    async def async_validate(self) -> MeterReading:
        """Log in now and read the meter once (used by the config flow)."""
        async with self._lock:
            await self._async_login()
            status, payload = await self._async_meter_request()
            return self._parse_or_raise(status, payload)

    @staticmethod
    def _parse_or_raise(status: int, payload: Any | None) -> MeterReading:
        if status in (401, 403):
            raise LotteCastleAuthError("meter request refused right after a fresh login")
        if payload is None:
            raise LotteCastleApiError("meter response is not the expected JSON")
        return parse_meter(payload)

    async def _async_renew_token(self) -> None:
        """Try the cookie-based token endpoint first, then a password login."""
        if self._token and await self._async_try_cookie_refresh():
            return
        await self._async_login()

    async def _async_try_cookie_refresh(self) -> bool:
        """Try to get a new access token from the cookies, without a password.

        The site's JavaScript never refreshes tokens itself: it reads the
        access cookie through /common/getCookie before each API call and
        goes to a "session out" page on 401. If the site renews the cookie
        from front_refresh_token, it must happen on the server, so load a
        page as the app would and read the cookie again. Returns True only
        if this yields a token that is not about to expire.
        """
        try:
            async with self._session.get(
                self._url("/energy/electronic"),
                headers=self._headers(self._url("/common/main"), ajax=False),
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            ) as resp:
                await resp.read()
        except (aiohttp.ClientError, TimeoutError):
            return False
        try:
            async with self._session.post(
                self._url("/common/getCookie"),
                data={"key": ACCESS_COOKIE},
                headers={
                    **self._headers(self._url("/energy/electronic"), ajax=False),
                    "X-Requested-With": "XMLHttpRequest",
                },
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            ) as resp:
                if resp.status != 200:
                    return False
                text = (await resp.text()).strip().strip('"')
        except (aiohttp.ClientError, TimeoutError):
            return False
        for candidate in (text, self._cookie(ACCESS_COOKIE)):
            if not candidate or candidate == self._token:
                continue
            expiry = jwt_expiry(candidate)
            if expiry is not None and self._utcnow() + TOKEN_MARGIN < expiry:
                self._set_token(candidate)
                self.stats["cookie_renewals"] += 1
                self.stats["last_cookie_renewal"] = self._utcnow().isoformat()
                _LOGGER.debug("access token renewed without password login")
                return True
        return False

    async def _async_login(self) -> None:
        now = self._monotonic()
        if (
            self._last_login is not None
            and now - self._last_login < self._min_login_interval
        ):
            raise LotteCastleApiError(
                "login skipped: the previous login was less than "
                f"{int(self._min_login_interval)} s ago"
            )
        self._last_login = now
        self.stats["password_logins"] += 1
        self.stats["last_login"] = self._utcnow().isoformat()
        self._token = None
        self._token_expiry = None
        self._session.cookie_jar.clear()

        my_state = "".join(secrets.choice(string.ascii_lowercase) for _ in range(10))
        auth_url = self._url("/api/oauth2/authorize") + "?" + urlencode(
            {
                "client_id": CLIENT_ID,
                "redirect_uri": self._url("/oauth2/callback"),
                "state": my_state,
                "response_type": "code",
            }
        )
        try:
            async with self._session.get(
                auth_url, headers=self._headers(auth_url, ajax=False), timeout=REQUEST_TIMEOUT
            ) as resp:
                if resp.status != 200:
                    raise LotteCastleConnectionError(f"login page HTTP {resp.status}")
                html = await resp.text()
            state = _hidden_input(html, "state") or my_state

            async with self._session.get(
                self._url("/common/public-key"),
                headers=self._headers(auth_url, ajax=False),
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                if resp.status != 200:
                    raise LotteCastleConnectionError(f"public-key HTTP {resp.status}")
                public_key = (await resp.json(content_type=None))["public-key"]

            form = {
                "state": state,
                "aptCode": self._apt_code,
                "identify": encrypt_v1(public_key, self._username),
                "password": encrypt_v1(public_key, self._password),
                "save_id": "N",
                "auto_login": "Y",
            }
            async with self._session.post(
                self._url("/api/v1/common/user/login"),
                data=form,
                headers=self._headers(auth_url),
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                if resp.status == 408:
                    raise LotteCastleApiError("login state timed out (HTTP 408)")
                if resp.status != 200:
                    raise LotteCastleConnectionError(f"login HTTP {resp.status}")
                result = await resp.json(content_type=None)
        except (KeyError, ValueError) as err:
            raise LotteCastleApiError("unexpected login response") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise LotteCastleConnectionError(str(err) or type(err).__name__) from err

        if not isinstance(result, dict):
            raise LotteCastleApiError("login response is not an object")
        if "ErrorCode" in result:
            try:
                code: int | None = int(str(result.get("ErrorCode")).strip())
            except ValueError:
                code = None
            message = str(result.get("ErrorMessage") or "")
            if code == ERROR_LOGIN_LIMIT:
                raise LotteCastleLoginLimitError(f"login limited: {message}", code)
            raise LotteCastleAuthError(f"login refused ({code}): {message}", code)

        try:
            callback = urljoin(self._base + "/", result["redirect_uri"]) + "?" + urlencode(
                {"state": result["state"], "code": result["code"]}
            )
        except KeyError as err:
            raise LotteCastleApiError("login response has no code") from err

        try:
            async with self._session.get(
                callback, headers=self._headers(auth_url, ajax=False), timeout=REQUEST_TIMEOUT
            ) as resp:
                if resp.status >= 400:
                    raise LotteCastleConnectionError(f"oauth callback HTTP {resp.status}")
                await resp.read()

            token = self._cookie(ACCESS_COOKIE)
            if not token:
                async with self._session.post(
                    self._url("/common/getCookie"),
                    data={"key": ACCESS_COOKIE},
                    headers={
                        **self._headers(self._url("/common/main"), ajax=False),
                        "X-Requested-With": "XMLHttpRequest",
                    },
                    timeout=REQUEST_TIMEOUT,
                ) as resp:
                    token = (await resp.text()).strip().strip('"') if resp.status == 200 else None
        except (aiohttp.ClientError, TimeoutError) as err:
            raise LotteCastleConnectionError(str(err) or type(err).__name__) from err

        if not token:
            raise LotteCastleApiError("no access token after login")
        self._set_token(token)
        _LOGGER.debug("logged in, token expires %s", self._token_expiry)

    async def _async_meter_request(
        self, contents_type: str = "ELECTRONIC"
    ) -> tuple[int, Any | None]:
        """Return (HTTP status, JSON body or None if the body is not JSON)."""
        try:
            async with self._session.post(
                self._url("/api/v1/condition/meter"),
                data={"data": json.dumps({"ContentsType": contents_type}, separators=(",", ":"))},
                headers={
                    **self._headers(self._url("/energy/electronic")),
                    "Authorization": f"Bearer {self._token}",
                    "IS_API": "true",
                },
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            ) as resp:
                if resp.status in (401, 403):
                    return resp.status, None
                if resp.status in (301, 302, 303, 307, 308):
                    return 401, None  # sent to the login page
                if resp.status != 200:
                    raise LotteCastleConnectionError(f"meter HTTP {resp.status}")
                try:
                    payload = await resp.json(content_type=None)
                except ValueError:
                    return resp.status, None
                if not isinstance(payload, dict) or "Envelope" not in payload:
                    return resp.status, None
                return resp.status, payload
        except (aiohttp.ClientError, TimeoutError) as err:
            raise LotteCastleConnectionError(str(err) or type(err).__name__) from err
