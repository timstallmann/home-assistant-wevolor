"""Calibration coordinator for experimental timed positioning."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from typing import TYPE_CHECKING, Literal, Protocol, get_args

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import (
    CALIBRATION_SETTLE_SECONDS,
    CALIBRATION_STOP_POLL_SECS,
    CALIBRATION_STOP_WAIT_SECS,
    CALIBRATION_TARGET_POSITION,
    CALIBRATION_TOLERANCE,
    OPTION_EXPERIMENTAL_POSITIONING,
    OPTION_FULL_TRAVEL_TIME_SECS,
)

if TYPE_CHECKING:
    from . import WevolorRuntimeData

_LOGGER = logging.getLogger(__name__)

CalibrationStatus = Literal[
    "idle",
    "starting",
    "opening_to_anchor",
    "moving_to_target",
    "awaiting_observation",
    "adjusting",
    "complete",
    "invalid_observation",
    "interrupted",
    "missing_cover",
    "error",
]
CALIBRATION_STATUSES: tuple[CalibrationStatus, ...] = get_args(CalibrationStatus)

FULLY_OPEN = 100


class CalibrationCover(Protocol):
    """What calibration needs from the cover entity (``WevolorShade``)."""

    @property
    def current_cover_position(self) -> int | None:
        """Return the estimated position."""

    @property
    def is_opening(self) -> bool | None:
        """Return whether the cover is opening."""

    @property
    def is_closing(self) -> bool | None:
        """Return whether the cover is closing."""

    def is_settled_at(self, position: int) -> bool:
        """Return whether the cover is confirmed idle at *position*."""

    def set_calibration_travel_time(self, travel_time: float | None) -> None:
        """Override the travel time while calibrating."""

    def set_full_travel_time(self, travel_time: float) -> None:
        """Set the configured travel time in place."""

    async def async_open_cover(self) -> None:
        """Fully open (always sends)."""

    async def async_set_cover_position(self, *, position: int) -> None:
        """Timed move to a position."""


class CalibrationInterrupted(Exception):
    """The cover didn't end up where a calibration step sent it."""


