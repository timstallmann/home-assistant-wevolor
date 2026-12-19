"""Tests for experimental timed cover positioning."""

import asyncio
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.exceptions import HomeAssistantError

from custom_components.wevolor.cover import (
    ANCHOR_TTL_SECS,
    MAX_POSITION,
    MIN_POSITION,
    WevolorShade,
)


def _create_cover(
    hass,
    *,
    full_travel_time_secs: float = 10.0,
    treat_favorite_as_closed: bool = False,
    experimental_positioning: bool = True,
) -> WevolorShade:
    """Create a cover entity with a mocked client (all commands succeed)."""
    client = AsyncMock()
    cover = WevolorShade(
        client,
        channels=[1],
        name="office",
        experimental_positioning=experimental_positioning,
        full_travel_time_secs=full_travel_time_secs,
        treat_favorite_as_closed=treat_favorite_as_closed,
    )
    cover.entity_id = "cover.wevolor_office"
    cover.hass = hass
    cover.async_write_ha_state = Mock()
    _CREATED_COVERS.append(cover)
    return cover


_CREATED_COVERS: list[WevolorShade] = []


@pytest.fixture(autouse=True)
def _cancel_cover_timers():
    """Cancel completion timers tests leave behind (lingering-timer check)."""
    yield
    for created in _CREATED_COVERS:
        created._cancel_completion_timer()
    _CREATED_COVERS.clear()


@pytest.fixture
def cover(hass, fake_clock) -> WevolorShade:
    """Experimental-positioning cover (10 s travel) driven by the fake clock."""
    return _create_cover(hass)


async def test_experimental_cover_supports_set_position(hass) -> None:
    """Experimental positioning should expose set-position support."""
    cover = _create_cover(hass)

    assert cover.supported_features & CoverEntityFeature.SET_POSITION


async def test_non_experimental_cover_has_no_position(hass) -> None:
    """Without experimental positioning, the cover reports no position."""
    cover = _create_cover(hass, experimental_positioning=False)

    assert not cover.supported_features & CoverEntityFeature.SET_POSITION
    assert cover.current_cover_position is None
    assert cover.is_closed is None


async def test_set_cover_position_schedules_timed_stop(cover, fake_clock) -> None:
    """Moving to an intermediate position should stop after the computed time."""
    await cover.async_set_cover_position(position=50)

    cover._wevolor.close_blinds.assert_awaited_once_with([1])
    assert cover.is_closing

    # 100 -> 50 at 10 s full travel = 5 s; nothing happens before that.
    await fake_clock.advance(4.9)
    cover._wevolor.stop_blinds.assert_not_awaited()
    assert cover.is_closing
    assert cover.current_cover_position == 51

    await fake_clock.advance(0.1)
    cover._wevolor.stop_blinds.assert_awaited_once_with([1])
    assert not cover.is_closing
    assert cover.current_cover_position == 50


async def test_set_cover_position_opening_direction(cover, fake_clock) -> None:
    """Moving up to an intermediate position sends open then a timed stop."""
    cover._current_position = 20

    await cover.async_set_cover_position(position=50)

    cover._wevolor.open_blinds.assert_awaited_once_with([1])
    assert cover.is_opening
    await fake_clock.advance(3.0)
    cover._wevolor.stop_blinds.assert_awaited_once_with([1])
    assert cover.current_cover_position == 50


async def test_stop_cover_persists_partial_progress(cover, fake_clock) -> None:
    """Stopping mid-travel should keep the estimated partial position."""
    await cover.async_close_cover()
    await fake_clock.advance(2.0)
    await cover.async_stop_cover()

    assert cover.current_cover_position == 80
    assert not cover.is_closing
    cover._wevolor.stop_blinds.assert_awaited_once_with([1])

    # The cancelled completion must not fire later.
    await fake_clock.advance(20.0)
    assert cover.current_cover_position == 80
    cover._wevolor.stop_blinds.assert_awaited_once_with([1])


