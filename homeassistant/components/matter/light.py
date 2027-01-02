"""Matter light."""

from dataclasses import dataclass
from typing import Any, override

from chip.clusters import Objects as clusters
from chip.clusters.Objects import NullValue
from matter_server.client.models import device_types
from matter_server.common import custom_clusters

from homeassistant.components.light import (
    DEFAULT_MAX_KELVIN,
    DEFAULT_MIN_KELVIN,
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityDescription,
    LightEntityFeature,
    LightServiceArgument,
    filter_supported_color_modes,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import color as color_util

from .const import DOMAIN, LOGGER, MATTER_MAX_MIREDS
from .entity import MatterEntity, MatterEntityDescription
from .helpers import MatterConfigEntry
from .models import MatterDiscoverySchema
from .util import (
    convert_to_hass_hs,
    convert_to_hass_xy,
    convert_to_matter_hs,
    convert_to_matter_xy,
    renormalize,
)

_CC_COLOR_MODE = clusters.ColorControl.Enums.ColorModeEnum

COLOR_MODE_MAP = {
    _CC_COLOR_MODE.kCurrentHueAndCurrentSaturation: ColorMode.HS,
    _CC_COLOR_MODE.kCurrentXAndCurrentY: ColorMode.XY,
    _CC_COLOR_MODE.kColorTemperatureMireds: ColorMode.COLOR_TEMP,
}

_AQARA_EFFECT_LABEL = (
    custom_clusters.AqaraLightingCluster.Enums.BuiltInEffectLabelIDEnum
)

AQARA_LIGHTING_EFFECTS: dict[
    custom_clusters.AqaraLightingCluster.Enums.BuiltInEffectLabelIDEnum, str
] = {
    _AQARA_EFFECT_LABEL.kLeisure: "relax_white",
    _AQARA_EFFECT_LABEL.kReading: "read",
    _AQARA_EFFECT_LABEL.kWork: "work",
    _AQARA_EFFECT_LABEL.kGoodNight: "night",
    _AQARA_EFFECT_LABEL.kMindfulnessBreath: "mindful_breathing",
    _AQARA_EFFECT_LABEL.kWakeUp: "wake",
    _AQARA_EFFECT_LABEL.kSleepCompanion: "sleep",
    _AQARA_EFFECT_LABEL.kCandle: "candlelight",
    _AQARA_EFFECT_LABEL.kSecurity: "security",
    _AQARA_EFFECT_LABEL.kChristmas: "christmas",
    _AQARA_EFFECT_LABEL.kCandyCane: "candy_cane",
    _AQARA_EFFECT_LABEL.kHalloween: "halloween",
    _AQARA_EFFECT_LABEL.kIndependenceDay: "fourth_of_july",
    _AQARA_EFFECT_LABEL.kThanksgiving: "thanksgiving",
    _AQARA_EFFECT_LABEL.kNewYearsEve: "new_years_eve",
    _AQARA_EFFECT_LABEL.kCheer: "cheer",
    _AQARA_EFFECT_LABEL.kTipsy: "euphoria",
    _AQARA_EFFECT_LABEL.kDopamine: "dopamine",
    _AQARA_EFFECT_LABEL.kNeon: "neon",
    _AQARA_EFFECT_LABEL.kSettingSun: "sunset",
    _AQARA_EFFECT_LABEL.kBlues: "blues",
    _AQARA_EFFECT_LABEL.kStream: "stream",
    _AQARA_EFFECT_LABEL.kRipple: "ripples",
    _AQARA_EFFECT_LABEL.kFirefly: "fireflies",
    _AQARA_EFFECT_LABEL.kSecretRealm: "secret_garden",
    _AQARA_EFFECT_LABEL.kWarmth: "warm",
    _AQARA_EFFECT_LABEL.kFocus: "focus",
    _AQARA_EFFECT_LABEL.kNewYear: "chinese_new_year",
    _AQARA_EFFECT_LABEL.kEaster: "easter",
    _AQARA_EFFECT_LABEL.kValentinesDay: "valentines_day",
    _AQARA_EFFECT_LABEL.kFathersDay: "fathers_day",
    _AQARA_EFFECT_LABEL.kMothersDay: "mothers_day",
    _AQARA_EFFECT_LABEL.kHoliday: "holiday",
    _AQARA_EFFECT_LABEL.kFourLeafClover: "four_leaf_clover",
    _AQARA_EFFECT_LABEL.kHighlight: "highlight",
    _AQARA_EFFECT_LABEL.kZen: "relax",
    _AQARA_EFFECT_LABEL.kHealing: "healing",
    _AQARA_EFFECT_LABEL.kSweet: "sweet",
    _AQARA_EFFECT_LABEL.kJoy: "joy",
    _AQARA_EFFECT_LABEL.kDream: "dream",
    _AQARA_EFFECT_LABEL.kDynamic: "dynamic",
    _AQARA_EFFECT_LABEL.kEarlySpring: "early_spring",
    _AQARA_EFFECT_LABEL.kMidsummer: "high_summer",
    _AQARA_EFFECT_LABEL.kWinterSnow: "winter_snow",
    _AQARA_EFFECT_LABEL.kTwilight: "dusk",
    _AQARA_EFFECT_LABEL.kOcean: "ocean",
    _AQARA_EFFECT_LABEL.kMorningMist: "morning_fog",
    _AQARA_EFFECT_LABEL.kNebula: "nebula",
    _AQARA_EFFECT_LABEL.kColorful: "colorful",
    _AQARA_EFFECT_LABEL.kBreathe: "breathe",
    _AQARA_EFFECT_LABEL.kSunrise: "sunrise",
    _AQARA_EFFECT_LABEL.kClearSky: "clear_sky",
    _AQARA_EFFECT_LABEL.kSunset: "natural_sunset",
    _AQARA_EFFECT_LABEL.kFlowerSea: "flower_sea",
    _AQARA_EFFECT_LABEL.kForest: "forest",
    _AQARA_EFFECT_LABEL.kAurora: "aurora",
    _AQARA_EFFECT_LABEL.kBlueSkyWhiteClouds: "blue_sky_white_clouds",
    _AQARA_EFFECT_LABEL.kGoldenBeach: "golden_beach",
    _AQARA_EFFECT_LABEL.kSunriseGlow: "sunrise_glow",
    _AQARA_EFFECT_LABEL.kSunsetGlow: "sunset_glow",
    _AQARA_EFFECT_LABEL.kBeach: "beach",
    _AQARA_EFFECT_LABEL.kClouds: "clouds",
    _AQARA_EFFECT_LABEL.kAutumn: "autumn",
    _AQARA_EFFECT_LABEL.kDawn: "dawn",
    _AQARA_EFFECT_LABEL.kEveningGlow: "evening_glow",
    _AQARA_EFFECT_LABEL.kManor: "manor",
    _AQARA_EFFECT_LABEL.kWelcome: "welcome",
    _AQARA_EFFECT_LABEL.kCompanion: "companion",
    _AQARA_EFFECT_LABEL.kNight: "nighttime",
    _AQARA_EFFECT_LABEL.kDeepSpace: "deep_space",
    _AQARA_EFFECT_LABEL.kGlacier: "glacier",
    _AQARA_EFFECT_LABEL.kSandDune: "sand_dune",
    _AQARA_EFFECT_LABEL.kLava: "lava",
    _AQARA_EFFECT_LABEL.kWindowCoveringWakeUp: "window_covering_wake_up",
    _AQARA_EFFECT_LABEL.kSunsetSleep: "sunset_sleep",
}

# there's a bug in (at least) Espressif's implementation of light transitions
# on devices based on Matter 1.0. Mark potential devices with this issue.
# https://github.com/home-assistant/core/issues/113775
# vendorid (attributeKey 0/40/2)
# productid (attributeKey 0/40/4)
# hw version (attributeKey 0/40/8)
# sw version (attributeKey 0/40/10)
TRANSITION_BLOCKLIST = (
    (4107, 8475, "v1.0", "v1.0"),
    (4107, 8550, "v1.0", "v1.0"),
    (4107, 8551, "v1.0", "v1.0"),
    (4107, 8571, "v1.0", "v1.0"),
    (4107, 8656, "v1.0", "v1.0"),
    (4448, 36866, "V1", "V1.0.0.5"),
    (4456, 1011, "1.0.0", "2.00.00"),
    (4488, 260, "1.0", "1.0.0"),
    (4488, 514, "1.0", "1.0.0"),
    (4921, 42, "1.0", "1.01.060"),
    (4921, 43, "1.0", "1.01.060"),
    (4999, 24875, "1.0", "27.0"),
    (4999, 25057, "1.0", "27.0"),
    (5009, 514, "1.0", "1.0.0"),
    (5010, 769, "3.0", "1.0.0"),
    (5130, 544, "v0.4", "6.7.196e9d4e08-14"),
    (5127, 4232, "ver_0.1", "v1.00.51"),
    (5245, 1412, "1.0", "1.0.21"),
)


def _level_range(level_control: clusters.LevelControl) -> tuple[int, int]:
    """Return the level range of the device.

    Brightness scaling divides by the width of the range, so a device that
    reports a range without width gets the default range instead.
    """
    min_level = level_control.minLevel or 1
    max_level = level_control.maxLevel or 254
    if max_level <= min_level:
        return (1, 254)
    return (min_level, max_level)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MatterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Matter Light from Config Entry."""
    matter = config_entry.runtime_data.adapter
    matter.register_platform_handler(Platform.LIGHT, async_add_entities)


@dataclass(frozen=True, kw_only=True)
class MatterLightEntityDescription(LightEntityDescription, MatterEntityDescription):
    """Describe Matter Light entities."""


class MatterLight(MatterEntity, LightEntity):
    """Representation of a Matter light."""

    entity_description: MatterLightEntityDescription
    _supports_brightness = False
    _supports_color = False
    _supports_color_temperature = False
    _supports_aqara_effects = False
    _transitions_disabled = False
    _off_brightness: int | None = None
    _platform_translation_key = "light"
    _attr_min_color_temp_kelvin = DEFAULT_MIN_KELVIN
    _attr_max_color_temp_kelvin = DEFAULT_MAX_KELVIN
    _aqara_effect_name_to_id: dict[str, int]

    async def _set_xy_color(
        self, xy_color: tuple[float, float], transition: float = 0.0
    ) -> None:
        """Set xy color."""

        matter_xy = convert_to_matter_xy(xy_color)

        await self.send_device_command(
            clusters.ColorControl.Commands.MoveToColor(
                colorX=int(matter_xy[0]),
                colorY=int(matter_xy[1]),
                # transition in matter is measured in tenths of a second
                transitionTime=int(transition * 10),
                # allow setting the color while the light is off,
                # by setting the optionsMask to 1 (=ExecuteIfOff)
                optionsMask=1,
                optionsOverride=1,
            )
        )

    async def _set_hs_color(
        self, hs_color: tuple[float, float], transition: float = 0.0
    ) -> None:
        """Set hs color."""

        matter_hs = convert_to_matter_hs(hs_color)

        await self.send_device_command(
            clusters.ColorControl.Commands.MoveToHueAndSaturation(
                hue=round(matter_hs[0]),
                saturation=round(matter_hs[1]),
                # transition in matter is measured in tenths of a second
                transitionTime=int(transition * 10),
                # allow setting the color while the light is off,
                # by setting the optionsMask to 1 (=ExecuteIfOff)
                optionsMask=1,
                optionsOverride=1,
            )
        )

    async def _set_color_temp(
        self, color_temp_kelvin: int, transition: float = 0.0
    ) -> None:
        """Set color temperature."""
        color_temp_mired = color_util.color_temperature_kelvin_to_mired(
            color_temp_kelvin
        )
        await self.send_device_command(
            clusters.ColorControl.Commands.MoveToColorTemperature(
                colorTemperatureMireds=min(color_temp_mired, MATTER_MAX_MIREDS),
                # transition in matter is measured in tenths of a second
                transitionTime=int(transition * 10),
                # allow setting the color while the light is off,
                # by setting the optionsMask to 1 (=ExecuteIfOff)
                optionsMask=1,
                optionsOverride=1,
            )
        )

    async def _set_brightness(self, brightness: int, transition: float = 0.0) -> None:
        """Set brightness."""

        level_control = self._endpoint.get_cluster(clusters.LevelControl)

        assert level_control is not None

        level = round(renormalize(brightness, (0, 255), _level_range(level_control)))

        await self.send_device_command(
            clusters.LevelControl.Commands.MoveToLevelWithOnOff(
                level=level,
                # transition in matter is measured in tenths of a second
                transitionTime=int(transition * 10),
            )
        )

    async def _set_aqara_effect(self, effect: str) -> None:
        """Set Aqara lighting effect."""
        if (effect_id := self._aqara_effect_name_to_id.get(effect)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_effect",
                translation_placeholders={"effect": effect},
            )
        await self.send_device_command(
            custom_clusters.AqaraLightingCluster.Commands.StartEffect(
                effectID=effect_id,
            )
        )

    def _get_xy_color(self) -> tuple[float, float] | None:
        """Get xy color from matter."""

        x_color = self.get_matter_attribute_value(
            clusters.ColorControl.Attributes.CurrentX
        )
        y_color = self.get_matter_attribute_value(
            clusters.ColorControl.Attributes.CurrentY
        )

        if x_color is None or y_color is None:
            return None

        xy_color = convert_to_hass_xy((x_color, y_color))
        LOGGER.debug(
            "Got xy color %s for %s",
            xy_color,
            self.entity_id,
        )

        return xy_color

    def _get_hs_color(self) -> tuple[float, float] | None:
        """Get hs color from matter."""

        hue = self.get_matter_attribute_value(
            clusters.ColorControl.Attributes.CurrentHue
        )

        saturation = self.get_matter_attribute_value(
            clusters.ColorControl.Attributes.CurrentSaturation
        )

        if hue is None or saturation is None:
            return None

        hs_color = convert_to_hass_hs((hue, saturation))

        LOGGER.debug(
            "Got hs color %s for %s",
            hs_color,
            self.entity_id,
        )

        return hs_color

    def _get_color_temperature(self) -> int | None:
        """Get color temperature from matter."""

        color_temp = self.get_matter_attribute_value(
            clusters.ColorControl.Attributes.ColorTemperatureMireds
        )

        if color_temp is None:
            LOGGER.debug("Got no color temperature for %s", self.entity_id)
            return None

        LOGGER.debug(
            "Got color temperature %s for %s",
            color_temp,
            self.entity_id,
        )

        return int(color_temp)

    def _get_brightness(self) -> int | None:
        """Get brightness from matter."""

        level_control = self._endpoint.get_cluster(clusters.LevelControl)

        if level_control is None:
            # we should not get here if brightness is not supported
            LOGGER.debug("Got no level control cluster for %s", self.entity_id)
            return None

        LOGGER.debug(
            "Got brightness %s for %s",
            level_control.currentLevel,
            self.entity_id,
        )

        if level_control.currentLevel is NullValue:
            # currentLevel is a nullable value.
            return None

        return round(
            renormalize(
                level_control.currentLevel, _level_range(level_control), (0, 255)
            )
        )

    def _get_color_mode(self) -> ColorMode:
        """Get color mode from matter."""

        color_mode = self.get_matter_attribute_value(
            clusters.ColorControl.Attributes.ColorMode
        )

        if (ha_color_mode := COLOR_MODE_MAP.get(color_mode)) is None:
            # ColorMode is nullable and a device is free to report a value
            # outside of the enum, neither of which we can map to a color
            LOGGER.debug(
                "Got unexpected color mode (%s) for %s",
                color_mode,
                self.entity_id,
            )
            return ColorMode.UNKNOWN

        LOGGER.debug(
            "Got color mode (%s) for %s",
            ha_color_mode,
            self.entity_id,
        )

        return ha_color_mode

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn light on."""

        hs_color = kwargs.get(LightServiceArgument.HS_COLOR)
        xy_color = kwargs.get(LightServiceArgument.XY_COLOR)
        color_temp_kelvin = kwargs.get(LightServiceArgument.COLOR_TEMP_KELVIN)
        brightness = kwargs.get(LightServiceArgument.BRIGHTNESS)
        effect = kwargs.get(LightServiceArgument.EFFECT)
        transition = kwargs.get(LightServiceArgument.TRANSITION, 0)
        if self._transitions_disabled:
            transition = 0

        # Any turn_on consumes or supersedes the cached value. Clear it before
        # sending, so a fade-off while we wait for the device can cache a new one.
        off_brightness = self._off_brightness
        self._off_brightness = None
        if brightness is None and off_brightness is not None:
            # The light was turned off with a transition, which left it at the
            # minimum level. Restore the brightness it had before being turned off.
            brightness = off_brightness

        try:
            if effect not in (None, EFFECT_OFF) and self._supports_aqara_effects:
                await self._set_aqara_effect(effect)
            elif self.supported_color_modes is not None:
                if hs_color is not None and ColorMode.HS in self.supported_color_modes:
                    await self._set_hs_color(hs_color, transition)
                elif (
                    xy_color is not None and ColorMode.XY in self.supported_color_modes
                ):
                    await self._set_xy_color(xy_color, transition)
                elif (
                    color_temp_kelvin is not None
                    and ColorMode.COLOR_TEMP in self.supported_color_modes
                ):
                    await self._set_color_temp(color_temp_kelvin, transition)

            if brightness is not None and self._supports_brightness:
                await self._set_brightness(brightness, transition)
            else:
                await self.send_device_command(
                    clusters.OnOff.Commands.On(),
                )
        except HomeAssistantError:
            # Keep the cached value for the next try, unless a newer one was
            # cached in the meantime.
            if self._off_brightness is None:
                self._off_brightness = off_brightness
            raise

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn light off."""
        transition = kwargs.get(LightServiceArgument.TRANSITION, 0)
        if self._transitions_disabled:
            transition = 0

        # Only fade while the light is on, otherwise we would move a light that
        # is already off to the minimum level and lose its brightness.
        if transition > 0 and self._supports_brightness and self._attr_is_on:
            # Per the Matter spec, moving to the minimum level turns the
            # light off, so this fades the light down and then turns it off.
            min_level = (
                self.get_matter_attribute_value(
                    clusters.LevelControl.Attributes.MinLevel
                )
                or 1
            )
            # Remember the brightness so the next plain turn_on can restore it
            # instead of coming back at the minimum level we faded down to.
            # A brightness of 0 is the minimum level, which would leave the
            # light off on the next turn_on, so don't cache it. Keep an existing
            # value, as the light reports intermediate levels while it fades.
            cached = self._off_brightness is None and bool(self._attr_brightness)
            if cached:
                self._off_brightness = self._attr_brightness
            try:
                await self.send_device_command(
                    clusters.LevelControl.Commands.MoveToLevelWithOnOff(
                        level=min_level,
                        # transition in matter is measured in tenths of a second
                        transitionTime=int(transition * 10),
                    )
                )
            except HomeAssistantError:
                # The light didn't fade, so drop the value we just cached.
                if cached:
                    self._off_brightness = None
                raise
            return

        await self.send_device_command(
            clusters.OnOff.Commands.Off(),
        )

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        if self._attr_supported_color_modes is None:
            # work out what (color)features are supported
            supported_color_modes = {ColorMode.ONOFF}
            # brightness support
            if self._entity_info.endpoint.has_attribute(
                None, clusters.LevelControl.Attributes.CurrentLevel
            ) and self._entity_info.endpoint.device_types != {device_types.OnOffLight}:
                # We need to filter out the OnOffLight device type here because
                # that can have an optional LevelControl cluster present
                # which we should ignore.
                supported_color_modes.add(ColorMode.BRIGHTNESS)
                self._supports_brightness = True
            # colormode(s)
            if self._entity_info.endpoint.has_attribute(
                None, clusters.ColorControl.Attributes.ColorMode
            ) and self._entity_info.endpoint.has_attribute(
                None, clusters.ColorControl.Attributes.ColorCapabilities
            ):
                capabilities = self.get_matter_attribute_value(
                    clusters.ColorControl.Attributes.ColorCapabilities
                )

                assert capabilities is not None

                color_caps = clusters.ColorControl.Bitmaps.ColorCapabilitiesBitmap
                if capabilities & color_caps.kHueSaturation:
                    supported_color_modes.add(ColorMode.HS)
                    self._supports_color = True

                if capabilities & color_caps.kXy:
                    supported_color_modes.add(ColorMode.XY)
                    self._supports_color = True

                if capabilities & color_caps.kColorTemperature:
                    supported_color_modes.add(ColorMode.COLOR_TEMP)
                    self._supports_color_temperature = True
                    min_mireds = self.get_matter_attribute_value(
                        clusters.ColorControl.Attributes.ColorTempPhysicalMinMireds
                    )
                    if min_mireds > 0:
                        self._attr_max_color_temp_kelvin = (
                            color_util.color_temperature_mired_to_kelvin(min_mireds)
                        )
                    max_mireds = self.get_matter_attribute_value(
                        clusters.ColorControl.Attributes.ColorTempPhysicalMaxMireds
                    )
                    if max_mireds > 0:
                        self._attr_min_color_temp_kelvin = (
                            color_util.color_temperature_mired_to_kelvin(max_mireds)
                        )

            supported_color_modes = filter_supported_color_modes(supported_color_modes)
            self._attr_supported_color_modes = supported_color_modes
            self._check_transition_blocklist()
            # flag support for transition as soon as we support
            # setting brightness and/or color
            if (
                supported_color_modes != {ColorMode.ONOFF}
                and not self._transitions_disabled
            ):
                self._attr_supported_features |= LightEntityFeature.TRANSITION

            if self._entity_info.endpoint.has_attribute(
                None, custom_clusters.AqaraLightingCluster.Attributes.CurrentEffectID
            ):
                self._supports_aqara_effects = True
                self._attr_supported_features |= LightEntityFeature.EFFECT

            LOGGER.debug(
                "Supported color modes: %s for %s",
                self._attr_supported_color_modes,
                self.entity_id,
            )

        # set current values
        previously_on = self._attr_is_on
        self._attr_is_on = self.get_matter_attribute_value(
            clusters.OnOff.Attributes.OnOff
        )
        if self._attr_is_on and not previously_on:
            # The light was turned on (possibly by another fabric), so any cached
            # brightness from a previous "off with transition" is no longer valid.
            self._off_brightness = None

        if self._supports_brightness:
            previous_brightness = self._attr_brightness
            self._attr_brightness = self._get_brightness()
            if (
                self._off_brightness is not None
                and previous_brightness is not None
                and self._attr_brightness is not None
                and self._attr_brightness > previous_brightness
            ):
                # Our fade only lowers the level, so another controller changed
                # it and the cached brightness is no longer valid.
                self._off_brightness = None

        if self._supports_color_temperature:
            # a device without a usable value has no color temperature to
            # report, rather than the one it gave us last time
            color_temperature = self._get_color_temperature()
            self._attr_color_temp_kelvin = (
                color_util.color_temperature_mired_to_kelvin(color_temperature)
                if color_temperature
                else None
            )

        if self._supports_color:
            self._attr_color_mode = color_mode = self._get_color_mode()
            if (
                ColorMode.HS in self._attr_supported_color_modes
                and color_mode == ColorMode.HS
            ):
                self._attr_hs_color = self._get_hs_color()
            elif (
                ColorMode.XY in self._attr_supported_color_modes
                and color_mode == ColorMode.XY
            ):
                self._attr_xy_color = self._get_xy_color()
        elif self._supports_color_temperature:
            self._attr_color_mode = ColorMode.COLOR_TEMP
        elif self._supports_brightness:
            self._attr_color_mode = ColorMode.BRIGHTNESS
        else:
            self._attr_color_mode = ColorMode.ONOFF

        if self._supports_aqara_effects:
            self._update_aqara_effects()

    def _update_aqara_effects(self) -> None:
        """Update Aqara lighting effects."""
        effects_by_id: dict[int, str] = {}
        effect_name_to_id: dict[str, int] = {}

        def _register_effect(effect_id: int, name: str) -> None:
            if effect_id in effects_by_id:
                return
            exposed_name = name
            if exposed_name in effect_name_to_id or exposed_name == EFFECT_OFF:
                exposed_name = f"{name} ({effect_id})"
                suffix = 2
                while exposed_name in effect_name_to_id:
                    exposed_name = f"{name} ({effect_id}, {suffix})"
                    suffix += 1
            effects_by_id[effect_id] = exposed_name
            effect_name_to_id[exposed_name] = effect_id

        built_in_effects: (
            list[custom_clusters.AqaraLightingCluster.Structs.AqaraBuiltInEffectStruct]
            | None
        ) = self.get_matter_attribute_value(
            custom_clusters.AqaraLightingCluster.Attributes.BuiltInEffects
        )
        if built_in_effects:
            for built_in_effect in sorted(
                built_in_effects, key=lambda effect: effect.effectID
            ):
                if (
                    name := AQARA_LIGHTING_EFFECTS.get(
                        built_in_effect.builtInEffectLabelID
                    )
                ) is not None:
                    _register_effect(built_in_effect.effectID, name)
        user_defined_effects: (
            list[
                custom_clusters.AqaraLightingCluster.Structs.AqaraUserDefinedEffectStruct
            ]
            | None
        ) = self.get_matter_attribute_value(
            custom_clusters.AqaraLightingCluster.Attributes.UserDefinedEffects
        )
        if user_defined_effects:
            for user_effect in sorted(
                user_defined_effects, key=lambda effect: effect.effectID
            ):
                if user_effect.effectName:
                    _register_effect(user_effect.effectID, user_effect.effectName)
        self._aqara_effect_name_to_id = effect_name_to_id
        self._attr_effect_list = list(effect_name_to_id)
        effect_id = self.get_matter_attribute_value(
            custom_clusters.AqaraLightingCluster.Attributes.CurrentEffectID
        )
        self._attr_effect = (
            effects_by_id.get(effect_id) if effect_id is not None else EFFECT_OFF
        )

    def _check_transition_blocklist(self) -> None:
        """Check if this device is reported to have non working transitions."""
        device_info = self._endpoint.device_info
        if device_info is None or isinstance(
            device_info, clusters.BridgedDeviceBasicInformation
        ):
            return
        if (
            device_info.vendorID,
            device_info.productID,
            device_info.hardwareVersionString,
            device_info.softwareVersionString,
        ) in TRANSITION_BLOCKLIST:
            self._transitions_disabled = True
            LOGGER.warning(
                "Detected a device that has been reported to have firmware issues "
                "with light transitions. Transitions will be disabled for this "
                "light: %s %s (vendor_id: %s, product_id: %s, hw: %s, sw: %s)",
                device_info.vendorName,
                device_info.productName,
                device_info.vendorID,
                device_info.productID,
                device_info.hardwareVersionString,
                device_info.softwareVersionString,
            )


# Discovery schema(s) to map Matter Attributes to HA entities
DISCOVERY_SCHEMAS = [
    MatterDiscoverySchema(
        platform=Platform.LIGHT,
        entity_description=MatterLightEntityDescription(
            key="MatterLight",
            name=None,
        ),
        entity_class=MatterLight,
        required_attributes=(clusters.OnOff.Attributes.OnOff,),
        optional_attributes=(
            clusters.LevelControl.Attributes.CurrentLevel,
            clusters.ColorControl.Attributes.ColorMode,
            clusters.ColorControl.Attributes.CurrentHue,
            clusters.ColorControl.Attributes.CurrentSaturation,
            clusters.ColorControl.Attributes.CurrentX,
            clusters.ColorControl.Attributes.CurrentY,
            clusters.ColorControl.Attributes.ColorTemperatureMireds,
            custom_clusters.AqaraLightingCluster.Attributes.BuiltInEffects,
            custom_clusters.AqaraLightingCluster.Attributes.CurrentEffectID,
            custom_clusters.AqaraLightingCluster.Attributes.UserDefinedEffects,
        ),
        device_type=(
            device_types.ColorTemperatureLight,
            device_types.DimmableLight,
            device_types.DimmablePlugInUnit,
            device_types.MountedDimmableLoadControl,
            device_types.ExtendedColorLight,
            device_types.OnOffLight,
            device_types.DimmerSwitch,
            device_types.ColorDimmerSwitch,
        ),
    ),
    # Additional schema to match (HS Color) lights with incorrect/missing device type
    MatterDiscoverySchema(
        platform=Platform.LIGHT,
        entity_description=MatterLightEntityDescription(
            key="MatterHSColorLightFallback",
            name=None,
        ),
        entity_class=MatterLight,
        required_attributes=(
            clusters.OnOff.Attributes.OnOff,
            clusters.ColorControl.Attributes.CurrentHue,
            clusters.ColorControl.Attributes.CurrentSaturation,
        ),
        optional_attributes=(
            clusters.LevelControl.Attributes.CurrentLevel,
            clusters.ColorControl.Attributes.ColorTemperatureMireds,
            clusters.ColorControl.Attributes.ColorMode,
            clusters.ColorControl.Attributes.CurrentX,
            clusters.ColorControl.Attributes.CurrentY,
        ),
    ),
    # Additional schema to match (XY Color) lights with incorrect/missing device type
    MatterDiscoverySchema(
        platform=Platform.LIGHT,
        entity_description=MatterLightEntityDescription(
            key="MatterXYColorLightFallback",
            name=None,
        ),
        entity_class=MatterLight,
        required_attributes=(
            clusters.OnOff.Attributes.OnOff,
            clusters.ColorControl.Attributes.CurrentX,
            clusters.ColorControl.Attributes.CurrentY,
        ),
        optional_attributes=(
            clusters.LevelControl.Attributes.CurrentLevel,
            clusters.ColorControl.Attributes.ColorTemperatureMireds,
            clusters.ColorControl.Attributes.ColorMode,
            clusters.ColorControl.Attributes.CurrentHue,
            clusters.ColorControl.Attributes.CurrentSaturation,
        ),
    ),
    # Additional schema to match (color temperature) lights
    # with incorrect/missing device type
    MatterDiscoverySchema(
        platform=Platform.LIGHT,
        entity_description=MatterLightEntityDescription(
            key="MatterColorTemperatureLightFallback",
            name=None,
        ),
        entity_class=MatterLight,
        required_attributes=(
            clusters.OnOff.Attributes.OnOff,
            clusters.LevelControl.Attributes.CurrentLevel,
            clusters.ColorControl.Attributes.ColorTemperatureMireds,
        ),
        optional_attributes=(clusters.ColorControl.Attributes.ColorMode,),
    ),
]
