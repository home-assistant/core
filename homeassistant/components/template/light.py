"""Support for Template lights."""

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
from functools import partial
import logging
from typing import TYPE_CHECKING, Any, Self, override

import probatio

from homeassistant.components.light import (
    DEFAULT_MAX_KELVIN,
    DEFAULT_MIN_KELVIN,
    DOMAIN as LIGHT_DOMAIN,
    ENTITY_ID_FORMAT,
    ColorMode,
    LightEntity,
    LightEntityCapabilityAttribute,
    LightEntityFeature,
    LightEntityStateAttribute,
    LightServiceArgument,
    filter_supported_color_modes,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_EFFECT,
    CONF_HS,
    CONF_NAME,
    CONF_RGB,
    CONF_STATE,
    CONF_XY,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType, Undefined
from homeassistant.util import color as color_util

from . import validators as tcv
from .const import (
    DEFAULT_NAMES,
    DOMAIN,
    LIGHT_DEPRECATED_OPTIONS,
    LIGHT_REQUIRED_ACTIONS_OPTIONS,
)
from .coordinator import TriggerUpdateCoordinator
from .entity import AbstractTemplateEntity
from .helpers import (
    async_setup_template_entry,
    async_setup_template_platform,
    async_setup_template_preview,
)
from .repairs import format_deprecated_options
from .schemas import (
    TEMPLATE_ENTITY_COMMON_CONFIG_ENTRY_SCHEMA,
    TEMPLATE_ENTITY_OPTIMISTIC_SCHEMA,
    make_template_entity_common_schema,
)
from .template_entity import TemplateEntity
from .trigger_entity import TriggerEntity

_LOGGER = logging.getLogger(__name__)

# Legacy
ATTR_COLOR_TEMP = "color_temp"

CONF_HS_ACTION = "set_hs"
CONF_RGB_ACTION = "set_rgb"
CONF_RGBW = "rgbw"
CONF_RGBW_ACTION = "set_rgbw"
CONF_RGBWW = "rgbww"
CONF_RGBWW_ACTION = "set_rgbww"
CONF_EFFECT_ACTION = "set_effect"
CONF_EFFECT_LIST = "effect_list"
CONF_LEVEL = "level"
CONF_LEVEL_ACTION = "set_level"
CONF_MAX_KELVIN = "max_kelvin"
CONF_MAX_MIREDS = "max_mireds"
CONF_MIN_KELVIN = "min_kelvin"
CONF_MIN_MIREDS = "min_mireds"
CONF_OFF_ACTION = "turn_off"
CONF_ON_ACTION = "turn_on"
CONF_SUPPORTS_TRANSITION = "supports_transition"
CONF_TEMPERATURE_ACTION = "set_temperature"
CONF_TEMPERATURE = "temperature"
CONF_TEMPERATURE_KELVIN = "temperature_kelvin"
CONF_XY_ACTION = "set_xy"

DEPRECATED_TEMPERATURE_ISSUE_ID = "deprecated_light_temperature"
DEPRECATED_HELPER_MISSING_ACTIONS_ISSUE_ID = "deprecated_light_helper_missing_actions"

# Above this, the mireds convert to 0 kelvin
MAX_MIREDS = 1_000_000


DEFAULT_NAME = DEFAULT_NAMES[Platform.LIGHT]

SCRIPT_FIELDS = (
    CONF_EFFECT_ACTION,
    CONF_HS_ACTION,
    CONF_LEVEL_ACTION,
    CONF_OFF_ACTION,
    CONF_ON_ACTION,
    CONF_RGB_ACTION,
    CONF_RGBW_ACTION,
    CONF_RGBWW_ACTION,
    CONF_TEMPERATURE_ACTION,
    CONF_XY_ACTION,
)

LIGHT_COMMON_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_EFFECT_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(CONF_EFFECT_LIST): cv.template,
        probatio.Optional(CONF_EFFECT): cv.template,
        probatio.Optional(CONF_HS_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(CONF_HS): cv.template,
        probatio.Optional(CONF_LEVEL_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(CONF_LEVEL): cv.template,
        probatio.Optional(CONF_MAX_KELVIN): cv.template,
        probatio.Optional(CONF_MAX_MIREDS): cv.template,
        probatio.Optional(CONF_MIN_KELVIN): cv.template,
        probatio.Optional(CONF_MIN_MIREDS): cv.template,
        probatio.Required(CONF_OFF_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Required(CONF_ON_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(CONF_RGB_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(CONF_RGB): cv.template,
        probatio.Optional(CONF_RGBW_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(CONF_RGBW): cv.template,
        probatio.Optional(CONF_RGBWW_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(CONF_RGBWW): cv.template,
        probatio.Optional(CONF_STATE): cv.template,
        probatio.Optional(CONF_SUPPORTS_TRANSITION): cv.template,
        probatio.Optional(CONF_TEMPERATURE_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(CONF_TEMPERATURE): cv.template,
        probatio.Optional(CONF_TEMPERATURE_KELVIN): cv.template,
        probatio.Optional(CONF_XY): cv.template,
        probatio.Optional(CONF_XY_ACTION): cv.SCRIPT_SCHEMA,
    }
)


def _validate_color_temp_range(config: dict[str, Any]) -> dict[str, Any]:
    """Validate that the color temperature range is not set in mireds and kelvin."""
    if any(option in config for option in (CONF_MIN_MIREDS, CONF_MAX_MIREDS)) and any(
        option in config for option in (CONF_MIN_KELVIN, CONF_MAX_KELVIN)
    ):
        raise probatio.Invalid(
            f"'{CONF_MIN_KELVIN}' and '{CONF_MAX_KELVIN}' cannot be used together with"
            f" '{CONF_MIN_MIREDS}' or '{CONF_MAX_MIREDS}'"
        )
    return config


_LIGHT_VALIDATION = (
    tcv.inclusive_group("effect", CONF_EFFECT, CONF_EFFECT_LIST, CONF_EFFECT_ACTION),
    _validate_color_temp_range,
)

_BLOCKED_ATTRIBUTES = tcv.BlockedTemplateAttributes(
    attributes=(LightEntityCapabilityAttribute, LightEntityStateAttribute),
)

LIGHT_YAML_SCHEMA = probatio.All(
    LIGHT_COMMON_SCHEMA.extend(TEMPLATE_ENTITY_OPTIMISTIC_SCHEMA).extend(
        make_template_entity_common_schema(
            LIGHT_DOMAIN, DEFAULT_NAME, _BLOCKED_ATTRIBUTES
        ).schema
    ),
    *_LIGHT_VALIDATION,
)

LIGHT_CONFIG_ENTRY_SCHEMA = probatio.All(
    LIGHT_COMMON_SCHEMA.extend(TEMPLATE_ENTITY_COMMON_CONFIG_ENTRY_SCHEMA.schema),
    *_LIGHT_VALIDATION,
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the template lights."""
    await async_setup_template_platform(
        hass,
        LIGHT_DOMAIN,
        config,
        StateLightEntity,
        TriggerLightEntity,
        async_add_entities,
        discovery_info,
        script_options=SCRIPT_FIELDS,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Initialize config entry."""
    issue_id = f"{DEPRECATED_TEMPERATURE_ISSUE_ID}_{config_entry.entry_id}"
    if CONF_TEMPERATURE in config_entry.options:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            breaks_in_ha_version=LIGHT_DEPRECATED_OPTIONS.breaks_in_ha_version,
            config_entry_id=config_entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=DEPRECATED_TEMPERATURE_ISSUE_ID,
            translation_placeholders={
                "name": config_entry.title,
                "breaks_in_ha_version": LIGHT_DEPRECATED_OPTIONS.breaks_in_ha_version,
            },
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)

    issue_id = f"{DEPRECATED_HELPER_MISSING_ACTIONS_ISSUE_ID}_{config_entry.entry_id}"
    if missing := LIGHT_REQUIRED_ACTIONS_OPTIONS.deprecated_options(
        config_entry.options
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            breaks_in_ha_version=LIGHT_REQUIRED_ACTIONS_OPTIONS.breaks_in_ha_version,
            config_entry_id=config_entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=DEPRECATED_HELPER_MISSING_ACTIONS_ISSUE_ID,
            translation_placeholders={
                "name": config_entry.title,
                "breaks_in_ha_version": (
                    LIGHT_REQUIRED_ACTIONS_OPTIONS.breaks_in_ha_version
                ),
                "options": format_deprecated_options(
                    hass, LIGHT_REQUIRED_ACTIONS_OPTIONS, missing, {}
                ),
            },
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)

    await async_setup_template_entry(
        hass,
        config_entry,
        async_add_entities,
        StateLightEntity,
        LIGHT_CONFIG_ENTRY_SCHEMA,
        True,
        script_options=SCRIPT_FIELDS,
    )


@callback
def async_create_preview_light(
    hass: HomeAssistant, name: str, config: dict[str, Any]
) -> StateLightEntity:
    """Create a preview."""
    return async_setup_template_preview(
        hass,
        name,
        config,
        StateLightEntity,
        LIGHT_CONFIG_ENTRY_SCHEMA,
        True,
    )


def _effective_color_temp_range(
    min_kelvin: int | None, max_kelvin: int | None
) -> tuple[int, int]:
    """Return the color temperature range, the default range when inverted."""
    if min_kelvin is None or max_kelvin is None or min_kelvin > max_kelvin:
        return DEFAULT_MIN_KELVIN, DEFAULT_MAX_KELVIN
    return min_kelvin, max_kelvin


def _string_to_list(result: str) -> list[float]:
    for char in "()[] ":
        result = result.replace(char, "")
    return [float(v) for v in result.split(",")]


def two_color_list(
    entity: AbstractTemplateLight,
    option: str,
    option_one: str,
    min_1: int,
    max_1: int,
    option_two: str,
    min_2: int,
    max_2: int,
) -> Callable[[Any], list[int | float] | None]:
    """Convert the result to a list of 2 numbers that represent a color."""

    option_range = f"({min_1}-{max_1}, {min_2}-{max_2})"

    def convert(result: Any) -> list[int | float] | None:
        if tcv.check_result_for_none(result):
            return None

        if isinstance(result, str):
            with contextlib.suppress(ValueError):
                result = _string_to_list(result)

        if (
            isinstance(result, (list, tuple))
            and len(result) == 2
            and all(isinstance(value, (int, float)) for value in result)
        ):
            one, two = result
            if not (min_1 <= one <= max_1) or not (min_2 <= two <= max_2):
                tcv.log_validation_result_error(
                    entity,
                    option,
                    result,
                    (
                        f"expected {option_one} value between {min_1} and {max_1} and "
                        f"{option_two} value between {min_2} and {max_2}: {option_range}"
                    ),
                )
                return None

            return list(result)

        tcv.log_validation_result_error(
            entity,
            option,
            result,
            f"expected a list of numbers: {option_range}",
        )
        return None

    return convert


def rgb_color_list(
    entity: AbstractTemplateLight, attribute: str, length: int
) -> Callable[[Any], list[int] | None]:
    """Convert the result to a list of numbers that represent a color."""
    example = "[" + ", ".join(("0-255",) * length) + "]"
    message = f"expected a list of {length} numbers between 0 and 255: {example}"

    def convert(result: Any) -> list[int] | None:
        if tcv.check_result_for_none(result):
            return None

        if isinstance(result, str):
            with contextlib.suppress(ValueError):
                result = _string_to_list(result)

        if (
            isinstance(result, (list, tuple))
            and len(result) == length
            and all(isinstance(value, (int, float)) for value in result)
        ):
            # Ensure the result are numbers between 0 and 255.
            if all(0 <= value <= 255 for value in result):
                return list(result)

        tcv.log_validation_result_error(entity, attribute, result, message)
        return None

    return convert


@dataclass(kw_only=True)
class LightExtraStoredData(ExtraStoredData):
    """Object to hold extra stored data."""

    is_on: bool | None
    brightness: int | None
    color_mode: ColorMode | None
    color_temp_kelvin: int | None
    effect_list: list[str] | None
    effect: str | None
    hs_color: tuple[float, float] | None
    max_color_temp_kelvin: int
    min_color_temp_kelvin: int
    rgb_color: tuple[int, int, int] | None
    rgbw_color: tuple[int, int, int, int] | None
    rgbww_color: tuple[int, int, int, int, int] | None
    supported_color_modes: set[ColorMode] | None
    xy_color: tuple[float, float] | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return {
            "is_on": self.is_on,
            "brightness": self.brightness,
            "color_mode": self.color_mode.value if self.color_mode else None,
            "color_temp_kelvin": self.color_temp_kelvin,
            "effect_list": self.effect_list,
            "effect": self.effect,
            "hs_color": self.hs_color,
            "max_color_temp_kelvin": self.max_color_temp_kelvin,
            "min_color_temp_kelvin": self.min_color_temp_kelvin,
            "rgb_color": self.rgb_color,
            "rgbw_color": self.rgbw_color,
            "rgbww_color": self.rgbww_color,
            "supported_color_modes": (
                [mode.value for mode in self.supported_color_modes]
                if self.supported_color_modes
                else None
            ),
            "xy_color": self.xy_color,
        }

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize a stored state from a dict."""

        try:
            color_mode: ColorMode | None = None
            if _color_mode := restored["color_mode"]:
                color_mode = ColorMode(_color_mode)

            supported_color_modes: set[ColorMode] | None = None
            if _supported_color_modes := restored["supported_color_modes"]:
                supported_color_modes = {
                    ColorMode(item) for item in _supported_color_modes
                }

            return cls(
                is_on=restored["is_on"],
                brightness=restored["brightness"],
                color_mode=color_mode,
                color_temp_kelvin=restored["color_temp_kelvin"],
                effect_list=restored["effect_list"],
                effect=restored["effect"],
                hs_color=restored["hs_color"],
                max_color_temp_kelvin=restored["max_color_temp_kelvin"],
                min_color_temp_kelvin=restored["min_color_temp_kelvin"],
                rgb_color=restored["rgb_color"],
                rgbw_color=restored["rgbw_color"],
                rgbww_color=restored["rgbww_color"],
                supported_color_modes=supported_color_modes,
                xy_color=restored["xy_color"],
            )
        except KeyError, ValueError:
            return None


class AbstractTemplateLight(AbstractTemplateEntity, LightEntity, RestoreEntity):
    """Representation of a template lights features."""

    _entity_id_format = ENTITY_ID_FORMAT
    _optimistic_entity = True
    _attr_max_color_temp_kelvin = DEFAULT_MAX_KELVIN
    _attr_min_color_temp_kelvin = DEFAULT_MIN_KELVIN
    _state_option = CONF_STATE
    _restore_state_extra_data = LightExtraStoredData
    _restore_state_properties = ("_attr_is_on",)
    _blocked_attributes = _BLOCKED_ATTRIBUTES

    # The super init is not called because TemplateEntity
    # and TriggerEntity will call
    # AbstractTemplateEntity.__init__. This ensures that
    # the __init__ on AbstractTemplateEntity is not
    # called twice.
    def __init__(  # pylint: disable=super-init-not-called
        self, name: str, config: dict[str, Any]
    ) -> None:
        """Initialize the features."""

        # Setup state and brightness
        self.setup_state_template("_attr_is_on", tcv.boolean(self, CONF_STATE))
        self.setup_template(
            CONF_LEVEL,
            "_attr_brightness",
            tcv.number(self, CONF_LEVEL, 0, 255, int),
        )
        self.add_assumed_attribute("_attr_brightness", CONF_LEVEL, CONF_LEVEL_ACTION)

        # Min/Max temperature templates, set up first to validate the temperature
        self.setup_template(
            CONF_MAX_MIREDS,
            "_attr_min_color_temp_kelvin",
            tcv.number(self, CONF_MAX_MIREDS, 1, MAX_MIREDS),
            partial(
                self._update_min_kelvin,
                convert=color_util.color_temperature_mired_to_kelvin,
            ),
            none_on_template_error=False,
        )
        self.setup_template(
            CONF_MIN_MIREDS,
            "_attr_max_color_temp_kelvin",
            tcv.number(self, CONF_MIN_MIREDS, 1, MAX_MIREDS),
            partial(
                self._update_max_kelvin,
                convert=color_util.color_temperature_mired_to_kelvin,
            ),
            none_on_template_error=False,
        )
        self.setup_template(
            CONF_MIN_KELVIN,
            "_attr_min_color_temp_kelvin",
            tcv.number(self, CONF_MIN_KELVIN, 1, None, int),
            self._update_min_kelvin,
            none_on_template_error=False,
        )
        self.setup_template(
            CONF_MAX_KELVIN,
            "_attr_max_color_temp_kelvin",
            tcv.number(self, CONF_MAX_KELVIN, 1, None, int),
            self._update_max_kelvin,
            none_on_template_error=False,
        )

        # Setup Color temperature, temperature_kelvin takes precedence over the
        # deprecated temperature option
        self._temperature_option = CONF_TEMPERATURE_KELVIN
        self._temperature_validator = self._validate_temperature_kelvin
        if CONF_TEMPERATURE in config and CONF_TEMPERATURE_KELVIN not in config:
            self._temperature_option = CONF_TEMPERATURE
            self._temperature_validator = self._validate_temperature
        # The raw result is cached to revalidate it when the min/max range changes
        self._rendered_temperature: Any = Undefined
        self._range_before_render: tuple[int, int] | None = None
        self.setup_template(
            self._temperature_option,
            "_attr_color_temp_kelvin",
            on_update=self._update_temperature,
            none_on_template_error=False,
        )
        self.add_assumed_attribute(
            "_attr_color_temp_kelvin",
            self._temperature_option,
            CONF_TEMPERATURE_ACTION,
        )

        # Setup Hue Saturation
        self.setup_template(
            CONF_HS,
            "_attr_hs_color",
            two_color_list(self, CONF_HS, "a hue", 0, 360, "a saturation", 0, 100),
            self._update_color("_attr_hs_color", ColorMode.HS),
            render_complex=True,
        )
        self.add_assumed_attribute("_attr_hs_color", CONF_HS, CONF_HS_ACTION)

        # Setup RGB Colors
        for option, attribute, length, colormode, action in (
            (CONF_RGB, "_attr_rgb_color", 3, ColorMode.RGB, CONF_RGB_ACTION),
            (CONF_RGBW, "_attr_rgbw_color", 4, ColorMode.RGBW, CONF_RGBW_ACTION),
            (CONF_RGBWW, "_attr_rgbww_color", 5, ColorMode.RGBWW, CONF_RGBWW_ACTION),
        ):
            self.setup_template(
                option,
                attribute,
                rgb_color_list(self, option, length),
                self._update_color(attribute, colormode),
                render_complex=True,
            )
            self.add_assumed_attribute(attribute, option, action)

        # Setup XY Color
        self.setup_template(
            CONF_XY,
            "_attr_xy_color",
            two_color_list(self, CONF_XY, "an x", 0, 1, "a y", 0, 1),
            self._update_color("_attr_xy_color", ColorMode.XY),
            render_complex=True,
        )
        self.add_assumed_attribute("_attr_xy_color", CONF_XY, CONF_XY_ACTION)

        # Setup Effect templates
        self.setup_template(
            CONF_EFFECT_LIST,
            "_attr_effect_list",
            tcv.list_of_strings(self, CONF_EFFECT_LIST, none_on_empty=True),
            render_complex=True,
        )
        self.setup_template(
            CONF_EFFECT,
            "_attr_effect",
            tcv.item_in_list(
                self,
                "_attr_effect",
                "_attr_effect_list",
                CONF_EFFECT_LIST,
                stringify_result=True,
            ),
        )
        self.add_assumed_attribute("_attr_effect", CONF_EFFECT, CONF_EFFECT_ACTION)

        # Transition
        self.setup_template(
            CONF_SUPPORTS_TRANSITION,
            "_supports_transition_template",
            tcv.boolean(self, CONF_SUPPORTS_TRANSITION),
            self._update_supports_transition,
        )

        # Stored values for template attributes
        self._supports_transition = False
        self._inverted_color_temp_range = False

        color_modes = {ColorMode.ONOFF}
        for action_id, color_mode in (
            (CONF_ON_ACTION, None),
            (CONF_OFF_ACTION, None),
            (CONF_EFFECT_ACTION, None),
            (CONF_TEMPERATURE_ACTION, ColorMode.COLOR_TEMP),
            (CONF_LEVEL_ACTION, ColorMode.BRIGHTNESS),
            (CONF_HS_ACTION, ColorMode.HS),
            (CONF_RGB_ACTION, ColorMode.RGB),
            (CONF_RGBW_ACTION, ColorMode.RGBW),
            (CONF_RGBWW_ACTION, ColorMode.RGBWW),
            (CONF_XY_ACTION, ColorMode.XY),
        ):
            if (action_config := config.get(action_id)) is not None:
                self.add_script(action_id, action_config, name, DOMAIN)
                if color_mode:
                    color_modes.add(color_mode)

        self._attr_supported_color_modes = filter_supported_color_modes(color_modes)
        if len(self._attr_supported_color_modes) > 1:
            self._attr_color_mode = ColorMode.UNKNOWN
        if len(self._attr_supported_color_modes) == 1:
            self._attr_color_mode = next(iter(self._attr_supported_color_modes))

        self._attr_supported_features = LightEntityFeature(0)
        if self._action_scripts.get(CONF_EFFECT_ACTION):
            self._attr_supported_features |= LightEntityFeature.EFFECT
        if self._supports_transition is True:
            self._attr_supported_features |= LightEntityFeature.TRANSITION

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        script_id, script_params = self.get_registered_script(**kwargs)
        await self.async_run_script(
            self._action_scripts[script_id],
            run_variables=script_params,
            context=self._context,
        )
        optimistic_set = self.set_optimistic_attributes(**kwargs)

        if optimistic_set:
            self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        off_script = self._action_scripts[CONF_OFF_ACTION]
        if (
            LightServiceArgument.TRANSITION in kwargs
            and self._supports_transition is True
        ):
            await self.async_run_script(
                off_script,
                run_variables={"transition": kwargs[LightServiceArgument.TRANSITION]},
                context=self._context,
            )
        else:
            await self.async_run_script(off_script, context=self._context)
        if self._attr_assumed_state:
            self._attr_is_on = False
            self.async_write_ha_state()

    def set_optimistic_attributes(self, **kwargs) -> bool:
        """Update attributes which should be set optimistically.

        Returns True if any attribute was updated.
        """
        optimistic_set = False
        if self._attr_assumed_state:
            self._attr_is_on = True
            optimistic_set = True

        if LightServiceArgument.BRIGHTNESS in kwargs and self.update_assumed_attribute(
            CONF_LEVEL, kwargs[LightServiceArgument.BRIGHTNESS]
        ):
            optimistic_set = True

        for option, attr, color_mode, validator in (
            (
                self._temperature_option,
                LightServiceArgument.COLOR_TEMP_KELVIN,
                ColorMode.COLOR_TEMP,
                None,
            ),
            (
                self._temperature_option,
                ATTR_COLOR_TEMP,
                ColorMode.COLOR_TEMP,
                color_util.color_temperature_mired_to_kelvin,
            ),
            (CONF_HS, LightServiceArgument.HS_COLOR, ColorMode.HS, None),
            (CONF_RGB, LightServiceArgument.RGB_COLOR, ColorMode.RGB, None),
            (CONF_RGBW, LightServiceArgument.RGBW_COLOR, ColorMode.RGBW, None),
            (CONF_RGBWW, LightServiceArgument.RGBWW_COLOR, ColorMode.RGBWW, None),
            (CONF_XY, LightServiceArgument.XY_COLOR, ColorMode.XY, None),
        ):
            if attr in kwargs and self._update_assumed_color(
                option,
                validator(kwargs[attr]) if validator else kwargs[attr],
                color_mode,
            ):
                optimistic_set = True

        if (
            LightServiceArgument.EFFECT in kwargs
            and self._attr_effect_list is not None
            and (effect := kwargs[LightServiceArgument.EFFECT])
            in self._attr_effect_list
            and self.update_assumed_attribute(CONF_EFFECT, effect)
        ):
            optimistic_set = True

        if optimistic_set and not self._attr_assumed_state:
            # If we are optmistically setting color or level but the state template
            # has not rendered, optimisically set the state to 'on'.
            self._attr_is_on = True

        return optimistic_set

    def _update_assumed_color(
        self, option: str, value: Any, color_mode: ColorMode
    ) -> bool:
        if updated := self.update_assumed_attribute(option, value):
            self._attr_color_mode = color_mode

            for _option in (
                self._temperature_option,
                CONF_HS,
                CONF_RGB,
                CONF_RGBW,
                CONF_RGBWW,
                CONF_XY,
            ):
                if _option == option:
                    continue

                if (assumed_attr := self._assumed_attributes.get(_option)) is not None:
                    setattr(self, assumed_attr, None)

        return updated

    def get_registered_script(self, **kwargs) -> tuple[str, dict]:
        """Get registered script for turn_on."""
        common_params = {}

        if LightServiceArgument.BRIGHTNESS in kwargs:
            brightness = kwargs[LightServiceArgument.BRIGHTNESS]
            common_params["brightness"] = brightness
            common_params["brightness_pct"] = round(brightness / 255 * 100)

        if (
            LightServiceArgument.TRANSITION in kwargs
            and self._supports_transition is True
        ):
            common_params["transition"] = kwargs[LightServiceArgument.TRANSITION]

        if (
            LightServiceArgument.COLOR_TEMP_KELVIN in kwargs
            and (script := CONF_TEMPERATURE_ACTION) in self._action_scripts
        ):
            kelvin = kwargs[LightServiceArgument.COLOR_TEMP_KELVIN]
            common_params[LightServiceArgument.COLOR_TEMP_KELVIN] = kelvin
            common_params[ATTR_COLOR_TEMP] = (
                color_util.color_temperature_kelvin_to_mired(kelvin)
            )

            return (script, common_params)

        if (
            LightServiceArgument.EFFECT in kwargs
            and (script := CONF_EFFECT_ACTION) in self._action_scripts
        ):
            assert self._attr_effect_list is not None
            effect = kwargs[LightServiceArgument.EFFECT]
            if (
                self._attr_effect_list is not None
                and effect not in self._attr_effect_list
            ):
                _LOGGER.error(
                    "Received invalid effect: %s for entity %s. Expected one of: %s",
                    effect,
                    self.entity_id,
                    self._attr_effect_list,
                )

            common_params["effect"] = effect

            return (script, common_params)

        if (
            LightServiceArgument.HS_COLOR in kwargs
            and (script := CONF_HS_ACTION) in self._action_scripts
        ):
            hs_value = kwargs[LightServiceArgument.HS_COLOR]
            common_params["hs"] = hs_value
            common_params["h"] = int(hs_value[0])
            common_params["s"] = int(hs_value[1])

            return (script, common_params)

        if (
            LightServiceArgument.RGBWW_COLOR in kwargs
            and (script := CONF_RGBWW_ACTION) in self._action_scripts
        ):
            rgbww_value = kwargs[LightServiceArgument.RGBWW_COLOR]
            common_params["rgbww"] = rgbww_value
            common_params["rgb"] = (
                int(rgbww_value[0]),
                int(rgbww_value[1]),
                int(rgbww_value[2]),
            )
            common_params["r"] = int(rgbww_value[0])
            common_params["g"] = int(rgbww_value[1])
            common_params["b"] = int(rgbww_value[2])
            common_params["cw"] = int(rgbww_value[3])
            common_params["ww"] = int(rgbww_value[4])

            return (script, common_params)

        if (
            LightServiceArgument.RGBW_COLOR in kwargs
            and (script := CONF_RGBW_ACTION) in self._action_scripts
        ):
            rgbw_value = kwargs[LightServiceArgument.RGBW_COLOR]
            common_params["rgbw"] = rgbw_value
            common_params["rgb"] = (
                int(rgbw_value[0]),
                int(rgbw_value[1]),
                int(rgbw_value[2]),
            )
            common_params["r"] = int(rgbw_value[0])
            common_params["g"] = int(rgbw_value[1])
            common_params["b"] = int(rgbw_value[2])
            common_params["w"] = int(rgbw_value[3])

            return (script, common_params)

        if (
            LightServiceArgument.RGB_COLOR in kwargs
            and (script := CONF_RGB_ACTION) in self._action_scripts
        ):
            rgb_value = kwargs[LightServiceArgument.RGB_COLOR]
            common_params["rgb"] = rgb_value
            common_params["r"] = int(rgb_value[0])
            common_params["g"] = int(rgb_value[1])
            common_params["b"] = int(rgb_value[2])

            return (script, common_params)

        if (
            LightServiceArgument.XY_COLOR in kwargs
            and (script := CONF_XY_ACTION) in self._action_scripts
        ):
            xy_value = kwargs[LightServiceArgument.XY_COLOR]
            common_params["xy"] = xy_value
            common_params["x"] = float(xy_value[0])
            common_params["y"] = float(xy_value[1])

            return (script, common_params)

        if (
            LightServiceArgument.BRIGHTNESS in kwargs
            and (script := CONF_LEVEL_ACTION) in self._action_scripts
        ):
            return (script, common_params)

        return (CONF_ON_ACTION, common_params)

    def _update_color(
        self, attribute: str, color_mode: ColorMode
    ) -> Callable[[Any], None]:
        """Update the color."""

        def update(render) -> None:
            if render is None:
                setattr(self, attribute, None)
                return

            setattr(self, attribute, render)
            self._attr_color_mode = color_mode

        return update

    @callback
    def _update_temperature(self, result: Any) -> None:
        """Store the rendered temperature and validate it against the range."""
        if isinstance(result, TemplateError):
            result = None
        self._rendered_temperature = result
        self._update_color("_attr_color_temp_kelvin", ColorMode.COLOR_TEMP)(
            self._temperature_validator(result)
        )

    @callback
    def _discard_temperature_excluded(self, previous_range: tuple[int, int]) -> None:
        """Discard a temperature the previous range allowed and the range excludes.

        A temperature already outside the previous range is kept, an optimistic
        temperature is not limited to the range.
        """
        temperature = self._attr_color_temp_kelvin
        if temperature is None:
            return
        previous_min, previous_max = previous_range
        min_kelvin, max_kelvin = self._color_temp_range
        if (
            previous_min <= temperature <= previous_max
            and not min_kelvin <= temperature <= max_kelvin
        ):
            self._attr_color_temp_kelvin = None

    @callback
    @override
    def _async_render_complete(self) -> None:
        """Discard an optimistic temperature the rendered range excludes."""
        if (previous_range := self._range_before_render) is None:
            return
        self._range_before_render = None
        # Checked once per render, the bounds update one at a time
        if self._rendered_temperature is Undefined:
            self._discard_temperature_excluded(previous_range)

    @callback
    def _remember_range_before_render(self) -> None:
        """Remember the range before the first bound update of a render."""
        if self._range_before_render is None:
            self._range_before_render = self._color_temp_range

    @callback
    def _revalidate_temperature(self) -> None:
        """Revalidate the rendered temperature after the range changed."""
        if self._rendered_temperature is Undefined:
            return

        self._attr_color_temp_kelvin = self._temperature_validator(
            self._rendered_temperature
        )
        # Another color mode stays active, only an unset mode switches over
        if self._attr_color_temp_kelvin is not None and self._attr_color_mode in (
            None,
            ColorMode.UNKNOWN,
        ):
            self._attr_color_mode = ColorMode.COLOR_TEMP

    @property
    def _color_temp_range(self) -> tuple[int, int]:
        """Return the color temperature range, the default range when inverted."""
        return _effective_color_temp_range(
            self._attr_min_color_temp_kelvin, self._attr_max_color_temp_kelvin
        )

    @property
    @override
    def min_color_temp_kelvin(self) -> int:
        """Return the warmest color temperature this light supports."""
        return self._color_temp_range[0]

    @property
    @override
    def max_color_temp_kelvin(self) -> int:
        """Return the coldest color temperature this light supports."""
        return self._color_temp_range[1]

    @property
    @override
    def capability_attributes(self) -> dict[str, Any]:
        """Return capability attributes, warning once about an inverted range."""
        # Checked on write, the bounds can be inverted between their updates
        inverted = (
            self._attr_min_color_temp_kelvin is not None
            and self._attr_max_color_temp_kelvin is not None
            and self._attr_min_color_temp_kelvin > self._attr_max_color_temp_kelvin
        )
        if inverted and not self._inverted_color_temp_range:
            _LOGGER.warning(
                "The color temperature range of %s is inverted, min %s K is above "
                "max %s K, using the default range %s-%s K",
                self.entity_id,
                self._attr_min_color_temp_kelvin,
                self._attr_max_color_temp_kelvin,
                DEFAULT_MIN_KELVIN,
                DEFAULT_MAX_KELVIN,
            )
        self._inverted_color_temp_range = inverted
        return super().capability_attributes

    @callback
    def _validate_temperature(self, result: Any) -> int | None:
        """Validate the temperature from the template."""
        if tcv.check_result_for_none(result):
            return None

        min_kelvin, max_kelvin = self._color_temp_range
        max_mireds = color_util.color_temperature_kelvin_to_mired(min_kelvin)
        min_mireds = color_util.color_temperature_kelvin_to_mired(max_kelvin)

        if isinstance(result, (int, float)) and min_mireds <= result <= max_mireds:
            return color_util.color_temperature_mired_to_kelvin(result)

        tcv.log_validation_result_error(
            self,
            CONF_TEMPERATURE,
            result,
            f"expected a number between {min_mireds} and {max_mireds}",
        )
        return None

    @callback
    def _validate_temperature_kelvin(self, result: Any) -> int | None:
        """Validate the temperature in kelvin from the template."""
        if tcv.check_result_for_none(result):
            return None

        min_kelvin, max_kelvin = self._color_temp_range
        if (
            isinstance(result, (int, float))
            and not isinstance(result, bool)
            and min_kelvin <= result <= max_kelvin
        ):
            return round(result)

        tcv.log_validation_result_error(
            self,
            CONF_TEMPERATURE_KELVIN,
            result,
            f"expected a number between {min_kelvin} and {max_kelvin}",
        )
        return None

    @callback
    def _update_min_kelvin(
        self, render: Any, convert: Callable[[int], int] | None = None
    ) -> None:
        """Update the min kelvin from the template."""
        self._remember_range_before_render()
        if render is None or isinstance(render, TemplateError):
            self._attr_min_color_temp_kelvin = DEFAULT_MIN_KELVIN
            self._revalidate_temperature()
            return

        try:
            value = int(render)
            self._attr_min_color_temp_kelvin = convert(value) if convert else value
        except ValueError:
            _LOGGER.exception(
                "Template must supply an integer temperature within the range for"
                " this light, or 'None'"
            )
            self._attr_min_color_temp_kelvin = DEFAULT_MIN_KELVIN
        self._revalidate_temperature()

    @callback
    def _update_max_kelvin(
        self, render: Any, convert: Callable[[int], int] | None = None
    ) -> None:
        """Update the max kelvin from the template."""
        self._remember_range_before_render()
        if render is None or isinstance(render, TemplateError):
            self._attr_max_color_temp_kelvin = DEFAULT_MAX_KELVIN
            self._revalidate_temperature()
            return

        try:
            value = int(render)
            self._attr_max_color_temp_kelvin = convert(value) if convert else value
        except ValueError:
            _LOGGER.exception(
                "Template must supply an integer temperature within the range for"
                " this light, or 'None'"
            )
            self._attr_max_color_temp_kelvin = DEFAULT_MAX_KELVIN
        self._revalidate_temperature()

    @callback
    def _update_supports_transition(self, render):
        """Update the supports transition from the template."""
        if render is None:
            self._supports_transition = False
            return
        self._attr_supported_features &= ~LightEntityFeature.TRANSITION
        self._supports_transition = bool(render)
        if self._supports_transition:
            self._attr_supported_features |= LightEntityFeature.TRANSITION

    @property
    @override
    def extra_restore_state_data(self) -> LightExtraStoredData:
        """Return weather specific state data to be restored."""
        return LightExtraStoredData(
            is_on=self._attr_is_on,
            brightness=self._attr_brightness,
            color_mode=self._attr_color_mode,
            color_temp_kelvin=self._attr_color_temp_kelvin,
            effect_list=self._attr_effect_list,
            effect=self._attr_effect,
            hs_color=self._attr_hs_color,
            max_color_temp_kelvin=self._attr_max_color_temp_kelvin,
            min_color_temp_kelvin=self._attr_min_color_temp_kelvin,
            rgb_color=self._attr_rgb_color,
            rgbw_color=self._attr_rgbw_color,
            rgbww_color=self._attr_rgbww_color,
            supported_color_modes=self._attr_supported_color_modes,
            xy_color=self._attr_xy_color,
        )

    @override
    def restore_extra_data(self, extra_data: LightExtraStoredData) -> None:
        """Restore the extra data."""
        self._attr_is_on = extra_data.is_on
        # Supported color modes are derived from the configured actions
        if (
            self._attr_supported_color_modes
            and len(self._attr_supported_color_modes) > 1
            and extra_data.color_mode in self._attr_supported_color_modes
        ):
            self._attr_color_mode = extra_data.color_mode
        for option, attribute, value in (
            (CONF_LEVEL, "_attr_brightness", extra_data.brightness),
            (
                self._temperature_option,
                "_attr_color_temp_kelvin",
                extra_data.color_temp_kelvin,
            ),
            (CONF_EFFECT_LIST, "_attr_effect_list", extra_data.effect_list),
            (CONF_EFFECT, "_attr_effect", extra_data.effect),
            (CONF_HS, "_attr_hs_color", extra_data.hs_color),
            (
                CONF_MIN_MIREDS,
                "_attr_max_color_temp_kelvin",
                extra_data.max_color_temp_kelvin,
            ),
            (
                CONF_MAX_MIREDS,
                "_attr_min_color_temp_kelvin",
                extra_data.min_color_temp_kelvin,
            ),
            (
                CONF_MIN_KELVIN,
                "_attr_min_color_temp_kelvin",
                extra_data.min_color_temp_kelvin,
            ),
            (
                CONF_MAX_KELVIN,
                "_attr_max_color_temp_kelvin",
                extra_data.max_color_temp_kelvin,
            ),
            (CONF_RGB, "_attr_rgb_color", extra_data.rgb_color),
            (CONF_RGBW, "_attr_rgbw_color", extra_data.rgbw_color),
            (CONF_RGBWW, "_attr_rgbww_color", extra_data.rgbww_color),
            (CONF_XY, "_attr_xy_color", extra_data.xy_color),
        ):
            if self.option_restorable(option):
                setattr(self, attribute, value)
        self._discard_temperature_excluded(
            _effective_color_temp_range(
                extra_data.min_color_temp_kelvin, extra_data.max_color_temp_kelvin
            )
        )


class StateLightEntity(TemplateEntity, AbstractTemplateLight):
    """Representation of a templated Light, including dimmable."""

    _attr_should_poll = False

    def __init__(
        self,
        hass: HomeAssistant,
        config: dict[str, Any],
        unique_id: str | None,
    ) -> None:
        """Initialize the light."""
        TemplateEntity.__init__(self, hass, config, unique_id)
        name = self._attr_name
        if TYPE_CHECKING:
            assert name is not None
        AbstractTemplateLight.__init__(self, name, config)


class TriggerLightEntity(TriggerEntity, AbstractTemplateLight):
    """Light entity based on trigger data."""

    domain = LIGHT_DOMAIN

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: TriggerUpdateCoordinator,
        config: ConfigType,
    ) -> None:
        """Initialize the entity."""
        TriggerEntity.__init__(self, hass, coordinator, config)
        # Render the _attr_name before initializing TemplateLightEntity
        self._attr_name = name = self._rendered.get(CONF_NAME, DEFAULT_NAME)
        AbstractTemplateLight.__init__(self, name, config)
