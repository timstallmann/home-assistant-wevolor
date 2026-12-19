"""The Wevolor Control for Levolor Motorized Blinds integration."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import logging
from typing import TYPE_CHECKING, Any, TypeAlias

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .calibration import WevolorCalibrationCoordinator
from .const import (
    CONFIG_HOST,
    CONFIG_NAME,
    DOMAIN,
    OPTION_EXPERIMENTAL_POSITIONING,
    OPTION_FULL_TRAVEL_TIME_SECS,
)
from .wevolor_client import WevolorClient

if TYPE_CHECKING:
    from .cover import WevolorShade

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.COVER,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SENSOR,
]


@dataclass
class WevolorRuntimeData:
    """Runtime data for a Wevolor config entry (``entry.runtime_data``)."""

    client: WevolorClient
    entry: ConfigEntry
    calibration: WevolorCalibrationCoordinator | None = None
    # The entry's cover entity, once the cover platform has set it up.
    cover: WevolorShade | None = None
    # Options the entry was set up with; lets the update listener tell an
    # in-place travel-time change from one that needs a reload.
    setup_options: dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any | None = None) -> Any:
        """Return a merged config value, preferring options over entry data."""
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key, default)

    @property
    def calibration_configured(self) -> bool:
        """Return whether the calibration entities should exist."""
        return bool(
            self.get(OPTION_EXPERIMENTAL_POSITIONING, False)
            and self.get(OPTION_FULL_TRAVEL_TIME_SECS) is not None
            and self.calibration is not None
        )


WevolorConfigEntry: TypeAlias = ConfigEntry[WevolorRuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: WevolorConfigEntry) -> bool:
    """Set up Wevolor Control for Levolor Motorized Blinds from a config entry."""
    # TODO(1.3): remove pre-release migration
    _async_migrate_branch_identifiers(hass, entry)

    runtime_data = WevolorRuntimeData(
        client=WevolorClient(hass, entry.data[CONFIG_HOST]),
        entry=entry,
        setup_options=dict(entry.options),
    )
    calibration = WevolorCalibrationCoordinator(hass, runtime_data)
    runtime_data.calibration = calibration
    entry.runtime_data = runtime_data
    # Cancel a running calibration trial when the entry unloads/reloads.
    entry.async_on_unload(calibration.async_shutdown)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: WevolorConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def only_travel_time_changed(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    """Return whether only the (already active) travel time differs.

    That change can be applied to the running cover in place; anything else
    (toggling experimental positioning, adding/removing the travel time,
    treat-favorite-as-closed) changes the entity set and needs a reload.
    """
    if old == new:
        return False
    old_rest = {k: v for k, v in old.items() if k != OPTION_FULL_TRAVEL_TIME_SECS}
    new_rest = {k: v for k, v in new.items() if k != OPTION_FULL_TRAVEL_TIME_SECS}
    return (
        old_rest == new_rest
        and bool(new.get(OPTION_EXPERIMENTAL_POSITIONING))
        and old.get(OPTION_FULL_TRAVEL_TIME_SECS) is not None
        and new.get(OPTION_FULL_TRAVEL_TIME_SECS) is not None
    )


async def _async_update_listener(
    hass: HomeAssistant, entry: WevolorConfigEntry
) -> None:
    """Apply changed options: in place for travel time only, else reload.

    Applying the travel time in place keeps the calibration state (e.g. the
    "complete" status after calibration saved its result).
    """
    runtime_data = entry.runtime_data
    new_options = dict(entry.options)
    if only_travel_time_changed(runtime_data.setup_options, new_options):
        travel_time = float(new_options[OPTION_FULL_TRAVEL_TIME_SECS])
        _LOGGER.debug(
            "Applying Wevolor travel time %.3fs to %s without reload",
            travel_time,
            entry.title,
        )
        runtime_data.setup_options = new_options
        if runtime_data.cover is not None:
            runtime_data.cover.set_full_travel_time(travel_time)
        if runtime_data.calibration is not None:
            runtime_data.calibration.async_notify_listeners()
        return
    if new_options == runtime_data.setup_options:
        return
    await hass.config_entries.async_reload(entry.entry_id)


# TODO(1.3): remove pre-release migration
@callback
def _async_migrate_branch_identifiers(
    hass: HomeAssistant, entry: WevolorConfigEntry
) -> None:
    """Move pre-release device/calibration identifiers to entry_id-based ones.

    Pre-release builds of 1.2.0 used ``host:name`` as the device identifier
    and ``<platform>.wevolor_<name>_<key>`` as calibration-entity unique IDs.
    Released 1.1.x had neither, so this is a no-op when upgrading from it.
    """
    name = entry.data.get(CONFIG_NAME)
    host = entry.data.get(CONFIG_HOST)
    if name is None or host is None:
        return

    device_registry = dr.async_get(hass)
    old_device = device_registry.async_get_device(
        identifiers={(DOMAIN, f"{host}:{name}")}
    )
    if (
        old_device is not None
        and entry.entry_id in old_device.config_entries
        and device_registry.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
        is None
    ):
        device_registry.async_update_device(
            old_device.id, new_identifiers={(DOMAIN, entry.entry_id)}
        )

    old_unique_ids = {
        f"button.wevolor_{name}_start_calibration": f"{entry.entry_id}_start_calibration",
        f"number.wevolor_{name}_observed_percent_open": (
            f"{entry.entry_id}_observed_percent_open"
        ),
        f"sensor.wevolor_{name}_calibration_status": (
            f"{entry.entry_id}_calibration_status"
        ),
    }
    entity_registry = er.async_get(hass)
    for reg_entry in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        new_unique_id = old_unique_ids.get(reg_entry.unique_id)
        if new_unique_id is None:
            continue
        if entity_registry.async_get_entity_id(reg_entry.domain, DOMAIN, new_unique_id):
            continue
        entity_registry.async_update_entity(
            reg_entry.entity_id, new_unique_id=new_unique_id
        )
