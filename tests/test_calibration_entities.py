"""Integration tests: calibration entities, unload, options update in place."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wevolor import wevolor_client
from custom_components.wevolor.const import (
    CONFIG_CHANNEL_1,
    CONFIG_CHANNEL_2,
    CONFIG_CHANNEL_3,
    CONFIG_CHANNEL_4,
    CONFIG_CHANNEL_5,
    CONFIG_CHANNEL_6,
    CONFIG_HOST,
    CONFIG_NAME,
    CONFIG_TILT,
    DOMAIN,
    OPTION_EXPERIMENTAL_POSITIONING,
    OPTION_FULL_TRAVEL_TIME_SECS,
    OPTION_TREAT_FAVORITE_AS_CLOSED,
)

DATA = {
    CONFIG_HOST: "192.168.1.100",
    CONFIG_CHANNEL_1: True,
    CONFIG_CHANNEL_2: False,
    CONFIG_CHANNEL_3: False,
    CONFIG_CHANNEL_4: False,
    CONFIG_CHANNEL_5: False,
    CONFIG_CHANNEL_6: False,
    CONFIG_NAME: "office",
    CONFIG_TILT: False,
}
EXPERIMENTAL = {
    OPTION_EXPERIMENTAL_POSITIONING: True,
    OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
}

COVER = "cover.wevolor_office"
FAVORITE = "button.wevolor_office_to_favorite_position"
START = "button.wevolor_office_start_calibration"
OBSERVED = "number.wevolor_office_observed_percent_open"
STATUS = "sensor.wevolor_office_calibration_status"


async def _setup(
    hass: HomeAssistant, hub: AsyncMock, options: dict[str, Any] | None = None
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, data=DATA, options=EXPERIMENTAL if options is None else options
    )
    entry.add_to_hass(hass)
    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _press_start(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": START}, blocking=True
    )


async def test_calibration_entities_metadata(hass) -> None:
    """New entities: entry_id unique IDs, categories, unit, one device."""
    entry = await _setup(hass, AsyncMock())
    registry = er.async_get(hass)

    start = registry.async_get(START)
    observed = registry.async_get(OBSERVED)
    status = registry.async_get(STATUS)
    assert start and observed and status
    assert start.unique_id == f"{entry.entry_id}_start_calibration"
    assert observed.unique_id == f"{entry.entry_id}_observed_percent_open"
    assert status.unique_id == f"{entry.entry_id}_calibration_status"
    assert start.entity_category is EntityCategory.CONFIG
    assert observed.entity_category is EntityCategory.CONFIG
    assert status.entity_category is EntityCategory.DIAGNOSTIC
    assert start.translation_key == "start_calibration"
    assert hass.states.get(OBSERVED).attributes["unit_of_measurement"] == PERCENTAGE

    # Existing entities keep their 1.1.x unique IDs.
    assert registry.async_get(COVER).unique_id == "cover.wevolor_office"
    assert registry.async_get(FAVORITE).unique_id == "button.wevolor_office"

    # Status details only on the sensor.
    assert "trial_count" in hass.states.get(STATUS).attributes
    assert "trial_count" not in hass.states.get(START).attributes
    assert "trial_count" not in hass.states.get(OBSERVED).attributes

    devices = dr.async_get(hass)
    device = devices.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    assert device is not None
    assert device.name == "Wevolor office"
    assert {
        e.device_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    } == {device.id}


async def test_calibration_complete_survives_saving(hass, fake_clock) -> None:
    """Saving the calibrated travel time doesn't reload; status stays complete."""
    hub = AsyncMock()
    entry = await _setup(hass, hub)
    cover = entry.runtime_data.cover
    assert cover is not None

    await _press_start(hass)
    await fake_clock.advance(11.0)  # anchor open + settle
    assert hass.states.get(STATUS).state == "moving_to_target"
    await fake_clock.advance(6.0)  # half travel + settle
    assert hass.states.get(STATUS).state == "awaiting_observation"
    assert hass.states.get(OBSERVED).state != "unavailable"
    hub.open_blinds.assert_awaited_once()
    hub.close_blinds.assert_awaited_once()
    hub.stop_blinds.assert_awaited_once()

    await hass.services.async_call(
        "number", "set_value", {"entity_id": OBSERVED, "value": 48}, blocking=True
    )
    await hass.async_block_till_done()

    # 10 * 50 / 52
    assert entry.options[OPTION_FULL_TRAVEL_TIME_SECS] == 9.615
    assert entry.runtime_data.cover is cover  # not reloaded
    assert cover._full_travel_time_secs == 9.615
    assert cover._calibration_travel_time_secs is None
    status = hass.states.get(STATUS)
    assert status.state == "complete"
    assert status.attributes["configured_travel_time"] == 9.615
    assert hass.states.get(OBSERVED).state == "unavailable"


