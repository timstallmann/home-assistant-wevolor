"""Button entities: Favorite position and Start calibration."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import WevolorConfigEntry
from .calibration import WevolorCalibrationCoordinator
from .const import (
    CONFIG_CHANNEL_,
    CONFIG_NAME,
    DOMAIN,
    OPTION_TREAT_FAVORITE_AS_CLOSED,
)
from .entity import (
    WevolorCalibrationEntity,
    async_remove_calibration_entity,
    wevolor_device_info,
)
from .wevolor_client import WevolorClient

START_CALIBRATION_KEY = "start_calibration"


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WevolorConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Favorite and calibration buttons for a Wevolor group."""
    runtime_data = config_entry.runtime_data
    channels = [i for i in range(1, 7) if runtime_data.get(f"{CONFIG_CHANNEL_}{i}")]

    entities: list[ButtonEntity] = []
    if runtime_data.get(OPTION_TREAT_FAVORITE_AS_CLOSED, False):
        # Close sends Favorite instead; drop the (now unused) Favorite button
        # from the registry so it doesn't linger as "unavailable". Normal setup
        # re-creates it (same unique_id/entity_id) when the option is off again.
        _async_remove_favorite_button(hass, config_entry)
    else:

        @callback
        def _favorite_sent() -> None:
            if runtime_data.cover is not None:
                runtime_data.cover.async_favorite_sent()

        entities.append(
            WevolorFavoriteButton(
                hass,
                runtime_data.client,
                channels,
                runtime_data.get(CONFIG_NAME),
                device_info=wevolor_device_info(config_entry),
                on_sent=_favorite_sent,
            )
        )
    if runtime_data.calibration_configured:
        assert runtime_data.calibration is not None
        entities.append(
            WevolorStartCalibrationButton(config_entry, runtime_data.calibration)
        )
    else:
        async_remove_calibration_entity(
            hass, config_entry, "button", START_CALIBRATION_KEY
        )
    async_add_entities(entities)


@callback
def _async_remove_favorite_button(
    hass: HomeAssistant, config_entry: WevolorConfigEntry
) -> None:
    """Remove this entry's Favorite button from the entity registry."""
    registry = er.async_get(hass)
    calibration_unique_id = f"{config_entry.entry_id}_{START_CALIBRATION_KEY}"
    for reg_entry in er.async_entries_for_config_entry(registry, config_entry.entry_id):
        if (
            reg_entry.domain == "button"
            and reg_entry.platform == DOMAIN
            and reg_entry.unique_id != calibration_unique_id
        ):
            registry.async_remove(reg_entry.entity_id)


class WevolorFavoriteButton(ButtonEntity):
    """Button entity to set a wevolor blind to favorite position.

    Name and unique_id are unchanged since 1.1.x (keeps entity IDs stable).
    """

    _channels: list[int]
    _wevolor: WevolorClient

    def __init__(
        self,
        hass: HomeAssistant,
        wevolor: WevolorClient,
        channels: list[int],
        name: str,
        *,
        device_info: DeviceInfo | None = None,
        on_sent: Callable[[], None] | None = None,
    ) -> None:
        """Set up wevolor and channel properties."""
        super().__init__()
        self._wevolor = wevolor
        # Called after a successful favorite command (lets the cover entity
        # drop its position anchor / in-flight move tracking).
        self._on_sent = on_sent
        self._channels = channels
        self._attr_name = f"Wevolor {name} to Favorite Position"
        self._attr_icon = "mdi:heart"
        self._attr_unique_id = generate_entity_id("button.wevolor_{}", name, None, hass)
        self._attr_device_info = device_info

    async def async_press(self) -> None:
        """Set this channel to favorite position."""
        await self._wevolor.favorite_blinds(self._channels)
        if self._on_sent is not None:
            self._on_sent()


class WevolorStartCalibrationButton(WevolorCalibrationEntity, ButtonEntity):
    """Button entity to start guided calibration."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:tune-variant"

    def __init__(
        self,
        entry: WevolorConfigEntry,
        calibration: WevolorCalibrationCoordinator,
    ) -> None:
        """Initialize the calibration button."""
        super().__init__(entry, calibration, START_CALIBRATION_KEY)

    @property
    def available(self) -> bool:
        """Return whether calibration can be started."""
        return self._calibration.supports_calibration and not self._calibration.active

    async def async_press(self) -> None:
        """Start the calibration workflow."""
        await self._calibration.async_start()
