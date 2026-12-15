"""Button platform for LED Infrared integration."""

from typing import override

from homeassistant.components.button import ButtonEntity
from homeassistant.components.infrared import InfraredEmitterConsumerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONF_DEVICE_TYPE,
    CONF_INFRARED_ENTITY_ID,
    SIGNAL_LIGHT_EFFECT,
    LEDIrDeviceType,
)
from .entity import LEDIrBaseEntity

PARALLEL_UPDATES = 1

GENERIC_10_KEY_BUTTONS = [
    "brightness_up",
    "brightness_down",
    "timer_2h",
    "timer_4h",
    "timer_6h",
    "timer_8h",
]

SUPPORTED_BUTTONS = {
    LEDIrDeviceType.GENERIC_24_KEY: ["brightness_up", "brightness_down"],
    LEDIrDeviceType.GENERIC_13_KEY: ["brightness_up", "brightness_down", "timer"],
    LEDIrDeviceType.GENERIC_40_KEY: [
        "brightness_up",
        "brightness_down",
        "white_brightness_up",
        "white_brightness_down",
        "white_on",
        "white_off",
        "white_brightness_25",
        "white_brightness_50",
        "white_brightness_75",
        "white_brightness_100",
        "quick",
        "slow",
    ],
    LEDIrDeviceType.GENERIC_44_KEY: [
        "brightness_up",
        "brightness_down",
        "red_up",
        "green_up",
        "blue_up",
        "red_down",
        "green_down",
        "blue_down",
        "quick",
        "slow",
    ],
    LEDIrDeviceType.GENERIC_6_KEY: [
        "timer_4h",
        "timer_6h",
        "timer_8h",
        "timer_10h",
    ],
    LEDIrDeviceType.GENERIC_10_KEY: GENERIC_10_KEY_BUTTONS,
    LEDIrDeviceType.GENERIC_10_KEY_B708: GENERIC_10_KEY_BUTTONS,
    LEDIrDeviceType.GENERIC_21_KEY: [
        "brightness_down",
        "brightness_up",
        "mode_down",
        "mode_up",
        "speed_down",
        "speed_up",
    ],
    LEDIrDeviceType.GENERIC_21_KEY_2: ["speed_down", "speed_up"],
}

# Buttons that send a code with another name
BUTTON_CODES = {
    LEDIrDeviceType.GENERIC_21_KEY_2: {
        "speed_down": "BRIGHTNESS_DOWN",
        "speed_up": "BRIGHTNESS_UP",
    },
}

# Buttons that are only available while the light runs one of these effects.
# Outside these effects the brightness keys of the 21-key variant dim the light,
# after which it hardly reacts to keys.
BUTTON_EFFECTS = {
    LEDIrDeviceType.GENERIC_21_KEY_2: ("flash", "smooth"),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up platform from config entry."""
    if not (infrared_entity_id := entry.data.get(CONF_INFRARED_ENTITY_ID)):
        return

    async_add_entities(
        [
            LEDIrButtonEntity(
                entry, entry.data[CONF_DEVICE_TYPE], infrared_entity_id, key
            )
            for key in SUPPORTED_BUTTONS.get(entry.data[CONF_DEVICE_TYPE], [])
        ]
    )


class LEDIrButtonEntity(LEDIrBaseEntity, InfraredEmitterConsumerEntity, ButtonEntity):
    """Represents a LED Infrared button entity."""

    _effect_running = False

    def __init__(
        self,
        entry: ConfigEntry,
        device_type: LEDIrDeviceType,
        infrared_entity_id: str,
        key: str,
    ) -> None:
        """Initialize the entity."""
        super().__init__(entry, device_type)
        self._infrared_emitter_entity_id = infrared_entity_id
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._code = BUTTON_CODES.get(device_type, {}).get(key, key.upper())
        self._effects = BUTTON_EFFECTS.get(device_type, ())
        self._attr_translation_key = key

    @property
    @override
    def available(self) -> bool:
        """Return if the button is available."""
        if not self._effects:
            return super().available
        # Not super().available: that is not updated while this returns False
        return self._effect_running and all(self._infrared_availability.values())

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the effect of the light when needed."""
        await super().async_added_to_hass()
        if self._effects:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    SIGNAL_LIGHT_EFFECT.format(self._entry.entry_id),
                    self._async_light_effect_changed,
                )
            )

    @callback
    def _async_light_effect_changed(self, effect: str | None) -> None:
        """Update availability when the effect of the light changes."""
        self._effect_running = effect in self._effects
        self.async_write_ha_state()

    @override
    async def async_press(self) -> None:
        """Press the button."""
        await self._send_command(self._codes[self._code].to_command())
