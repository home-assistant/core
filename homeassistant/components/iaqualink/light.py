"""Support for Aqualink pool lights."""

from typing import Any, override

from iaqualink.device import AqualinkLight

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AqualinkConfigEntry, refresh_system
from .coordinator import AqualinkDataUpdateCoordinator
from .entity import AqualinkEntity
from .utils import await_or_reraise

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: AqualinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up discovered lights."""
    async_add_entities(
        HassAqualinkLight(
            config_entry.runtime_data.coordinators[dev.system.serial], dev
        )
        for dev in config_entry.runtime_data.lights
    )


class HassAqualinkLight(AqualinkEntity[AqualinkLight], LightEntity):
    """Representation of a light."""

    def __init__(
        self, coordinator: AqualinkDataUpdateCoordinator, dev: AqualinkLight
    ) -> None:
        """Initialize AquaLink light."""
        super().__init__(coordinator, dev)
        if dev.supports_effect:
            self._attr_effect_list = list(dev.supported_effects)
            self._attr_supported_features = LightEntityFeature.EFFECT
        color_mode = ColorMode.ONOFF
        if dev.supports_brightness:
            color_mode = ColorMode.BRIGHTNESS
        self._attr_color_mode = color_mode
        self._attr_supported_color_modes = {color_mode}

    @property
    @override
    def is_on(self) -> bool:
        """Return whether the light is on or off."""
        return self.dev.is_on

    @refresh_system
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the light.

        This handles brightness and light effects for lights that do support
        them.
        """
        # For now I'm assuming lights support either effects or brightness.
        if effect_name := kwargs.get(LightServiceArgument.EFFECT):
            await await_or_reraise(
                self.hass,
                self.coordinator.config_entry,
                self.dev.set_effect_by_name(effect_name),
            )
        elif brightness := kwargs.get(LightServiceArgument.BRIGHTNESS):
            # Aqualink supports percentages in 25% increments.
            pct = round(brightness * 4.0 / 255) * 25
            await await_or_reraise(
                self.hass, self.coordinator.config_entry, self.dev.set_brightness(pct)
            )
        else:
            await await_or_reraise(
                self.hass, self.coordinator.config_entry, self.dev.turn_on()
            )

    @refresh_system
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the light."""
        await await_or_reraise(
            self.hass, self.coordinator.config_entry, self.dev.turn_off()
        )

    @property
    @override
    def brightness(self) -> int:
        """Return current brightness of the light.

        The scale needs converting between 0-100 and 0-255.
        """
        return round(self.dev.brightness * 255 / 100)

    @property
    @override
    def effect(self) -> str:
        """Return the current light effect if supported."""
        return self.dev.effect
