"""Tests for config and options flows."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wevolor import only_travel_time_changed, wevolor_client
from custom_components.wevolor.const import (
    DEFAULT_EXPERIMENTAL_POSITIONING,
    DEFAULT_TREAT_FAVORITE_AS_CLOSED,
    DOMAIN,
    OPTION_EXPERIMENTAL_POSITIONING,
    OPTION_FULL_TRAVEL_TIME_SECS,
    OPTION_TREAT_FAVORITE_AS_CLOSED,
)


async def test_options_flow_defaults(hass) -> None:
    """Test default options flow values."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] == "form"
    assert result["step_id"] == "init"
    schema = result["data_schema"]
    values = schema({})
    assert values[OPTION_EXPERIMENTAL_POSITIONING] is DEFAULT_EXPERIMENTAL_POSITIONING
    assert OPTION_FULL_TRAVEL_TIME_SECS not in values


async def test_options_flow_enables_calibration(hass) -> None:
    """Test enabling experimental positioning prompts for calibration."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(
        entry.entry_id,
        data={OPTION_EXPERIMENTAL_POSITIONING: True},
    )

    assert result["type"] == "form"
    values = result["data_schema"](
        {
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
        }
    )
    assert values[OPTION_EXPERIMENTAL_POSITIONING] is True
    assert values[OPTION_FULL_TRAVEL_TIME_SECS] == 10.0


async def test_options_flow_saves_calibration(hass) -> None:
    """Test saving experimental positioning options."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(
        entry.entry_id,
        data={OPTION_EXPERIMENTAL_POSITIONING: True},
    )
    assert result["type"] == "form"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
        },
    )

    assert result["type"] == "create_entry"
    assert result["data"] == {
        OPTION_EXPERIMENTAL_POSITIONING: True,
        OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
        OPTION_TREAT_FAVORITE_AS_CLOSED: DEFAULT_TREAT_FAVORITE_AS_CLOSED,
    }


async def test_options_flow_shows_calibration_field_when_enabled(hass) -> None:
    """Test calibration field appears once experimental mode is saved."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 12.5,
        },
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] == "form"
    schema = result["data_schema"]
    values = schema(
        {
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 12.5,
        }
    )
    assert values[OPTION_EXPERIMENTAL_POSITIONING] is True
    assert values[OPTION_FULL_TRAVEL_TIME_SECS] == 12.5


async def test_options_flow_treat_favorite_as_closed_default(hass) -> None:
    """Test that treat_favorite_as_closed defaults to False."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] == "form"
    schema = result["data_schema"]
    values = schema({})
    assert values[OPTION_TREAT_FAVORITE_AS_CLOSED] is DEFAULT_TREAT_FAVORITE_AS_CLOSED


async def test_options_flow_saves_treat_favorite_as_closed(hass) -> None:
    """Test that enabling treat_favorite_as_closed is persisted."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_configure(
        (await hass.config_entries.options.async_init(entry.entry_id))["flow_id"],
        {
            OPTION_EXPERIMENTAL_POSITIONING: False,
            OPTION_TREAT_FAVORITE_AS_CLOSED: True,
        },
    )

    assert result["type"] == "create_entry"
    assert result["data"][OPTION_TREAT_FAVORITE_AS_CLOSED] is True


async def test_options_flow_disabling_keeps_travel_time(hass) -> None:
    """Turning experimental off keeps the stored travel time."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 12.5,
        },
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            OPTION_EXPERIMENTAL_POSITIONING: False,
            OPTION_TREAT_FAVORITE_AS_CLOSED: False,
        },
    )

    assert result["type"] == "create_entry"
    assert result["data"] == {
        OPTION_EXPERIMENTAL_POSITIONING: False,
        OPTION_FULL_TRAVEL_TIME_SECS: 12.5,
        OPTION_TREAT_FAVORITE_AS_CLOSED: False,
    }

    # Re-enabling suggests the kept value.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_TREAT_FAVORITE_AS_CLOSED: False,
        },
    )
    assert result["type"] == "form"
    assert result["errors"] == {}
    field = _schema_key(result, OPTION_FULL_TRAVEL_TIME_SECS)
    assert field.description == {"suggested_value": 12.5}


def _schema_key(result, name):
    return next(k for k in result["data_schema"].schema if k == name)


