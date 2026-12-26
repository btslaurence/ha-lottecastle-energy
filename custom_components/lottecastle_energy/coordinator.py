"""Polling coordinator."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    LotteCastleApiError,
    LotteCastleAuthError,
    LotteCastleClient,
    LotteCastleError,
    MeterReading,
)
from .const import DOMAIN, LOGGER, UPDATE_INTERVAL, AdditionalMeter

type LotteCastleConfigEntry = ConfigEntry[LotteCastleCoordinator]


@dataclass(frozen=True, slots=True)
class MeterReadings:
    """Readings from one polling cycle."""

    electricity: MeterReading
    additional: dict[AdditionalMeter, MeterReading | None]


class LotteCastleCoordinator(DataUpdateCoordinator[MeterReadings]):
    """Read the energy and water meters every 30 minutes."""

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
        self._failed_meters: set[AdditionalMeter] = set()

    async def _async_update_data(self) -> MeterReadings:
        try:
            electricity = await self.client.async_get_meter()
        except LotteCastleAuthError as err:
            # Stop polling and ask for the password again; repeated failed
            # logins can lock the account on the site.
            raise ConfigEntryAuthFailed(str(err)) from err
        except LotteCastleError as err:
            raise UpdateFailed(str(err)) from err

        additional = {
            meter: await self._async_read_additional_meter(meter, electricity)
            for meter in AdditionalMeter
        }
        return MeterReadings(electricity=electricity, additional=additional)

    async def _async_read_additional_meter(
        self, meter: AdditionalMeter, electricity: MeterReading
    ) -> MeterReading | None:
        label = meter.name.replace("_", " ").capitalize()
        try:
            reading = await self.client.async_get_additional_meter(meter)
            # The site can echo the requested type while returning electricity usage.
            if (
                reading.month_usage == electricity.month_usage
                and reading.average_usage == electricity.average_usage
                and reading.history == electricity.history
            ):
                raise LotteCastleApiError("meter response matches electricity usage")
        except LotteCastleError as err:
            if meter not in self._failed_meters:
                LOGGER.warning("%s usage is unavailable: %s", label, err)
                self._failed_meters.add(meter)
            return None

        if meter in self._failed_meters:
            LOGGER.info("%s usage is available again", label)
            self._failed_meters.remove(meter)
        return reading