async def test_full_close_snaps_to_zero(cover, fake_clock) -> None:
    """A full close command should reset the implied position to zero."""
    await cover.async_close_cover()
    cover._wevolor.close_blinds.assert_awaited_once_with([1])

    await fake_clock.advance(9.9)
    assert cover.is_closing

    await fake_clock.advance(0.1)
    assert not cover.is_closing
    assert cover.current_cover_position == MIN_POSITION
    assert cover.is_closed
    cover._wevolor.stop_blinds.assert_not_awaited()


async def test_open_cover_snaps_back_to_full_open(cover, fake_clock) -> None:
    """A full open command should reset the implied position to 100."""
    cover._current_position = 25

    await cover.async_open_cover()
    cover._wevolor.open_blinds.assert_awaited_once_with([1])

    # 25 -> 100 at 10 s full travel = 7.5 s.
    await fake_clock.advance(7.4)
    assert cover.is_opening
    await fake_clock.advance(0.1)

    assert not cover.is_opening
    assert cover.current_cover_position == MAX_POSITION
    cover._wevolor.stop_blinds.assert_not_awaited()


async def test_failed_command_clears_motion_state(cover, fake_clock) -> None:
    """If the hub rejects the command, no move is tracked or scheduled."""
    cover._wevolor.close_blinds.side_effect = HomeAssistantError("boom")

    with pytest.raises(HomeAssistantError):
        await cover.async_set_cover_position(position=50)

    assert not cover.is_closing
    assert cover._completion_unsub is None
    await fake_clock.advance(10.0)
    cover._wevolor.stop_blinds.assert_not_awaited()
    assert cover.current_cover_position == MAX_POSITION


async def test_async_added_to_hass_restores_last_position(hass) -> None:
    """Restored state should seed the implied current position."""
    cover = _create_cover(hass)
    cover.async_get_last_state = AsyncMock(
        return_value=SimpleNamespace(attributes={"current_position": 37})
    )

    await cover.async_added_to_hass()

    assert cover.current_cover_position == 37


async def test_close_cover_dispatches_favorite_when_option_on(hass, fake_clock) -> None:
    """async_close_cover should call favorite_blinds when treat_favorite_as_closed is True."""
    cover = _create_cover(hass, treat_favorite_as_closed=True)
    client = cast(AsyncMock, cover._wevolor)

    await cover.async_close_cover()

    client.favorite_blinds.assert_awaited_once_with([1])
    client.close_blinds.assert_not_awaited()
    await fake_clock.advance(10.0)
    assert cover.current_cover_position == MIN_POSITION


async def test_close_cover_dispatches_normal_close_when_option_off(
    hass, fake_clock
) -> None:
    """async_close_cover should call close_blinds when treat_favorite_as_closed is False."""
    cover = _create_cover(hass, treat_favorite_as_closed=False)
    client = cast(AsyncMock, cover._wevolor)

    await cover.async_close_cover()

    client.close_blinds.assert_awaited_once_with([1])
    client.favorite_blinds.assert_not_awaited()
    await fake_clock.advance(10.0)
    assert cover.current_cover_position == MIN_POSITION


async def test_failed_open_raises_and_keeps_position(cover, fake_clock) -> None:
    """A failed open raises, clears motion and keeps the previous estimate."""
    cover._current_position = 30
    cover._wevolor.open_blinds.side_effect = HomeAssistantError("boom")

    with pytest.raises(HomeAssistantError):
        await cover.async_open_cover()

    assert not cover.is_opening
    assert cover._completion_unsub is None
    assert cover.current_cover_position == 30
    # Not recorded as a full open: the next open must send again.
    cover._wevolor.open_blinds.side_effect = None
    await cover.async_open_cover()
    assert cover._wevolor.open_blinds.await_count == 2


async def test_failed_close_raises_and_clears_motion(cover, fake_clock) -> None:
    """A failed close raises and clears motion state."""
    cover._wevolor.close_blinds.side_effect = HomeAssistantError("boom")

    with pytest.raises(HomeAssistantError):
        await cover.async_close_cover()

    assert not cover.is_closing
    assert cover._completion_unsub is None
    assert cover.current_cover_position == MAX_POSITION
    cast(Mock, cover.async_write_ha_state).assert_called()