async def test_options_flow_enable_shows_field_then_requires_it(hass) -> None:
    """Enabling shows the travel-time field; submitting it empty is an error."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert OPTION_FULL_TRAVEL_TIME_SECS not in result["data_schema"].schema
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_TREAT_FAVORITE_AS_CLOSED: True,
        },
    )
    assert result["type"] == "form"
    assert result["errors"] == {}
    assert OPTION_FULL_TRAVEL_TIME_SECS in result["data_schema"].schema
    # The user's other choice is preserved as the suggested value.
    favorite = _schema_key(result, OPTION_TREAT_FAVORITE_AS_CLOSED)
    assert favorite.description == {"suggested_value": True}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_TREAT_FAVORITE_AS_CLOSED: True,
        },
    )
    assert result["type"] == "form"
    assert result["errors"] == {OPTION_FULL_TRAVEL_TIME_SECS: "travel_time_required"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_TREAT_FAVORITE_AS_CLOSED: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 8,
        },
    )
    assert result["type"] == "create_entry"
    assert result["data"] == {
        OPTION_EXPERIMENTAL_POSITIONING: True,
        OPTION_TREAT_FAVORITE_AS_CLOSED: True,
        OPTION_FULL_TRAVEL_TIME_SECS: 8.0,
    }


async def test_options_flow_rejects_non_positive_travel_time(hass) -> None:
    """Travel time must be > 0."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(vol.Invalid):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                OPTION_EXPERIMENTAL_POSITIONING: True,
                OPTION_TREAT_FAVORITE_AS_CLOSED: False,
                OPTION_FULL_TRAVEL_TIME_SECS: 0,
            },
        )


async def test_options_flow_suggests_stored_values(hass) -> None:
    """The form pre-fills stored options via suggested values (no None defaults)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 12.5,
            OPTION_TREAT_FAVORITE_AS_CLOSED: True,
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)

    travel = _schema_key(result, OPTION_FULL_TRAVEL_TIME_SECS)
    assert travel.description == {"suggested_value": 12.5}
    assert travel.default is vol.UNDEFINED
    assert _schema_key(result, OPTION_EXPERIMENTAL_POSITIONING).description == {
        "suggested_value": True
    }


def test_only_travel_time_changed() -> None:
    """Helper deciding between in-place update and reload."""
    on = {OPTION_EXPERIMENTAL_POSITIONING: True, OPTION_FULL_TRAVEL_TIME_SECS: 10.0}
    assert only_travel_time_changed(on, {**on, OPTION_FULL_TRAVEL_TIME_SECS: 9.0})
    assert not only_travel_time_changed(on, dict(on))
    assert not only_travel_time_changed(
        on, {**on, OPTION_EXPERIMENTAL_POSITIONING: False}
    )
    assert not only_travel_time_changed(
        on,
        {
            **on,
            OPTION_FULL_TRAVEL_TIME_SECS: 9.0,
            OPTION_TREAT_FAVORITE_AS_CLOSED: True,
        },
    )
    # Travel time newly added (experimental just enabled) needs a reload.
    assert not only_travel_time_changed({OPTION_EXPERIMENTAL_POSITIONING: True}, on)
    # Changing the stored travel time while experimental is off: reload is
    # harmless, but nothing to apply in place.
    off = {OPTION_EXPERIMENTAL_POSITIONING: False, OPTION_FULL_TRAVEL_TIME_SECS: 10.0}
    assert not only_travel_time_changed(off, {**off, OPTION_FULL_TRAVEL_TIME_SECS: 9.0})


_USER_INPUT = {
    "host": "192.168.1.100",
    "channel_1": True,
    "channel_2": False,
    "channel_3": False,
    "channel_4": False,
    "channel_5": False,
    "channel_6": False,
    "support_tilt": False,
    "name": "office",
}


async def test_user_flow_creates_entry(hass) -> None:
    """The user step validates the hub and creates a VERSION 1 entry."""
    hub = AsyncMock()
    hub.get_status.return_value = {"remote": "Living room"}
    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        assert result["type"] == "form"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], _USER_INPUT
        )
        await hass.async_block_till_done()

    assert result["type"] == "create_entry"
    assert result["title"] == "Living room"
    assert result["data"] == _USER_INPUT
    assert result["result"].version == 1
    assert result["result"].unique_id == "office"


@pytest.mark.parametrize(
    ("status", "side_effect", "error"),
    [
        (None, None, "cannot_connect"),
        # Any exception from the hub call is a connection problem now.
        (None, RuntimeError("x"), "cannot_connect"),
        ({}, None, "cannot_connect"),
        ({"other": 1}, None, "cannot_connect"),
        ("not a dict", None, "cannot_connect"),
    ],
)
async def test_user_flow_errors(hass, status, side_effect, error) -> None:
    """Connection problems are shown as form errors."""
    hub = AsyncMock()
    hub.get_status.return_value = status
    hub.get_status.side_effect = side_effect
    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], _USER_INPUT
        )

    assert result["type"] == "form"
    assert result["errors"] == {"base": error}


async def test_user_flow_unexpected_error(hass) -> None:
    """Errors outside the hub call are reported as unknown."""
    with patch(
        "custom_components.wevolor.config_flow.validate_input",
        side_effect=RuntimeError("boom"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], _USER_INPUT
        )

    assert result["type"] == "form"
    assert result["errors"] == {"base": "unknown"}


async def test_user_flow_hub_timeout(hass, monkeypatch) -> None:
    """A hub that never answers fails validation after the client timeout."""

    async def _hang() -> dict:
        await asyncio.Event().wait()
        return {}

    monkeypatch.setattr(wevolor_client, "COMMAND_TIMEOUT_SECS", 0.01)
    hub = AsyncMock()
    hub.get_status.side_effect = _hang
    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], _USER_INPUT
        )

    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}
    hub.get_status.assert_awaited_once()
