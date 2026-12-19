"""Self-tests for the FakeClock test helper (see conftest.py)."""

import asyncio

import pytest
from homeassistant.core import callback

from homeassistant.helpers.event import async_call_later

from custom_components.wevolor import cover


async def test_fake_clock_drives_module_monotonic(hass, fake_clock) -> None:
    """Integration modules see the fake monotonic time; it moves on advance."""
    start = cover.time.monotonic()
    await fake_clock.advance(12.5)
    assert cover.time.monotonic() - start == pytest.approx(12.5, abs=0.01)
    assert cover.time.monotonic() == pytest.approx(hass.loop.time(), abs=0.01)


async def test_fake_clock_fires_sleep_chains(hass, fake_clock) -> None:
    """Chained asyncio.sleep calls complete exactly when their time is reached."""
    fired: list[float] = []
    start = fake_clock.now

    async def _chain() -> None:
        await asyncio.sleep(3)
        fired.append(fake_clock.now)
        await asyncio.sleep(4)
        fired.append(fake_clock.now)

    task = hass.async_create_task(_chain())
    await fake_clock.advance(2.9)
    assert fired == []
    await fake_clock.advance(10)
    assert [t - start for t in fired] == pytest.approx([3.0, 7.0], abs=0.01)
    assert task.done()


async def test_fake_clock_fires_async_call_later(hass, fake_clock) -> None:
    """HA's async_call_later timers are advanced too."""
    fired: list[float] = []
    start = fake_clock.now

    @callback
    def _fire(_now) -> None:
        fired.append(fake_clock.now)

    async_call_later(hass, 5, _fire)

    await fake_clock.advance(4.9)
    assert fired == []
    await fake_clock.advance(0.1)
    assert [t - start for t in fired] == pytest.approx([5.0], abs=0.01)
