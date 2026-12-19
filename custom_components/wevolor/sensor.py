"""Calibration status sensor for the Wevolor integration."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import WevolorConfigEntry
from .calibration import CALIBRATION_STATUSES, WevolorCalibrationCoordinator
from .entity import WevolorCalibrationEntity, async_remove_calibration_entity

CALIBRATION_STATUS_KEY = "calibration_status"

CALIBRATION_STATUS_OPTIONS = list(CALIBRATION_STATUSES)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WevolorConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the calibration status sensor."""
    runtime_data = config_entry.runtime_data
    if not runtime_data.calibration_configured:
        async_remove_calibration_entity(
            hass, config_entry, "sensor", CALIBRATION_STATUS_KEY
        )
        return
    assert runtime_data.calibration is not None
    async_add_entities(
        [WevolorCalibrationStatusSensor(config_entry, runtime_data.calibration)]
    )


class WevolorCalibrationStatusSensor(WevolorCalibrationEntity, SensorEntity):
    """Sensor reporting the current calibration workflow status.

    The only calibration entity carrying the detailed state as attributes.
    """

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = CALIBRATION_STATUS_OPTIONS

    def __init__(
        self,
        entry: WevolorConfigEntry,
        calibration: WevolorCalibrationCoordinator,
    ) -> None:
        """Initialize the calibration status sensor."""
        super().__init__(entry, calibration, CALIBRATION_STATUS_KEY)

    @property
    def native_value(self) -> str:
        """Return the current calibration status."""
        return self._calibration.last_status

    @property
    def extra_state_attributes(self) -> dict[str, str | int | float | bool | None]:
        """Expose calibration status attributes."""
        return self._calibration.status_attributes
