"""Constants for the Template Platform Components."""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, override
from weakref import ReferenceType

from homeassistant.const import Platform
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .entity import AbstractTemplateEntity


@dataclass
class LinkedTemplateEntity:
    """Factory and lifecycle of a YAML entity linked to a device."""

    add_entities: AddEntitiesCallback
    create_entity: Callable[[], AbstractTemplateEntity]
    entity: ReferenceType[AbstractTemplateEntity]
    removed: bool = False

    async def async_remove(self) -> None:
        """Remove the live instance or join its ongoing removal."""
        if (entity := self.entity()) is not None and entity.platform is not None:
            await entity.async_remove()


type LinkedEntities = dict[tuple[str, str], LinkedTemplateEntity]
DATA_LINKED_ENTITIES: HassKey[LinkedEntities] = HassKey("template_linked_entities")


@dataclass
class TemplateSetup:
    """Track replacements belonging to one YAML configuration."""

    pending: set[tuple[str, str]] = field(default_factory=set)
    validating: set[tuple[str, str]] = field(default_factory=set)
    adding: set[asyncio.Event] = field(default_factory=set)


DATA_RELOADING_LINKS: HassKey[TemplateSetup] = HassKey("template_reloading_links")

CONF_ADDITIONAL_OPTIONS = "additional_options"
CONF_ATTRIBUTE_TEMPLATES = "attribute_templates"
CONF_ATTRIBUTES = "attributes"
CONF_AVAILABILITY = "availability"
CONF_AVAILABILITY_TEMPLATE = "availability_template"
CONF_DEFAULT_ENTITY_ID = "default_entity_id"
CONF_MAX = "max"
CONF_MIN = "min"
CONF_PICTURE = "picture"
CONF_PRESS = "press"
CONF_STEP = "step"
CONF_TRIGGER_VARIABLES = "trigger_variables"
CONF_TURN_OFF = "turn_off"
CONF_TURN_ON = "turn_on"

DOMAIN = "template"

PLATFORM_STORAGE_KEY = "template_platforms"

PLATFORMS = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
    Platform.FAN,
    Platform.IMAGE,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
    Platform.VACUUM,
    Platform.WATER_HEATER,
    Platform.WEATHER,
]

DEFAULT_NAMES: dict[Platform, str] = {
    Platform.ALARM_CONTROL_PANEL: "Template Alarm Control Panel",
    Platform.BINARY_SENSOR: "Template Binary Sensor",
    Platform.BUTTON: "Template Button",
    Platform.CLIMATE: "Template Climate",
    Platform.COVER: "Template Cover",
    Platform.DEVICE_TRACKER: "Template Device Tracker",
    Platform.EVENT: "Template Event",
    Platform.FAN: "Template Fan",
    Platform.IMAGE: "Template Image",
    Platform.LIGHT: "Template Light",
    Platform.LOCK: "Template Lock",
    Platform.MEDIA_PLAYER: "Template Media Player",
    Platform.NUMBER: "Template Number",
    Platform.SELECT: "Template Select",
    Platform.SENSOR: "Template Sensor",
    Platform.SWITCH: "Template Switch",
    Platform.UPDATE: "Template Update",
    Platform.VACUUM: "Template Vacuum",
    Platform.WATER_HEATER: "Template Water Heater",
    Platform.WEATHER: "Template Weather",
}


# Legacy weather option to its replacement, deprecated in 2026.12
WEATHER_DEPRECATED_TEMPLATE_OPTIONS = {
    "apparent_temperature_template": "apparent_temperature",
    "attribution_template": "attribution",
    "cloud_coverage_template": "cloud_coverage",
    "condition_template": "condition",
    "dew_point_template": "dew_point",
    "forecast_daily_template": "forecast_daily",
    "forecast_hourly_template": "forecast_hourly",
    "forecast_twice_daily_template": "forecast_twice_daily",
    "humidity_template": "humidity",
    "ozone_template": "ozone",
    "pressure_template": "pressure",
    "temperature_template": "temperature",
    "uv_index_template": "uv_index",
    "visibility_template": "visibility",
    "wind_bearing_template": "wind_bearing",
    "wind_gust_speed_template": "wind_gust_speed",
    "wind_speed_template": "wind_speed",
}