class WevolorCalibrationCoordinator:
    """Coordinate guided calibration for timed positioning.

    A trial opens the cover fully (anchor), waits for the full travel time,
    then moves it to CALIBRATION_TARGET_POSITION using the working travel time
    and asks the user for the observed position. The trial runs as a config
    entry background task, so unloading/reloading the entry cancels it.
    """

    def __init__(self, hass: HomeAssistant, runtime_data: WevolorRuntimeData) -> None:
        """Initialize calibration state."""
        self._hass = hass
        self._runtime_data = runtime_data
        self._cover: CalibrationCover | None = None
        self._listeners: list[Callable[[], None]] = []
        self._task: asyncio.Task[None] | None = None
        self.active = False
        self.awaiting_observation = False
        self.trial_count = 0
        self.last_observed_open_percent: float | None = None
        self.last_refined_travel_time: float | None = None
        self.working_travel_time: float | None = None
        self.last_status: CalibrationStatus = "idle"

    def register_cover(self, cover: CalibrationCover) -> None:
        """Register the cover used for calibration moves."""
        self._cover = cover

    def register_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Register a state-update listener; returns its remover."""
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    @property
    def target_position(self) -> int:
        """Return the calibration target position."""
        return CALIBRATION_TARGET_POSITION

    @property
    def tolerance(self) -> int:
        """Return the accepted target tolerance."""
        return CALIBRATION_TOLERANCE

    @property
    def configured_travel_time(self) -> float | None:
        """Return the currently configured travel time."""
        travel_time = self._runtime_data.get(OPTION_FULL_TRAVEL_TIME_SECS)
        if travel_time is None:
            return None
        return float(travel_time)

    @property
    def supports_calibration(self) -> bool:
        """Return whether calibration can be started."""
        return bool(
            self._runtime_data.get(OPTION_EXPERIMENTAL_POSITIONING, False)
            and self.configured_travel_time is not None
            and self._cover is not None
        )

    @property
    def status_attributes(self) -> dict[str, str | int | float | bool | None]:
        """Expose calibration state for the status sensor."""
        return {
            "active": self.active,
            "awaiting_observation": self.awaiting_observation,
            "trial_count": self.trial_count,
            "target_position": self.target_position,
            "tolerance": self.tolerance,
            "configured_travel_time": self.configured_travel_time,
            "working_travel_time": self.working_travel_time,
            "last_observed_open_percent": self.last_observed_open_percent,
            "last_refined_travel_time": self.last_refined_travel_time,
            "status": self.last_status,
        }

    async def async_start(self) -> None:
        """Start or restart the calibration loop."""
        if not self.supports_calibration:
            _LOGGER.debug("Ignoring Wevolor calibration start; requirements not met")
            return

        self._cancel_task()
        self.active = True
        self.awaiting_observation = False
        self.trial_count = 0
        self.last_observed_open_percent = None
        self.last_refined_travel_time = self.configured_travel_time
        self.working_travel_time = self.configured_travel_time
        self.last_status = "starting"
        if self._cover is not None:
            self._cover.set_calibration_travel_time(self.working_travel_time)
        self.async_notify_listeners()
        self._start_trial()

    async def async_submit_observed_position(
        self, observed_open_percent: float
    ) -> None:
        """Handle user-submitted midpoint observation."""
        if not self.active or not self.awaiting_observation:
            _LOGGER.debug(
                "Ignoring Wevolor calibration observation %.1f; active=%s awaiting=%s",
                observed_open_percent,
                self.active,
                self.awaiting_observation,
            )
            return

        observed_open_percent = max(0.0, min(100.0, observed_open_percent))
        self.last_observed_open_percent = observed_open_percent
        observed_delta = 100.0 - observed_open_percent
        commanded_delta = 100.0 - self.target_position
        current_travel_time = self.working_travel_time
        if current_travel_time is None or observed_delta <= 0:
            self.last_status = "invalid_observation"
            self.async_notify_listeners()
            return

        refined_travel_time = current_travel_time * (commanded_delta / observed_delta)
        self.last_refined_travel_time = refined_travel_time

        if abs(observed_open_percent - self.target_position) <= self.tolerance:
            self.last_status = "complete"
            self.awaiting_observation = False
            self.active = False
            self.working_travel_time = refined_travel_time
            persisted = round(refined_travel_time, 3)
            if self._cover is not None:
                # Apply in place right away; the options update listener then
                # sees only the travel time changed and skips the reload, so
                # this "complete" status survives.
                self._cover.set_full_travel_time(persisted)
                self._cover.set_calibration_travel_time(None)
            self._persist_travel_time(persisted)
            self.async_notify_listeners()
            return

        self.last_status = "adjusting"
        self.awaiting_observation = False
        self.working_travel_time = refined_travel_time
        if self._cover is not None:
            self._cover.set_calibration_travel_time(refined_travel_time)
        self.async_notify_listeners()
        self._start_trial()

    @callback
    def async_shutdown(self) -> None:
        """Cancel a running trial (entry unload/reload)."""
        self._cancel_task()
        self.active = False
        self.awaiting_observation = False
        self._listeners.clear()

    def _start_trial(self) -> None:
        """Run the next trial as a background task tied to the config entry."""
        self._task = self._runtime_data.entry.async_create_background_task(
            self._hass,
            self._async_run_trial(),
            name=f"wevolor calibration {self._runtime_data.entry.title}",
        )

    async def _async_run_trial(self) -> None:
        """Run a single full-open then midpoint calibration trial."""
        cover = self._cover
        if cover is None:
            self.last_status = "missing_cover"
            self.active = False
            self.async_notify_listeners()
            return

        self.trial_count += 1
        self.last_status = "opening_to_anchor"
        self.async_notify_listeners()
        _LOGGER.debug("Starting Wevolor calibration trial %s", self.trial_count)
        travel_time = self.working_travel_time or 0.0
        try:
            cover.set_calibration_travel_time(self.working_travel_time)
            await cover.async_open_cover()
            await asyncio.sleep(travel_time + CALIBRATION_SETTLE_SECONDS)
            await self._async_wait_settled(cover, FULLY_OPEN)

            self.last_status = "moving_to_target"
            self.async_notify_listeners()
            await cover.async_set_cover_position(position=self.target_position)
            await asyncio.sleep(travel_time / 2 + CALIBRATION_SETTLE_SECONDS)
            await self._async_wait_settled(cover, self.target_position)
        except asyncio.CancelledError:
            _LOGGER.debug("Cancelled Wevolor calibration trial %s", self.trial_count)
            raise
        except CalibrationInterrupted as err:
            _LOGGER.warning(
                "Wevolor calibration trial %s interrupted: %s", self.trial_count, err
            )
            self._abort(cover, "interrupted")
        except HomeAssistantError as err:
            # Hub rejected/timed out a move: abort calibration instead of
            # asking the user to observe a position the blind never reached.
            _LOGGER.error(
                "Wevolor calibration trial %s aborted: %s", self.trial_count, err
            )
            self._abort(cover, "error")
        except Exception:
            _LOGGER.exception(
                "Unexpected error in Wevolor calibration trial %s", self.trial_count
            )
            self._abort(cover, "error")
        else:
            self.awaiting_observation = True
            self.last_status = "awaiting_observation"
            self.async_notify_listeners()

    @staticmethod
    async def _async_wait_settled(cover: CalibrationCover, position: int) -> None:
        """Wait until the cover is confirmed idle at *position*, else raise.

        The cover's estimate reaches the target when its timer fires, but a
        partial move only really ends once the timed stop has been accepted by
        the hub, which can be delayed by other commands queued on the same
        hub. Wait (bounded) for that confirmation, so the user is never asked
        to observe a blind that may still be moving. Raise immediately if the
        cover is moving or somewhere else (stopped/moved by someone, or the
        stop failed and the estimate snapped to an endpoint).
        """
        waited = 0.0
        while not cover.is_settled_at(position):
            if cover.is_opening or cover.is_closing:
                raise CalibrationInterrupted(
                    f"cover still moving, expected {position} %"
                )
            current = cover.current_cover_position
            if current != position:
                raise CalibrationInterrupted(
                    f"cover at {current} %, expected {position} %"
                )
            if waited >= CALIBRATION_STOP_WAIT_SECS:
                raise CalibrationInterrupted(
                    f"stop at {position} % not confirmed after "
                    f"{CALIBRATION_STOP_WAIT_SECS:.0f}s"
                )
            await asyncio.sleep(CALIBRATION_STOP_POLL_SECS)
            waited += CALIBRATION_STOP_POLL_SECS

    def _abort(self, cover: CalibrationCover, status: CalibrationStatus) -> None:
        """End calibration with *status*, restoring the configured travel time."""
        self.active = False
        self.awaiting_observation = False
        self.last_status = status
        cover.set_calibration_travel_time(None)
        self.async_notify_listeners()

    def _persist_travel_time(self, travel_time: float) -> None:
        """Persist a refined travel time into config-entry options."""
        entry = self._runtime_data.entry
        updated_options = dict(entry.options)
        updated_options[OPTION_FULL_TRAVEL_TIME_SECS] = travel_time
        self._hass.config_entries.async_update_entry(entry, options=updated_options)

    def _cancel_task(self) -> None:
        """Cancel an in-flight calibration task."""
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self._cover is not None:
            self._cover.set_calibration_travel_time(None)

    @callback
    def async_notify_listeners(self) -> None:
        """Notify UI entities that calibration state changed."""
        for listener in list(self._listeners):
            listener()
