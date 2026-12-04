"""Support for Qbus light."""

from abc import abstractmethod
from typing import Any, override

from qbusmqttapi.discovery import QbusMqttOutput
from qbusmqttapi.state import StateType
from qbusmqttapi.state.analog import QbusMqttAnalogState
from qbusmqttapi.state.light import (
    LightRegime,
    MultiColorStateProperty,
    QbusMqttLightState,
    QbusMqttMultiColorState,
    QbusMqttWwcwState,
)

from homeassistant.components.light import (
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.components.mqtt import client as mqtt
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import (
    brightness_to_value,
    color_temperature_kelvin_to_mired,
    color_temperature_mired_to_kelvin,
    value_to_brightness,
)

from .coordinator import QbusConfigEntry
from .entity import QbusEntity, create_new_entities

PARALLEL_UPDATES = 0

# Same key for all color outputs
_PRESET_MOVIE = MultiColorStateProperty.PRESET_MOVIE

# Qbus mixes the warm (0) and cold (100) white channels without knowing the
# Kelvin range of the LED strip, so assume a typical CCT strip range.
# Mixing two whites is linear in mired, not in Kelvin.
_WWCW_MIN_KELVIN = 2700
_WWCW_MAX_KELVIN = 6500
_WWCW_WARM_MIRED = color_temperature_kelvin_to_mired(_WWCW_MIN_KELVIN)
_WWCW_COLD_MIRED = color_temperature_kelvin_to_mired(_WWCW_MAX_KELVIN)


def _kelvin_to_temperature(kelvin: int) -> float:
    """Convert a color temperature in Kelvin to the Qbus 0-100 scale."""
    mired = color_temperature_kelvin_to_mired(
        max(_WWCW_MIN_KELVIN, min(_WWCW_MAX_KELVIN, kelvin))
    )
    return round(
        (_WWCW_WARM_MIRED - mired) / (_WWCW_WARM_MIRED - _WWCW_COLD_MIRED) * 100, 1
    )


def _temperature_to_kelvin(temperature: float) -> int:
    """Convert the Qbus 0-100 temperature scale to Kelvin."""
    mired = _WWCW_WARM_MIRED - (_WWCW_WARM_MIRED - _WWCW_COLD_MIRED) * temperature / 100
    kelvin = color_temperature_mired_to_kelvin(mired)
    # Whole mired endpoints map the cold end slightly above the max Kelvin
    return max(_WWCW_MIN_KELVIN, min(_WWCW_MAX_KELVIN, kelvin))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up light entities."""

    coordinator = entry.runtime_data
    added_outputs: list[QbusMqttOutput] = []

    def _check_outputs() -> None:
        entities: list[QbusEntity] = [
            *create_new_entities(
                coordinator,
                added_outputs,
                lambda output: output.type == "analog",
                QbusLight,
            ),
            *create_new_entities(
                coordinator,
                added_outputs,
                lambda output: output.type == "multicolor",
                QbusMultiColor,
            ),
            *create_new_entities(
                coordinator,
                added_outputs,
                lambda output: output.type == "wwcw",
                QbusWwcw,
            ),
        ]

        async_add_entities(entities)

    _check_outputs()
    coordinator.async_add_listener(_check_outputs)


class QbusLight(QbusEntity, LightEntity):
    """Representation of a Qbus light entity."""

    _state_cls = QbusMqttAnalogState

    _attr_name = None
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS

    def __init__(self, mqtt_output: QbusMqttOutput) -> None:
        """Initialize light entity."""

        super().__init__(mqtt_output)

        self._set_state(0)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        brightness = kwargs.get(LightServiceArgument.BRIGHTNESS)
        state = QbusMqttAnalogState(id=self._mqtt_output.id)

        if brightness is None:
            state.type = StateType.ACTION
            state.write_on_off(on=True)
        else:
            percentage = round(brightness_to_value((1, 100), brightness))

            state.type = StateType.STATE
            state.write_percentage(percentage)

        await self._async_publish_output_state(state)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        state = QbusMqttAnalogState(id=self._mqtt_output.id, type=StateType.ACTION)
        state.write_on_off(on=False)

        await self._async_publish_output_state(state)

    @override
    async def _handle_state_received(self, state: QbusMqttAnalogState) -> None:
        percentage = state.read_percentage()

        if percentage is not None:
            self._set_state(round(percentage))

    def _set_state(self, percentage: int) -> None:
        self._attr_is_on = percentage > 0
        self._attr_brightness = value_to_brightness((1, 100), percentage)


class QbusColorLight[StateT: QbusMqttLightState](QbusEntity[StateT], LightEntity):
    """Base class for Qbus color outputs with brightness, color and effects."""

    _attr_name = None

    def __init__(self, mqtt_output: QbusMqttOutput) -> None:
        """Initialize light entity."""

        super().__init__(mqtt_output)

        preset_movie: dict = mqtt_output.properties.get(_PRESET_MOVIE, {})
        effects: list[dict[str, Any]] = preset_movie.get("valueList", [])

        self._effect_name_to_value: dict[str, int] = {
            item["name"]: item["value"] for item in effects
        }
        self._effect_value_to_name: dict[int, str] = {
            item["value"]: item["name"] for item in effects
        }

        if effects:
            self._attr_supported_features |= LightEntityFeature.EFFECT
            self._attr_effect_list = [EFFECT_OFF]
            self._attr_effect_list.extend(effect["name"] for effect in effects)

        self._set_brightness(0)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""

        brightness = kwargs.get(LightServiceArgument.BRIGHTNESS)
        effect = kwargs.get(LightServiceArgument.EFFECT)

        state = self._state_cls(id=self._mqtt_output.id, type=StateType.STATE)

        if len(kwargs) == 0:
            state.write_on(True)

        if brightness is not None:
            percentage = round(brightness_to_value((1, 100), brightness))
            state.write_brightness(percentage)

        self._write_color(state, **kwargs)

        if effect == EFFECT_OFF:
            state.write_current_regime(LightRegime.COLOR_WHEEL)
        elif effect is not None:
            movie = self._effect_name_to_value.get(effect)

            if movie is not None:
                state.write_preset_movie(movie)

        await self._async_publish_output_state(state)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        state = self._state_cls(id=self._mqtt_output.id, type=StateType.STATE)
        state.write_on(False)

        await self._async_publish_output_state(state)

    @override
    async def _handle_state_received(self, state: StateT) -> None:
        if state.type == StateType.EVENT:
            # An event doesn't contain all properties, request full state
            await self._async_request_state()
            return

        brightness = state.read_brightness()

        if brightness is not None:
            self._set_brightness(round(brightness))

        if state.read_current_regime() == LightRegime.MOVIE_SELECT:
            movie = state.read_preset_movie()
            if movie is None:
                movie = -1
            self._attr_effect = self._effect_value_to_name.get(movie, EFFECT_OFF)
        else:
            self._read_color(state)
            self._attr_effect = EFFECT_OFF

    @abstractmethod
    def _write_color(self, state: StateT, **kwargs: Any) -> None:
        """Write the requested color to the state."""

    @abstractmethod
    def _read_color(self, state: StateT) -> None:
        """Update the color attributes from the received state."""

    def _set_brightness(self, brightness: int) -> None:
        self._attr_is_on = brightness > 0
        self._attr_brightness = value_to_brightness((1, 100), brightness)

    async def _async_request_state(self) -> None:
        request = self._message_factory.create_state_request([self._mqtt_output.id])
        await mqtt.async_publish(self.hass, request.topic, request.payload)


class QbusMultiColor(QbusColorLight[QbusMqttMultiColorState]):
    """Representation of a Qbus multi-color entity."""

    _state_cls = QbusMqttMultiColorState

    _attr_supported_color_modes = {ColorMode.HS}
    _attr_color_mode = ColorMode.HS

    @override
    def _write_color(self, state: QbusMqttMultiColorState, **kwargs: Any) -> None:
        hs_color = kwargs.get(LightServiceArgument.HS_COLOR)

        if hs_color is not None:
            state.write_hue(hs_color[0])
            state.write_saturation(hs_color[1])

    @override
    def _read_color(self, state: QbusMqttMultiColorState) -> None:
        hue = state.read_hue()
        saturation = state.read_saturation()

        if hue is not None and saturation is not None:
            self._attr_hs_color = (hue, saturation)


class QbusWwcw(QbusColorLight[QbusMqttWwcwState]):
    """Representation of a Qbus WWCW (warm white/cold white) entity."""

    _state_cls = QbusMqttWwcwState

    _attr_supported_color_modes = {ColorMode.COLOR_TEMP}
    _attr_color_mode = ColorMode.COLOR_TEMP
    _attr_min_color_temp_kelvin = _WWCW_MIN_KELVIN
    _attr_max_color_temp_kelvin = _WWCW_MAX_KELVIN

    @override
    def _write_color(self, state: QbusMqttWwcwState, **kwargs: Any) -> None:
        color_temp_kelvin = kwargs.get(LightServiceArgument.COLOR_TEMP_KELVIN)

        if color_temp_kelvin is not None:
            state.write_temperature(_kelvin_to_temperature(color_temp_kelvin))

    @override
    def _read_color(self, state: QbusMqttWwcwState) -> None:
        temperature = state.read_temperature()

        if temperature is not None:
            self._attr_color_temp_kelvin = _temperature_to_kelvin(temperature)
