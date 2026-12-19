"""Shared entity helpers for the Wevolor integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import CONFIG_HOST, CONFIG_NAME, DOMAIN

if TYPE_CHECKING:
    from .calibration import WevolorCalibrationCoordinator


def wevolor_device_info(entry: ConfigEntry) -> DeviceInfo:
    """Return the device (one per config entry / blind group) for an entry."""
    host = entry.data[CONFIG_HOST]
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        manufacturer="Wevolor",
        model="Levolor Blind Group",
        name=f"Wevolor {entry.data[CONFIG_NAME]}",
        configuration_url=f"http://{host}",
    )


@callback
def async_remove_calibration_entity(
    hass: HomeAssistant, entry: ConfigEntry, platform: str, key: str
) -> None:
    """Drop a calibration entity that is no longer provided from the registry.

    Called when experimental positioning is off, so turning it off doesn't
    leave orphaned "unavailable" calibration entities behind.
    """
    registry = er.async_get(hass)
    if entity_id := registry.async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_{key}"
    ):
        registry.async_remove(entity_id)


class WevolorCalibrationEntity(Entity):
    """Base for the calibration entities: naming, device and state updates."""

    _attr_has_entity_name = True
    # Push-updated via the calibration coordinator's listeners.
    _attr_should_poll = False

    def __init__(
        self,
        entry: ConfigEntry,
        calibration: WevolorCalibrationCoordinator,
        key: str,
    ) -> None:
        """Initialize from the config entry and calibration coordinator."""
        super().__init__()
        self._calibration = calibration
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = wevolor_device_info(entry)

    async def async_added_to_hass(self) -> None:
        """Write state whenever the calibration state changes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._calibration.register_listener(self.async_write_ha_state)
        )
