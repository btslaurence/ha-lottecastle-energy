"""Sensors for monthly energy and water usage."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import MeterReading
from .calc import month_start, previous_month_usage, projected_month_usage
from .const import DOMAIN, AdditionalMeter
from .coordinator import LotteCastleConfigEntry, LotteCastleCoordinator

PARALLEL_UPDATES = 0
HEATING_NATIVE_UNIT = UnitOfEnergy.MEGA_WATT_HOUR
ADDITIONAL_DISPLAY_PRECISION = 2
ADDITIONAL_SENSOR_UNITS = {
    AdditionalMeter.HEATING: (SensorDeviceClass.ENERGY, HEATING_NATIVE_UNIT),
    AdditionalMeter.WATER: (SensorDeviceClass.WATER, UnitOfVolume.CUBIC_METERS),
    AdditionalMeter.HOT_WATER: (SensorDeviceClass.WATER, UnitOfVolume.CUBIC_METERS),
}


@dataclass(frozen=True, kw_only=True)
class LotteCastleSensorDescription(SensorEntityDescription):
    """Describes a sensor built from a meter reading."""

    value_fn: Callable[[MeterReading, datetime], float | str | None]
    # Cumulative within the month: report the month start as last_reset.
    monthly_total: bool = False
    show_history: bool = False
    meter: AdditionalMeter | None = None


ELECTRICITY_SENSORS: tuple[LotteCastleSensorDescription, ...] = (
    LotteCastleSensorDescription(
        key="electricity_month",
        translation_key="electricity_month",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        monthly_total=True,
        show_history=True,
        value_fn=lambda r, _now: r.month_usage,
    ),
    LotteCastleSensorDescription(
        key="electricity_month_average",
        translation_key="electricity_month_average",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        monthly_total=True,
        value_fn=lambda r, _now: r.average_usage,
    ),
    LotteCastleSensorDescription(
        key="electricity_month_projection",
        translation_key="electricity_month_projection",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=0,
        value_fn=projected_month_usage,
    ),
    LotteCastleSensorDescription(
        key="electricity_last_month",
        translation_key="electricity_last_month",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        value_fn=lambda r, _now: previous_month_usage(r),
    ),
)

RANK_SENSOR = LotteCastleSensorDescription(
    key="rank",
    translation_key="rank",
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
    value_fn=lambda r, _now: r.rank,
)

def _additional_description(
    meter: AdditionalMeter, description: LotteCastleSensorDescription
) -> LotteCastleSensorDescription:
    key = description.key.replace("electricity_", f"{meter.name.lower()}_", 1)
    device_class, unit = ADDITIONAL_SENSOR_UNITS[meter]
    return replace(
        description,
        key=key,
        translation_key=key,
        device_class=device_class,
        native_unit_of_measurement=unit,
        suggested_unit_of_measurement=unit if device_class == SensorDeviceClass.WATER else None,
        suggested_display_precision=ADDITIONAL_DISPLAY_PRECISION,
        meter=meter,
        value_fn=partial(projected_month_usage, precision=ADDITIONAL_DISPLAY_PRECISION)
        if description.value_fn is projected_month_usage
        else description.value_fn,
    )


SENSORS = (
    *ELECTRICITY_SENSORS,
    RANK_SENSOR,
    *(
        _additional_description(meter, description)
        for meter in AdditionalMeter
        for description in ELECTRICITY_SENSORS
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LotteCastleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add sensors for a config entry."""
    coordinator = entry.runtime_data
    async_add_entities(LotteCastleSensor(coordinator, d) for d in SENSORS)


class LotteCastleSensor(CoordinatorEntity[LotteCastleCoordinator], SensorEntity):
    """A value from a monthly meter reading."""

    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"history"})
    entity_description: LotteCastleSensorDescription

    def __init__(
        self,
        coordinator: LotteCastleCoordinator,
        description: LotteCastleSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id}_{description.key}"
        # Stable English IDs on first registration; users can rename later.
        self.entity_id = f"sensor.lottecastle_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(entry.unique_id))},
            name="Lotte Castle Smart Home",
            model="Energy usage",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://smarthome.lottecastle.co.kr/energy/electronic",
        )

    @property
    def _reading(self) -> MeterReading | None:
        data = self.coordinator.data
        if (meter := self.entity_description.meter) is not None:
            return data.additional[meter]
        return data.electricity

    @property
    def available(self) -> bool:
        return super().available and self._reading is not None

    @property
    def native_value(self) -> float | str | None:
        if (reading := self._reading) is None:
            return None
        return self.entity_description.value_fn(reading, dt_util.utcnow())

    @property
    def last_reset(self) -> datetime | None:
        if not self.entity_description.monthly_total:
            return None
        if (reading := self._reading) is None or reading.month is None:
            return None
        # Follow the month the site reports, not the clock: just after
        # midnight on the 1st the site may still show last month's total.
        return month_start(reading.month, dt_util.utcnow())

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.entity_description.show_history or (reading := self._reading) is None:
            return None
        now = dt_util.utcnow()
        return {
            "history": [
                {
                    "month": month_start(item.month, now).strftime("%Y-%m"),
                    "usage": item.usage,
                    "average": item.average,
                }
                for item in reading.history
            ],
        }