async def test_failed_stop_raises(cover, fake_clock) -> None:
    """A failed explicit stop propagates to the caller."""
    cover._wevolor.stop_blinds.side_effect = HomeAssistantError("boom")

    with pytest.raises(HomeAssistantError):
        await cover.async_stop_cover()


@pytest.mark.parametrize(
    ("start", "target", "endpoint"),
    [(MAX_POSITION, MIN_POSITION, MIN_POSITION), (20, MAX_POSITION, MAX_POSITION)],
)
async def test_failed_stop_mid_move_snaps_to_endpoint(
    cover, fake_clock, start, target, endpoint
) -> None:
    """A manual stop that fails mid-move assumes the blind ran to its end."""
    cover._current_position = start
    if target == MIN_POSITION:
        await cover.async_close_cover()
    else:
        await cover.async_open_cover()
    await fake_clock.advance(2.0)
    cover._wevolor.stop_blinds.side_effect = HomeAssistantError("boom")

    with pytest.raises(HomeAssistantError):
        await cover.async_stop_cover()

    assert cover._movement_direction is None
    assert cover.current_cover_position == endpoint
    assert not cover._is_anchored_at(endpoint)
    # The cancelled completion must not fire later.
    await fake_clock.advance(20.0)
    assert cover.current_cover_position == endpoint


async def test_failed_stop_while_idle_keeps_position(cover, fake_clock) -> None:
    """A failed stop with no tracked move leaves the estimate alone."""
    cover._current_position = 40
    cover._wevolor.stop_blinds.side_effect = HomeAssistantError("boom")

    with pytest.raises(HomeAssistantError):
        await cover.async_stop_cover()

    assert cover.current_cover_position == 40


async def test_is_settled_at_waits_for_timed_stop(cover, fake_clock) -> None:
    """is_settled_at is only True once the timed stop was accepted."""
    release = asyncio.Event()

    async def _slow_stop(channels: list[int]) -> None:
        await release.wait()

    await cover.async_set_cover_position(position=50)
    assert not cover.is_settled_at(50)
    cast(AsyncMock, cover._wevolor.stop_blinds).side_effect = _slow_stop
    await fake_clock.advance(5.0)
    assert cover.current_cover_position == 50
    assert not cover.is_settled_at(50)

    release.set()
    await fake_clock.settle()
    assert cover.is_settled_at(50)
    assert not cover.is_settled_at(49)


async def test_failed_timed_stop_is_logged_not_raised(
    cover, fake_clock, caplog
) -> None:
    """The background timed stop logs a failure instead of crashing the task."""
    cover._wevolor.stop_blinds.side_effect = HomeAssistantError("boom")

    await cover.async_set_cover_position(position=50)
    await fake_clock.advance(5.0)

    cover._wevolor.stop_blinds.assert_awaited_once_with([1])
    assert not cover.is_closing
    assert "Timed stop failed" in caplog.text
    # The blind most likely kept closing: snap to the endpoint, un-anchored.
    assert cover.current_cover_position == MIN_POSITION
    assert not cover._is_anchored_at(MIN_POSITION)


async def test_failed_tilt_raises(hass) -> None:
    """Tilt command failures propagate."""
    cover = _create_cover(hass)
    cast(AsyncMock, cover._wevolor).open_blinds_tilt.side_effect = HomeAssistantError(
        "boom"
    )

    with pytest.raises(HomeAssistantError):
        await cover.async_open_cover_tilt()


# ---------------------------------------------------------------------------
# C1: explicit open/close always send; set_position skips anchored endpoints
# ---------------------------------------------------------------------------


async def test_open_cover_twice_sends_twice(cover, fake_clock) -> None:
    """Explicit open_cover is never suppressed, even right after a full open."""
    await cover.async_open_cover()
    await fake_clock.advance(10.0)
    await cover.async_open_cover()
    await fake_clock.advance(10.0)

    assert cover._wevolor.open_blinds.await_count == 2


