"""Tests for setting up the Wevolor integration."""

from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry
from homeassistant.core import State
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    mock_restore_cache,
)
from homeassistant.helpers import entity_registry
from homeassistant.helpers.entity import generate_entity_id

from custom_components.wevolor.const import (
    DOMAIN,
    CONFIG_HOST,
    CONFIG_CHANNEL_1,
    CONFIG_CHANNEL_2,
    CONFIG_CHANNEL_3,
    CONFIG_CHANNEL_4,
    CONFIG_CHANNEL_5,
    CONFIG_CHANNEL_6,
    CONFIG_NAME,
    CONFIG_TILT,
    OPTION_EXPERIMENTAL_POSITIONING,
    OPTION_FULL_TRAVEL_TIME_SECS,
    OPTION_TREAT_FAVORITE_AS_CLOSED,
)


async def test_setup_creates_cover_and_favorite_button(hass):
    """Default setup creates the cover and Favorite button on one device."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "name": "simple config",
            CONFIG_HOST: "192.168.1.100",
            CONFIG_CHANNEL_1: True,
            CONFIG_CHANNEL_2: True,
            CONFIG_CHANNEL_3: False,
            CONFIG_CHANNEL_4: False,
            CONFIG_CHANNEL_5: False,
            CONFIG_CHANNEL_6: False,
            CONFIG_NAME: "all_blinds",
            CONFIG_TILT: False,
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("cover.wevolor_all_blinds")
    favorite_state = hass.states.get("button.wevolor_all_blinds_to_favorite_position")
    assert state
    assert favorite_state
    registry = entity_registry.async_get(hass)
    devices = device_registry.async_get(hass)
    entity_ids = {e.entity_id for e in registry.entities.values()}
    assert entity_ids == {
        "cover.wevolor_all_blinds",
        "button.wevolor_all_blinds_to_favorite_position",
    }
    all_devices = list(devices.devices.values())
    assert len(all_devices) == 1
    assert all_devices[0].name == "Wevolor all_blinds"


async def test_experimental_setup_adds_calibration_entities(hass):
    """Experimental positioning should expose calibration controls."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "name": "simple config",
            CONFIG_HOST: "192.168.1.100",
            CONFIG_CHANNEL_1: True,
            CONFIG_CHANNEL_2: True,
            CONFIG_CHANNEL_3: False,
            CONFIG_CHANNEL_4: False,
            CONFIG_CHANNEL_5: False,
            CONFIG_CHANNEL_6: False,
            CONFIG_NAME: "all_blinds",
            CONFIG_TILT: False,
        },
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = entity_registry.async_get(hass)
    devices = device_registry.async_get(hass)
    all_entries = list(registry.entities.values())
    entity_ids = {entry.entity_id for entry in all_entries}
    assert "cover.wevolor_all_blinds" in entity_ids
    assert "button.wevolor_all_blinds_to_favorite_position" in entity_ids
    assert "button.wevolor_all_blinds_start_calibration" in entity_ids
    assert "number.wevolor_all_blinds_observed_percent_open" in entity_ids
    assert len(list(devices.devices.values())) == 1


_COMMON_DATA = {
    "name": "simple config",
    CONFIG_HOST: "192.168.1.100",
    CONFIG_CHANNEL_1: True,
    CONFIG_CHANNEL_2: True,
    CONFIG_CHANNEL_3: False,
    CONFIG_CHANNEL_4: False,
    CONFIG_CHANNEL_5: False,
    CONFIG_CHANNEL_6: False,
    CONFIG_NAME: "all_blinds",
    CONFIG_TILT: False,
}


async def test_favorite_button_not_created_when_treat_favorite_as_closed(hass) -> None:
    """Favorite-position button should be absent when treat_favorite_as_closed is on."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_COMMON_DATA,
        options={OPTION_TREAT_FAVORITE_AS_CLOSED: True},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = entity_registry.async_get(hass)
    entity_ids = {e.entity_id for e in registry.entities.values()}
    assert "cover.wevolor_all_blinds" in entity_ids
    assert "button.wevolor_all_blinds_to_favorite_position" not in entity_ids


async def test_favorite_button_created_when_treat_favorite_as_closed_off(hass) -> None:
    """Favorite-position button should be present when treat_favorite_as_closed is off."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_COMMON_DATA,
        options={OPTION_TREAT_FAVORITE_AS_CLOSED: False},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = entity_registry.async_get(hass)
    entity_ids = {e.entity_id for e in registry.entities.values()}
    assert "button.wevolor_all_blinds_to_favorite_position" in entity_ids


async def test_calibration_button_unaffected_by_treat_favorite_as_closed(hass) -> None:
    """Calibration button should still be created when treat_favorite_as_closed is on."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_COMMON_DATA,
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
            OPTION_TREAT_FAVORITE_AS_CLOSED: True,
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = entity_registry.async_get(hass)
    entity_ids = {e.entity_id for e in registry.entities.values()}
    assert "button.wevolor_all_blinds_start_calibration" in entity_ids
    assert "button.wevolor_all_blinds_to_favorite_position" not in entity_ids


async def test_favorite_button_press_unanchors_cover(hass, fake_clock) -> None:
    """Pressing Favorite tells the cover its anchored position is stale."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_COMMON_DATA,
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
        },
    )
    entry.add_to_hass(hass)
    hub = AsyncMock()
    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    cover = entry.runtime_data.cover
    assert cover is not None
    await hass.services.async_call(
        "cover", "open_cover", {"entity_id": "cover.wevolor_all_blinds"}, blocking=True
    )
    await fake_clock.advance(10.0)
    assert cover._is_anchored_at(100)

    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.wevolor_all_blinds_to_favorite_position"},
        blocking=True,
    )

    hub.favorite_blinds.assert_awaited_once()
    assert not cover._is_anchored_at(100)
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": "cover.wevolor_all_blinds", "position": 100},
        blocking=True,
    )
    assert hub.open_blinds.await_count == 2


