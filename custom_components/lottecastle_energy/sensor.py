"""Sensors for monthly electricity usage."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import MeterReading
from .calc import month_start, previous_month_usage, projected_month_usage
from .const import DOMAIN
from .coordinator import LotteCastleConfigEntry, LotteCastleCoordinator

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class LotteCastleSensorDescription(SensorEntityDescription):
    """Describes a sensor built from a meter reading."""

    value_fn: Callable[[MeterReading, datetime], float | str | None]
    # Cumulative within the month: report the month start as last_reset.
    monthly_total: bool = False


SENSORS: tuple[LotteCastleSensorDescription, ...] = (
    LotteCastleSensorDescription(
        key="electricity_month",
        translation_key="electricity_month",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        monthly_total=True,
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
    LotteCastleSensorDescription(
        key="rank",
        translation_key="rank",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda r, _now: r.rank,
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
    """A value from the monthly electricity reading."""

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
    def native_value(self) -> float | str | None:
        return self.entity_description.value_fn(self.coordinator.data, dt_util.utcnow())

    @property
    def last_reset(self) -> datetime | None:
        if not self.entity_description.monthly_total:
            return None
        month = self.coordinator.data.month
        if month is None:
            return None
        # Follow the month the site reports, not the clock: just after
        # midnight on the 1st the site may still show last month's total.
        return month_start(month, dt_util.utcnow())

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key != "electricity_month":
            return None
        now = dt_util.utcnow()
        return {
            "history": [
                {
                    "month": month_start(item.month, now).strftime("%Y-%m"),
                    "usage": item.usage,
                    "average": item.average,
                }
                for item in self.coordinator.data.history
            ],
        }
