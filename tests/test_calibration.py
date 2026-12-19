"""Tests for guided calibration."""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from homeassistant.exceptions import HomeAssistantError

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wevolor import WevolorRuntimeData
from custom_components.wevolor.calibration import WevolorCalibrationCoordinator
from custom_components.wevolor.const import (
    CALIBRATION_STOP_WAIT_SECS,
    DOMAIN,
    OPTION_EXPERIMENTAL_POSITIONING,
    OPTION_FULL_TRAVEL_TIME_SECS,
)

from .common import DummyCover


async def test_calibration_refines_in_memory_until_complete(hass, fake_clock) -> None:
    """Calibration should keep intermediate adjustments in memory.

    Refinement: new = old * (100 - target) / (100 - observed), target = 50.
    35 % observed: 10 * 50 / 65 = 7.692 (outside tolerance -> new trial)
    49 % observed: 7.692 * 50 / 51 = 7.541 (within 5 % -> complete & persist)
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
        },
    )
    entry.add_to_hass(hass)
    runtime_data = WevolorRuntimeData(entry=entry, client=cast(Any, SimpleNamespace()))
    coordinator = WevolorCalibrationCoordinator(hass, runtime_data)
    cover = DummyCover()
    coordinator.register_cover(cast(Any, cover))

    coordinator.active = True
    coordinator.awaiting_observation = True
    coordinator.working_travel_time = 10.0

    await coordinator.async_submit_observed_position(35.0)

    assert round(coordinator.working_travel_time, 3) == 7.692
    assert coordinator.last_refined_travel_time == coordinator.working_travel_time
    # "adjusting" is set, but the next trial task starts eagerly and
    # immediately moves the status on.
    assert coordinator.last_status == "opening_to_anchor"
    assert entry.options[OPTION_FULL_TRAVEL_TIME_SECS] == 10.0
    assert cover.calibration_travel_time == pytest.approx(7.692, abs=1e-3)

    # The adjusting step kicks off a new trial: open, wait, move to 50 %, wait.
    await fake_clock.settle()
    assert coordinator.trial_count == 1
    assert cover.calls == [("open",)]

    trial_travel_time = coordinator.working_travel_time
    await fake_clock.advance(trial_travel_time + 1.0)
    assert coordinator.last_status == "moving_to_target"
    assert cover.calls == [("open",), ("set_position", 50)]
    assert not coordinator.awaiting_observation

    await fake_clock.advance(trial_travel_time / 2 + 1.0)
    assert coordinator.awaiting_observation is True
    assert coordinator.last_status == "awaiting_observation"

    await coordinator.async_submit_observed_position(49.0)

    assert coordinator.active is False
    assert coordinator.awaiting_observation is False
    assert coordinator.last_status == "complete"
    assert cover.calibration_travel_time is None
    assert entry.options[OPTION_FULL_TRAVEL_TIME_SECS] == 7.541


class _FailingOpenCover(DummyCover):
    """Cover whose anchoring open fails at the hub."""

    async def async_open_cover(self, **kwargs):
        """Fail like the client does on a hub error."""
        self.calls.append(("open",))
        raise HomeAssistantError("hub down")


async def test_calibration_trial_aborts_on_hub_error(hass, fake_clock) -> None:
    """A hub error during a trial ends calibration with status 'error'."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
        },
    )
    entry.add_to_hass(hass)
    runtime_data = WevolorRuntimeData(entry=entry, client=cast(Any, SimpleNamespace()))
    coordinator = WevolorCalibrationCoordinator(hass, runtime_data)
    cover = _FailingOpenCover()
    coordinator.register_cover(cast(Any, cover))

    await coordinator.async_start()
    await fake_clock.settle()

    assert cover.calls == [("open",)]
    assert coordinator.last_status == "error"
    assert coordinator.active is False
    assert coordinator.awaiting_observation is False
    assert cover.calibration_travel_time is None


def _coordinator(hass, cover) -> WevolorCalibrationCoordinator:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={
            OPTION_EXPERIMENTAL_POSITIONING: True,
            OPTION_FULL_TRAVEL_TIME_SECS: 10.0,
        },
    )
    entry.add_to_hass(hass)
    runtime_data = WevolorRuntimeData(entry=entry, client=cast(Any, SimpleNamespace()))
    coordinator = WevolorCalibrationCoordinator(hass, runtime_data)
    coordinator.register_cover(cast(Any, cover))
    return coordinator


class _BrokenCover(DummyCover):
    """Cover raising something unexpected."""

    async def async_open_cover(self, **kwargs):
        """Fail with a non-HomeAssistantError."""
        raise RuntimeError("boom")


