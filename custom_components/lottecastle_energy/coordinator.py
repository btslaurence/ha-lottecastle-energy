"""Polling coordinator."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import LotteCastleAuthError, LotteCastleClient, LotteCastleError, MeterReading
from .const import DOMAIN, LOGGER, UPDATE_INTERVAL

type LotteCastleConfigEntry = ConfigEntry[LotteCastleCoordinator]


class LotteCastleCoordinator(DataUpdateCoordinator[MeterReading]):
    """Reads the electricity meter every 30 minutes."""

    config_entry: LotteCastleConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: LotteCastleConfigEntry,
        client: LotteCastleClient,
    ) -> None:
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client

    async def _async_update_data(self) -> MeterReading:
        try:
            return await self.client.async_get_meter()
        except LotteCastleAuthError as err:
            # Stop polling and ask for the password again; repeated failed
            # logins can lock the account on the site.
            raise ConfigEntryAuthFailed(str(err)) from err
        except LotteCastleError as err:
            raise UpdateFailed(str(err)) from err
