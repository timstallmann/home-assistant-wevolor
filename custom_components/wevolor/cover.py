"""Cover component for shades controlled by the Wevolor controller."""

from __future__ import annotations

from datetime import datetime
import logging
import math
import time
from typing import Any, Literal

from homeassistant.components.cover import (
    ATTR_CURRENT_POSITION,
    ATTR_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.restore_state import RestoreEntity

from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import WevolorConfigEntry
from .entity import wevolor_device_info
from .wevolor_client import WevolorClient
from .const import (
    CONFIG_CHANNEL_,
    CONFIG_NAME,
    CONFIG_TILT,
    OPTION_EXPERIMENTAL_POSITIONING,
    OPTION_FULL_TRAVEL_TIME_SECS,
    OPTION_TREAT_FAVORITE_AS_CLOSED,
)

_LOGGER = logging.getLogger(__name__)

MovementDirection = Literal["opening", "closing"]
MIN_POSITION = 0
MAX_POSITION = 100
MIN_POSITION_DELTA = 1

# How long a position reached by a command we actually sent counts as
# "anchored". While anchored, a set_position to that same position is skipped
# (no HTTP call) to spare the relay remote's battery. Monotonic and in-memory
# only: after a restart nothing is anchored, so the first command always sends.
ANCHOR_TTL_SECS = 12 * 60 * 60


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WevolorConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Wevolor shades."""
    runtime_data = config_entry.runtime_data
    channels = [i for i in range(1, 7) if runtime_data.get(f"{CONFIG_CHANNEL_}{i}")]

    entity = WevolorShade(
        runtime_data.client,
        channels,
        runtime_data.get(CONFIG_NAME),
        device_info=wevolor_device_info(config_entry),
        support_tilt=runtime_data.get(CONFIG_TILT, False),
        experimental_positioning=runtime_data.get(
            OPTION_EXPERIMENTAL_POSITIONING, False
        ),
        full_travel_time_secs=runtime_data.get(OPTION_FULL_TRAVEL_TIME_SECS),
        treat_favorite_as_closed=runtime_data.get(
            OPTION_TREAT_FAVORITE_AS_CLOSED, False
        ),
    )
    runtime_data.cover = entity
    if runtime_data.calibration is not None:
        runtime_data.calibration.register_cover(entity)
    async_add_entities([entity])


class WevolorShade(CoverEntity, RestoreEntity):
    """Cover entity for control of Wevolor remote channel.

    The Wevolor hub is fire-and-forget: it reports no position. With the
    (opt-in) experimental positioning the entity estimates the position from
    the configured full travel time:

    * A move's estimate starts when the hub has *accepted* the command, and
      the completion timer runs for exactly the remaining travel time from
      there, so estimate and timer always agree.
    * Every command bumps a move sequence number. Anything that finishes
      after a newer command was issued (a slow HTTP call, a timed stop, an
      unload) leaves the state alone.
    * A position reached by a command we sent successfully is *anchored* for
      ANCHOR_TTL_SECS; see ``async_set_cover_position``.

    With ``treat_favorite_as_closed`` the Favorite command replaces Close and
    the favorite position is reported as 0 %. Timed positioning then works on
    a scale from the favorite position (0 %) to fully open (100 %): partial
    moves use the real Close/Open commands plus a timed Stop, so the
    configured/calibrated travel time must be the open <-> favorite time.
    """

    _attr_assumed_state = True
    _channels: list[int]
    _wevolor: WevolorClient

    def __init__(
        self,
        wevolor: WevolorClient,
        channels: list[int],
        name: str,
        *,
        device_info: DeviceInfo | None = None,
        support_tilt: bool = False,
        experimental_positioning: bool = False,
        full_travel_time_secs: float | None = None,
        treat_favorite_as_closed: bool = False,
    ):
        """Create this wevolor shade cover entity."""
        super().__init__()
        self._wevolor = wevolor
        self._channels = channels
        self._experimental_positioning = experimental_positioning
        self._full_travel_time_secs = full_travel_time_secs
        self._treat_favorite_as_closed = treat_favorite_as_closed
        self._calibration_travel_time_secs: float | None = None
        # Name and unique_id are unchanged since 1.1.x (stable entity IDs).
        self._attr_name = f"Wevolor {name}"
        self._attr_device_info = device_info
        self._attr_device_class = CoverDeviceClass.SHADE
        self._attr_supported_features = (
            CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
        )
        self._attr_unique_id = "cover.wevolor_" + name
        # Estimated position when idle / at the start of the current move.
        # Only exposed with experimental positioning; assumed fully open until
        # restored or moved.
        self._current_position: int = MAX_POSITION
        self._target_position: int | None = None
        self._movement_direction: MovementDirection | None = None
        # Set once the hub has accepted the move command (None while pending).
        self._movement_started_monotonic: float | None = None
        self._movement_start_position: int | None = None
        self._completion_unsub: CALLBACK_TYPE | None = None
        # Position confirmed by a successfully sent command and when (monotonic).
        self._anchor_position: int | None = None
        self._anchor_monotonic: float | None = None
        # Bumped by every command; async completions compare against it and
        # bail out if a newer command (or removal) happened meanwhile.
        self._move_seq = 0

        if experimental_positioning and full_travel_time_secs is not None:
            self._attr_supported_features |= CoverEntityFeature.SET_POSITION

        if support_tilt:
            self._attr_device_class = CoverDeviceClass.BLIND
            self._attr_supported_features |= (
                CoverEntityFeature.OPEN_TILT
                | CoverEntityFeature.CLOSE_TILT
                | CoverEntityFeature.STOP_TILT
            )

    async def async_added_to_hass(self) -> None:
        """Restore the last implied position when experimental mode is enabled."""
        await super().async_added_to_hass()
        if not self._experimental_positioning:
            return

        last_state = await self.async_get_last_state()
        if last_state is None:
            return

        # Restored positions are never anchored: the first command after a
        # restart always reaches the hub.
        direction = last_state.attributes.get("movement_direction")
        if direction in ("opening", "closing"):
            # HA stopped/reloaded mid-move: the completion timer died with it
            # and no timed stop was sent, so the blind ran on to its endpoint.
            _LOGGER.debug(
                "Wevolor cover %s was %s at shutdown; assuming it reached the end",
                self.entity_id,
                direction,
            )
            self._current_position = (
                MAX_POSITION if direction == "opening" else MIN_POSITION
            )
            return

        # HA's own cover state attribute (ATTR_CURRENT_POSITION).
        raw_position = last_state.attributes.get(ATTR_CURRENT_POSITION)
        if raw_position is None:
            return
        try:
            restored_position = float(raw_position)
        except (TypeError, ValueError):
            restored_position = math.nan
        if not math.isfinite(restored_position):
            _LOGGER.debug(
                "Ignoring invalid restored position %r for Wevolor cover %s",
                raw_position,
                self.entity_id,
            )
            return
        self._current_position = self._clamp_position(restored_position)

    async def async_will_remove_from_hass(self) -> None:
        """Cancel the completion timer on unload/removal (no stop is sent).

        Bumping the move sequence also orphans a command still in flight, so
        it won't schedule anything or write state once it returns.
        """
        self._move_seq += 1
        self._clear_motion_state()
        await super().async_will_remove_from_hass()

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop motion.

        If the stop fails (after the client's retry) while a move was being
        tracked, the motor most likely keeps going: the estimate snaps to the
        endpoint in the direction of travel (un-anchored) before re-raising.
        """
        self._move_seq += 1
        seq = self._move_seq
        direction = self._movement_direction
        # A position derived from a stop is only an estimate: un-anchor it.
        self._clear_anchor()
        _LOGGER.debug(
            "Stopping Wevolor cover %s; current=%s target=%s direction=%s",
            self.entity_id,
            self._current_position,
            self._target_position,
            self._movement_direction,
        )
        self._sync_current_position()
        self._clear_motion_state()
        self.async_write_ha_state()
        try:
            await self._wevolor.stop_blinds(self._channels)
        except HomeAssistantError:
            if direction is not None and seq == self._move_seq:
                self._current_position = (
                    MAX_POSITION if direction == "opening" else MIN_POSITION
                )
                self.async_write_ha_state()
            raise

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover. Always sends the command."""
        await self._async_move("opening", MAX_POSITION, send_stop=False)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the cover (Favorite if treat_favorite_as_closed). Always sends."""
        await self._async_move("closing", MIN_POSITION, send_stop=False)

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to an estimated position.

        Skip rules (no HTTP call):

        * Anchored: the cover is idle and the target equals a position that a
          successfully sent command (full open/close, or a timed move whose
          stop succeeded) put it in less than ANCHOR_TTL_SECS ago. Stop,
          Favorite, any new move and a restart clear the anchor.
        * Not anchored, partial target equal to the idle estimate: nothing to
          do (a zero-length timed move can't re-anchor a partial position).

        Not-anchored endpoints (0/100) always send, delegating to close/open,
        which re-anchors the estimate. A target equal to the estimate while
        moving stops the cover there. Explicit open_cover/close_cover never
        skip.
        """
        if not self._supports_positioning:
            return

        requested_position = kwargs[ATTR_POSITION]
        target_position = self._clamp_position(requested_position)
        if self._movement_direction is None and self._is_anchored_at(target_position):
            # Endpoint-skip: the blind was sent to exactly this position by a
            # command that succeeded less than ANCHOR_TTL_SECS ago and nothing
            # has moved it since (as far as we know), so spare the remote.
            # Explicit open_cover/close_cover never take this path.
            _LOGGER.debug(
                "Skipping set position %s for Wevolor cover %s; already there "
                "(anchored %.1fs ago)",
                target_position,
                self.entity_id,
                time.monotonic() - (self._anchor_monotonic or 0.0),
            )
            return
        # Not anchored: endpoints always re-send (this re-anchors the
        # estimate, e.g. after a restart, a stop or a favorite press).
        if target_position == MIN_POSITION:
            _LOGGER.debug(
                "Set position requested full close for Wevolor cover %s; delegating to close_cover",
                self.entity_id,
            )
            await self.async_close_cover(**kwargs)
            return
        if target_position == MAX_POSITION:
            _LOGGER.debug(
                "Set position requested full open for Wevolor cover %s; delegating to open_cover",
                self.entity_id,
            )
            await self.async_open_cover(**kwargs)
            return

        moving = self._movement_direction is not None
        current_position = self._estimated_position()
        position_delta = target_position - current_position
        _LOGGER.debug(
            "Set position requested for Wevolor cover %s; current=%s target=%s delta=%s",
            self.entity_id,
            current_position,
            target_position,
            position_delta,
        )
        if abs(position_delta) < MIN_POSITION_DELTA:
            if moving:
                # The blind is passing the requested position right now.
                await self.async_stop_cover()
                return
            # Partial target equal to an un-anchored estimate: nothing to do.
            # Sending a timed move of zero length cannot re-anchor a partial
            # position anyway (only endpoints are physical references).
            _LOGGER.debug(
                "Wevolor cover %s already at estimated position %s; not moving",
                self.entity_id,
                target_position,
            )
            return

        direction: MovementDirection = "opening" if position_delta > 0 else "closing"
        await self._async_move(direction, target_position, send_stop=True)

    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Open tilt."""
        await self._wevolor.open_blinds_tilt(self._channels)

    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Close tilt."""
        await self._wevolor.close_blinds_tilt(self._channels)

    async def async_stop_cover_tilt(self, **kwargs: Any) -> None:
        """Stop tilt."""
        await self._wevolor.stop_blinds_tilt(self._channels)

    @property
    def current_cover_position(self) -> int | None:
        """Return the estimated current cover position."""
        if not self._experimental_positioning:
            return None
        return self._estimated_position()

    @property
    def is_closed(self) -> bool | None:
        """Return the estimated closed state (None without positioning)."""
        position = self.current_cover_position
        if position is None:
            return None
        return position == MIN_POSITION

    @property
    def is_opening(self) -> bool | None:
        """Return whether the cover is opening."""
        return self._movement_direction == "opening"

    @property
    def is_closing(self) -> bool | None:
        """Return whether the cover is closing."""
        return self._movement_direction == "closing"

    @property
    def extra_state_attributes(self) -> dict[str, int | str] | None:
        """Expose the in-flight move (the position itself is current_position)."""
        if not self._experimental_positioning:
            return None

        attributes: dict[str, int | str] = {}
        if self._target_position is not None:
            attributes["target_position"] = self._target_position
        if self._movement_direction is not None:
            attributes["movement_direction"] = self._movement_direction
        return attributes or None

    async def _async_move(
        self,
        direction: MovementDirection,
        target_position: int,
        *,
        send_stop: bool,
    ) -> None:
        """Send open/close (or favorite) and track the resulting move.

        ``send_stop`` is True for partial moves (timed stop at the target)
        and False for full moves (the motor stops at the endpoint itself).
        """
        seq = self._begin_motion(direction, target_position)
        _LOGGER.debug(
            "Moving Wevolor cover %s; direction=%s current=%s target=%s "
            "supports_positioning=%s treat_favorite_as_closed=%s",
            self.entity_id,
            direction,
            self._current_position,
            target_position,
            self._supports_positioning,
            self._treat_favorite_as_closed,
        )
        self.async_write_ha_state()
        try:
            if direction == "opening":
                await self._wevolor.open_blinds(self._channels)
            elif self._treat_favorite_as_closed and not send_stop:
                await self._wevolor.favorite_blinds(self._channels)
            else:
                await self._wevolor.close_blinds(self._channels)
        except HomeAssistantError:
            if seq == self._move_seq:
                self._abandon_motion(direction)
            raise
        if seq != self._move_seq:
            # Stopped/superseded/removed while the request was in flight: the
            # newer command owns the state now; no anchor, no timer.
            _LOGGER.debug(
                "Wevolor cover %s %s superseded during request; not tracking",
                self.entity_id,
                direction,
            )
            return
        if self._supports_positioning:
            self._start_timed_motion(seq, target_position, send_stop=send_stop)

    def _begin_motion(self, direction: MovementDirection, target_position: int) -> int:
        """Mark a move as requested; return its sequence number.

        The estimate doesn't advance until the hub accepts the command
        (``_start_timed_motion``), so a failed or slow request doesn't skew it.
        """
        self._move_seq += 1
        if not self._supports_positioning:
            return self._move_seq

        self._sync_current_position()
        self._cancel_completion_timer()
        self._clear_anchor()
        self._movement_direction = direction
        self._target_position = target_position
        self._movement_started_monotonic = None
        self._movement_start_position = self._current_position
        _LOGGER.debug(
            "Begin motion for Wevolor cover %s; direction=%s start_position=%s",
            self.entity_id,
            direction,
            self._movement_start_position,
        )
        return self._move_seq

    def _start_timed_motion(
        self, seq: int, target_position: int, *, send_stop: bool
    ) -> None:
        """Start the estimate and the completion timer once the hub accepted.

        Both start at the same instant, so the estimate reaches the target
        exactly when the timer fires (no skew from the HTTP round trip).
        """
        start_position = self._current_position
        self._movement_start_position = start_position
        self._movement_started_monotonic = time.monotonic()
        self._schedule_completion_for_duration(
            seq,
            self._travel_time_for_delta(abs(target_position - start_position)),
            target_position,
            send_stop=send_stop,
        )

    def _estimated_position(self) -> int:
        """Return the position implied by elapsed motion time (no side effects)."""
        if (
            not self._supports_positioning
            or self._movement_direction is None
            or self._movement_started_monotonic is None
            or self._movement_start_position is None
        ):
            return self._current_position

        elapsed_seconds = max(0.0, time.monotonic() - self._movement_started_monotonic)
        # _supports_positioning (checked above) guarantees this is non-None and > 0.
        assert self._effective_full_travel_time_secs is not None
        elapsed_position_delta = round(
            elapsed_seconds / self._effective_full_travel_time_secs * MAX_POSITION
        )
        signed_delta = (
            elapsed_position_delta
            if self._movement_direction == "opening"
            else -elapsed_position_delta
        )
        position = self._clamp_position(self._movement_start_position + signed_delta)

        if self._target_position is not None:
            if self._movement_direction == "opening":
                position = min(position, self._target_position)
            else:
                position = max(position, self._target_position)
        return position

    def _sync_current_position(self) -> None:
        """Store the elapsed-time estimate as the current position."""
        self._current_position = self._estimated_position()

    def _abandon_motion(self, command: str) -> None:
        """Drop the motion started for a command the hub did not accept."""
        _LOGGER.debug(
            "Wevolor %s command failed for cover %s; abandoning move",
            command,
            self.entity_id,
        )
        # The estimate never started advancing, so the position from before
        # the command is kept as is.
        self._clear_motion_state()
        self.async_write_ha_state()

    def _clear_motion_state(self) -> None:
        """Clear in-flight motion state."""
        _LOGGER.debug(
            "Clearing motion state for Wevolor cover %s; current=%s target=%s direction=%s",
            self.entity_id,
            self._current_position,
            self._target_position,
            self._movement_direction,
        )
        self._cancel_completion_timer()
        self._target_position = None
        self._movement_direction = None
        self._movement_started_monotonic = None
        self._movement_start_position = None

    def _cancel_completion_timer(self) -> None:
        """Cancel the scheduled move completion if one exists."""
        if self._completion_unsub is not None:
            _LOGGER.debug(
                "Cancelling scheduled completion for Wevolor cover %s", self.entity_id
            )
            self._completion_unsub()
            self._completion_unsub = None

    @property
    def _supports_positioning(self) -> bool:
        """Return whether timed positioning is configured."""
        return (
            self._experimental_positioning
            and self._effective_full_travel_time_secs is not None
            and self._effective_full_travel_time_secs > 0
        )

    def _travel_time_for_delta(self, position_delta: int) -> float:
        """Convert a position delta into a travel duration."""
        # All callers are guarded by _supports_positioning, which ensures non-None and > 0.
        assert self._effective_full_travel_time_secs is not None
        return self._effective_full_travel_time_secs * position_delta / MAX_POSITION

    def _schedule_completion_for_duration(
        self,
        seq: int,
        duration_seconds: float,
        target_position: int,
        *,
        send_stop: bool,
    ) -> None:
        """Schedule completion handling for the current timed movement.

        Uses a loop timer (``async_call_later``) rather than a sleeping task,
        so ``async_block_till_done`` and shutdown never wait for a move, and
        removal can cancel it synchronously.
        """
        self._cancel_completion_timer()
        _LOGGER.debug(
            "Scheduling completion for Wevolor cover %s in %.3fs; target=%s send_stop=%s",
            self.entity_id,
            duration_seconds,
            target_position,
            send_stop,
        )

        @callback
        def _completion_due(_now: datetime) -> None:
            self._completion_unsub = None
            self._complete_motion(seq, target_position, send_stop=send_stop)

        self._completion_unsub = async_call_later(
            self.hass, max(0.0, duration_seconds), _completion_due
        )

    @callback
    def _complete_motion(
        self,
        seq: int,
        target_position: int,
        *,
        send_stop: bool,
    ) -> None:
        """Finish a timed move: snap to the target, then stop if partial."""
        if seq != self._move_seq:
            return
        direction = self._movement_direction
        _LOGGER.debug(
            "Handling scheduled completion for Wevolor cover %s; current=%s target=%s send_stop=%s",
            self.entity_id,
            self._current_position,
            target_position,
            send_stop,
        )
        self._current_position = target_position
        self._clear_motion_state()
        self.async_write_ha_state()
        if not send_stop:
            # Full open/close: the motor stops at the endpoint by itself.
            self._set_anchor()
            return
        self.hass.async_create_background_task(
            self._async_send_timed_stop(seq, direction),
            name=f"wevolor timed stop {self.entity_id}",
        )

    async def _async_send_timed_stop(
        self, seq: int, direction: MovementDirection | None
    ) -> None:
        """Send the stop that ends a partial move (background, not awaited)."""
        _LOGGER.debug("Issuing timed stop for Wevolor cover %s", self.entity_id)
        try:
            await self._wevolor.stop_blinds(self._channels)
        except HomeAssistantError as err:
            # Nobody awaits this task, so log instead of raising.
            _LOGGER.error(
                "Timed stop failed for Wevolor cover %s: %s", self.entity_id, err
            )
            if seq == self._move_seq:
                # The motor most likely kept going to the end of its travel.
                # Not anchored: the next set_position to that endpoint sends.
                self._current_position = (
                    MAX_POSITION if direction == "opening" else MIN_POSITION
                )
                self.async_write_ha_state()
            return
        if seq == self._move_seq:
            self._set_anchor()

    def _set_anchor(self) -> None:
        """Anchor the current estimate: a command we sent put the blind there."""
        self._anchor_position = self._current_position
        self._anchor_monotonic = time.monotonic()

    def _clear_anchor(self) -> None:
        """Forget the anchor; the estimate is no longer backed by a command."""
        self._anchor_position = None
        self._anchor_monotonic = None

    def _is_anchored_at(self, position: int) -> bool:
        """Return whether *position* is the anchored, still-valid estimate."""
        return (
            self._anchor_position is not None
            and self._anchor_monotonic is not None
            and self._anchor_position == position
            and self._current_position == position
            and time.monotonic() - self._anchor_monotonic < ANCHOR_TTL_SECS
        )

    def is_settled_at(self, position: int) -> bool:
        """Return whether a sent command is confirmed to have left it at *position*.

        True once a full open/close has run its travel time, or a partial
        move's timed stop was accepted by the hub. While that stop is still
        queued/in flight (or after it failed) this is False. Used by guided
        calibration before asking the user to observe the blind.
        """
        return self._movement_direction is None and self._is_anchored_at(position)

    @callback
    def async_favorite_sent(self) -> None:
        """Handle a Favorite command sent outside this entity (Favorite button).

        The blind is now heading to the favorite position, which this entity
        cannot map onto its 0-100 scale: stop tracking any move in progress
        (so a pending timed stop doesn't interrupt the favorite move), keep the
        current estimate and drop the anchor, so the next set_position to an
        endpoint sends again.
        """
        _LOGGER.debug(
            "Favorite sent for Wevolor cover %s; un-anchoring estimate %s",
            self.entity_id,
            self._current_position,
        )
        self._move_seq += 1
        self._sync_current_position()
        self._clear_motion_state()
        self._clear_anchor()
        if self.hass is not None:
            self.async_write_ha_state()

    def _clamp_position(self, position: int | float) -> int:
        """Clamp a position to HA cover bounds."""
        return max(MIN_POSITION, min(MAX_POSITION, round(position)))

    @property
    def _effective_full_travel_time_secs(self) -> float | None:
        """Return the active travel-time estimate."""
        return self._calibration_travel_time_secs or self._full_travel_time_secs

    def set_calibration_travel_time(self, travel_time: float | None) -> None:
        """Override the travel-time estimate during guided calibration."""
        self._calibration_travel_time_secs = travel_time

    def set_full_travel_time(self, travel_time: float) -> None:
        """Apply a changed configured travel time without reloading.

        Only used while timed positioning stays enabled (old and new travel
        time both set), so the supported features don't change. A move in
        progress keeps its already scheduled completion.
        """
        self._full_travel_time_secs = travel_time