async def test_calibration_unexpected_exception_sets_error(hass, fake_clock) -> None:
    """Any unexpected exception ends calibration with 'error' and notifies."""
    cover = _BrokenCover()
    coordinator = _coordinator(hass, cover)
    updates: list[str] = []
    coordinator.register_listener(lambda: updates.append(coordinator.last_status))

    await coordinator.async_start()
    await fake_clock.settle()

    assert coordinator.last_status == "error"
    assert coordinator.active is False
    assert coordinator.awaiting_observation is False
    assert cover.calibration_travel_time is None
    assert updates[-1] == "error"


class _StuckCover(DummyCover):
    """Cover whose open 'succeeds' but the estimate never reaches 100 %.

    Stands in for someone pressing Stop (or another command) mid-anchor.
    """

    async def async_open_cover(self, **kwargs):
        """Record the open without reaching the endpoint."""
        self.calls.append(("open",))
        self.current_cover_position = 40


async def test_calibration_interrupted_anchor(hass, fake_clock) -> None:
    """The trial verifies the anchoring open actually completed."""
    cover = _StuckCover()
    coordinator = _coordinator(hass, cover)

    await coordinator.async_start()
    await fake_clock.advance(11.0)

    assert coordinator.last_status == "interrupted"
    assert coordinator.active is False
    # Never moved to the target from an unknown position.
    assert cover.calls == [("open",)]


async def test_calibration_interrupted_target_move(hass, fake_clock) -> None:
    """A cover still moving / elsewhere after the target move aborts too."""
    cover = DummyCover()
    coordinator = _coordinator(hass, cover)

    await coordinator.async_start()
    await fake_clock.advance(11.0)
    assert coordinator.last_status == "moving_to_target"
    cover.is_closing = True
    await fake_clock.advance(6.0)

    assert coordinator.last_status == "interrupted"
    assert coordinator.awaiting_observation is False


async def test_calibration_waits_for_stop_confirmation(hass, fake_clock) -> None:
    """The observation is only requested once the timed stop is confirmed."""
    cover = DummyCover()
    coordinator = _coordinator(hass, cover)

    await coordinator.async_start()
    await fake_clock.advance(11.0)
    assert coordinator.last_status == "moving_to_target"
    # At the target, but the stop is still queued on the hub.
    cover.settled = False
    await fake_clock.advance(6.0)
    assert coordinator.last_status == "moving_to_target"
    assert coordinator.awaiting_observation is False

    await fake_clock.advance(10.0)
    assert coordinator.last_status == "moving_to_target"
    cover.settled = True
    await fake_clock.advance(0.5)
    assert coordinator.last_status == "awaiting_observation"
    assert coordinator.awaiting_observation is True


async def test_calibration_unconfirmed_stop_interrupts(hass, fake_clock) -> None:
    """A stop that is never confirmed ends calibration as interrupted."""
    cover = DummyCover()
    coordinator = _coordinator(hass, cover)

    await coordinator.async_start()
    await fake_clock.advance(11.0)
    cover.settled = False
    await fake_clock.advance(6.0 + CALIBRATION_STOP_WAIT_SECS - 1.0)
    assert coordinator.last_status == "moving_to_target"
    await fake_clock.advance(2.0)

    assert coordinator.last_status == "interrupted"
    assert coordinator.active is False
    assert coordinator.awaiting_observation is False


async def test_calibration_restart_cancels_previous_trial(hass, fake_clock) -> None:
    """Starting again mid-trial cancels the old trial (no duplicate moves)."""
    cover = DummyCover()
    coordinator = _coordinator(hass, cover)

    await coordinator.async_start()
    await fake_clock.advance(2.0)
    await coordinator.async_start()
    await fake_clock.advance(20.0)

    assert coordinator.trial_count == 1
    assert cover.calls == [("open",), ("open",), ("set_position", 50)]
    assert coordinator.last_status == "awaiting_observation"


async def test_calibration_shutdown_cancels_trial(hass, fake_clock) -> None:
    """async_shutdown cancels the running trial and re-raises cancellation."""
    cover = DummyCover()
    coordinator = _coordinator(hass, cover)

    await coordinator.async_start()
    task = coordinator._task
    assert task is not None
    await fake_clock.advance(2.0)
    coordinator.async_shutdown()
    await fake_clock.settle()

    assert task.cancelled()
    assert coordinator.active is False
    await fake_clock.advance(30.0)
    assert cover.calls == [("open",)]
    assert cover.calibration_travel_time is None
