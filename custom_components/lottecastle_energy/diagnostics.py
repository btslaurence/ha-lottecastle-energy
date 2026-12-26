"""Diagnostics: no credentials, no tokens, no account identifiers."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import AdditionalMeter
from .coordinator import LotteCastleConfigEntry

TO_REDACT = {CONF_USERNAME, CONF_PASSWORD}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: LotteCastleConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    client = coordinator.client
    readings = coordinator.data
    diagnostics = {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "last_update_success": coordinator.last_update_success,
        "token_expiry": client.token_expiry.isoformat() if client.token_expiry else None,
        "auth_stats": dict(client.stats),
        "reading": asdict(readings.electricity) if readings else None,
    }
    for meter in AdditionalMeter:
        reading = readings.additional[meter] if readings else None
        diagnostics[meter.name.lower()] = asdict(reading) if reading else None
    return diagnostics
