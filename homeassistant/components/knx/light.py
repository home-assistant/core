"""Support for KNX light entities."""

from typing import Any, cast, override

from propcache.api import cached_property
from xknx import XKNX
from xknx.devices.light import ColorTemperatureType, Light as XknxLight, XYYColor
from xknx.telegram.address import DeviceGroupAddress

from homeassistant import config_entries
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ATTR_RGB_COLOR,
    ATTR_RGBW_COLOR,
    ATTR_XY_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.const import CONF_NAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import color as color_util

from .const import CONF_SYNC_STATE, KNX_ADDRESS, KNX_MODULE_KEY, ColorTempModes
from .entity import (
    KnxUiEntity,
    KnxUiEntityPlatformController,
    KnxYamlEntity,
    _KnxActorEntity,
    build_yaml_unique_id,
)
from .knx_module import KNXModule
from .schema import LightSchema
from .storage.entity_store_schema import (
    KnxEntityData,
    LightColorHsvAddresses,
    LightColorIndividualAddresses,
    LightColorMode,
    LightColorSingleAddress,
    LightKnxConfig,
)
from .storage.knx_selector import GroupAddressConfig, state_and_passive, write_address


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up light(s) for KNX platform."""
    knx_module = hass.data[KNX_MODULE_KEY]
    platform = async_get_current_platform()
    knx_module.config_store.add_platform(
        platform=Platform.LIGHT,
        controller=KnxUiEntityPlatformController(
            knx_module=knx_module,
            entity_platform=platform,
            entity_class=KnxUiLight,
        ),
    )

    entities: list[KnxYamlEntity | KnxUiEntity] = []
    if yaml_platform_config := knx_module.config_yaml.get(Platform.LIGHT):
        entities.extend(
            KnxYamlLight(knx_module, entity_config)
            for entity_config in yaml_platform_config
        )
    if ui_config := knx_module.config_store.get_entity_configs(
        Platform.LIGHT, LightKnxConfig
    ):
        entities.extend(
            KnxUiLight(knx_module, unique_id, config)
            for unique_id, config in ui_config.items()
        )
    if entities:
        async_add_entities(entities)


def _create_yaml_light(xknx: XKNX, config: ConfigType) -> XknxLight:
    """Return a KNX Light device to be used within XKNX."""

    def individual_color_addresses(color: str, feature: str) -> Any | None:
        """Load individual color address list from configuration structure."""
        if (
            LightSchema.CONF_INDIVIDUAL_COLORS not in config
            or color not in config[LightSchema.CONF_INDIVIDUAL_COLORS]
        ):
            return None
        return config[LightSchema.CONF_INDIVIDUAL_COLORS][color].get(feature)

    group_address_tunable_white = None
    group_address_tunable_white_state = None
    group_address_color_temp = None
    group_address_color_temp_state = None
    color_temperature_type = ColorTemperatureType.UINT_2_BYTE
    if config[LightSchema.CONF_COLOR_TEMP_MODE] == ColorTempModes.RELATIVE:
        group_address_tunable_white = config.get(LightSchema.CONF_COLOR_TEMP_ADDRESS)
        group_address_tunable_white_state = config.get(
            LightSchema.CONF_COLOR_TEMP_STATE_ADDRESS
        )
    else:
        # absolute uint or float
        group_address_color_temp = config.get(LightSchema.CONF_COLOR_TEMP_ADDRESS)
        group_address_color_temp_state = config.get(
            LightSchema.CONF_COLOR_TEMP_STATE_ADDRESS
        )
        if config[LightSchema.CONF_COLOR_TEMP_MODE] == ColorTempModes.ABSOLUTE_FLOAT:
            color_temperature_type = ColorTemperatureType.FLOAT_2_BYTE

    return XknxLight(
        xknx,
        name=config[CONF_NAME],
        group_address_switch=config.get(KNX_ADDRESS),
        group_address_switch_state=config.get(LightSchema.CONF_STATE_ADDRESS),
        group_address_brightness=config.get(LightSchema.CONF_BRIGHTNESS_ADDRESS),
        group_address_brightness_state=config.get(
            LightSchema.CONF_BRIGHTNESS_STATE_ADDRESS
        ),
        group_address_color=config.get(LightSchema.CONF_COLOR_ADDRESS),
        group_address_color_state=config.get(LightSchema.CONF_COLOR_STATE_ADDRESS),
        group_address_rgbw=config.get(LightSchema.CONF_RGBW_ADDRESS),
        group_address_rgbw_state=config.get(LightSchema.CONF_RGBW_STATE_ADDRESS),
        group_address_hue=config.get(LightSchema.CONF_HUE_ADDRESS),
        group_address_hue_state=config.get(LightSchema.CONF_HUE_STATE_ADDRESS),
        group_address_saturation=config.get(LightSchema.CONF_SATURATION_ADDRESS),
        group_address_saturation_state=config.get(
            LightSchema.CONF_SATURATION_STATE_ADDRESS
        ),
        group_address_xyy_color=config.get(LightSchema.CONF_XYY_ADDRESS),
        group_address_xyy_color_state=config.get(LightSchema.CONF_XYY_STATE_ADDRESS),
        group_address_tunable_white=group_address_tunable_white,
        group_address_tunable_white_state=group_address_tunable_white_state,
        group_address_color_temperature=group_address_color_temp,
        group_address_color_temperature_state=group_address_color_temp_state,
        group_address_switch_red=individual_color_addresses(
            LightSchema.CONF_RED, KNX_ADDRESS
        ),
        group_address_switch_red_state=individual_color_addresses(
            LightSchema.CONF_RED, LightSchema.CONF_STATE_ADDRESS
        ),
        group_address_brightness_red=individual_color_addresses(
            LightSchema.CONF_RED, LightSchema.CONF_BRIGHTNESS_ADDRESS
        ),
        group_address_brightness_red_state=individual_color_addresses(
            LightSchema.CONF_RED, LightSchema.CONF_BRIGHTNESS_STATE_ADDRESS
        ),
        group_address_switch_green=individual_color_addresses(
            LightSchema.CONF_GREEN, KNX_ADDRESS
        ),
        group_address_switch_green_state=individual_color_addresses(
            LightSchema.CONF_GREEN, LightSchema.CONF_STATE_ADDRESS
        ),
        group_address_brightness_green=individual_color_addresses(
            LightSchema.CONF_GREEN, LightSchema.CONF_BRIGHTNESS_ADDRESS
        ),
        group_address_brightness_green_state=individual_color_addresses(
            LightSchema.CONF_GREEN, LightSchema.CONF_BRIGHTNESS_STATE_ADDRESS
        ),
        group_address_switch_blue=individual_color_addresses(
            LightSchema.CONF_BLUE, KNX_ADDRESS
        ),
        group_address_switch_blue_state=individual_color_addresses(
            LightSchema.CONF_BLUE, LightSchema.CONF_STATE_ADDRESS
        ),
        group_address_brightness_blue=individual_color_addresses(
            LightSchema.CONF_BLUE, LightSchema.CONF_BRIGHTNESS_ADDRESS
        ),
        group_address_brightness_blue_state=individual_color_addresses(
            LightSchema.CONF_BLUE, LightSchema.CONF_BRIGHTNESS_STATE_ADDRESS
        ),
        group_address_switch_white=individual_color_addresses(
            LightSchema.CONF_WHITE, KNX_ADDRESS
        ),
        group_address_switch_white_state=individual_color_addresses(
            LightSchema.CONF_WHITE, LightSchema.CONF_STATE_ADDRESS
        ),
        group_address_brightness_white=individual_color_addresses(
            LightSchema.CONF_WHITE, LightSchema.CONF_BRIGHTNESS_ADDRESS
        ),
        group_address_brightness_white_state=individual_color_addresses(
            LightSchema.CONF_WHITE, LightSchema.CONF_BRIGHTNESS_STATE_ADDRESS
        ),
        color_temperature_type=color_temperature_type,
        min_kelvin=config[LightSchema.CONF_MIN_KELVIN],
        max_kelvin=config[LightSchema.CONF_MAX_KELVIN],
        sync_state=config[CONF_SYNC_STATE],
    )


def _create_ui_light(xknx: XKNX, conf: LightKnxConfig, name: str | None) -> XknxLight:
    """Return a KNX Light device to be used within XKNX."""
    group_address_tunable_white = None
    group_address_tunable_white_state = None
    group_address_color_temp = None
    group_address_color_temp_state = None

    color_temperature_type = ColorTemperatureType.UINT_2_BYTE
    if (color_temp := conf.ga_color_temp) is not None:
        if color_temp.dpt == ColorTempModes.RELATIVE.value:
            group_address_tunable_white = color_temp.write
            group_address_tunable_white_state = state_and_passive(color_temp)
        else:
            # absolute uint or float
            group_address_color_temp = color_temp.write
            group_address_color_temp_state = state_and_passive(color_temp)
            if color_temp.dpt == ColorTempModes.ABSOLUTE_FLOAT.value:
                color_temperature_type = ColorTemperatureType.FLOAT_2_BYTE

    rgb: GroupAddressConfig | None = None
    rgbw: GroupAddressConfig | None = None
    xyy: GroupAddressConfig | None = None
    hue: GroupAddressConfig | None = None
    saturation: GroupAddressConfig | None = None
    channels: LightColorIndividualAddresses | None = None
    match conf.color:
        case LightColorSingleAddress(ga_color=GroupAddressConfig() as color):
            match color.dpt:
                case LightColorMode.RGB:
                    rgb = color
                case LightColorMode.RGBW:
                    rgbw = color
                case LightColorMode.XYY:
                    xyy = color
        case LightColorHsvAddresses():
            hue = conf.color.ga_hue
            saturation = conf.color.ga_saturation
        case LightColorIndividualAddresses():
            channels = conf.color

    return XknxLight(
        xknx,
        name=name,
        group_address_switch=write_address(conf.ga_switch),
        group_address_switch_state=state_and_passive(conf.ga_switch),
        group_address_brightness=write_address(conf.ga_brightness),
        group_address_brightness_state=state_and_passive(conf.ga_brightness),
        group_address_color=write_address(rgb),
        group_address_color_state=state_and_passive(rgb),
        group_address_rgbw=write_address(rgbw),
        group_address_rgbw_state=state_and_passive(rgbw),
        group_address_hue=write_address(hue),
        group_address_hue_state=state_and_passive(hue),
        group_address_saturation=write_address(saturation),
        group_address_saturation_state=state_and_passive(saturation),
        group_address_xyy_color=write_address(xyy),
        group_address_xyy_color_state=state_and_passive(xyy),
        group_address_tunable_white=group_address_tunable_white,
        group_address_tunable_white_state=group_address_tunable_white_state,
        group_address_color_temperature=group_address_color_temp,
        group_address_color_temperature_state=group_address_color_temp_state,
        group_address_switch_red=(
            write_address(channels.ga_red_switch) if channels else None
        ),
        group_address_switch_red_state=(
            state_and_passive(channels.ga_red_switch) if channels else None
        ),
        group_address_brightness_red=(
            write_address(channels.ga_red_brightness) if channels else None
        ),
        group_address_brightness_red_state=(
            state_and_passive(channels.ga_red_brightness) if channels else None
        ),
        group_address_switch_green=(
            write_address(channels.ga_green_switch) if channels else None
        ),
        group_address_switch_green_state=(
            state_and_passive(channels.ga_green_switch) if channels else None
        ),
        group_address_brightness_green=(
            write_address(channels.ga_green_brightness) if channels else None
        ),
        group_address_brightness_green_state=(
            state_and_passive(channels.ga_green_brightness) if channels else None
        ),
        group_address_switch_blue=(
            write_address(channels.ga_blue_switch) if channels else None
        ),
        group_address_switch_blue_state=(
            state_and_passive(channels.ga_blue_switch) if channels else None
        ),
        group_address_brightness_blue=(
            write_address(channels.ga_blue_brightness) if channels else None
        ),
        group_address_brightness_blue_state=(
            state_and_passive(channels.ga_blue_brightness) if channels else None
        ),
        group_address_switch_white=(
            write_address(channels.ga_white_switch) if channels else None
        ),
        group_address_switch_white_state=(
            state_and_passive(channels.ga_white_switch) if channels else None
        ),
        group_address_brightness_white=(
            write_address(channels.ga_white_brightness) if channels else None
        ),
        group_address_brightness_white_state=(
            state_and_passive(channels.ga_white_brightness) if channels else None
        ),
        color_temperature_type=color_temperature_type,
        min_kelvin=conf.color_temp_min,
        max_kelvin=conf.color_temp_max,
        sync_state=conf.sync_state,
    )


class _KnxLight(LightEntity, _KnxActorEntity):
    """Representation of a KNX light."""

    _attr_max_color_temp_kelvin: int
    _attr_min_color_temp_kelvin: int
    _device: XknxLight

    @override
    def _knx_state_initialized(self) -> bool:
        """Wait for the main switch or all configured individual color channels."""
        if not super()._knx_state_initialized():
            return False
        if self._device.switch.initialized:
            return self._device.switch.value is not None
        # XKNX can report off after only one individual channel has responded.
        return self._device.state is not None and all(
            channel.is_on is not None
            for channel in (
                self._device.red,
                self._device.green,
                self._device.blue,
                self._device.white,
            )
            if channel.switch.initialized or channel.brightness.initialized
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return true if light is on."""
        return bool(self._device.state)

    @property
    @override
    def brightness(self) -> int | None:
        """Return the brightness of this light between 0..255."""
        if self._device.supports_brightness:
            return self._device.current_brightness
        if self._device.current_xyy_color is not None:
            return self._device.current_xyy_color.brightness
        if self._device.supports_color or self._device.supports_rgbw:
            rgb, white = self._device.current_color
            if rgb is None:
                return white
            if white is None:
                return max(rgb)
            return max(*rgb, white)
        return None

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the rgb color value [int, int, int]."""
        if self._device.supports_color:
            rgb, _ = self._device.current_color
            if rgb is not None:
                if not self._device.supports_brightness:
                    # brightness will be calculated from color
                    # so color must not hold brightness again
                    return cast(
                        tuple[int, int, int], color_util.match_max_scale((255,), rgb)
                    )
                return rgb
        return None

    @property
    @override
    def rgbw_color(self) -> tuple[int, int, int, int] | None:
        """Return the rgbw color value [int, int, int, int]."""
        if self._device.supports_rgbw:
            rgb, white = self._device.current_color
            if rgb is not None and white is not None:
                if not self._device.supports_brightness:
                    # brightness will be calculated from color
                    # so color must not hold brightness again
                    return cast(
                        tuple[int, int, int, int],
                        color_util.match_max_scale((255,), (*rgb, white)),
                    )
                return (*rgb, white)
        return None

    @property
    @override
    def hs_color(self) -> tuple[float, float] | None:
        """Return the hue and saturation color value [float, float]."""
        # Hue is scaled 0..360 int encoded in 1 byte in KNX
        # (-> only 256 possible values)
        # Saturation is scaled 0..100 int
        return self._device.current_hs_color

    @property
    @override
    def xy_color(self) -> tuple[float, float] | None:
        """Return the xy color value [float, float]."""
        if self._device.current_xyy_color is not None:
            return self._device.current_xyy_color.color
        return None

    @property
    @override
    def color_temp_kelvin(self) -> int | None:
        """Return the color temperature in Kelvin."""
        if self._device.supports_color_temperature:
            if kelvin := self._device.current_color_temperature:
                return int(kelvin)
        if self._device.supports_tunable_white:
            relative_ct = self._device.current_tunable_white
            if relative_ct is not None:
                return int(
                    self._attr_min_color_temp_kelvin
                    + (
                        (relative_ct / 255)
                        * (
                            self._attr_max_color_temp_kelvin
                            - self._attr_min_color_temp_kelvin
                        )
                    )
                )
        return None

    @cached_property
    @override
    def supported_color_modes(self) -> set[ColorMode]:
        """Get supported color modes."""
        color_mode = set()
        if (
            self._device.supports_color_temperature
            or self._device.supports_tunable_white
        ):
            color_mode.add(ColorMode.COLOR_TEMP)
        if self._device.supports_xyy_color:
            color_mode.add(ColorMode.XY)
        if self._device.supports_rgbw:
            color_mode.add(ColorMode.RGBW)
        elif self._device.supports_color:
            # one of RGB or RGBW so individual color configurations work properly
            color_mode.add(ColorMode.RGB)
        if self._device.supports_hs_color:
            color_mode.add(ColorMode.HS)
        if not color_mode:
            # brightness or on/off must be the only supported mode
            if self._device.supports_brightness:
                color_mode.add(ColorMode.BRIGHTNESS)
            else:
                color_mode.add(ColorMode.ONOFF)
        return color_mode

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        with self._telegram_context():
            brightness = kwargs.get(ATTR_BRIGHTNESS)
            # LightEntity color translation will ensure that only attributes of supported
            # color modes are passed to this method - so we can't set unsupported mode here
            if color_temp := kwargs.get(ATTR_COLOR_TEMP_KELVIN):
                self._attr_color_mode = ColorMode.COLOR_TEMP
            if rgb := kwargs.get(ATTR_RGB_COLOR):
                self._attr_color_mode = ColorMode.RGB
            if rgbw := kwargs.get(ATTR_RGBW_COLOR):
                self._attr_color_mode = ColorMode.RGBW
            if hs_color := kwargs.get(ATTR_HS_COLOR):
                self._attr_color_mode = ColorMode.HS
            if xy_color := kwargs.get(ATTR_XY_COLOR):
                self._attr_color_mode = ColorMode.XY

            if (
                not self.is_on
                and brightness is None
                and color_temp is None
                and rgb is None
                and rgbw is None
                and hs_color is None
                and xy_color is None
            ):
                await self._device.set_on()
                return

            async def set_color(
                rgb: tuple[int, int, int], white: int | None, brightness: int | None
            ) -> None:
                """Set color of light. Normalize colors for brightness when not writable."""
                if self._device.brightness.writable:
                    # let the KNX light controller handle brightness
                    await self._device.set_color(rgb, white)
                    if brightness:
                        await self._device.set_brightness(brightness)
                    return

                if brightness is None:
                    # normalize for brightness if brightness is derived from color
                    brightness = self.brightness or 255
                rgb = cast(
                    tuple[int, int, int],
                    tuple(color * brightness // 255 for color in rgb),
                )
                white = white * brightness // 255 if white is not None else None
                await self._device.set_color(rgb, white)

            # return after RGB(W) color has changed as it implicitly sets the brightness
            if rgbw is not None:
                await set_color(rgbw[:3], rgbw[3], brightness)
                return
            if rgb is not None:
                await set_color(rgb, None, brightness)
                return

            if color_temp is not None:
                color_temp = min(
                    self._attr_max_color_temp_kelvin,
                    max(self._attr_min_color_temp_kelvin, color_temp),
                )
                if self._device.supports_color_temperature:
                    await self._device.set_color_temperature(color_temp)
                elif self._device.supports_tunable_white:
                    relative_ct = round(
                        255
                        * (color_temp - self._attr_min_color_temp_kelvin)
                        / (
                            self._attr_max_color_temp_kelvin
                            - self._attr_min_color_temp_kelvin
                        )
                    )
                    await self._device.set_tunable_white(relative_ct)

            if xy_color is not None:
                await self._device.set_xyy_color(
                    XYYColor(color=xy_color, brightness=brightness)
                )
                return

            if hs_color is not None:
                # round so only one telegram will be sent if the other matches state
                hue = round(hs_color[0])
                sat = round(hs_color[1])
                await self._device.set_hs_color((hue, sat))

            if brightness is not None:
                # brightness: 1..255; 0 brightness will call async_turn_off()
                if self._device.brightness.writable:
                    await self._device.set_brightness(brightness)
                    return
                # brightness without color in kwargs; set via color
                if self._attr_color_mode == ColorMode.XY:
                    await self._device.set_xyy_color(XYYColor(brightness=brightness))
                    return
                # default to white if color not known for RGB(W)
                if self._attr_color_mode == ColorMode.RGBW:
                    _rgbw = self.rgbw_color
                    if not _rgbw or not any(_rgbw):
                        _rgbw = (0, 0, 0, 255)
                    await set_color(_rgbw[:3], _rgbw[3], brightness)
                    return
                if self._attr_color_mode == ColorMode.RGB:
                    _rgb = self.rgb_color
                    if not _rgb or not any(_rgb):
                        _rgb = (255, 255, 255)
                    await set_color(_rgb, None, brightness)
                    return

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        with self._telegram_context():
            await self._device.set_off()


class KnxYamlLight(_KnxLight, KnxYamlEntity):
    """Representation of a KNX light."""

    _device: XknxLight

    def __init__(self, knx_module: KNXModule, config: ConfigType) -> None:
        """Initialize of KNX light."""
        self._device = _create_yaml_light(knx_module.xknx, config)
        super().__init__(
            knx_module=knx_module,
            unique_id=build_yaml_unique_id(*self._unique_id_parts()),
            entity_config=config,
        )
        self._attr_color_mode = next(iter(self.supported_color_modes))
        self._attr_max_color_temp_kelvin: int = config[LightSchema.CONF_MAX_KELVIN]
        self._attr_min_color_temp_kelvin: int = config[LightSchema.CONF_MIN_KELVIN]

    def _unique_id_parts(self) -> tuple[DeviceGroupAddress | None, ...]:
        """Return the group addresses this device's unique id is built from."""
        if self._device.switch.group_address is not None:
            return (self._device.switch.group_address,)
        return (
            self._device.red.brightness.group_address,
            self._device.green.brightness.group_address,
            self._device.blue.brightness.group_address,
        )


class KnxUiLight(_KnxLight, KnxUiEntity):
    """Representation of a KNX light."""

    _device: XknxLight

    def __init__(
        self,
        knx_module: KNXModule,
        unique_id: str,
        config: KnxEntityData[LightKnxConfig],
    ) -> None:
        """Initialize of KNX light."""
        super().__init__(
            knx_module=knx_module,
            unique_id=unique_id,
            entity_config=config.entity,
        )
        self._device = _create_ui_light(knx_module.xknx, config.knx, config.entity.name)
        self._attr_color_mode = next(iter(self.supported_color_modes))
        self._attr_max_color_temp_kelvin = config.knx.color_temp_max
        self._attr_min_color_temp_kelvin = config.knx.color_temp_min