# Attribute with a dedicated option to that option, deprecated in 2026.12
BINARY_SENSOR_DEPRECATED_ATTRIBUTES_OPTIONS = {"device_class": "device_class"}
EVENT_DEPRECATED_ATTRIBUTES_OPTIONS = {
    "device_class": "device_class",
    "event_type": "event_type",
    "event_types": "event_types",
}
SENSOR_DEPRECATED_ATTRIBUTES_OPTIONS = {
    "device_class": "device_class",
    "state_class": "state_class",
    "last_reset": "last_reset",
}
VACUUM_DEPRECATED_ATTRIBUTES_OPTIONS = {
    "fan_speed": "fan_speed",
    "fan_speed_list": "fan_speeds",
}

# Light option in mireds to its replacement in kelvin, deprecated in 2026.12
LIGHT_DEPRECATED_MIREDS_OPTIONS = {
    "temperature": "temperature_kelvin",
    "max_mireds": "min_kelvin",
    "min_mireds": "max_kelvin",
}

# Light option to the action it requires, deprecated in 2026.12
LIGHT_REQUIRED_ACTIONS = {
    "hs": "set_hs",
    "level": "set_level",
    "rgb": "set_rgb",
    "rgbw": "set_rgbw",
    "rgbww": "set_rgbww",
    "temperature": "set_temperature",
    "temperature_kelvin": "set_temperature",
    "xy": "set_xy",
}

# Cover option to the action it requires, deprecated in 2026.12
COVER_REQUIRED_ACTIONS = {"tilt": "set_cover_tilt_position"}


@dataclass(frozen=True, kw_only=True)
class TemplateOptionsDeprecation(ABC):
    """Deprecated use of YAML options of a template platform that creates repairs."""

    platform: Platform
    # The options whose file and line are kept for the repairs
    options: Collection[str]
    # Also the prefix of the issue ids
    translation_key: str
    blueprint_translation_key: str
    breaks_in_ha_version: str
    # The entity option holding the deprecated options, the entity config when None
    parent_option: str | None = None

    def options_config(self, entity_config: Mapping[str, Any]) -> Mapping[Any, Any]:
        """Return the config holding the deprecated options of an entity."""
        if self.parent_option is None:
            return entity_config
        # A parent option rendered from a single template can't hold options
        if isinstance(options := entity_config.get(self.parent_option), dict):
            return options
        return {}

    def option_name(self, option: str) -> str:
        """Return the name of an option as the user configures it."""
        if self.parent_option is None:
            return option
        return f"{self.parent_option}: {option}"

    def option_fingerprint(self, option: str, value: Any) -> str:
        """Return the part of the issue id of a deprecated option."""
        return f"{option}={getattr(value, 'template', value)}"

    @abstractmethod
    def deprecated_options(self, entity_config: Mapping[str, Any]) -> list[str]:
        """Return the deprecated options set in the config of an entity."""

    @abstractmethod
    def describe_option(self, option: str) -> str:
        """Return how to fix a deprecated option, in markdown."""


