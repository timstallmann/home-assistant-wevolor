"""Fixtures for testing."""

from __future__ import annotations

import asyncio
import time
import types

import pytest
from homeassistant.core import HomeAssistant

# Integration modules whose ``time.monotonic()`` is driven by ``FakeClock``.
# Modules that don't exist (or don't import ``time``) are skipped.
_CLOCK_PATCHED_MODULES = (
    "custom_components.wevolor.cover",
    "custom_components.wevolor.calibration",
    "custom_components.wevolor.wevolor_client",
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable loading custom integrations in every test."""
    yield


@pytest.fixture(autouse=True)
def reset_wevolor_client_locks(monkeypatch):
    """Give every test a fresh per-host lock registry.

    ``WevolorClient._locks_by_host`` is a class-level dict shared across the
    whole process, so a lock created in one test's event loop would leak into
    the next test (which runs on a new loop). Until the locks move into
    ``hass.data`` (plan item B3) we swap in a fresh dict per test.
    """
    from custom_components.wevolor import wevolor_client

    if hasattr(wevolor_client.WevolorClient, "_locks_by_host"):
        monkeypatch.setattr(wevolor_client.WevolorClient, "_locks_by_host", {})
    yield


class _FakeTimeModule(types.ModuleType):
    """Stand-in for the ``time`` module whose ``monotonic`` follows FakeClock."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__("time")
        self._clock = clock

    def monotonic(self) -> float:
        return self._clock.now

    def __getattr__(self, name: str):
        return getattr(time, name)


class FakeClock:
    """Clock that lets tests jump forward in time without real sleeps.

    Fake time = real monotonic time + ``offset``. The fixture applies it to
    both the event loop (``hass.loop.time``) and ``time.monotonic()`` as seen
    by the integration modules (the global ``time`` module is NOT patched), so
    timed estimates and loop timers always agree.

    * ``now``: current fake monotonic time.
    * ``advance(seconds)``: jump forward, stepping through every loop timer
      (``asyncio.sleep``, ``loop.call_later``, ``async_call_later`` ...) that
      becomes due, in order, and letting the loop settle after each one, so
      chained sleeps/timers fire exactly as they would in real time.
    * ``settle()``: run everything that is ready *without* waiting for tasks
      that are still sleeping. Prefer it over ``hass.async_block_till_done()``
      while a timed move is in flight: ``async_block_till_done`` waits for
      tracked tasks, i.e. it would sit in a sleep for the full travel time.

    Because real time keeps flowing underneath, values are exact only to a
    few milliseconds; compare times with ``pytest.approx``.

    Works with the current ``hass.async_create_task(asyncio.sleep(...))``
    implementation and with an ``async_call_later``-based one.
    """

    def __init__(self, hass: HomeAssistant, real_loop_time) -> None:
        self.hass = hass
        self.offset = 0.0
        self._real_loop_time = real_loop_time

    @property
    def now(self) -> float:
        """Return the current fake monotonic time."""
        return self._real_loop_time() + self.offset

    def _pending_timers(self) -> list:
        return [h for h in self.hass.loop._scheduled if not h.cancelled()]

    async def settle(self) -> None:
        """Run ready callbacks and due timers until the loop is idle."""
        loop = self.hass.loop
        for _ in range(1000):
            await asyncio.sleep(0)
            due = any(h.when() <= loop.time() for h in self._pending_timers())
            if not loop._ready and not due:
                return
        raise RuntimeError("FakeClock.settle did not converge")  # pragma: no cover

    async def advance(self, seconds: float) -> None:
        """Advance fake time by *seconds*, firing everything that becomes due."""
        assert seconds >= 0
        await self.settle()
        target = self.now + seconds
        for _ in range(10_000):
            next_when = min((h.when() for h in self._pending_timers()), default=None)
            if next_when is None or next_when > target:
                break
            if next_when > self.now:
                self.offset += next_when - self.now
            await self.settle()
        else:  # pragma: no cover - safety net against runaway periodic timers
            raise RuntimeError("FakeClock.advance did not converge")
        if target > self.now:
            self.offset += target - self.now
        await self.settle()


@pytest.fixture
def fake_clock(hass: HomeAssistant, monkeypatch) -> FakeClock:
    """Return a ``FakeClock`` wired into the integration modules."""
    import importlib

    clock = FakeClock(hass, hass.loop.time)
    monkeypatch.setattr(hass.loop, "time", lambda: clock.now)
    fake_time = _FakeTimeModule(clock)
    for module_name in _CLOCK_PATCHED_MODULES:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        if getattr(module, "time", None) is time:
            monkeypatch.setattr(module, "time", fake_time)
    return clock
