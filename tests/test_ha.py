"""Config flow, setup and sensor tests (need pytest-homeassistant-custom-component)."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.lottecastle_energy.api import (
    LotteCastleAuthError,
    LotteCastleConnectionError,
    LotteCastleLoginLimitError,
    parse_meter,
)
from custom_components.lottecastle_energy.const import CONF_APT_CODE, DOMAIN

from .test_api import METER_RESPONSE

CLIENT = "custom_components.lottecastle_energy.api.LotteCastleClient"
KST = ZoneInfo("Asia/Seoul")
DATA = {CONF_USERNAME: "user1", CONF_PASSWORD: "pw", CONF_APT_CODE: "81"}


async def test_user_flow_creates_entry(hass: HomeAssistant) -> None:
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


async def test_sensors(hass: HomeAssistant, freezer) -> None:
    freezer.move_to(datetime(2026, 12, 21, 1, 34, tzinfo=KST))
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="user1")
    entry.add_to_hass(hass)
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


async def test_auth_failure_starts_reauth(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="user1")
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.async_get_meter", side_effect=LotteCastleAuthError("bad", -98)):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_reauth_updates_password(hass: HomeAssistant) -> None:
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
