"""Shared test helpers."""

from __future__ import annotations


class DummyCover:
    """Minimal cover stub for calibration tests."""

    def __init__(self) -> None:
        self.calibration_travel_time = None
        self.calls: list[tuple] = []

    def set_calibration_travel_time(self, travel_time):
        """Store the active calibration travel time."""
        self.calibration_travel_time = travel_time

    async def async_open_cover(self, **kwargs):
        """Record a full-open request."""
        self.calls.append(("open",))

    async def async_set_cover_position(self, **kwargs):
        """Record a set-position request."""
        self.calls.append(("set_position", kwargs["position"]))
