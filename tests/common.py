"""Shared test helpers."""

from __future__ import annotations


class DummyCover:
    """Minimal cover stub for calibration tests.

    Moves are instantaneous: the position jumps to the requested one.
    """

    def __init__(self) -> None:
        self.calibration_travel_time = None
        self.full_travel_time: float | None = None
        self.calls: list[tuple] = []
        self.current_cover_position: int | None = 0
        self.is_opening = False
        self.is_closing = False
        # Whether a reached position counts as confirmed (stop accepted).
        self.settled = True

    def is_settled_at(self, position: int) -> bool:
        """Return whether the stub is idle and confirmed at *position*."""
        return (
            self.settled
            and not self.is_opening
            and not self.is_closing
            and self.current_cover_position == position
        )

    def set_calibration_travel_time(self, travel_time):
        """Store the active calibration travel time."""
        self.calibration_travel_time = travel_time

    def set_full_travel_time(self, travel_time):
        """Store the configured travel time."""
        self.full_travel_time = travel_time

    async def async_open_cover(self, **kwargs):
        """Record a full-open request."""
        self.calls.append(("open",))
        self.current_cover_position = 100

    async def async_set_cover_position(self, **kwargs):
        """Record a set-position request."""
        self.calls.append(("set_position", kwargs["position"]))
        self.current_cover_position = kwargs["position"]
