"""Light for Shelly."""

from dataclasses import dataclass
from typing import Any, Final, cast, override

from aioshelly.block_device import Block
from aioshelly.const import MODEL_BULB, RPC_GENERATIONS

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntity,
    LightEntityDescription,
    LightEntityFeature,
    LightServiceArgument,
    brightness_supported,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import color as color_util

from .const import (
    BLOCK_MAX_TRANSITION_TIME_MS,
    DOMAIN,
    DUAL_MODE_LIGHT_MODELS,
    KELVIN_MAX_VALUE,
    KELVIN_MIN_VALUE_COLOR,
    KELVIN_MIN_VALUE_WHITE,
    LOGGER,
    MODELS_SUPPORTING_LIGHT_TRANSITION,
    RGBW_MODELS,
    RPC_MIN_TRANSITION_TIME_SEC,
    SHBLB_1_RGB_EFFECTS,
    STANDARD_RGB_EFFECTS,
)
from .coordinator import ShellyBlockCoordinator, ShellyConfigEntry, ShellyRpcCoordinator
from .entity import (
    BlockEntityDescription,
    RpcEntityDescription,
    ShellyBlockAttributeEntity,
    ShellyRpcAttributeEntity,
    async_setup_entry_block,
    async_setup_entry_rpc,
    rpc_call,
)
from .utils import (
    async_remove_orphaned_entities,
    brightness_to_percentage,
    get_device_entry_gen,
    get_rpc_channel_name,
    get_rpc_key_id,
    is_block_channel_type_light,
    is_rpc_channel_type_light,
    is_rpc_ledstrip_control_available,
    percentage_to_brightness,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class BlockLightDescription(BlockEntityDescription, LightEntityDescription):
    """Description for a Shelly BLOCK light entity."""


BLOCK_LIGHTS = {
    ("light", "output"): BlockLightDescription(
        key="light|output",
    ),
    ("relay", "output"): BlockLightDescription(
        key="relay|output",
        removal_condition=lambda settings, block: (
            not is_block_channel_type_light(settings, block)
        ),
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up light entities."""
    if get_device_entry_gen(config_entry) in RPC_GENERATIONS:
        return _async_setup_rpc_entry(hass, config_entry, async_add_entities)

    return _async_setup_block_entry(hass, config_entry, async_add_entities)


@callback
def _async_setup_block_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up entities for BLOCK device."""
    coordinator = config_entry.runtime_data.block
    assert coordinator

    async_setup_entry_block(
        hass, config_entry, async_add_entities, BLOCK_LIGHTS, BlockShellyLight
    )


class BlockShellyLight(ShellyBlockAttributeEntity, LightEntity):
    """Entity that controls a light on block based Shelly devices."""

    entity_description: BlockLightDescription
    _attr_supported_color_modes: set[ColorMode]

    def __init__(
        self,
        coordinator: ShellyBlockCoordinator,
        block: Block,
        attribute: str,
        description: BlockLightDescription,
    ) -> None:
        """Initialize block light."""
        super().__init__(coordinator, block, attribute, description)
        self.control_result: dict[str, Any] | None = None
        self._attr_name = None  # Main device entity
        self._attr_unique_id: str = f"{coordinator.mac}-{block.description}"
        self._attr_supported_color_modes = set()
        self._attr_min_color_temp_kelvin = KELVIN_MIN_VALUE_WHITE
        self._attr_max_color_temp_kelvin = KELVIN_MAX_VALUE

        if hasattr(block, "red") and hasattr(block, "green") and hasattr(block, "blue"):
            self._attr_min_color_temp_kelvin = KELVIN_MIN_VALUE_COLOR
            if coordinator.model in RGBW_MODELS:
                self._attr_supported_color_modes.add(ColorMode.RGBW)
            else:
                self._attr_supported_color_modes.add(ColorMode.RGB)

        if hasattr(block, "colorTemp"):
            self._attr_supported_color_modes.add(ColorMode.COLOR_TEMP)

        if not self._attr_supported_color_modes:
            if hasattr(block, "brightness") or hasattr(block, "gain"):
                self._attr_supported_color_modes.add(ColorMode.BRIGHTNESS)
            else:
                self._attr_supported_color_modes.add(ColorMode.ONOFF)

        if hasattr(block, "effect"):
            self._attr_supported_features |= LightEntityFeature.EFFECT

        if coordinator.model in MODELS_SUPPORTING_LIGHT_TRANSITION:
            self._attr_supported_features |= LightEntityFeature.TRANSITION

    @property
    @override
    def is_on(self) -> bool:
        """If light is on."""
        if self.control_result:
            return cast(bool, self.control_result["ison"])

        return bool(self.block.output)

    @property
    def mode(self) -> str:
        """Return the color mode of the light."""
        if self.control_result and self.control_result.get("mode"):
            return cast(str, self.control_result["mode"])

        if hasattr(self.block, "mode"):
            return cast(str, self.block.mode)

        if (
            hasattr(self.block, "red")
            and hasattr(self.block, "green")
            and hasattr(self.block, "blue")
        ):
            return "color"

        return "white"

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness of this light between 0..255."""
        if self.mode == "color":
            if self.control_result:
                return percentage_to_brightness(self.control_result["gain"])
            return percentage_to_brightness(cast(int, self.block.gain))

        # white mode
        if self.control_result:
            return percentage_to_brightness(self.control_result["brightness"])
        return percentage_to_brightness(cast(int, self.block.brightness))

    @property
    @override
    def color_mode(self) -> ColorMode:
        """Return the color mode of the light."""
        if self.mode == "color":
            if self.coordinator.model in RGBW_MODELS:
                return ColorMode.RGBW
            return ColorMode.RGB

        if hasattr(self.block, "colorTemp"):
            return ColorMode.COLOR_TEMP

        if hasattr(self.block, "brightness") or hasattr(self.block, "gain"):
            return ColorMode.BRIGHTNESS

        return ColorMode.ONOFF

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int]:
        """Return the rgb color value [int, int, int]."""
        if self.control_result:
            red = self.control_result["red"]
            green = self.control_result["green"]
            blue = self.control_result["blue"]
        else:
            red = self.block.red
            green = self.block.green
            blue = self.block.blue
        return (cast(int, red), cast(int, green), cast(int, blue))

    @property
    @override
    def rgbw_color(self) -> tuple[int, int, int, int]:
        """Return the rgbw color value [int, int, int, int]."""
        if self.control_result:
            white = self.control_result["white"]
        else:
            white = self.block.white

        return (*self.rgb_color, cast(int, white))

    @property
    @override
    def color_temp_kelvin(self) -> int:
        """Return the CT color value in kelvin."""
        color_temp = cast(int, self.block.colorTemp)
        if self.control_result:
            color_temp = self.control_result["temp"]

        return min(
            self.max_color_temp_kelvin,
            max(self.min_color_temp_kelvin, color_temp),
        )

    @property
    @override
    def effect_list(self) -> list[str] | None:
        """Return the list of supported effects."""
        if self.coordinator.model == MODEL_BULB:
            return list(SHBLB_1_RGB_EFFECTS.values())

        return list(STANDARD_RGB_EFFECTS.values())

    @property
    @override
    def effect(self) -> str | None:
        """Return the current effect."""
        if self.control_result:
            effect_index = self.control_result["effect"]
        else:
            effect_index = self.block.effect

        if self.coordinator.model == MODEL_BULB:
            return SHBLB_1_RGB_EFFECTS[cast(int, effect_index)]

        return STANDARD_RGB_EFFECTS[cast(int, effect_index)]

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on light."""
        if self.block.type == "relay":
            self.control_result = await self.set_state(turn="on")
            self.async_write_ha_state()
            return

        set_mode = None
        supported_color_modes = self._attr_supported_color_modes
        params: dict[str, Any] = {"turn": "on"}

        if LightServiceArgument.TRANSITION in kwargs:
            params["transition"] = min(
                int(kwargs[LightServiceArgument.TRANSITION] * 1000),
                BLOCK_MAX_TRANSITION_TIME_MS,
            )

        if LightServiceArgument.BRIGHTNESS in kwargs and brightness_supported(
            supported_color_modes
        ):
            if hasattr(self.block, "gain"):
                params["gain"] = brightness_to_percentage(
                    kwargs[LightServiceArgument.BRIGHTNESS]
                )
            if hasattr(self.block, "brightness"):
                params["brightness"] = brightness_to_percentage(
                    kwargs[LightServiceArgument.BRIGHTNESS]
                )

        if (
            LightServiceArgument.COLOR_TEMP_KELVIN in kwargs
            and ColorMode.COLOR_TEMP in supported_color_modes
        ):
            # Color temperature change - used only in white mode,
            # switch device mode to white
            color_temp = kwargs[LightServiceArgument.COLOR_TEMP_KELVIN]
            set_mode = "white"
            params["temp"] = int(
                min(
                    self.max_color_temp_kelvin,
                    max(self.min_color_temp_kelvin, color_temp),
                )
            )

        if (
            LightServiceArgument.RGB_COLOR in kwargs
            and ColorMode.RGB in supported_color_modes
        ):
            # Color channels change - used only in color mode,
            # switch device mode to color
            set_mode = "color"
            (params["red"], params["green"], params["blue"]) = kwargs[
                LightServiceArgument.RGB_COLOR
            ]

        if (
            LightServiceArgument.RGBW_COLOR in kwargs
            and ColorMode.RGBW in supported_color_modes
        ):
            # Color channels change - used only in color mode,
            # switch device mode to color
            set_mode = "color"
            (params["red"], params["green"], params["blue"], params["white"]) = kwargs[
                LightServiceArgument.RGBW_COLOR
            ]

        if (
            LightServiceArgument.EFFECT in kwargs
            and LightServiceArgument.COLOR_TEMP_KELVIN not in kwargs
        ):
            # Color effect change - used only in color mode, switch device mode to color
            set_mode = "color"
            if self.coordinator.model == MODEL_BULB:
                effect_dict = SHBLB_1_RGB_EFFECTS
            else:
                effect_dict = STANDARD_RGB_EFFECTS
            if kwargs[LightServiceArgument.EFFECT] in effect_dict.values():
                params["effect"] = [
                    k
                    for k, v in effect_dict.items()
                    if v == kwargs[LightServiceArgument.EFFECT]
                ][0]
            else:
                LOGGER.error(
                    "Effect '%s' not supported by device %s",
                    kwargs[LightServiceArgument.EFFECT],
                    self.coordinator.model,
                )

        if (
            set_mode
            and set_mode != self.mode
            and self.coordinator.model in DUAL_MODE_LIGHT_MODELS
        ):
            params["mode"] = set_mode

        self.control_result = await self.set_state(**params)
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off light."""
        params: dict[str, Any] = {"turn": "off"}

        if LightServiceArgument.TRANSITION in kwargs:
            params["transition"] = min(
                int(kwargs[LightServiceArgument.TRANSITION] * 1000),
                BLOCK_MAX_TRANSITION_TIME_MS,
            )

        self.control_result = await self.set_state(**params)

        self.async_write_ha_state()

    @callback
    @override
    def _update_callback(self) -> None:
        """When device updates, clear control & mode result that overrides state."""
        self.control_result = None
        super()._update_callback()


@dataclass(frozen=True, kw_only=True)
class RpcLightDescription(RpcEntityDescription, LightEntityDescription):
    """Description for a Shelly RPC light entity."""


class RpcShellyLightBase(ShellyRpcAttributeEntity, LightEntity):
    """Base Entity for RPC based Shelly devices."""

    entity_description: RpcLightDescription
    _id: int

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcEntityDescription,
    ) -> None:
        """Initialize light."""
        super().__init__(coordinator, key, attribute, description)
        self._attr_name = get_rpc_channel_name(coordinator.device, key)
        self._attr_unique_id = f"{coordinator.mac}-{key}"

    @property
    @override
    def is_on(self) -> bool:
        """If light is on."""
        return bool(self.status["output"])

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness of this light between 0..255."""
        return percentage_to_brightness(self.status["brightness"])

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the rgb color value [int, int, int]."""
        return cast(tuple, self.status["rgb"])

    @property
    @override
    def rgbw_color(self) -> tuple[int, int, int, int]:
        """Return the rgbw color value [int, int, int, int]."""
        return (*self.status["rgb"], self.status["white"])

    @property
    @override
    def color_temp_kelvin(self) -> int:
        """Return the CT color value in Kelvin."""
        return cast(int, self.status["ct"])

    async def _async_set(self, params: dict[str, Any]) -> None:
        """Set the light parameters."""
        await self.coordinator.device.light_set(self._id, params)

    @rpc_call
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on light."""
        params: dict[str, Any] = {"on": True}

        if LightServiceArgument.BRIGHTNESS in kwargs:
            params["brightness"] = brightness_to_percentage(
                kwargs[LightServiceArgument.BRIGHTNESS]
            )

        if LightServiceArgument.COLOR_TEMP_KELVIN in kwargs:
            params["ct"] = kwargs[LightServiceArgument.COLOR_TEMP_KELVIN]

        if LightServiceArgument.TRANSITION in kwargs:
            params["transition_duration"] = max(
                kwargs[LightServiceArgument.TRANSITION], RPC_MIN_TRANSITION_TIME_SEC
            )

        if LightServiceArgument.RGB_COLOR in kwargs:
            params["rgb"] = list(kwargs[LightServiceArgument.RGB_COLOR])

        if LightServiceArgument.RGBW_COLOR in kwargs:
            params["rgb"] = list(kwargs[LightServiceArgument.RGBW_COLOR][:-1])
            params["white"] = kwargs[LightServiceArgument.RGBW_COLOR][-1]

        if LightServiceArgument.EFFECT in kwargs:
            params["effect"] = kwargs[LightServiceArgument.EFFECT]

        if self.status.get("mode") is not None:
            if LightServiceArgument.COLOR_TEMP_KELVIN in kwargs:
                params["mode"] = "cct"
            elif LightServiceArgument.RGB_COLOR in kwargs:
                params["mode"] = "rgb"

        await self._async_set(params)

    @rpc_call
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off light."""
        params: dict[str, Any] = {"on": False}

        if LightServiceArgument.TRANSITION in kwargs:
            params["transition_duration"] = max(
                kwargs[LightServiceArgument.TRANSITION], RPC_MIN_TRANSITION_TIME_SEC
            )

        await self._async_set(params)


class RpcShellySwitchAsLight(RpcShellyLightBase):
    """Entity that controls a relay as light on RPC based Shelly devices."""

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}

    @override
    async def _async_set(self, params: dict[str, Any]) -> None:
        """Set the switch output."""
        await self.coordinator.device.switch_set(self._id, params["on"])


class RpcShellyLight(RpcShellyLightBase):
    """Entity that controls a light on RPC based Shelly devices."""

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_supported_features = LightEntityFeature.TRANSITION


class RpcShellyCctLight(RpcShellyLightBase):
    """Entity that controls a CCT light on RPC based Shelly devices."""

    _attr_color_mode = ColorMode.COLOR_TEMP
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP}
    _attr_supported_features = LightEntityFeature.TRANSITION

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcEntityDescription,
    ) -> None:
        """Initialize light."""
        super().__init__(coordinator, key, attribute, description)
        if color_temp_range := coordinator.device.config[key].get("ct_range"):
            self._attr_min_color_temp_kelvin = color_temp_range[0]
            self._attr_max_color_temp_kelvin = color_temp_range[1]
        else:
            self._attr_min_color_temp_kelvin = KELVIN_MIN_VALUE_WHITE
            self._attr_max_color_temp_kelvin = KELVIN_MAX_VALUE

    @override
    async def _async_set(self, params: dict[str, Any]) -> None:
        """Set the light parameters."""
        await self.coordinator.device.cct_set(self._id, params)


class RpcShellyRgbCctLight(RpcShellyLightBase):
    """Entity that controls a RGBCCT light on RPC based Shelly devices."""

    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.RGB}
    _attr_supported_features = LightEntityFeature.TRANSITION
    _attr_min_color_temp_kelvin = KELVIN_MIN_VALUE_WHITE
    _attr_max_color_temp_kelvin = KELVIN_MAX_VALUE

    @property
    @override
    def color_mode(self) -> ColorMode:
        """Return the color mode."""
        if self.status["mode"] == "cct":
            return ColorMode.COLOR_TEMP

        return ColorMode.RGB

    @override
    async def _async_set(self, params: dict[str, Any]) -> None:
        """Set the light parameters."""
        await self.coordinator.device.rgbcct_set(self._id, params)


class RpcShellyLedStrip(RpcShellyLightBase):
    """Entity that controls a LED strip on RPC based Shelly devices."""

    _attr_color_mode = ColorMode.RGB
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_supported_features = LightEntityFeature.EFFECT

    @property
    @override
    def is_on(self) -> bool:
        """If light is on."""
        return bool(self.status["on"])

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the rgb color value, None if the current effect does not use it."""
        if not is_rpc_ledstrip_control_available(
            self.coordinator.config_entry.runtime_data.rpc_ledstrip_effects,
            self.status,
            "rgb",
        ):
            return None

        return cast(tuple[int, int, int], tuple(self.status["rgb"]))

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on light, rejecting a color the target effect does not use."""
        if LightServiceArgument.RGB_COLOR in kwargs:
            effect = kwargs.get(LightServiceArgument.EFFECT, self.status["effect"])
            effects = self.coordinator.config_entry.runtime_data.rpc_ledstrip_effects
            if (
                effects is None
                or (effect_info := effects.get(effect)) is None
                or "rgb" not in effect_info["controls"]
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="ledstrip_effect_no_color",
                    translation_placeholders={
                        "effect": effect,
                        "entity": self.entity_id,
                    },
                )

        await super().async_turn_on(**kwargs)

    @property
    @override
    def effect_list(self) -> list[str]:
        """Return the list of supported effects."""
        if (
            effects := self.coordinator.config_entry.runtime_data.rpc_ledstrip_effects
        ) is not None:
            return list(effects)

        return []

    @property
    @override
    def effect(self) -> str:
        """Return the current effect."""
        return cast(str, self.status["effect"])

    @override
    async def _async_set(self, params: dict[str, Any]) -> None:
        """Set the light parameters."""
        await self.coordinator.device.ledstrip_set(self._id, params)


class RpcShellyLedStripBackground(ShellyRpcAttributeEntity, LightEntity):
    """Entity that controls the background color of LED strip effects."""

    entity_description: RpcLightDescription
    _id: int
    _attr_color_mode = ColorMode.RGB
    _attr_supported_color_modes = {ColorMode.RGB}
    _last_bg_rgb: tuple[int, ...] = (255, 255, 255)

    @property
    @override
    def available(self) -> bool:
        """Return if the current effect uses a background color."""
        return super().available and is_rpc_ledstrip_control_available(
            self.coordinator.config_entry.runtime_data.rpc_ledstrip_effects,
            self.status,
            "bg_rgb",
        )

    @property
    def _bg_rgb(self) -> list[int]:
        """Return the raw background color."""
        return cast(list[int], self.status["bg_rgb"])

    @property
    @override
    def is_on(self) -> bool:
        """Return if the LED strip is on and the background color is not black."""
        return bool(self.status["on"]) and any(self._bg_rgb)

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness, the highest channel of the background color."""
        return max(self._bg_rgb)

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int]:
        """Return the background color at full brightness."""
        return cast(
            tuple[int, int, int],
            color_util.match_max_scale((255,), tuple(self._bg_rgb)),
        )

    @rpc_call
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the LED strip with the background color."""
        bg_rgb = tuple(self._bg_rgb) if any(self._bg_rgb) else self._last_bg_rgb
        rgb = kwargs.get(LightServiceArgument.RGB_COLOR) or color_util.match_max_scale(
            (255,), bg_rgb
        )
        brightness = kwargs.get(LightServiceArgument.BRIGHTNESS) or max(bg_rgb)
        await self.coordinator.device.ledstrip_set(
            self._id,
            {
                "on": True,
                "bg_rgb": list(color_util.match_max_scale((brightness,), rgb)),
            },
        )

    @rpc_call
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Set the background color to black."""
        # Keep the effect's stored background color when the strip is already off
        if not self.status["on"]:
            return
        if any(self._bg_rgb):
            self._last_bg_rgb = tuple(self._bg_rgb)
        await self.coordinator.device.ledstrip_set(self._id, {"bg_rgb": [0, 0, 0]})


class RpcShellyRgbLight(RpcShellyLightBase):
    """Entity that controls a RGB light on RPC based Shelly devices."""

    _attr_color_mode = ColorMode.RGB
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_supported_features = LightEntityFeature.TRANSITION

    @override
    async def _async_set(self, params: dict[str, Any]) -> None:
        """Set the light parameters."""
        await self.coordinator.device.rgb_set(self._id, params)


class RpcShellyRgbwLight(RpcShellyLightBase):
    """Entity that controls a RGBW light on RPC based Shelly devices."""

    _attr_color_mode = ColorMode.RGBW
    _attr_supported_color_modes = {ColorMode.RGBW}
    _attr_supported_features = LightEntityFeature.TRANSITION

    @override
    async def _async_set(self, params: dict[str, Any]) -> None:
        """Set the light parameters."""
        await self.coordinator.device.rgbw_set(self._id, params)


LIGHTS: Final = (
    RpcEntityDescription(
        key="switch",
        components=("switch",),
        sub_key="output",
        removal_condition=lambda config, _status, key: (
            not is_rpc_channel_type_light(config, get_rpc_key_id(key))
        ),
        entity_class=RpcShellySwitchAsLight,
    ),
    RpcEntityDescription(
        key="light",
        components=("light",),
        sub_key="output",
        entity_class=RpcShellyLight,
    ),
    RpcEntityDescription(
        key="cct",
        components=("cct",),
        sub_key="output",
        entity_class=RpcShellyCctLight,
    ),
    RpcEntityDescription(
        key="rgb",
        components=("rgb",),
        sub_key="output",
        entity_class=RpcShellyRgbLight,
    ),
    RpcEntityDescription(
        key="rgbcct",
        components=("rgbcct",),
        sub_key="output",
        entity_class=RpcShellyRgbCctLight,
    ),
    RpcEntityDescription(
        key="rgbw",
        components=("rgbw",),
        sub_key="output",
        entity_class=RpcShellyRgbwLight,
    ),
    RpcEntityDescription(
        key="ledstrip",
        components=("ledstrip",),
        sub_key="on",
        translation_key="ledstrip",
        entity_class=RpcShellyLedStrip,
    ),
    RpcLightDescription(
        key="ledstrip_background",
        components=("ledstrip",),
        sub_key="bg_rgb",
        translation_key="ledstrip_background",
        supported=lambda _: True,
        entity_class=RpcShellyLedStripBackground,
    ),
)


@callback
def _async_setup_rpc_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up entities for RPC device."""
    coordinator = config_entry.runtime_data.rpc
    assert coordinator

    async_setup_entry_rpc(
        hass, config_entry, async_add_entities, LIGHTS, RpcShellyLight
    )

    async_remove_orphaned_entities(
        hass,
        config_entry.entry_id,
        coordinator.mac,
        LIGHT_DOMAIN,
        coordinator.device.status,
    )