async def test_unload_cancels_calibration(hass, fake_clock) -> None:
    """Unloading mid-trial cancels the trial: no further hub commands."""
    hub = AsyncMock()
    entry = await _setup(hass, hub)
    calibration = entry.runtime_data.calibration
    assert calibration is not None

    await _press_start(hass)
    await fake_clock.advance(2.0)
    task = calibration._task
    assert task is not None and not task.done()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert task.cancelled()
    assert calibration.active is False

    await fake_clock.advance(30.0)
    hub.close_blinds.assert_not_awaited()
    hub.stop_blinds.assert_not_awaited()


async def test_reload_resets_calibration(hass, fake_clock) -> None:
    """A reload mid-trial cancels it; the new entry starts idle."""
    hub = AsyncMock()
    entry = await _setup(hass, hub)
    await _press_start(hass)
    await fake_clock.advance(2.0)

    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    await fake_clock.advance(30.0)

    hub.close_blinds.assert_not_awaited()
    assert hass.states.get(STATUS).state == "idle"


async def test_travel_time_option_change_applied_in_place(hass) -> None:
    """Changing only the travel time updates the cover without a reload."""
    entry = await _setup(hass, AsyncMock())
    cover = entry.runtime_data.cover

    hass.config_entries.async_update_entry(
        entry, options={**EXPERIMENTAL, OPTION_FULL_TRAVEL_TIME_SECS: 20.0}
    )
    await hass.async_block_till_done()

    assert entry.runtime_data.cover is cover
    assert cover is not None and cover._full_travel_time_secs == 20.0
    assert hass.states.get(STATUS).attributes["configured_travel_time"] == 20.0


async def test_other_option_change_reloads(hass) -> None:
    """Toggling another option reloads (entity set may change)."""
    hub = AsyncMock()
    entry = await _setup(hass, hub)
    cover = entry.runtime_data.cover

    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        hass.config_entries.async_update_entry(
            entry, options={**EXPERIMENTAL, OPTION_EXPERIMENTAL_POSITIONING: False}
        )
        await hass.async_block_till_done()

    assert entry.runtime_data.cover is not cover
    # Calibration entities are no longer provided: removed, not orphaned.
    registry = er.async_get(hass)
    for entity_id in (START, OBSERVED, STATUS):
        assert registry.async_get(entity_id) is None
        assert hass.states.get(entity_id) is None
    assert registry.async_get(FAVORITE) is not None


async def test_favorite_button_removed_and_recreated(hass) -> None:
    """treat_favorite_as_closed removes the Favorite button; off re-creates it."""
    hub = AsyncMock()
    entry = await _setup(hass, hub, options={})
    registry = er.async_get(hass)
    assert registry.async_get(FAVORITE) is not None

    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        hass.config_entries.async_update_entry(
            entry, options={OPTION_TREAT_FAVORITE_AS_CLOSED: True}
        )
        await hass.async_block_till_done()
    assert registry.async_get(FAVORITE) is None
    assert hass.states.get(FAVORITE) is None

    with patch("custom_components.wevolor.wevolor_client.Wevolor", return_value=hub):
        hass.config_entries.async_update_entry(
            entry, options={OPTION_TREAT_FAVORITE_AS_CLOSED: False}
        )
        await hass.async_block_till_done()
    favorite = registry.async_get(FAVORITE)
    assert favorite is not None
    assert favorite.unique_id == "button.wevolor_office"
    assert hass.states.get(FAVORITE) is not None