async def test_close_cover_twice_sends_twice(cover, fake_clock) -> None:
    """Explicit close_cover is never suppressed, even right after a full close."""
    await cover.async_close_cover()
    await fake_clock.advance(10.0)
    await cover.async_close_cover()
    await fake_clock.advance(10.0)

    assert cover._wevolor.close_blinds.await_count == 2


async def test_set_position_skips_anchored_endpoint(cover, fake_clock) -> None:
    """set_position(100) right after a completed full open sends nothing."""
    await cover.async_open_cover()
    await fake_clock.advance(10.0)
    cast(Mock, cover.async_write_ha_state).reset_mock()

    await cover.async_set_cover_position(position=100)

    assert cover._wevolor.open_blinds.await_count == 1
    assert not cover.is_opening
    assert cover.current_cover_position == MAX_POSITION
    cast(Mock, cover.async_write_ha_state).assert_not_called()


async def test_set_position_zero_skips_anchored_close(cover, fake_clock) -> None:
    """set_position(0) after a completed full close sends nothing."""
    await cover.async_close_cover()
    await fake_clock.advance(10.0)

    await cover.async_set_cover_position(position=0)

    assert cover._wevolor.close_blinds.await_count == 1


async def test_set_position_skips_anchored_partial_move(cover, fake_clock) -> None:
    """A completed timed move anchors its target too."""
    await cover.async_set_cover_position(position=50)
    await fake_clock.advance(5.0)
    cover._wevolor.stop_blinds.assert_awaited_once()

    await cover.async_set_cover_position(position=50)

    cover._wevolor.close_blinds.assert_awaited_once()
    cover._wevolor.stop_blinds.assert_awaited_once()


async def test_set_position_sends_after_anchor_ttl(cover, fake_clock) -> None:
    """After ANCHOR_TTL_SECS the endpoint is re-sent (and re-anchored)."""
    await cover.async_open_cover()
    await fake_clock.advance(10.0)

    await fake_clock.advance(ANCHOR_TTL_SECS - 20.0)
    await cover.async_set_cover_position(position=100)
    assert cover._wevolor.open_blinds.await_count == 1

    await fake_clock.advance(20.0)
    await cover.async_set_cover_position(position=100)
    assert cover._wevolor.open_blinds.await_count == 2

    # The re-send re-anchors.
    await fake_clock.advance(0)
    await cover.async_set_cover_position(position=100)
    assert cover._wevolor.open_blinds.await_count == 2


async def test_set_position_sends_after_restart(hass, fake_clock) -> None:
    """A restored position is never anchored: the first endpoint command sends."""
    cover = _create_cover(hass)
    cover.async_get_last_state = AsyncMock(
        return_value=SimpleNamespace(attributes={"current_position": 100})
    )
    await cover.async_added_to_hass()
    assert cover.current_cover_position == MAX_POSITION

    await cover.async_set_cover_position(position=100)

    cast(AsyncMock, cover._wevolor).open_blinds.assert_awaited_once_with([1])


async def test_set_position_sends_after_stop(cover, fake_clock) -> None:
    """Stop clears the anchor, even when the blind was already at the endpoint."""
    await cover.async_open_cover()
    await fake_clock.advance(10.0)
    await cover.async_stop_cover()

    await cover.async_set_cover_position(position=100)

    assert cover._wevolor.open_blinds.await_count == 2


async def test_set_position_sends_after_favorite(cover, fake_clock) -> None:
    """A Favorite press clears the anchor; open after favorite always sends."""
    await cover.async_open_cover()
    await fake_clock.advance(10.0)

    cover.async_favorite_sent()
    await cover.async_set_cover_position(position=100)
    assert cover._wevolor.open_blinds.await_count == 2

    await fake_clock.advance(0)
    cover.async_favorite_sent()
    await cover.async_open_cover()
    assert cover._wevolor.open_blinds.await_count == 3


