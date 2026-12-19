"""Calibration number entity for the Wevolor integration."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import WevolorConfigEntry
from .calibration import WevolorCalibrationCoordinator
from .entity import WevolorCalibrationEntity, async_remove_calibration_entity

OBSERVED_PERCENT_OPEN_KEY = "observed_percent_open"


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WevolorConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the calibration number entity."""
    runtime_data = config_entry.runtime_data
    if not runtime_data.calibration_configured:
        async_remove_calibration_entity(
            hass, config_entry, "number", OBSERVED_PERCENT_OPEN_KEY
        )
        return
    assert runtime_data.calibration is not None
    async_add_entities(
        [WevolorObservedOpenPercentNumber(config_entry, runtime_data.calibration)]
    )


class WevolorObservedOpenPercentNumber(WevolorCalibrationEntity, NumberEntity):
    """User input for the observed open percentage during calibration."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(
        self,
        entry: WevolorConfigEntry,
        calibration: WevolorCalibrationCoordinator,
    ) -> None:
        """Initialize the observed-open number entity."""
        super().__init__(entry, calibration, OBSERVED_PERCENT_OPEN_KEY)

    @property
    def available(self) -> bool:
        """Return whether the entity should accept user input.

        Only available during the exact window when the calibration workflow
        is active and waiting for the user to report the observed position.
        """
        return (
            self._calibration.supports_calibration
            and self._calibration.active
            and self._calibration.awaiting_observation
        )

    @property
    def native_value(self) -> float | None:
        """Return the last observed percent open."""
        return self._calibration.last_observed_open_percent

    async def async_set_native_value(self, value: float) -> None:
        """Submit the observed percent open."""
        await self._calibration.async_submit_observed_position(value)
