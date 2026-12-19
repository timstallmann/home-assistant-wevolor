"""Tests for the WevolorClient wrapper (serialization, timeout, errors, retry)."""

from __future__ import annotations

import asyncio
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wevolor import wevolor_client
from custom_components.wevolor.const import (
    CONFIG_CHANNEL_1,
    CONFIG_HOST,
    CONFIG_NAME,
    DOMAIN,
)
from custom_components.wevolor.wevolor_client import (
    COMMAND_TIMEOUT_SECS,
    WevolorClient,
    get_host_lock,
)


def _client(
    hass: HomeAssistant, host: str = "10.0.0.1"
) -> tuple[WevolorClient, AsyncMock]:
    """Return a client whose underlying pywevolor instance is a mock."""
    client = WevolorClient(hass, host)
    hub = AsyncMock()
    hub.open_blinds.return_value = True
    hub.close_blinds.return_value = True
    hub.stop_blinds.return_value = True
    hub.favorite_blinds.return_value = True
    hub.open_blinds_tilt.return_value = True
    hub.close_blinds_tilt.return_value = True
    hub.stop_blinds_tilt.return_value = True
    hub.get_status.return_value = {"ok": 1}
    client._client = cast(Any, hub)
    return client, hub


@pytest.fixture
def no_stop_retry_delay(monkeypatch) -> None:
    """Skip the real STOP retry delay."""
    monkeypatch.setattr(wevolor_client, "STOP_RETRY_DELAY_SECS", 0)


class _GatedHub:
    """Fake hub method that blocks until released and records ordering."""

    def __init__(self, name: str, log: list[str]) -> None:
        self.name = name
        self.log = log
        self.release = asyncio.Event()

    async def run(self, channels: list[int]) -> bool:
        self.log.append(f"{self.name}:start")
        await self.release.wait()
        self.log.append(f"{self.name}:end")
        return True


async def test_success_returns_none_and_passes_channels(hass) -> None:
    """Commands call pywevolor with the channels (and return None)."""
    client, hub = _client(hass)

    await client.open_blinds([1, 3])
    await client.close_blinds([2])
    await client.favorite_blinds([4])
    await client.open_blinds_tilt([5])
    await client.close_blinds_tilt([6])
    await client.stop_blinds_tilt([1])
    await client.stop_blinds([1])
    assert await client.get_status() == {"ok": 1}

    hub.open_blinds.assert_awaited_once_with([1, 3])
    hub.close_blinds.assert_awaited_once_with([2])
    hub.favorite_blinds.assert_awaited_once_with([4])
    hub.open_blinds_tilt.assert_awaited_once_with([5])
    hub.close_blinds_tilt.assert_awaited_once_with([6])
    hub.stop_blinds_tilt.assert_awaited_once_with([1])
    hub.stop_blinds.assert_awaited_once_with([1])


async def test_same_host_shares_lock_per_hass(hass) -> None:
    """Clients for one host share a lock; other hosts get their own."""
    a = WevolorClient(hass, "10.0.0.1")
    b = WevolorClient(hass, "10.0.0.1")
    c = WevolorClient(hass, "10.0.0.2")

    assert a._lock is b._lock is get_host_lock(hass, "10.0.0.1")
    assert a._lock is not c._lock


async def test_same_host_calls_are_serialized(hass) -> None:
    """Two concurrent commands to one host run one after the other."""
    log: list[str] = []
    client_a, hub_a = _client(hass)
    client_b, hub_b = _client(hass)
    gate_a, gate_b = _GatedHub("a", log), _GatedHub("b", log)
    hub_a.open_blinds.side_effect = gate_a.run
    hub_b.close_blinds.side_effect = gate_b.run

    task_a = hass.async_create_task(client_a.open_blinds([1]))
    task_b = hass.async_create_task(client_b.close_blinds([2]))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert log == ["a:start"]

    gate_b.release.set()  # b must still wait for a
    await asyncio.sleep(0)
    assert log == ["a:start"]

    gate_a.release.set()
    await asyncio.gather(task_a, task_b)
    assert log == ["a:start", "a:end", "b:start", "b:end"]


async def test_different_hosts_run_concurrently(hass) -> None:
    """Commands to different hosts don't block each other."""
    log: list[str] = []
    client_a, hub_a = _client(hass, "10.0.0.1")
    client_b, hub_b = _client(hass, "10.0.0.2")
    gate_a, gate_b = _GatedHub("a", log), _GatedHub("b", log)
    hub_a.open_blinds.side_effect = gate_a.run
    hub_b.open_blinds.side_effect = gate_b.run

    task_a = hass.async_create_task(client_a.open_blinds([1]))
    task_b = hass.async_create_task(client_b.open_blinds([1]))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sorted(log) == ["a:start", "b:start"]

    gate_a.release.set()
    gate_b.release.set()
    await asyncio.gather(task_a, task_b)


async def test_timeout_raises_and_releases_lock(hass, fake_clock) -> None:
    """A hung hub times out, raises, and frees the host lock."""
    client, hub = _client(hass)
    hung = asyncio.Event()

    async def _hang(channels: list[int]) -> bool:
        await hung.wait()
        return True

    hub.open_blinds.side_effect = _hang
    task = hass.async_create_task(client.open_blinds([1]))
    await fake_clock.settle()
    assert client._lock.locked()

    await fake_clock.advance(COMMAND_TIMEOUT_SECS - 0.5)
    assert not task.done()

    await fake_clock.advance(1.0)
    assert task.done()
    with pytest.raises(HomeAssistantError) as exc_info:
        task.result()
    assert exc_info.value.translation_key == "command_timeout"
    assert exc_info.value.translation_placeholders == {
        "action": "open",
        "channels": "1",
        "host": "10.0.0.1",
    }
    assert not client._lock.locked()

    # The next command goes through.
    await client.close_blinds([1])
    hub.close_blinds.assert_awaited_once_with([1])


@pytest.mark.parametrize(
    ("side_effect", "return_value"),
    [
        (None, False),  # pywevolor: non-200 or swallowed aiohttp.ClientError
        (aiohttp.ClientError("boom"), None),
        (OSError("unreachable"), None),
        (ValueError("bad"), None),
    ],
)
async def test_failures_map_to_home_assistant_error(
    hass, side_effect, return_value
) -> None:
    """Non-OK results and exceptions become HomeAssistantError."""
    client, hub = _client(hass)
    hub.close_blinds.side_effect = side_effect
    hub.close_blinds.return_value = return_value

    with pytest.raises(HomeAssistantError) as exc_info:
        await client.close_blinds([2, 3])

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_failed"
    assert exc_info.value.translation_placeholders == {
        "action": "close",
        "channels": "2, 3",
        "host": "10.0.0.1",
    }
    if side_effect is not None:
        assert exc_info.value.__cause__ is side_effect
    assert not client._lock.locked()


async def test_get_status_none_raises(hass) -> None:
    """A missing status response raises."""
    client, hub = _client(hass)
    hub.get_status.return_value = None

    with pytest.raises(HomeAssistantError):
        await client.get_status()


async def test_cancellation_propagates_and_releases_lock(hass) -> None:
    """Cancelling a caller is not turned into HomeAssistantError."""
    client, hub = _client(hass)
    hub.open_blinds.side_effect = _GatedHub("a", []).run

    task = hass.async_create_task(client.open_blinds([1]))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not client._lock.locked()


async def test_stop_retries_once_on_failure(hass, no_stop_retry_delay) -> None:
    """A failed STOP is retried once; success on retry returns normally."""
    client, hub = _client(hass)
    hub.stop_blinds.side_effect = [False, True]

    await client.stop_blinds([1])

    assert hub.stop_blinds.await_count == 2


async def test_stop_retry_after_exception(hass, no_stop_retry_delay) -> None:
    """A STOP that raised is also retried."""
    client, hub = _client(hass)
    hub.stop_blinds.side_effect = [aiohttp.ClientError("x"), True]

    await client.stop_blinds([1])

    assert hub.stop_blinds.await_count == 2


async def test_stop_raises_after_failed_retry(hass, no_stop_retry_delay) -> None:
    """Two failed STOPs raise; no third attempt."""
    client, hub = _client(hass)
    hub.stop_blinds.return_value = False

    with pytest.raises(HomeAssistantError):
        await client.stop_blinds([1])

    assert hub.stop_blinds.await_count == 2


async def test_stop_not_retried_on_success(hass) -> None:
    """A successful STOP is sent exactly once."""
    client, hub = _client(hass)

    await client.stop_blinds([1])

    hub.stop_blinds.assert_awaited_once_with([1])


async def test_tilt_has_no_retry(hass) -> None:
    """Only STOP is retried."""
    client, hub = _client(hass)
    hub.stop_blinds_tilt.return_value = False

    with pytest.raises(HomeAssistantError):
        await client.stop_blinds_tilt([1])

    hub.stop_blinds_tilt.assert_awaited_once()


async def test_service_call_surfaces_error(hass) -> None:
    """A failing hub makes the cover service call raise, with a translated message."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONFIG_HOST: "10.0.0.9", CONFIG_CHANNEL_1: True, CONFIG_NAME: "office"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "pywevolor.Wevolor.open_blinds", new=AsyncMock(return_value=False)
        ) as open_mock,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            "cover", "open_cover", {"entity_id": "cover.wevolor_office"}, blocking=True
        )

    open_mock.assert_awaited_once_with([1])
    assert "10.0.0.9" in str(exc_info.value)
    assert "open" in str(exc_info.value)
    state = hass.states.get("cover.wevolor_office")
    assert state is not None
    assert state.state != "opening"
