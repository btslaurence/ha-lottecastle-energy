"""Config flow, setup and sensor tests (need pytest-homeassistant-custom-component)."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from homeassistant import config_entries
from homeassistant.components.sensor import DATA_COMPONENT, async_rounded_state
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, STATE_UNAVAILABLE, UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.lottecastle_energy.api import (
    LotteCastleAuthError,
    LotteCastleClient,
    LotteCastleConnectionError,
    LotteCastleLoginLimitError,
    parse_meter,
)
from custom_components.lottecastle_energy.const import CONF_APT_CODE, DOMAIN, AdditionalMeter

from custom_components.lottecastle_energy.diagnostics import async_get_config_entry_diagnostics

from .test_api import ADDITIONAL_RESPONSES, METER_RESPONSE, Clock
from .test_api import session as session
from .test_api import site as site

CLIENT = "custom_components.lottecastle_energy.api.LotteCastleClient"
KST = ZoneInfo("Asia/Seoul")
DATA = {CONF_USERNAME: "user1", CONF_PASSWORD: "pw", CONF_APT_CODE: "81"}


METER_KEYS = ("month", "month_average", "month_projection", "last_month")
EXPECTED_MONTH_USAGE = {"heating": 1.27, "water": 13.34, "hot_water": 6.47}


@pytest.fixture
def additional_readings():
    async def read_meter(meter):
        return parse_meter(ADDITIONAL_RESPONSES[meter])

    with patch(f"{CLIENT}.async_get_additional_meter", side_effect=read_meter):
        yield

async def test_user_flow_creates_entry(hass: HomeAssistant, additional_readings) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    with (
        patch(f"{CLIENT}.async_validate", return_value=parse_meter(METER_RESPONSE)) as validate,
        patch(f"{CLIENT}.async_get_meter", return_value=parse_meter(METER_RESPONSE)),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: " User1 ", CONF_PASSWORD: "pw", CONF_APT_CODE: "81"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_USERNAME: "User1", CONF_PASSWORD: "pw", CONF_APT_CODE: "81"}
    assert result["result"].unique_id == "user1"
    assert validate.call_count == 1


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (LotteCastleAuthError("bad", -98), "invalid_auth"),
        (LotteCastleLoginLimitError("limit", -99), "login_limited"),
        (LotteCastleConnectionError("down"), "cannot_connect"),
    ],
)
async def test_user_flow_errors(hass: HomeAssistant, error, key) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(f"{CLIENT}.async_validate", side_effect=error):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], DATA)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": key}


async def test_sensors(hass: HomeAssistant, freezer, additional_readings) -> None:
    freezer.move_to(datetime(2026, 12, 21, 1, 34, tzinfo=KST))
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="user1")
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    # Seed the entries as registered by the previous version.
    existing_ids = {}
    for key in (
        "electricity_month",
        "electricity_month_average",
        "electricity_month_projection",
        "electricity_last_month",
        "rank",
    ):
        existing = registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"user1_{key}",
            config_entry=entry,
            suggested_object_id=f"lottecastle_{key}",
            disabled_by=er.RegistryEntryDisabler.INTEGRATION if key == "rank" else None,
        )
        existing_ids[key] = existing.id

    with patch(f"{CLIENT}.async_get_meter", return_value=parse_meter(METER_RESPONSE)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    month = hass.states.get("sensor.lottecastle_electricity_month")
    assert month is not None
    assert month.state == "300.5"
    assert month.attributes["unit_of_measurement"] == "kWh"
    assert month.attributes["state_class"] == "total"
    assert month.attributes["device_class"] == "energy"
    assert month.attributes["last_reset"] == "2026-12-01T00:00:00+09:00"
    assert month.attributes["history"][1] == {"month": "2026-11", "usage": 400.0, "average": 250.0}

    assert hass.states.get("sensor.lottecastle_electricity_month_average").state == "200.0"
    projection = float(hass.states.get("sensor.lottecastle_electricity_month_projection").state)
    assert projection == pytest.approx(300.5 * 31 / (20 + 94 / 1440), abs=0.1)
    assert hass.states.get("sensor.lottecastle_electricity_last_month").state == "400.0"
    assert hass.states.get("sensor.lottecastle_rank") is None  # disabled by default

    for key, registry_id in existing_ids.items():
        entity_id = f"sensor.lottecastle_{key}"
        registered = registry.async_get(entity_id)
        assert registered.id == registry_id
        assert registered.unique_id == f"user1_{key}"
        if key != "rank":
            assert hass.states.get(entity_id).attributes["unit_of_measurement"] == "kWh"

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["reading"]["month_usage"] == 300.5
    for key, value in EXPECTED_MONTH_USAGE.items():
        assert diagnostics[key]["month_usage"] == value


@pytest.mark.parametrize(
    ("prefix", "device_class", "unit", "month", "values", "last_average"),
    [
        ("heating", "energy", UnitOfEnergy.MEGA_WATT_HOUR, 11, ("1.27", "0.82", "1.27", "0.20"), 0.17),
        ("water", "water", UnitOfVolume.CUBIC_METERS, 12, ("13.34", "10.70", "20.61", "8.20"), 8.41),
        ("hot_water", "water", UnitOfVolume.CUBIC_METERS, 12, ("6.47", "3.33", "10.00", "2.07"), 2.63),
    ],
)
async def test_additional_sensors(
    hass: HomeAssistant, freezer, additional_readings, prefix, device_class, unit, month, values, last_average
) -> None:
    freezer.move_to(datetime(2026, 12, 21, 1, 34, tzinfo=KST))
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="user1")
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.async_get_meter", return_value=parse_meter(METER_RESPONSE)):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    component = hass.data[DATA_COMPONENT]
    for suffix, value in zip(METER_KEYS, values, strict=True):
        key = f"{prefix}_{suffix}"
        entity_id = f"sensor.lottecastle_{key}"
        assert registry.async_get(entity_id).unique_id == f"user1_{key}"
        entity = component.get_entity(entity_id)
        assert entity.native_unit_of_measurement == unit
        assert entity.suggested_unit_of_measurement == (unit if device_class == "water" else None)
        assert entity.suggested_display_precision == 2
        state = hass.states.get(entity_id)
        assert float(state.state) == float(value)
        assert async_rounded_state(hass, entity_id, state) == value
        assert state.attributes["unit_of_measurement"] == unit
        assert state.attributes["device_class"] == device_class
        if suffix in ("month", "month_average"):
            assert state.attributes["state_class"] == "total"
            assert state.attributes["last_reset"] == f"2026-{month:02}-01T00:00:00+09:00"
        else:
            assert "state_class" not in state.attributes
            assert "last_reset" not in state.attributes
        if suffix == "month":
            assert state.attributes["history"][1] == {
                "month": f"2026-{month - 1:02}", "usage": float(values[-1]), "average": last_average,
            }
            assert "history" in entity._unrecorded_attributes
        else:
            assert "history" not in state.attributes
    assert registry.async_get(f"sensor.lottecastle_{prefix}_rank") is None


@pytest.mark.parametrize("meter", list(AdditionalMeter))
@pytest.mark.parametrize("failure", ["connection", "format", "error_code", "unauthorized", "fallback"])
async def test_meter_failure_and_recovery(
    hass: HomeAssistant, freezer, caplog, site, session, meter, failure
) -> None:
    freezer.move_to(datetime(2026, 12, 21, 1, 34, tzinfo=KST))
    caplog.set_level("INFO", logger="custom_components.lottecastle_energy")
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="user1")
    entry.add_to_hass(hass)
    clock = Clock()
    client = LotteCastleClient(
        session, site.username, site.password, "81", base_url=site.base,
        monotonic=lambda: clock.mono, utcnow=lambda: clock.now,
    )
    with patch("custom_components.lottecastle_energy.async_create_client", return_value=client):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    prefix = meter.name.lower()
    entity_id = f"sensor.lottecastle_{prefix}_month"
    assert float(hass.states.get(entity_id).state) == EXPECTED_MONTH_USAGE[prefix]

    electricity = site.electricity_payload["Envelope"]["Body"]
    electricity["MonthUsage"] = "301.50"
    if failure == "connection":
        site.meter_statuses[meter] = 503
    elif failure == "format":
        site.additional_payloads[meter]["Envelope"]["Body"] = []
    elif failure == "error_code":
        site.additional_payloads[meter]["Envelope"]["Body"]["ErrorCode"] = "-1"
    elif failure == "unauthorized":
        site.meter_statuses[meter] = 401
    else:
        fallback = deepcopy(site.electricity_payload)
        fallback["Envelope"]["Header"]["TransactionID"] = "another-transaction"
        fallback["Envelope"]["Body"].update(ContentsType=meter.value, Rank="9")
        site.additional_payloads[meter] = fallback

    coordinator = entry.runtime_data
    for _ in range(2):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert coordinator.last_update_success
        assert hass.states.get("sensor.lottecastle_electricity_month").state == "301.5"
        for suffix in METER_KEYS:
            assert hass.states.get(f"sensor.lottecastle_{prefix}_{suffix}").state == STATE_UNAVAILABLE
        for key, value in EXPECTED_MONTH_USAGE.items():
            if key != prefix:
                assert float(hass.states.get(f"sensor.lottecastle_{key}_month").state) == value
        assert (await async_get_config_entry_diagnostics(hass, entry))[prefix] is None

    site.meter_statuses.pop(meter, None)
    site.additional_payloads[meter] = deepcopy(ADDITIONAL_RESPONSES[meter])
    for _ in range(2):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert float(hass.states.get(entity_id).state) == EXPECTED_MONTH_USAGE[prefix]

    assert site.logins == client.stats["password_logins"] == 1
    assert client.stats["cookie_renewals"] == 0
    assert not hass.config_entries.flow.async_progress()
    assert [json.loads(call["form"]["data"])["ContentsType"] for call in site.meter_calls] == [
        "ELECTRONIC", "HEATING", "WATER", "HOTWATER",
    ] * 5
    assert all(call["token"] == site.issued[0] for call in site.meter_calls)
    label = prefix.replace("_", " ").capitalize()
    reason = {
        "connection": "meter HTTP 503",
        "format": "meter Body is not an object",
        "error_code": "meter ErrorCode -1:",
        "unauthorized": "additional meter request refused",
        "fallback": "meter response matches electricity usage",
    }[failure]
    messages = [record.message for record in caplog.records if "usage is" in record.message]
    assert messages == [
        f"{label} usage is unavailable: {reason}",
        f"{label} usage is available again",
    ]


async def test_auth_failure_starts_reauth(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="user1")
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.async_get_meter", side_effect=LotteCastleAuthError("bad", -98)):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_reauth_updates_password(hass: HomeAssistant, additional_readings) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="user1")
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with (
        patch(f"{CLIENT}.async_validate", return_value=parse_meter(METER_RESPONSE)),
        patch(f"{CLIENT}.async_get_meter", return_value=parse_meter(METER_RESPONSE)),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-pw"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-pw"