async def _setup_experimental(hass, hub):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_COMMON_DATA,
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
        },
    )
    entry.add_to_hass(hass)
    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_unload_during_timed_move_cancels_completion(hass, fake_clock) -> None:
    """Unloading mid-move: no timed stop is sent and no state written after."""
    hub = AsyncMock()
    entry = await _setup_experimental(hass, hub)
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": "cover.wevolor_all_blinds", "position": 50},
        blocking=True,
    )
    await fake_clock.advance(1.0)
    assert hass.states.get("cover.wevolor_all_blinds").state == "closing"

    # Doesn't wait for the move (would hang/sleep with a task-based timer).
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    unloaded = hass.states.get("cover.wevolor_all_blinds")

    await fake_clock.advance(20.0)
    hub.stop_blinds.assert_not_awaited()
    assert hass.states.get("cover.wevolor_all_blinds") is unloaded


async def test_reload_during_timed_move_cancels_completion(hass, fake_clock) -> None:
    """Reloading mid-move: the old entity's timer doesn't fire a stop."""
    hub = AsyncMock()
    entry = await _setup_experimental(hass, hub)
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": "cover.wevolor_all_blinds", "position": 50},
        blocking=True,
    )
    await fake_clock.advance(1.0)

    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    reloaded = hass.states.get("cover.wevolor_all_blinds")
    assert reloaded is not None
    # No stop was sent, so the blind is assumed to have closed all the way.
    assert reloaded.attributes["current_position"] == 0
    assert "movement_direction" not in reloaded.attributes

    await fake_clock.advance(20.0)
    hub.stop_blinds.assert_not_awaited()
    assert hass.states.get("cover.wevolor_all_blinds") is reloaded


async def test_restart_restores_ha_current_position(hass) -> None:
    """The estimate is restored from HA's own current_position attribute."""
    mock_restore_cache(
        hass,
        [State("cover.wevolor_all_blinds", "open", {"current_position": 37})],
    )
    hub = AsyncMock()
    await _setup_experimental(hass, hub)

    state = hass.states.get("cover.wevolor_all_blinds")
    assert state.attributes["current_position"] == 37
    # No duplicate/extra position attributes when idle.
    assert "target_position" not in state.attributes
    assert "movement_direction" not in state.attributes


async def test_upgrade_from_1_1_keeps_entity_ids(hass) -> None:
    """Registry entries created by 1.1.x are reused: same IDs, no ``_2``.

    Unique IDs/entity IDs are derived exactly as on ``main`` (1.1.x):
    cover unique_id ``"cover.wevolor_" + name``, Favorite button unique_id
    ``generate_entity_id("button.wevolor_{}", name, None, hass)``, entity IDs
    from the names ``Wevolor <name>`` / ``Wevolor <name> to Favorite Position``.
    """
    names = ["Living Room", "Bedroom"]
    entries = []
    registry = entity_registry.async_get(hass)
    for index, name in enumerate(names):
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=name,
            title=name,
            data={
                **_COMMON_DATA,
                CONFIG_NAME: name,
                CONFIG_CHANNEL_1: index == 0,
                CONFIG_CHANNEL_6: index == 1,
                CONFIG_TILT: index == 1,
            },
        )
        entry.add_to_hass(hass)
        entries.append(entry)
        registry.async_get_or_create(
            "cover",
            DOMAIN,
            "cover.wevolor_" + name,
            suggested_object_id=f"Wevolor {name}",
            config_entry=entry,
        )
        registry.async_get_or_create(
            "button",
            DOMAIN,
            generate_entity_id("button.wevolor_{}", name, None, hass),
            suggested_object_id=f"Wevolor {name} to Favorite Position",
            config_entry=entry,
        )
    before = {
        reg_entry.entity_id: reg_entry.unique_id
        for reg_entry in registry.entities.values()
    }
    assert set(before) == {
        "cover.wevolor_living_room",
        "button.wevolor_living_room_to_favorite_position",
        "cover.wevolor_bedroom",
        "button.wevolor_bedroom_to_favorite_position",
    }

    hub = AsyncMock()
    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        # Setting up the domain loads every entry, like an HA restart.
        assert await hass.config_entries.async_setup(entries[0].entry_id)
        await hass.async_block_till_done()
    assert all(entry.state is ConfigEntryState.LOADED for entry in entries)

    after = {
        reg_entry.entity_id: reg_entry.unique_id
        for reg_entry in registry.entities.values()
    }
    assert after == before
    for entity_id in before:
        assert hass.states.get(entity_id) is not None, entity_id
        assert not entity_id.endswith("_2")
    assert len(hass.states.async_all()) == len(before)

    # The pre-existing entities are attached to their entry's new device.
    devices = device_registry.async_get(hass)
    for entry in entries:
        device = devices.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
        assert device is not None
        attached = entity_registry.async_entries_for_device(registry, device.id)
        assert len(attached) == 2