async def test_favorite_removal_keeps_calibration_button(hass) -> None:
    """Only the Favorite button is removed, not Start calibration."""
    await _setup(
        hass,
        AsyncMock(),
        options={**EXPERIMENTAL, OPTION_TREAT_FAVORITE_AS_CLOSED: True},
    )
    registry = er.async_get(hass)
    assert registry.async_get(START) is not None
    assert registry.async_get(FAVORITE) is None


async def test_migrates_pre_release_identifiers(hass) -> None:
    """host:name device and name-based calibration unique IDs are migrated."""
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, options=EXPERIMENTAL)
    entry.add_to_hass(hass)
    devices = dr.async_get(hass)
    old_device = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "192.168.1.100:office")},
        name="Wevolor office",
    )
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "sensor.wevolor_office_calibration_status",
        config_entry=entry,
        suggested_object_id="wevolor_office_calibration_status",
    )

    with patch(
        "custom_components.wevolor.wevolor_client.Wevolor", return_value=AsyncMock()
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    device = devices.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    assert device is not None and device.id == old_device.id
    status = registry.async_get(STATUS)
    assert status is not None
    assert status.unique_id == f"{entry.entry_id}_calibration_status"
    assert registry.async_get(f"{STATUS}_2") is None


async def test_calibration_entities_are_not_polled(hass: HomeAssistant) -> None:
    """Calibration entities are push-updated by the coordinator."""
    entry = await _setup(hass, AsyncMock())
    platforms = {"button", "number", "sensor"}
    entities = [
        entity
        for platform in hass.data["entity_components"].values()
        if platform.domain in platforms
        for entity in platform.entities
        if entity.unique_id and entity.unique_id.startswith(entry.entry_id)
    ]
    assert len(entities) == 3
    assert not any(entity.should_poll for entity in entities)


async def test_calibration_waits_for_queued_timed_stop(hass, fake_clock) -> None:
    """With the real cover, observation waits until the hub accepted the stop."""
    hub = AsyncMock()
    release = asyncio.Event()

    async def _slow_stop(channels: list[int]) -> bool:
        await release.wait()
        return True

    hub.stop_blinds.side_effect = _slow_stop
    await _setup(hass, hub)

    await _press_start(hass)
    await fake_clock.advance(11.0)  # anchor open + settle
    await fake_clock.advance(8.0)  # half travel + settle, stop still pending
    hub.stop_blinds.assert_awaited_once()
    assert hass.states.get(STATUS).state == "moving_to_target"
    assert hass.states.get(OBSERVED).state == "unavailable"

    release.set()
    await fake_clock.advance(1.0)
    assert hass.states.get(STATUS).state == "awaiting_observation"


async def test_calibration_failed_timed_stop_interrupts(
    hass, fake_clock, monkeypatch
) -> None:
    """A failed timed stop (estimate snaps to closed) interrupts calibration."""
    monkeypatch.setattr(wevolor_client, "STOP_RETRY_DELAY_SECS", 0)
    hub = AsyncMock()
    hub.stop_blinds.return_value = False  # non-200 on both attempts
    await _setup(hass, hub)

    await _press_start(hass)
    await fake_clock.advance(11.0)
    await fake_clock.advance(6.0)

    assert hub.stop_blinds.await_count == 2
    assert hass.states.get(STATUS).state == "interrupted"
    assert hass.states.get(COVER).attributes["current_position"] == 0