async def test_set_position_not_skipped_while_moving(cover, fake_clock) -> None:
    """While moving, set_position to the anchored endpoint still sends."""
    await cover.async_open_cover()
    await fake_clock.advance(10.0)
    await cover.async_set_cover_position(position=50)
    await fake_clock.advance(1.0)
    assert cover.is_closing

    await cover.async_set_cover_position(position=100)

    assert cover._wevolor.open_blinds.await_count == 2
    assert cover.is_opening


async def test_unanchored_partial_equal_target_is_noop(cover, fake_clock) -> None:
    """A partial target equal to the (unanchored) estimate sends nothing."""
    cover._current_position = 40

    await cover.async_set_cover_position(position=40)

    cover._wevolor.open_blinds.assert_not_awaited()
    cover._wevolor.close_blinds.assert_not_awaited()
    assert cover.current_cover_position == 40
    assert cover._target_position is None


async def test_failed_open_does_not_anchor(cover, fake_clock) -> None:
    """A failed open leaves nothing anchored: the next set_position(100) sends."""
    cover._wevolor.open_blinds.side_effect = HomeAssistantError("boom")
    with pytest.raises(HomeAssistantError):
        await cover.async_open_cover()
    cover._wevolor.open_blinds.side_effect = None

    await cover.async_set_cover_position(position=100)

    assert cover._wevolor.open_blinds.await_count == 2


async def test_tilt_keeps_anchor(hass, fake_clock) -> None:
    """Tilt commands don't touch the anchor."""
    cover = _create_cover(hass)
    await cover.async_open_cover()
    await fake_clock.advance(10.0)

    await cover.async_close_cover_tilt()
    await cover.async_set_cover_position(position=100)

    assert cast(AsyncMock, cover._wevolor).open_blinds.await_count == 1


# ---------------------------------------------------------------------------
# C2-C10: lifecycle, races, timing, failure paths, restore
# ---------------------------------------------------------------------------


class _Gate:
    """Blocks a hub call until released; use ``gate.call`` as side effect.

    (Pass the bound coroutine *method*: AsyncMock doesn't await an instance
    whose ``__call__`` is async, which would hang ``started.wait()``.)
    """

    def __init__(self, error: Exception | None = None) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.error = error

    async def call(self, *args: Any) -> None:
        self.started.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error


async def test_reverse_direction_mid_move(cover, fake_clock) -> None:
    """Reversing mid-move starts from the estimate and drops the old timer."""
    await cover.async_close_cover()
    await fake_clock.advance(3.0)
    assert cover.current_cover_position == 70

    await cover.async_set_cover_position(position=90)

    cover._wevolor.open_blinds.assert_awaited_once_with([1])
    assert cover.is_opening
    # 70 -> 90 = 2 s; the original close completion (at 10 s) must not fire.
    await fake_clock.advance(2.0)
    cover._wevolor.stop_blinds.assert_awaited_once_with([1])
    assert cover.current_cover_position == 90
    await fake_clock.advance(10.0)
    assert cover.current_cover_position == 90
    assert not cover.is_closing


async def test_set_position_to_estimate_while_moving_stops(cover, fake_clock) -> None:
    """Asking for the position the blind is passing right now stops it there."""
    await cover.async_close_cover()
    await fake_clock.advance(4.0)

    await cover.async_set_cover_position(position=60)

    cover._wevolor.stop_blinds.assert_awaited_once_with([1])
    assert not cover.is_closing
    assert cover.current_cover_position == 60


async def test_stop_during_request_wins(cover, fake_clock) -> None:
    """A stop issued while the move request is in flight cancels tracking."""
    gate = _Gate()
    cover._wevolor.close_blinds.side_effect = gate.call
    move = asyncio.create_task(cover.async_set_cover_position(position=50))
    await gate.started.wait()
    assert cover.is_closing

    await cover.async_stop_cover()
    gate.release.set()
    await move

    assert not cover.is_closing
    assert cover._completion_unsub is None
    assert cover.current_cover_position == MAX_POSITION
    await fake_clock.advance(10.0)
    # Only the explicit stop; no timed stop from the superseded move.
    cover._wevolor.stop_blinds.assert_awaited_once_with([1])
    assert cover.current_cover_position == MAX_POSITION


