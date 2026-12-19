"""Tests for experimental timed cover positioning."""

from types import SimpleNamespace
from typing import cast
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
        host="192.168.1.1",
        channels=[1],
        name="office",
        experimental_positioning=experimental_positioning,
        full_travel_time_secs=full_travel_time_secs,
        treat_favorite_as_closed=treat_favorite_as_closed,
    )
    cover.entity_id = "cover.wevolor_office"
    cover.hass = hass
    cover.async_write_ha_state = Mock()
    return cover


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
    assert cover._scheduled_completion_task is None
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
    assert cover._scheduled_completion_task is None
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
    assert cover._scheduled_completion_task is None
    assert cover.current_cover_position == MAX_POSITION
    cast(Mock, cover.async_write_ha_state).assert_called()


async def test_failed_stop_raises(cover, fake_clock) -> None:
    """A failed explicit stop propagates to the caller."""
    cover._wevolor.stop_blinds.side_effect = HomeAssistantError("boom")

    with pytest.raises(HomeAssistantError):
        await cover.async_stop_cover()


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