@dataclass(frozen=True, kw_only=True)
class DeprecatedTemplateOptions(TemplateOptionsDeprecation):
    """Deprecated YAML options of a template platform that are replaced."""

    # Deprecated option to the option that replaces it, or to the option it
    # requires when requires_mapped_option is set
    options: Mapping[str, str]
    # The options are only deprecated while the option they map to is missing
    requires_mapped_option: bool = False

    @override
    def deprecated_options(self, entity_config: Mapping[str, Any]) -> list[str]:
        """Return the deprecated options set in the config of an entity."""
        options_config = self.options_config(entity_config)
        return [
            key
            for key in options_config
            if key in self.options
            and not (
                self.requires_mapped_option and self.options[key] in options_config
            )
        ]

    @override
    def describe_option(self, option: str) -> str:
        """Return the deprecated option and how to fix it."""
        if self.requires_mapped_option:
            return f"`{self.option_name(option)}` requires `{self.options[option]}`"
        return f"`{self.option_name(option)}` → `{self.options[option]}`"


@dataclass(frozen=True, kw_only=True)
class IncompleteTemplateOptionGroup(TemplateOptionsDeprecation):
    """Options of a template platform that will be validated as an inclusive group.

    The first option requires all other options, the other options require each
    other but not the first option.
    """

    options: tuple[str, ...]
    # Only set when it has items, the frontend sends an empty list when cleared
    list_option: str
    action_option: str

    @override
    def deprecated_options(self, entity_config: Mapping[str, Any]) -> list[str]:
        """Return the options of a partially set group."""
        options_config = self.options_config(entity_config)
        is_set = [
            key
            for key in self.options
            if key in options_config
            and (key != self.list_option or options_config[key])
        ]
        if not is_set or set(is_set).issuperset(self.options[1:]):
            return []
        return is_set

    @override
    def option_fingerprint(self, option: str, value: Any) -> str:
        """Return the part of the issue id of an option of the group."""
        # Validated actions can hold objects without a stable representation
        if option == self.action_option:
            return option
        return super().option_fingerprint(option, value)

    @override
    def describe_option(self, option: str) -> str:
        """Return the option and the options it requires."""
        required = [f"`{key}`" for key in self.options[1:] if key != option]
        return f"`{self.option_name(option)}` requires {' and '.join(required)}"


WEATHER_DEPRECATED_OPTIONS = DeprecatedTemplateOptions(
    platform=Platform.WEATHER,
    options=WEATHER_DEPRECATED_TEMPLATE_OPTIONS,
    translation_key="deprecated_weather_template_options",
    blueprint_translation_key="deprecated_weather_template_options_blueprint",
    breaks_in_ha_version="2027.6.0",
)

BINARY_SENSOR_DEPRECATED_ATTRIBUTES = DeprecatedTemplateOptions(
    platform=Platform.BINARY_SENSOR,
    options=BINARY_SENSOR_DEPRECATED_ATTRIBUTES_OPTIONS,
    translation_key="deprecated_binary_sensor_attributes",
    blueprint_translation_key="deprecated_binary_sensor_attributes_blueprint",
    breaks_in_ha_version="2027.6.0",
    parent_option=CONF_ATTRIBUTES,
)

EVENT_DEPRECATED_ATTRIBUTES = DeprecatedTemplateOptions(
    platform=Platform.EVENT,
    options=EVENT_DEPRECATED_ATTRIBUTES_OPTIONS,
    translation_key="deprecated_event_attributes",
    blueprint_translation_key="deprecated_event_attributes_blueprint",
    breaks_in_ha_version="2027.6.0",
    parent_option=CONF_ATTRIBUTES,
)

SENSOR_DEPRECATED_ATTRIBUTES = DeprecatedTemplateOptions(
    platform=Platform.SENSOR,
    options=SENSOR_DEPRECATED_ATTRIBUTES_OPTIONS,
    translation_key="deprecated_sensor_attributes",
    blueprint_translation_key="deprecated_sensor_attributes_blueprint",
    breaks_in_ha_version="2027.6.0",
    parent_option=CONF_ATTRIBUTES,
)

VACUUM_DEPRECATED_ATTRIBUTES = DeprecatedTemplateOptions(
    platform=Platform.VACUUM,
    options=VACUUM_DEPRECATED_ATTRIBUTES_OPTIONS,
    translation_key="deprecated_vacuum_attributes",
    blueprint_translation_key="deprecated_vacuum_attributes_blueprint",
    breaks_in_ha_version="2027.6.0",
    parent_option=CONF_ATTRIBUTES,
)

