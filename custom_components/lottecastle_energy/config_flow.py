"""Config flow: account login, checked once against the site."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import async_create_client
from .api import (
    LotteCastleAuthError,
    LotteCastleConnectionError,
    LotteCastleError,
    LotteCastleLoginLimitError,
)
from .const import CONF_APT_CODE, DEFAULT_APT_CODE, DOMAIN, LOGGER

PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class LotteCastleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    async def _async_check(self, data: dict[str, Any]) -> dict[str, str]:
        """Log in once and read the meter. Returns form errors."""
        client = async_create_client(self.hass, data)
        try:
            await client.async_validate()
        except LotteCastleLoginLimitError:
            return {"base": "login_limited"}
        except LotteCastleAuthError:
            return {"base": "invalid_auth"}
        except LotteCastleConnectionError:
            return {"base": "cannot_connect"}
        except LotteCastleError:
            LOGGER.exception("Unexpected response from the site")
            return {"base": "unknown"}
        return {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input = {
                CONF_USERNAME: user_input[CONF_USERNAME].strip(),
                CONF_PASSWORD: user_input[CONF_PASSWORD],
                CONF_APT_CODE: str(user_input[CONF_APT_CODE]).strip(),
            }
            await self.async_set_unique_id(user_input[CONF_USERNAME].lower())
            self._abort_if_unique_id_configured()
            errors = await self._async_check(user_input)
            if not errors:
                return self.async_create_entry(
                    title=f"Lotte Castle ({user_input[CONF_USERNAME]})",
                    data=user_input,
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
                vol.Required(CONF_APT_CODE, default=DEFAULT_APT_CODE): str,
            }
        )
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(
                schema,
                {k: v for k, v in user_input.items() if k != CONF_PASSWORD},
            )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            errors = await self._async_check(data)
            if not errors:
                return self.async_update_reload_and_abort(entry, data=data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR}),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )
