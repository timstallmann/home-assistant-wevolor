"""Client wrapper around the pywevolor Wevolor client.

Wraps every hub call with:

- **Serialization**: one ``asyncio.Lock`` per relay host, stored in
  ``hass.data`` so every config entry that talks to the same hub shares it
  (and locks never outlive the Home Assistant instance / event loop).
- **Timeout**: each call is bounded by ``COMMAND_TIMEOUT_SECS`` *inside* the
  lock, so a hung hub releases the lock instead of blocking every later
  command (pywevolor 0.0.2 uses a fresh aiohttp session with aiohttp's 300 s
  default timeout).
- **Errors**: a non-OK response, a timeout or any exception is logged and
  raised as :class:`homeassistant.exceptions.HomeAssistantError`, so service
  calls and automations see the failure. Successful commands return ``None``.
- **STOP retry**: ``stop_blinds`` retries once after a short delay to reduce
  the chance of a motor running to its limit.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.hass_dict import HassKey
from pywevolor import Wevolor

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Upper bound for a single HTTP call to the hub (seconds).
COMMAND_TIMEOUT_SECS = 10.0
# Delay before the single STOP retry (seconds).
STOP_RETRY_DELAY_SECS = 0.25

# Per-hass registry of per-host locks: {host: Lock}.
HOST_LOCKS_KEY: HassKey[dict[str, asyncio.Lock]] = HassKey(f"{DOMAIN}_host_locks")


def get_host_lock(hass: HomeAssistant, host: str) -> asyncio.Lock:
    """Return the lock that serializes all requests to *host* in this hass."""
    locks = hass.data.setdefault(HOST_LOCKS_KEY, {})
    if (lock := locks.get(host)) is None:
        lock = locks[host] = asyncio.Lock()
    return lock


class WevolorClient:
    """Proxy around :class:`pywevolor.Wevolor` with serialization, timeout and errors.

    Command methods return ``None`` on success and raise
    :class:`HomeAssistantError` on failure.
    """

    def __init__(self, hass: HomeAssistant, host: str) -> None:
        """Create the proxy and an underlying Wevolor client for *host*."""
        self._host = host
        self._client = Wevolor(host=host)
        self._lock = get_host_lock(hass, host)

    @property
    def host(self) -> str:
        """Return the relay host."""
        return self._host

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _error(
        self, translation_key: str, action: str, channels: list[int] | None
    ) -> HomeAssistantError:
        """Build a translated HomeAssistantError for a failed hub call."""
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders={
                "action": action,
                "channels": ", ".join(str(c) for c in channels or []) or "-",
                "host": self._host,
            },
        )

    async def _call(
        self,
        action: str,
        channels: list[int] | None,
        call: Callable[[], Awaitable[Any]],
        is_ok: Callable[[Any], bool],
    ) -> Any:
        """Run *call* under the host lock with a timeout; raise on failure."""
        async with self._lock:
            _LOGGER.debug(
                "Wevolor request: host=%s action=%s channels=%s",
                self._host,
                action,
                channels,
            )
            t_start = time.monotonic()
            try:
                async with asyncio.timeout(COMMAND_TIMEOUT_SECS):
                    result = await call()
            except TimeoutError as err:
                _LOGGER.warning(
                    "Wevolor timeout: host=%s action=%s channels=%s after %.1fs",
                    self._host,
                    action,
                    channels,
                    time.monotonic() - t_start,
                )
                raise self._error("command_timeout", action, channels) from err
            except Exception as err:  # noqa: BLE001 - any failure is surfaced
                _LOGGER.warning(
                    "Wevolor error: host=%s action=%s channels=%s elapsed=%.3fs: %r",
                    self._host,
                    action,
                    channels,
                    time.monotonic() - t_start,
                    err,
                    exc_info=_LOGGER.isEnabledFor(logging.DEBUG),
                )
                raise self._error("command_failed", action, channels) from err

            elapsed = time.monotonic() - t_start
            if not is_ok(result):
                # pywevolor returns False for non-200 responses and swallows
                # aiohttp.ClientError (also -> False / None).
                _LOGGER.warning(
                    "Wevolor failure: host=%s action=%s channels=%s "
                    "(non-200 or network error) elapsed=%.3fs",
                    self._host,
                    action,
                    channels,
                    elapsed,
                )
                raise self._error("command_failed", action, channels)
            _LOGGER.debug(
                "Wevolor response OK: host=%s action=%s channels=%s elapsed=%.3fs",
                self._host,
                action,
                channels,
                elapsed,
            )
            return result

    async def _command(
        self, method_name: str, channels: list[int], action: str
    ) -> None:
        """Send a blind command via pywevolor's *method_name*."""
        method = getattr(self._client, method_name)
        await self._call(action, channels, lambda: method(channels), bool)

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    async def get_status(self) -> dict[str, Any]:
        """Return the hub's status JSON; raise HomeAssistantError on failure."""
        result: dict[str, Any] = await self._call(
            "status", None, self._client.get_status, lambda r: r is not None
        )
        return result

    # ------------------------------------------------------------------
    # Multi-channel command methods (called by cover.py / button.py)
    # ------------------------------------------------------------------

    async def open_blinds(self, channels: list[int]) -> None:
        """Open blinds on *channels*."""
        await self._command("open_blinds", channels, "open")

    async def close_blinds(self, channels: list[int]) -> None:
        """Close blinds on *channels*."""
        await self._command("close_blinds", channels, "close")

    async def stop_blinds(self, channels: list[int]) -> None:
        """Stop blinds on *channels*, retrying exactly once on failure.

        Any failure of the first attempt (non-200, network error, timeout)
        triggers one retry after ``STOP_RETRY_DELAY_SECS``; if that also fails
        the error is raised. The lock is released between the two attempts,
        so other commands can slip through during the gap; that is intended.

        NOTE: a non-200 may still have reached the hub, so the retry can send
        a second STOP to an already-stopped blind. Whether a double STOP on a
        stationary Levolor blind is harmless (vs. e.g. moving it to the
        favorite position, as on some remotes) needs hardware verification;
        see the release manual-test plan.
        """
        try:
            await self._command("stop_blinds", channels, "stop")
        except HomeAssistantError:
            _LOGGER.warning(
                "Wevolor stop failed; retrying once in %.2fs (host=%s channels=%s)",
                STOP_RETRY_DELAY_SECS,
                self._host,
                channels,
            )
        else:
            return
        await asyncio.sleep(STOP_RETRY_DELAY_SECS)
        try:
            await self._command("stop_blinds", channels, "stop")
        except HomeAssistantError:
            _LOGGER.error(
                "Wevolor stop retry failed (host=%s channels=%s); motor may run to its limit",
                self._host,
                channels,
            )
            raise

    async def favorite_blinds(self, channels: list[int]) -> None:
        """Move blinds on *channels* to the favorite position."""
        await self._command("favorite_blinds", channels, "favorite")

    async def open_blinds_tilt(self, channels: list[int]) -> None:
        """Open tilt on *channels*."""
        await self._command("open_blinds_tilt", channels, "tiltopen")

    async def close_blinds_tilt(self, channels: list[int]) -> None:
        """Close tilt on *channels*."""
        await self._command("close_blinds_tilt", channels, "tiltclose")

    async def stop_blinds_tilt(self, channels: list[int]) -> None:
        """Stop tilt on *channels* (the hub only has one 'stop' action)."""
        await self._command("stop_blinds_tilt", channels, "stop")
