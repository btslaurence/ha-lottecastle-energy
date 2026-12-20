"""Lotte Castle smart home energy integration."""

from __future__ import annotations

import aiohttp

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import LotteCastleClient
from .const import CONF_APT_CODE, DATA_SESSION
from .coordinator import LotteCastleConfigEntry, LotteCastleCoordinator

PLATFORMS = [Platform.SENSOR]


def async_get_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """One session with its own cookie jar, shared by entries and flows.

    The login needs cookies (OAuth state, session); keeping them out of the
    shared Home Assistant session and reusing one session avoids leaking a
    new one on every reload.
    """
    session: aiohttp.ClientSession | None = hass.data.get(DATA_SESSION)
    if session is None or session.closed:
        session = async_create_clientsession(hass, cookie_jar=aiohttp.CookieJar())
        hass.data[DATA_SESSION] = session
    return session


def async_create_client(hass: HomeAssistant, data: dict) -> LotteCastleClient:
    """Create a client from config entry data."""
    return LotteCastleClient(
        async_get_session(hass),
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
        data[CONF_APT_CODE],
    )


async def async_setup_entry(hass: HomeAssistant, entry: LotteCastleConfigEntry) -> bool:
    """Set up from a config entry."""
    coordinator = LotteCastleCoordinator(hass, entry, async_create_client(hass, dict(entry.data)))
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LotteCastleConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
