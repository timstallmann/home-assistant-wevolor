"""Config flow for Wevolor Control for Levolor Motorized Blinds integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import (
    CONFIG_HOST,
    CONFIG_CHANNEL_1,
    CONFIG_CHANNEL_2,
    CONFIG_CHANNEL_3,
    CONFIG_CHANNEL_4,
    CONFIG_CHANNEL_5,
    CONFIG_CHANNEL_6,
    CONFIG_NAME,
    CONFIG_TILT,
    DEFAULT_EXPERIMENTAL_POSITIONING,
    DEFAULT_TREAT_FAVORITE_AS_CLOSED,
    DOMAIN,
    OPTION_EXPERIMENTAL_POSITIONING,
    OPTION_FULL_TRAVEL_TIME_SECS,
    OPTION_TREAT_FAVORITE_AS_CLOSED,
)
from .wevolor_client import WevolorClient

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONFIG_HOST): str,
        vol.Required(CONFIG_CHANNEL_1, default=False): bool,
        vol.Required(CONFIG_CHANNEL_2, default=False): bool,
        vol.Required(CONFIG_CHANNEL_3, default=False): bool,
        vol.Required(CONFIG_CHANNEL_4, default=False): bool,
        vol.Required(CONFIG_CHANNEL_5, default=False): bool,
        vol.Required(CONFIG_CHANNEL_6, default=False): bool,
        vol.Required(CONFIG_TILT, default=False): bool,
        vol.Required(CONFIG_NAME): str,
    }
)


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect.

    Goes through WevolorClient so the check shares the per-host lock with
    running entries and is bounded by its timeout (pywevolor alone would wait
    up to aiohttp's 300 s default for an unresponsive host).
    """
    try:
        status = await WevolorClient(hass, data[CONFIG_HOST]).get_status()
    except HomeAssistantError as err:
        raise CannotConnect from err

    if not isinstance(status, dict) or "remote" not in status:
        raise CannotConnect

    return status


class WevolorConfigFlow(ConfigFlow, domain=DOMAIN):  # type: ignore[call-arg]
    """Handle a config flow for Wevolor Control for Levolor Motorized Blinds."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> WevolorOptionsFlowHandler:
        """Return the options flow handler."""
        return WevolorOptionsFlowHandler()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=STEP_USER_DATA_SCHEMA
            )

        errors: dict[str, str] = {}

        try:
            info = await validate_input(self.hass, user_input)
        except CannotConnect:
            errors["base"] = "cannot_connect"
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.exception("Unexpected exception: %s", err)
            errors["base"] = "unknown"
        else:
            await self.async_set_unique_id(user_input[CONFIG_NAME])
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=info["remote"], data=user_input)

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class WevolorOptionsFlowHandler(OptionsFlow):
    """Handle options for the Wevolor integration.

    The travel-time field is shown once experimental positioning is enabled
    (on submit, if it was just switched on). Turning experimental positioning
    off keeps the stored travel time for next time.
    """

    def __init__(self) -> None:
        """Initialize the options flow."""
        self._show_travel_time: bool | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the integration options."""
        options = self.config_entry.options
        if self._show_travel_time is None:
            self._show_travel_time = bool(
                options.get(
                    OPTION_EXPERIMENTAL_POSITIONING, DEFAULT_EXPERIMENTAL_POSITIONING
                )
            )
        errors: dict[str, str] = {}
        suggested: dict[str, Any] = dict(options)

        if user_input is not None:
            experimental = bool(user_input.get(OPTION_EXPERIMENTAL_POSITIONING))
            if not experimental or user_input.get(OPTION_FULL_TRAVEL_TIME_SECS):
                # Merge so values not on the form (e.g. the travel time while
                # experimental is off) are kept.
                return self.async_create_entry(data={**options, **user_input})
            if self._show_travel_time:
                errors[OPTION_FULL_TRAVEL_TIME_SECS] = "travel_time_required"
            # Experimental just switched on: ask for the travel time.
            self._show_travel_time = True
            suggested.update(user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                self._build_options_schema(), suggested
            ),
            errors=errors,
        )

    def _build_options_schema(self) -> vol.Schema:
        """Build the options schema (values come from suggested values)."""
        schema: dict[vol.Marker, Any] = {
            vol.Required(
                OPTION_EXPERIMENTAL_POSITIONING,
                default=DEFAULT_EXPERIMENTAL_POSITIONING,
            ): bool,
            vol.Required(
                OPTION_TREAT_FAVORITE_AS_CLOSED,
                default=DEFAULT_TREAT_FAVORITE_AS_CLOSED,
            ): bool,
        }
        if self._show_travel_time:
            schema[vol.Optional(OPTION_FULL_TRAVEL_TIME_SECS)] = vol.All(
                vol.Coerce(float), vol.Range(min=0.1)
            )
        return vol.Schema(schema)