LIGHT_DEPRECATED_OPTIONS = DeprecatedTemplateOptions(
    platform=Platform.LIGHT,
    options=LIGHT_DEPRECATED_MIREDS_OPTIONS,
    translation_key="deprecated_light_mireds_options",
    blueprint_translation_key="deprecated_light_mireds_options_blueprint",
    breaks_in_ha_version="2027.6.0",
)

LIGHT_REQUIRED_ACTIONS_OPTIONS = DeprecatedTemplateOptions(
    platform=Platform.LIGHT,
    options=LIGHT_REQUIRED_ACTIONS,
    translation_key="deprecated_light_missing_actions",
    blueprint_translation_key="deprecated_light_missing_actions_blueprint",
    breaks_in_ha_version="2027.6.0",
    requires_mapped_option=True,
)

COVER_REQUIRED_ACTIONS_OPTIONS = DeprecatedTemplateOptions(
    platform=Platform.COVER,
    options=COVER_REQUIRED_ACTIONS,
    translation_key="deprecated_cover_missing_actions",
    blueprint_translation_key="deprecated_cover_missing_actions_blueprint",
    breaks_in_ha_version="2027.6.0",
    requires_mapped_option=True,
)


FAN_INCOMPLETE_PRESET_MODE_OPTIONS = IncompleteTemplateOptionGroup(
    platform=Platform.FAN,
    options=("preset_mode", "preset_modes", "set_preset_mode"),
    list_option="preset_modes",
    action_option="set_preset_mode",
    translation_key="deprecated_fan_incomplete_preset_mode_options",
    blueprint_translation_key="deprecated_fan_incomplete_preset_mode_options_blueprint",
    breaks_in_ha_version="2027.6.0",
)

VACUUM_INCOMPLETE_FAN_SPEED_OPTIONS = IncompleteTemplateOptionGroup(
    platform=Platform.VACUUM,
    options=("fan_speed", "fan_speeds", "set_fan_speed"),
    list_option="fan_speeds",
    action_option="set_fan_speed",
    translation_key="deprecated_vacuum_incomplete_fan_speed_options",
    blueprint_translation_key="deprecated_vacuum_incomplete_fan_speed_options_blueprint",
    breaks_in_ha_version="2027.6.0",
)

DEPRECATED_TEMPLATE_OPTIONS: tuple[TemplateOptionsDeprecation, ...] = (
    WEATHER_DEPRECATED_OPTIONS,
    BINARY_SENSOR_DEPRECATED_ATTRIBUTES,
    EVENT_DEPRECATED_ATTRIBUTES,
    SENSOR_DEPRECATED_ATTRIBUTES,
    VACUUM_DEPRECATED_ATTRIBUTES,
    LIGHT_DEPRECATED_OPTIONS,
    LIGHT_REQUIRED_ACTIONS_OPTIONS,
    COVER_REQUIRED_ACTIONS_OPTIONS,
    FAN_INCOMPLETE_PRESET_MODE_OPTIONS,
    VACUUM_INCOMPLETE_FAN_SPEED_OPTIONS,
)


class TemplateConfig(dict):
    """Dummy class to allow adding attributes."""

    raw_config: ConfigType | None = None
    raw_blueprint_inputs: ConfigType | None = None
    # The file and line annotations are dropped from the config after validation,
    # keep them for the deprecated options per platform and entity for repairs
    option_locations: dict[str, list[dict[str, tuple[str, int]]]] | None = None


class TemplateConfigSections(list[TemplateConfig]):
    """Validated template config sections."""

    # Sections which failed validation are left out of the list
    has_invalid_sections: bool = False


class TemplateService(StrEnum):
    """Store keys for template services."""

    RELOAD = "reload"