async def test_superseded_failure_keeps_newer_state(cover, fake_clock) -> None:
    """A move that fails after being superseded doesn't clobber the newer move."""
    gate = _Gate(error=HomeAssistantError("boom"))
    cover._wevolor.close_blinds.side_effect = gate.call
    move = asyncio.create_task(cover.async_set_cover_position(position=50))
    await gate.started.wait()

    cover._current_position = 50
    await cover.async_set_cover_position(position=80)
    assert cover.is_opening
    gate.release.set()
    with pytest.raises(HomeAssistantError):
        await move

    assert cover.is_opening
    await fake_clock.advance(3.0)
    assert cover.current_cover_position == 80


async def test_estimate_starts_after_slow_request(cover, fake_clock) -> None:
    """Estimate and timer both start once the hub accepted the command."""

    async def slow_close(*args: Any) -> None:
        await asyncio.sleep(2.0)

    cover._wevolor.close_blinds.side_effect = slow_close
    move = asyncio.create_task(cover.async_set_cover_position(position=50))
    await fake_clock.advance(2.0)
    await move
    # The request took 2 s, but the estimate hasn't moved yet.
    assert cover.current_cover_position == MAX_POSITION

    await fake_clock.advance(4.9)
    cover._wevolor.stop_blinds.assert_not_awaited()
    assert cover.current_cover_position == 51
    await fake_clock.advance(0.1)
    cover._wevolor.stop_blinds.assert_awaited_once_with([1])
    assert cover.current_cover_position == 50


async def test_failed_opening_timed_stop_snaps_open(cover, fake_clock) -> None:
    """A failed timed stop while opening snaps the estimate to fully open."""
    cover._current_position = 20
    cover._wevolor.stop_blinds.side_effect = HomeAssistantError("boom")

    await cover.async_set_cover_position(position=50)
    await fake_clock.advance(3.0)

    assert cover.current_cover_position == MAX_POSITION
    # Not anchored: set_position(100) sends to make sure.
    await cover.async_set_cover_position(position=100)
    assert cover._wevolor.open_blinds.await_count == 2


async def test_failed_partial_move_keeps_position(cover, fake_clock) -> None:
    """A failed partial move keeps the previous estimate even if it was slow."""

    async def slow_fail(*args: Any) -> None:
        await asyncio.sleep(3.0)
        raise HomeAssistantError("timeout")

    cover._current_position = 80
    cover._wevolor.close_blinds.side_effect = slow_fail
    move = asyncio.create_task(cover.async_set_cover_position(position=50))
    await fake_clock.advance(3.0)
    with pytest.raises(HomeAssistantError):
        await move

    assert not cover.is_closing
    assert cover.current_cover_position == 80
    assert cover.extra_state_attributes is None


async def test_current_cover_position_has_no_side_effects(cover, fake_clock) -> None:
    """Reading the position mid-move doesn't mutate the stored estimate."""
    await cover.async_close_cover()
    await fake_clock.advance(2.0)

    assert cover.current_cover_position == 80
    assert cover.is_closed is False
    assert cover._current_position == MAX_POSITION


async def test_extra_state_attributes_without_current_position(
    cover, fake_clock
) -> None:
    """current_position comes from HA itself; extras only describe the move."""
    assert cover.extra_state_attributes is None

    await cover.async_set_cover_position(position=50)

    assert cover.extra_state_attributes == {
        "target_position": 50,
        "movement_direction": "closing",
    }
    assert cover.state_attributes["current_position"] == MAX_POSITION


@pytest.mark.parametrize("raw", ["garbage", None, float("nan"), [1]])
async def test_restore_ignores_invalid_position(hass, raw) -> None:
    """Bad restored values keep the default instead of crashing."""
    cover = _create_cover(hass)
    cover.async_get_last_state = AsyncMock(
        return_value=SimpleNamespace(attributes={"current_position": raw})
    )

    await cover.async_added_to_hass()

    assert cover.current_cover_position == MAX_POSITION


