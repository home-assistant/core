"""Light platform for LED Infrared integration."""

from typing import Any, override

from homeassistant.components.infrared import InfraredEmitterConsumerEntity
from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LEDIrConfigEntry
from .const import CONF_DEVICE_TYPE, CONF_INFRARED_ENTITY_ID, LEDIrDeviceType
from .entity import LEDIrBaseEntity

PARALLEL_UPDATES = 1


SUPPORTED_EFFECTS = {
    LEDIrDeviceType.GENERIC_24_KEY: ["flash", "strobe", "fade", "smooth"],
    LEDIrDeviceType.GENERIC_13_KEY: [
        "mode_1",
        "mode_2",
        "mode_3",
        "mode_4",
        "mode_5",
        "mode_6",
        "mode_7",
        "mode_8",
    ],
    LEDIrDeviceType.GENERIC_40_KEY: [
        "auto",
        "fade3",
        "fade7",
        "flash",
        "jump3",
        "jump7",
    ],
    LEDIrDeviceType.GENERIC_44_KEY: [
        "auto",
        "fade3",
        "fade7",
        "flash",
        "jump3",
        "jump7",
        "diy1",
        "diy2",
        "diy3",
        "diy4",
        "diy5",
        "diy6",
    ],
    LEDIrDeviceType.GENERIC_8_KEY: ["candle", "light"],
    LEDIrDeviceType.GENERIC_10_KEY: ["candle", "light"],
    LEDIrDeviceType.GENERIC_10_KEY_B708: ["candle", "light"],
    LEDIrDeviceType.GENERIC_21_KEY: ["auto"],
    # Strobe and fade are left out: while they run, the light hardly reacts to
    # keys, so it is almost impossible to get it back.
    LEDIrDeviceType.GENERIC_21_KEY_2: ["flash", "smooth"],
}

# Effects of a remote that are left out of the effect list. When the remote
# selects one of them, the light no longer runs the tracked effect.
UNSUPPORTED_EFFECTS = {
    LEDIrDeviceType.GENERIC_21_KEY_2: ("strobe", "fade"),
}


SUPPORTED_COLORS = {
    LEDIrDeviceType.GENERIC_24_KEY: [
        "red",
        "green",
        "blue",
        "white",
        "tomato",
        "light_green",
        "sky_blue",
        "orange_red",
        "cyan",
        "rebecca_purple",
        "orange",
        "turquoise",
        "purple",
        "yellow",
        "dark_cyan",
        "plum",
    ],
    LEDIrDeviceType.GENERIC_40_KEY: [
        "red",
        "green",
        "blue",
        "white",
        "tomato",
        "light_green",
        "deep_blue",
        "floral_white",
        "orange",
        "turquoise",
        "purple",
        "lavender_blush",
        "yellowish",
        "cyan",
        "magenta",
        "ghost_white",
        "yellow",
        "aqua",
        "pink",
        "light_cyan",
    ],
    LEDIrDeviceType.GENERIC_44_KEY: [
        "red",
        "green",
        "blue",
        "white",
        "tomato",
        "light_green",
        "deep_blue",
        "floral_white",
        "orange",
        "turquoise",
        "purple",
        "lavender_blush",
        "yellowish",
        "cyan",
        "magenta",
        "ghost_white",
        "yellow",
        "aqua",
        "pink",
        "light_cyan",
    ],
    LEDIrDeviceType.GENERIC_21_KEY: [
        "red",
        "green",
        "blue",
        "light_yellow",
        "moccasin",
        "yellow",
        "orange",
        "ghost_white",
        "sky_blue",
        "pink",
        "light_green",
        "floral_white",
    ],
    LEDIrDeviceType.GENERIC_21_KEY_2: [
        "red",
        "green",
        "blue",
        "cold_white",
        "yellow",
        "orange",
        "light_green",
        "sky_blue",
        "amber",
        "cyan",
        "purple",
        "light_blue",
        "pink",
    ],
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LEDIrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up platform from config entry."""
    if not (infrared_entity_id := entry.data.get(CONF_INFRARED_ENTITY_ID)):
        return

    async_add_entities(
        [LEDIrLightEntity(entry, entry.data[CONF_DEVICE_TYPE], infrared_entity_id)]
    )


class LEDIrLightEntity(LEDIrBaseEntity, InfraredEmitterConsumerEntity, LightEntity):
    """Represents a LED Infrared light entity."""

    _attr_assumed_state = True
    _attr_color_mode = ColorMode.ONOFF
    _attr_effect_list: list[str]
    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_translation_key = "light"

    def __init__(
        self,
        entry: LEDIrConfigEntry,
        device_type: LEDIrDeviceType,
        infrared_entity_id: str,
    ) -> None:
        """Initialize the entity."""
        super().__init__(entry, device_type)
        self._infrared_emitter_entity_id = infrared_entity_id
        self._attr_unique_id = entry.entry_id
        self._attr_effect_list = SUPPORTED_EFFECTS.get(
            device_type, []
        ) + SUPPORTED_COLORS.get(device_type, [])
        self._unsupported_effects = UNSUPPORTED_EFFECTS.get(device_type, ())
        self._runtime_data = entry.runtime_data
        if self._attr_effect_list:
            self._attr_supported_features = LightEntityFeature.EFFECT

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn device on."""
        await self._send_command(self._codes["ON"].to_command())
        self._attr_is_on = True
        effect: str | None = kwargs.get(LightServiceArgument.EFFECT)
        if effect and effect in self._attr_effect_list:
            await self._send_command(self._codes[effect.upper()].to_command())
            self._attr_effect = effect
            self._runtime_data.effect = effect

        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self._send_command(self._codes["OFF"].to_command())
        self._attr_is_on = False
        self.async_write_ha_state()

    @callback
    def _async_handle_event(self, event_type: str) -> None:
        """Handle event."""

        if event_type in ("on", "off"):
            self._attr_is_on = event_type == "on"
        elif event_type in self._attr_effect_list:
            self._attr_is_on = True
            self._attr_effect = event_type
            self._runtime_data.effect = event_type
        elif event_type in self._unsupported_effects:
            # Not offered as an effect, but the buttons need to know it runs.
            self._attr_is_on = True
            self._attr_effect = None
            self._runtime_data.effect = event_type

        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Register event callback."""

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._entry.entry_id, self._async_handle_event
            )
        )

        await super().async_added_to_hass()
