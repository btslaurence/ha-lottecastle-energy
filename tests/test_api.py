"""Tests for the site client against a local fake of the site.

The client and date helpers are loaded from their files under a stand-in
package name, so these tests do not set up the integration itself.
"""

from __future__ import annotations

import base64
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import importlib
import json
from pathlib import Path
import sys
import types
from urllib.parse import parse_qs

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
import pytest

PKG_DIR = Path(__file__).parents[1] / "custom_components" / "lottecastle_energy"
_pkg = types.ModuleType("lce")
_pkg.__path__ = [str(PKG_DIR)]
sys.modules.setdefault("lce", _pkg)
api = importlib.import_module("lce.api")
calc = importlib.import_module("lce.calc")

FIXED_NOW = datetime(2026, 12, 21, 1, 52, 32, tzinfo=UTC) - timedelta(hours=9)

METER_RESPONSE = {
    "Envelope": {
        "Header": {
            "ServiceCategory": "Contents",
            "AuthenticationID": "1234567",
            "ServiceID": "GetMeterContents",
            "TransactionID": "20261221013406007",
        },
        "Body": {
            "Usage": [
                {"Amount": "300.50", "Period": "12", "LastSameUsage": "0", "AverageUsage": "200.00"},
                {"Amount": "400.00", "Period": "11", "LastSameUsage": "0", "AverageUsage": "250.00"},
                {"Amount": "450.00", "Period": "10", "LastSameUsage": "0", "AverageUsage": "300.00"},
                {"Amount": "350.00", "Period": "09", "LastSameUsage": "0", "AverageUsage": "340.00"},
                {"Amount": "700.00", "Period": "08", "LastSameUsage": "0", "AverageUsage": "600.00"},
                {"Amount": "650.00", "Period": "07", "LastSameUsage": "0", "AverageUsage": "550.00"},
            ],
            "MonthUsage": "300.50",
            "EnergyValue": "0",
            "UnitName": "",
            "LastSameUsage": "0",
            "Rank": "7",
            "ErrorCode": "0",
            "ErrorMessage": "",
            "AverageUsage": "200.00",
            "EnergyOver": "N",
            "ContentsType": "ELECTRONIC",
        },
    }
}

HEATING_RESPONSE = {
    "Envelope": {
        "Body": {
            "Usage": [
                {"Amount": "1.27", "Period": "11", "AverageUsage": "0.82"},
                {"Amount": "0.20", "Period": "10", "AverageUsage": "0.17"},
            ],
            "MonthUsage": "1.27",
            "AverageUsage": "0.82",
            "ErrorCode": "0",
            "UnitName": "",
            "ContentsType": "HEATING",
        }
    }
}


ADDITIONAL_RESPONSES = {
    "HEATING": HEATING_RESPONSE,
    "WATER": {
        "Envelope": {
            "Body": {
                "Usage": [
                    {"Amount": "13.34", "Period": "12", "AverageUsage": "10.70"},
                    {"Amount": "8.20", "Period": "11", "AverageUsage": "8.41"},
                ],
                "MonthUsage": "13.34",
                "AverageUsage": "10.70",
                "ErrorCode": "0",
                "UnitName": "",
                "ContentsType": "WATER",
            }
        }
    },
    "HOTWATER": {
        "Envelope": {
            "Body": {
                "Usage": [
                    {"Amount": "6.47", "Period": "12", "AverageUsage": "3.33"},
                    {"Amount": "2.07", "Period": "11", "AverageUsage": "2.63"},
                ],
                "MonthUsage": "6.47",
                "AverageUsage": "3.33",
                "ErrorCode": "0",
                "UnitName": "",
                "ContentsType": "HOTWATER",
            }
        }
    },
}


def make_jwt(exp: datetime) -> str:
    def b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{b64({'alg': 'RS256'})}.{b64({'iat': int(exp.timestamp()) - 3600, 'exp': int(exp.timestamp())})}.sig"