async def test_restore_clamps_position(hass) -> None:
    """Restored values are clamped to 0-100."""
    cover = _create_cover(hass)
    cover.async_get_last_state = AsyncMock(
        return_value=SimpleNamespace(attributes={"current_position": "142.6"})
    )

    await cover.async_added_to_hass()

    assert cover.current_cover_position == MAX_POSITION


@pytest.mark.parametrize(
    ("direction", "expected"),
    [("opening", MAX_POSITION), ("closing", MIN_POSITION)],
)
async def test_restore_mid_move_assumes_endpoint(hass, direction, expected) -> None:
    """A restart mid-move restores the endpoint in the direction of travel."""
    cover = _create_cover(hass)
    cover.async_get_last_state = AsyncMock(
        return_value=SimpleNamespace(
            attributes={
                "current_position": 37,
                "target_position": 50,
                "movement_direction": direction,
            }
        )
    )

    await cover.async_added_to_hass()

    assert cover.current_cover_position == expected
    assert cover._movement_direction is None
    assert not cover._is_anchored_at(expected)


async def test_restore_ignores_unknown_direction(hass) -> None:
    """An unexpected movement_direction value falls back to current_position."""
    cover = _create_cover(hass)
    cover.async_get_last_state = AsyncMock(
        return_value=SimpleNamespace(
            attributes={"current_position": 37, "movement_direction": "sideways"}
        )
    )

    await cover.async_added_to_hass()

    assert cover.current_cover_position == 37


async def test_restore_skipped_with_experimental_off(hass) -> None:
    """Without experimental positioning nothing is restored or reported."""
    cover = _create_cover(hass, experimental_positioning=False)
    cover.async_get_last_state = AsyncMock(
        return_value=SimpleNamespace(attributes={"current_position": 37})
    )

    await cover.async_added_to_hass()

    cover.async_get_last_state.assert_not_awaited()
    assert cover.current_cover_position is None
    assert cover.extra_state_attributes is None


async def test_experimental_without_travel_time_tracks_nothing(
    hass, fake_clock
) -> None:
    """Experimental on but no travel time: commands send, no motion tracking."""
    cover = _create_cover(hass)
    cover._full_travel_time_secs = None

    await cover.async_close_cover()

    cast(AsyncMock, cover._wevolor).close_blinds.assert_awaited_once_with([1])
    assert not cover.is_closing
    assert cover._completion_unsub is None


async def test_will_remove_cancels_timer_and_inflight(cover, fake_clock) -> None:
    """Removal cancels the completion timer and orphans in-flight requests."""
    await cover.async_set_cover_position(position=50)
    await fake_clock.advance(1.0)

    await cover.async_will_remove_from_hass()

    assert cover._completion_unsub is None
    await fake_clock.advance(10.0)
    cover._wevolor.stop_blinds.assert_not_awaited()

    gate = _Gate()
    cover._wevolor.open_blinds.side_effect = gate.call
    move = asyncio.create_task(cover.async_open_cover())
    await gate.started.wait()
    await cover.async_will_remove_from_hass()
    gate.release.set()
    await move
    assert cover._completion_unsub is None


async def test_treat_favorite_partial_close_uses_close(hass, fake_clock) -> None:
    """With treat_favorite_as_closed, partial moves still use real close + stop."""
    cover = _create_cover(hass, treat_favorite_as_closed=True)
    client = cast(AsyncMock, cover._wevolor)

    await cover.async_set_cover_position(position=50)
    await fake_clock.advance(5.0)

    client.close_blinds.assert_awaited_once_with([1])
    client.favorite_blinds.assert_not_awaited()
    client.stop_blinds.assert_awaited_once_with([1])

    await cover.async_set_cover_position(position=0)
    client.favorite_blinds.assert_awaited_once_with([1])