class FakeSite:
    """Minimal stand-in for smarthome.lottecastle.co.kr."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        der = self.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        self.public_key_b64 = base64.b64encode(der).decode()
        self.password = "secret-pw"
        self.username = "user1"
        self.login_error: dict | None = None
        self.token_exp = FIXED_NOW + timedelta(hours=1)
        self.issued: list[str] = []
        self.valid_tokens: set[str] = set()
        self.meter_calls: list[dict] = []
        self.electricity_payload = deepcopy(METER_RESPONSE)
        self.additional_payloads = deepcopy(ADDITIONAL_RESPONSES)
        self.meter_statuses: dict[str, int] = {}
        self.logins = 0
        self.page_reissues_token = False
        self.app = web.Application()
        self.app.router.add_get("/api/oauth2/authorize", self.authorize)
        self.app.router.add_get("/common/public-key", self.public_key)
        self.app.router.add_post("/api/v1/common/user/login", self.login)
        self.app.router.add_get("/oauth2/callback", self.callback)
        self.app.router.add_get("/common/profile/loading", self.loading)
        self.app.router.add_get("/energy/electronic", self.energy_page)
        self.app.router.add_post("/common/getCookie", self.get_cookie)
        self.app.router.add_post("/api/v1/condition/meter", self.meter)

    def decrypt(self, value: str) -> str:
        assert value.startswith("ENCv1:")
        raw = base64.b64decode(value[6:])
        assert len(raw) == 256
        return self.key.decrypt(raw, padding.PKCS1v15()).decode()

    def new_token(self) -> str:
        token = make_jwt(self.token_exp)
        token += f".{len(self.issued)}"
        self.issued.append(token)
        self.valid_tokens.add(token)
        return token

    async def authorize(self, request: web.Request) -> web.Response:
        state = request.query["state"]
        resp = web.Response(
            text=f'<form><input type="hidden" id="state" value="{state}">'
            '<input type="hidden" id="aptCode" value=""></form>',
            content_type="text/html",
        )
        resp.set_cookie("SESSION", "s1")
        return resp

    async def public_key(self, request: web.Request) -> web.Response:
        return web.json_response({"public-key": self.public_key_b64})

    async def login(self, request: web.Request) -> web.Response:
        self.logins += 1
        form = {k: v[0] for k, v in parse_qs(await request.text()).items()}
        assert request.headers["REQ_AJAX"] == "true"
        assert form["aptCode"] == "81"
        if self.login_error is not None:
            return web.json_response(self.login_error)
        if self.decrypt(form["identify"]) != self.username or self.decrypt(form["password"]) != self.password:
            return web.json_response({"ErrorCode": -98, "ErrorMessage": "bad"})
        return web.json_response(
            {"redirect_uri": "/oauth2/callback", "state": form["state"], "code": "c0de"}
        )

    async def callback(self, request: web.Request) -> web.Response:
        assert request.query["code"] == "c0de"
        resp = web.HTTPFound("/common/profile/loading")
        resp.set_cookie("front_access_token", self.new_token(), httponly=True)
        resp.set_cookie("front_refresh_token", "refresh", httponly=True)
        raise resp

    async def loading(self, request: web.Request) -> web.Response:
        return web.Response(text="loading", content_type="text/html")

    async def energy_page(self, request: web.Request) -> web.Response:
        resp = web.Response(text="energy", content_type="text/html")
        if self.page_reissues_token and request.cookies.get("front_refresh_token") == "refresh":
            resp.set_cookie("front_access_token", self.new_token(), httponly=True)
        return resp

    async def get_cookie(self, request: web.Request) -> web.Response:
        form = {k: v[0] for k, v in parse_qs(await request.text()).items()}
        return web.Response(text=request.cookies.get(form["key"], ""))

    async def meter(self, request: web.Request) -> web.Response:
        auth = request.headers.get("Authorization", "")
        token = auth.removeprefix("Bearer ")
        form = {k: v[0] for k, v in parse_qs(await request.text()).items()}
        self.meter_calls.append({"token": token, "form": form})
        if token not in self.valid_tokens:
            return web.Response(status=401)
        contents_type = json.loads(form["data"])["ContentsType"]
        if contents_type == "ELECTRONIC":
            return web.json_response(self.electricity_payload)
        return web.json_response(
            self.additional_payloads[contents_type],
            status=self.meter_statuses.get(contents_type, 200),
        )


class Clock:
    def __init__(self) -> None:
        self.mono = 1000.0
        self.now = FIXED_NOW

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.now += timedelta(seconds=seconds)


@pytest.fixture
async def site(socket_enabled):
    # The fake site listens on 127.0.0.1; the Home Assistant test plugin
    # blocks sockets unless a test asks for socket_enabled.
    fake = FakeSite()
    server = TestServer(fake.app)
    await server.start_server()
    fake.base = str(server.make_url("")).rstrip("/")
    yield fake
    await server.close()


@pytest.fixture
async def session():
    # unsafe=True: the fake site runs on 127.0.0.1 (cookies on IPs).
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as sess:
        yield sess


def make_client(site: FakeSite, session, clock: Clock, password: str | None = None):
    return api.LotteCastleClient(
        session,
        site.username,
        password or site.password,
        "81",
        base_url=site.base,
        monotonic=lambda: clock.mono,
        utcnow=lambda: clock.now,
    )


async def test_login_and_meter(site, session):
    clock = Clock()
    client = make_client(site, session, clock)
    reading = await client.async_get_meter()
    assert reading.month_usage == 300.5
    assert reading.average_usage == 200.0
    assert reading.month == 12
    assert reading.rank == "7"
    assert [h.month for h in reading.history] == [12, 11, 10, 9, 8, 7]
    assert site.logins == 1
    assert client.token_expiry == site.token_exp
    assert client.stats["password_logins"] == 1


async def test_validate_reads_only_electricity(site, session):
    client = make_client(site, session, Clock())
    await client.async_validate()
    assert [call["form"]["data"] for call in site.meter_calls] == [
        '{"ContentsType":"ELECTRONIC"}',
    ]


async def test_token_reused_until_near_expiry(site, session):
    clock = Clock()
    client = make_client(site, session, clock)
    await client.async_get_meter()
    clock.advance(30 * 60)
    await client.async_get_meter()
    assert site.logins == 1  # still 30 min left
    clock.advance(26 * 60)  # 4 min left, inside the 5 min margin
    site.token_exp = clock.now + timedelta(hours=1)
    await client.async_get_meter()
    assert site.logins == 2


async def test_renewal_by_page_load_avoids_login(site, session):
    clock = Clock()
    client = make_client(site, session, clock)
    await client.async_get_meter()
    site.page_reissues_token = True
    clock.advance(58 * 60)
    site.token_exp = clock.now + timedelta(hours=1)
    await client.async_get_meter()
    assert site.logins == 1
    assert client.stats["cookie_renewals"] == 1
    assert site.meter_calls[-1]["token"] == site.issued[-1]


async def test_refused_token_triggers_one_login(site, session):
    clock = Clock()
    client = make_client(site, session, clock)
    await client.async_get_meter()
    site.valid_tokens.clear()  # server forgets the token
    clock.advance(15 * 60)
    reading = await client.async_get_meter()
    assert reading.month_usage == 300.5
    assert site.logins == 2


async def test_wrong_password_raises_auth_error(site, session):
    client = make_client(site, session, Clock(), password="wrong")
    with pytest.raises(api.LotteCastleAuthError) as err:
        await client.async_get_meter()
    assert err.value.code == -98
    assert not isinstance(err.value, api.LotteCastleLoginLimitError)


async def test_login_limit_raises_specific_error(site, session):
    site.login_error = {"ErrorCode": "-99", "ErrorMessage": "limit"}
    client = make_client(site, session, Clock())
    with pytest.raises(api.LotteCastleLoginLimitError):
        await client.async_get_meter()


async def test_no_second_login_within_interval(site, session):
    clock = Clock()
    client = make_client(site, session, clock)
    await client.async_get_meter()
    site.valid_tokens.clear()
    clock.advance(60)  # one minute after the first login
    with pytest.raises(api.LotteCastleApiError):
        await client.async_get_meter()
    assert site.logins == 1


def test_parse_meter_error_code():
    bad = json.loads(json.dumps(METER_RESPONSE))
    bad["Envelope"]["Body"]["ErrorCode"] = "-1"
    bad["Envelope"]["Body"]["ErrorMessage"] = "fail"
    with pytest.raises(api.LotteCastleApiError):
        api.parse_meter(bad)


def test_month_start_year_rollover():
    jan_first = datetime(2027, 1, 1, 0, 10, tzinfo=calc.SITE_TZ)
    assert calc.month_start(12, jan_first) == datetime(2026, 12, 1, tzinfo=calc.SITE_TZ)
    assert calc.month_start(1, jan_first) == datetime(2027, 1, 1, tzinfo=calc.SITE_TZ)


def test_projection():
    reading = api.parse_meter(METER_RESPONSE)
    # 12/21 01:34 KST: 20 days 1 h 34 min into December
    now = datetime(2026, 12, 21, 1, 34, tzinfo=calc.SITE_TZ)
    projected = calc.projected_month_usage(reading, now)
    assert projected == pytest.approx(300.5 * 31 / (20 + 94 / 1440), abs=0.1)
    # First day: no projection yet.
    assert calc.projected_month_usage(reading, datetime(2026, 12, 1, 12, tzinfo=calc.SITE_TZ)) is None
    # Site still shows December on 1 January: the finished total.
    assert calc.projected_month_usage(reading, datetime(2027, 1, 1, 0, 5, tzinfo=calc.SITE_TZ)) == 300.5
    assert calc.previous_month_usage(reading) == 400.0


def test_encrypt_v1_roundtrip():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    value = api.encrypt_v1(base64.b64encode(der).decode(), "hello")
    assert value.startswith("ENCv1:")
    assert key.decrypt(base64.b64decode(value[6:]), padding.PKCS1v15()) == b"hello"
