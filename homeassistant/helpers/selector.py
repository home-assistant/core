"""Selectors for Home Assistant."""

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from enum import StrEnum
from functools import cache
import importlib
from typing import TYPE_CHECKING, Any, Literal, Required, TypedDict, cast, override
from uuid import UUID

import probatio

from homeassistant.const import CONF_MODE, CONF_UNIT_OF_MEASUREMENT, Platform
from homeassistant.core import split_entity_id, valid_entity_id
from homeassistant.generated.countries import COUNTRIES
from homeassistant.util import decorator
from homeassistant.util.read_only_dict import ReadOnlyDict
from homeassistant.util.yaml import dumper

from . import config_validation as cv

SELECTORS: decorator.Registry[str, type[Selector]] = decorator.Registry()

if TYPE_CHECKING:
    from homeassistant.components.sensor import SensorStateClass

    from .template import Template


def _get_selector_type_and_class(config: Any) -> tuple[str, type[Selector]]:
    """Get selector type and class."""
    if not isinstance(config, dict):
        raise probatio.Invalid("Expected a dictionary")

    if len(config) != 1:
        raise probatio.Invalid(
            f"Only one type can be specified. Found {', '.join(config)}"
        )

    selector_type: str = list(config)[0]

    if (selector_class := SELECTORS.get(selector_type)) is None:
        raise probatio.Invalid(f"Unknown selector type {selector_type} found")

    return selector_type, selector_class


def selector(config: Any) -> Selector:
    """Instantiate a selector."""
    selector_type, selector_class = _get_selector_type_and_class(config)
    return selector_class(config[selector_type])


def validate_selector(config: Any) -> dict:
    """Validate a selector."""
    selector_type, selector_class = _get_selector_type_and_class(config)
    return {selector_type: selector_class.CONFIG_SCHEMA(config[selector_type])}


class Selector[_T: Mapping[str, Any]]:
    """Base class for selectors."""

    CONFIG_SCHEMA: Callable
    config: _T
    selector_type: str
    # Context keys that are allowed to be used in the
    # selector, with list of allowed selector types. Selectors
    # can use the value of other fields in the same schema as
    # context for filtering for example. The selector defines
    # which context keys it supports and what selector types
    # are allowed for each key.
    allowed_context_keys: Mapping[str, frozenset[str]] = ReadOnlyDict({})

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Instantiate a selector."""
        self.config = self.CONFIG_SCHEMA(config)

    @override
    def __eq__(self, other: object) -> bool:
        """Check equality."""
        if not isinstance(other, Selector):
            return NotImplemented

        return self.selector_type == other.selector_type and self.config == other.config

    def serialize(self) -> dict[str, dict[str, _T]]:
        """Serialize Selector for to_field_list."""
        return {"selector": {self.selector_type: self.config}}


@cache
def _entity_feature_flag(domain: str, enum_name: str, feature_name: str) -> int:
    """Return a cached lookup of an entity feature enum.

    This will import a module from disk and is run from an executor when
    loading the services schema files.
    """
    module = importlib.import_module(f"homeassistant.components.{domain}")
    enum = getattr(module, enum_name)
    feature = getattr(enum, feature_name)
    return cast(int, feature.value)


def _validate_supported_feature(supported_feature: str) -> int:
    """Validate a supported feature and resolve an enum string to its value."""

    try:
        domain, enum, feature = supported_feature.split(".", 2)
    except ValueError as exc:
        raise probatio.Invalid(
            f"Invalid supported feature '{supported_feature}', expected "
            "<domain>.<enum>.<member>"
        ) from exc

    try:
        return _entity_feature_flag(domain, enum, feature)
    except (ModuleNotFoundError, AttributeError) as exc:
        raise probatio.Invalid(
            f"Unknown supported feature '{supported_feature}'"
        ) from exc


def _validate_supported_features(supported_features: list[str]) -> int:
    """Validate supported features and resolve enum strings to their value."""

    feature_mask = 0

    for supported_feature in supported_features:
        feature_mask |= _validate_supported_feature(supported_feature)

    return feature_mask


def _validate_selector_reorder_config(config: Any) -> Any:
    """Validate selectors with reorder option."""
    if config.get("reorder") and not config.get("multiple"):
        raise probatio.Invalid("reorder can only be used when multiple is true")
    return config


def _validate_media_selector_config(config: Any) -> Any:
    """Validate media selectors with image_upload option."""
    if config.get("image_upload") and not config.get("accept"):
        raise probatio.Invalid("image_upload can only be used when accept is not empty")
    return config


def make_selector_config_schema(schema_dict: dict | None = None) -> probatio.Schema:
    """Make selector config schema."""
    if schema_dict is None:
        schema_dict = {}

    def none_to_empty_dict(value: Any) -> Any:
        if value is None:
            return {}
        return value

    return probatio.Schema(
        probatio.All(
            none_to_empty_dict,
            {
                probatio.Optional("read_only"): bool,
                **schema_dict,
            },
        )
    )


class BaseSelectorConfig(TypedDict, total=False):
    """Class to common options of all selectors."""

    read_only: bool


ENTITY_FILTER_SELECTOR_CONFIG_SCHEMA = probatio.Schema(
    {
        # Integration that provided the entity
        probatio.Optional("integration"): str,
        # Domain the entity belongs to
        probatio.Optional("domain"): probatio.All(probatio.EnsureList(), [str]),
        # Device class of the entity
        probatio.Optional("device_class"): probatio.All(probatio.EnsureList(), [str]),
        # Features supported by the entity
        probatio.Optional("supported_features"): [
            probatio.All(probatio.EnsureList(), [str], _validate_supported_features)
        ],
        # Capability attributes of the entity
        probatio.Optional("capabilities"): {
            str: [probatio.All(probatio.EnsureList(), [str])]
        },
        # Unit of measurement of the entity
        probatio.Optional(CONF_UNIT_OF_MEASUREMENT): probatio.All(
            probatio.EnsureList(), [str]
        ),
    }
)


class _LegacyEntityFilterSelectorConfig(TypedDict, total=False):
    """Class for legacy entity filter support in EntitySelectorConfig.

    Provided for backwards compatibility and remains feature frozen.
    """

    integration: str
    domain: str | list[str]
    device_class: str | list[str]


# Legacy entity selector config schema used directly under entity selectors
# is provided for backwards compatibility and remains feature frozen.
# New filtering features should be added under the `filter` key instead.
# https://github.com/home-assistant/frontend/pull/15302
_LEGACY_ENTITY_SELECTOR_CONFIG_SCHEMA_DICT = {
    # Integration that provided the entity
    probatio.Optional("integration"): str,
    # Domain the entity belongs to
    probatio.Optional("domain"): probatio.All(probatio.EnsureList(), [str]),
    # Device class of the entity
    probatio.Optional("device_class"): probatio.All(probatio.EnsureList(), [str]),
}


class EntityFilterSelectorConfig(TypedDict, total=False):
    """Class to represent a single entity selector config."""

    integration: str
    domain: str | list[str]
    device_class: str | list[str]
    supported_features: list[str]
    capabilities: dict[str, list[str | list[str]]]
    unit_of_measurement: str | list[str]


DEVICE_FILTER_SELECTOR_CONFIG_SCHEMA = probatio.Schema(
    {
        # Integration linked to it with a config entry
        probatio.Optional("integration"): str,
        # Manufacturer of device
        probatio.Optional("manufacturer"): str,
        # Model of device
        probatio.Optional("model"): str,
        # Model ID of device
        probatio.Optional("model_id"): str,
    }
)


# Legacy device selector config schema used directly under device selectors
# is provided for backwards compatibility and remains feature frozen.
# New filtering features should be added under the `filter` key instead.
# https://github.com/home-assistant/frontend/pull/15302
_LEGACY_DEVICE_SELECTOR_CONFIG_SCHEMA_DICT = {
    # Integration linked to it with a config entry
    probatio.Optional("integration"): str,
    # Manufacturer of device
    probatio.Optional("manufacturer"): str,
    # Model of device
    probatio.Optional("model"): str,
}


class DeviceFilterSelectorConfig(TypedDict, total=False):
    """Class to represent a single device selector config."""

    integration: str
    manufacturer: str
    model: str
    model_id: str


ENTITY_WITH_DEVICE_FILTER_SELECTOR_CONFIG_SCHEMA = (
    ENTITY_FILTER_SELECTOR_CONFIG_SCHEMA.extend(
        {
            # Filter on properties of the device the entity belongs to
            probatio.Optional("device"): DEVICE_FILTER_SELECTOR_CONFIG_SCHEMA,
        }
    )
)


class EntityWithDeviceFilterSelectorConfig(EntityFilterSelectorConfig, total=False):
    """Class to represent an entity selector filter config.

    Adds device filtering on top of the shared entity filter, only used by
    the entity selector.
    """

    device: DeviceFilterSelectorConfig


class ActionSelectorConfig(BaseSelectorConfig):
    """Class to represent an action selector config."""


@SELECTORS.register("action")
class ActionSelector(Selector[ActionSelectorConfig]):
    """Selector of an action sequence (script syntax)."""

    selector_type = "action"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: ActionSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        return data


class AppSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent an app selector config."""

    name: str
    slug: str


@SELECTORS.register("app")
class AppSelector(Selector[AppSelectorConfig]):
    """Selector of an app."""

    selector_type = "app"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("name"): str,
            probatio.Optional("slug"): str,
        }
    )

    def __init__(self, config: AppSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        app: str = probatio.Schema(str)(data)
        return app


# AddonSelectorConfig as an alias of AppSelectorConfig
AddonSelectorConfig = AppSelectorConfig


@SELECTORS.register("addon")
class AddonSelector(Selector[AddonSelectorConfig]):
    """Selector of an add-on.

    Kept for backward compatibility after add-ons -> apps
    rename.
    """

    selector_type = "addon"

    CONFIG_SCHEMA = AppSelector.CONFIG_SCHEMA

    def __init__(self, config: AddonSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        addon: str = probatio.Schema(str)(data)
        return addon


class AreaSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent an area selector config."""

    entity: EntityFilterSelectorConfig | list[EntityFilterSelectorConfig]
    device: DeviceFilterSelectorConfig | list[DeviceFilterSelectorConfig]
    multiple: bool
    reorder: bool


@SELECTORS.register("area")
class AreaSelector(Selector[AreaSelectorConfig]):
    """Selector of a single or list of areas."""

    selector_type = "area"

    CONFIG_SCHEMA = probatio.All(
        make_selector_config_schema(
            {
                probatio.Optional("entity"): probatio.All(
                    probatio.EnsureList(),
                    [ENTITY_FILTER_SELECTOR_CONFIG_SCHEMA],
                ),
                probatio.Optional("device"): probatio.All(
                    probatio.EnsureList(),
                    [DEVICE_FILTER_SELECTOR_CONFIG_SCHEMA],
                ),
                probatio.Optional("multiple", default=False): cv.boolean,
                probatio.Optional("reorder", default=False): cv.boolean,
            }
        ),
        _validate_selector_reorder_config,
    )

    def __init__(self, config: AreaSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str | list[str]:
        """Validate the passed selection."""
        if not self.config["multiple"]:
            area_id: str = probatio.Schema(str)(data)
            return area_id
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return [probatio.Schema(str)(val) for val in data]


class AssistPipelineSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent an assist pipeline selector config."""


@SELECTORS.register("assist_pipeline")
class AssistPipelineSelector(Selector[AssistPipelineSelectorConfig]):
    """Selector for an assist pipeline."""

    selector_type = "assist_pipeline"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: AssistPipelineSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        pipeline: str = probatio.Schema(str)(data)
        return pipeline


class AttributeSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent an attribute selector config."""

    entity_id: Required[str]
    hide_attributes: list[str]


@SELECTORS.register("attribute")
class AttributeSelector(Selector[AttributeSelectorConfig]):
    """Selector for an entity attribute."""

    selector_type = "attribute"

    allowed_context_keys = ReadOnlyDict(
        {
            # Filters the available attributes based on the selected entity
            "filter_entity": frozenset({"entity"})
        }
    )

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Required("entity_id"): cv.entity_id,
            # hide_attributes is used to hide attributes in the frontend.
            # A hidden attribute can still be provided manually.
            probatio.Optional("hide_attributes"): [str],
        }
    )

    def __init__(self, config: AttributeSelectorConfig) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        attribute: str = probatio.Schema(str)(data)
        return attribute


class AutomationBehavior(StrEnum):
    """Possible behaviors for an automation behavior selector."""

    ALL = "all"
    FIRST = "first"
    EACH = "each"
    ANY = "any"


class AutomationBehaviorSelectorMode(StrEnum):
    """Possible modes for an automation behavior selector."""

    TRIGGER = "trigger"
    CONDITION = "condition"


_AUTOMATION_BEHAVIOR_MODES: dict[AutomationBehaviorSelectorMode, list[str]] = {
    AutomationBehaviorSelectorMode.TRIGGER: [
        AutomationBehavior.FIRST,
        AutomationBehavior.ALL,
        AutomationBehavior.EACH,
    ],
    AutomationBehaviorSelectorMode.CONDITION: [
        AutomationBehavior.ALL,
        AutomationBehavior.ANY,
    ],
}


class AutomationBehaviorConfig(BaseSelectorConfig, total=False):
    """Class to represent an automation behavior selector config."""

    mode: Required[AutomationBehaviorSelectorMode]
    translation_key: str


@SELECTORS.register("automation_behavior")
class AutomationBehaviorSelector(Selector[AutomationBehaviorConfig]):
    """Selector of an automation behavior."""

    selector_type = "automation_behavior"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Required("mode"): probatio.All(
                probatio.Coerce(AutomationBehaviorSelectorMode), lambda val: val.value
            ),
            probatio.Optional("translation_key"): cv.string,
        },
    )

    def __init__(self, config: AutomationBehaviorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        if not isinstance(data, str):
            raise probatio.Invalid("Value should be a string")
        mode = AutomationBehaviorSelectorMode(self.config["mode"])
        return probatio.In(_AUTOMATION_BEHAVIOR_MODES[mode])(data)


class BackupLocationSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a backup location selector config."""


@SELECTORS.register("backup_location")
class BackupLocationSelector(Selector[BackupLocationSelectorConfig]):
    """Selector of a backup location."""

    selector_type = "backup_location"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: BackupLocationSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        name: str = probatio.Match(r"^(?:\/backup|\w+)$")(data)
        return name


class BooleanSelectorConfig(BaseSelectorConfig):
    """Class to represent a boolean selector config."""


@SELECTORS.register("boolean")
class BooleanSelector(Selector[BooleanSelectorConfig]):
    """Selector of a boolean value."""

    selector_type = "boolean"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: BooleanSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> bool:
        """Validate the passed selection."""
        value: bool = probatio.Coerce(bool)(data)
        return value


def reject_nested_choose_selector(config: dict[str, Any]) -> dict[str, Any]:
    """Reject nested choose selectors."""
    for choice in config.get("choices", {}).values():
        if isinstance(choice["selector"], dict):
            selector_type, _ = _get_selector_type_and_class(choice["selector"])
            if selector_type == "choose":
                raise probatio.Invalid("Nested choose selectors are not allowed")
    return config


class ChooseSelectorChoiceConfig(TypedDict, total=False):
    """Class to represent a choose selector choice config."""

    selector: Required[Selector | dict[str, Any]]


class ChooseSelectorConfig(BaseSelectorConfig):
    """Class to represent a choose selector config."""

    choices: Required[dict[str, ChooseSelectorChoiceConfig]]
    translation_key: str


@SELECTORS.register("choose")
class ChooseSelector(Selector[ChooseSelectorConfig]):
    """Selector allowing to choose one of several selectors."""

    selector_type = "choose"

    CONFIG_SCHEMA = probatio.All(
        make_selector_config_schema(
            {
                probatio.Required("choices"): {
                    str: {
                        probatio.Required("selector"): probatio.Any(
                            Selector, validate_selector
                        ),
                    }
                },
                probatio.Optional("translation_key"): cv.string,
            },
        ),
        reject_nested_choose_selector,
    )

    def __init__(self, config: ChooseSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    @override
    def serialize(self) -> dict[str, dict[str, ChooseSelectorConfig]]:
        """Serialize ChooseSelectorConfig for to_field_list."""
        _config = deepcopy(self.config)
        if "choices" in _config:
            for choice in _config["choices"].values():
                if isinstance(choice["selector"], Selector):
                    choice["selector"] = choice["selector"].serialize()["selector"]
        return {"selector": {self.selector_type: _config}}

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        if not isinstance(data, dict):
            for choice in self.config["choices"].values():
                try:
                    validated = selector(choice["selector"])(data)  # type: ignore[operator]
                except probatio.Invalid, probatio.MultipleInvalid:
                    continue
                else:
                    return validated

            raise probatio.Invalid("Value does not match any choice selector")

        if "active_choice" not in data:
            raise probatio.Invalid("Missing active_choice key")
        if data["active_choice"] not in data:
            raise probatio.Invalid("Missing value for active choice")

        choices = self.config.get("choices", {})
        if data["active_choice"] not in choices:
            raise probatio.Invalid("Invalid active_choice key")
        return selector(choices[data["active_choice"]]["selector"])(  # type: ignore[operator]
            data[data["active_choice"]]
        )


class ColorRGBSelectorConfig(BaseSelectorConfig):
    """Class to represent a color RGB selector config."""


@SELECTORS.register("color_rgb")
class ColorRGBSelector(Selector[ColorRGBSelectorConfig]):
    """Selector of an RGB color value."""

    selector_type = "color_rgb"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: ColorRGBSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> list[int]:
        """Validate the passed selection."""
        value: list[int] = probatio.All(list, probatio.ExactSequence((cv.byte,) * 3))(
            data
        )
        return value


class ColorTempSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a color temp selector config."""

    unit: ColorTempSelectorUnit
    min: int
    max: int
    max_mireds: int
    min_mireds: int


class ColorTempSelectorUnit(StrEnum):
    """Possible units for a color temperature selector."""

    KELVIN = "kelvin"
    MIRED = "mired"


@SELECTORS.register("color_temp")
class ColorTempSelector(Selector[ColorTempSelectorConfig]):
    """Selector of a color temperature."""

    selector_type = "color_temp"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional(
                "unit", default=ColorTempSelectorUnit.MIRED
            ): probatio.All(
                probatio.Coerce(ColorTempSelectorUnit), lambda val: val.value
            ),
            probatio.Optional("min"): probatio.Coerce(int),
            probatio.Optional("max"): probatio.Coerce(int),
            probatio.Optional("max_mireds"): probatio.Coerce(int),
            probatio.Optional("min_mireds"): probatio.Coerce(int),
        }
    )

    def __init__(self, config: ColorTempSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> float:
        """Validate the passed selection."""
        range_min = self.config.get("min")
        range_max = self.config.get("max")

        if range_min is None:
            range_min = self.config.get("min_mireds")

        if range_max is None:
            range_max = self.config.get("max_mireds")

        value: float = probatio.All(
            probatio.Coerce(float),
            probatio.Range(
                min=range_min,
                max=range_max,
            ),
        )(data)
        return value


class ConditionSelectorConfig(BaseSelectorConfig):
    """Class to represent a condition selector config."""


@SELECTORS.register("condition")
class ConditionSelector(Selector[ConditionSelectorConfig]):
    """Selector of a condition sequence (script syntax)."""

    selector_type = "condition"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: ConditionSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        return probatio.Schema(cv.CONDITIONS_SCHEMA)(data)


class ConfigEntrySelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a config entry selector config."""

    integration: str


@SELECTORS.register("config_entry")
class ConfigEntrySelector(Selector[ConfigEntrySelectorConfig]):
    """Selector of a config entry."""

    selector_type = "config_entry"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("integration"): str,
        }
    )

    def __init__(self, config: ConfigEntrySelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        config: str = probatio.Schema(str)(data)
        return config


class ConstantSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a constant selector config."""

    label: str
    translation_key: str
    value: str | int | bool


@SELECTORS.register("constant")
class ConstantSelector(Selector[ConstantSelectorConfig]):
    """Constant selector."""

    selector_type = "constant"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("label"): str,
            probatio.Optional("translation_key"): cv.string,
            probatio.Required("value"): probatio.Any(str, int, bool),
        }
    )

    def __init__(self, config: ConstantSelectorConfig) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        probatio.Schema(self.config["value"])(data)
        return self.config["value"]


class ConversationAgentSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a conversation agent selector config."""

    language: str


@SELECTORS.register("conversation_agent")
class ConversationAgentSelector(Selector[ConversationAgentSelectorConfig]):
    """Selector for a conversation agent."""

    selector_type = "conversation_agent"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("language"): str,
        }
    )

    def __init__(self, config: ConversationAgentSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        agent: str = probatio.Schema(str)(data)
        return agent


class CountrySelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a country selector config."""

    countries: list[str]
    no_sort: bool


@SELECTORS.register("country")
class CountrySelector(Selector[CountrySelectorConfig]):
    """Selector for a single-choice country select."""

    selector_type = "country"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("countries"): [str],
            probatio.Optional("no_sort", default=False): cv.boolean,
        }
    )

    def __init__(self, config: CountrySelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        country: str = probatio.Schema(str)(data)
        if "countries" in self.config and (
            country not in self.config["countries"] or country not in COUNTRIES
        ):
            raise probatio.Invalid(f"Value {country} is not a valid option")
        return country


class DateSelectorConfig(BaseSelectorConfig):
    """Class to represent a date selector config."""


@SELECTORS.register("date")
class DateSelector(Selector[DateSelectorConfig]):
    """Selector of a date."""

    selector_type = "date"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: DateSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        cv.date(data)
        return data


class DateTimeSelectorConfig(BaseSelectorConfig):
    """Class to represent a date time selector config."""


@SELECTORS.register("datetime")
class DateTimeSelector(Selector[DateTimeSelectorConfig]):
    """Selector of a datetime."""

    selector_type = "datetime"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: DateTimeSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        cv.datetime(data)
        return data


class DeviceClassSelectorContext(TypedDict, total=False):
    """Class to represent a device class selector context."""

    filter_unit_of_measurement: str


class DeviceClassSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a device class selector config."""

    domain: Required[Platform]
    multiple: bool
    # Maps context keys to the names of the fields providing their value
    context: DeviceClassSelectorContext


@cache
def _enum_options(domain: str, enum_name: str) -> list[str]:
    """Return a cached lookup of enum options for a domain.

    This will import a module from disk and is run from an executor when
    loading the services schema files.
    """
    module = importlib.import_module(f"homeassistant.components.{domain}")
    enum = getattr(module, enum_name)

    return [element.value for element in enum]


@SELECTORS.register("device_class")
class DeviceClassSelector(Selector[DeviceClassSelectorConfig]):
    """Selector for device class."""

    selector_type = "device_class"
    allowed_context_keys = ReadOnlyDict(
        {
            # Filters the available device classes based on the unit of measurement
            "filter_unit_of_measurement": frozenset({"unit_of_measurement"}),
        }
    )

    SUPPORTED_PLATFORMS = {
        Platform.BINARY_SENSOR: "BinarySensorDeviceClass",
        Platform.BUTTON: "ButtonDeviceClass",
        Platform.COVER: "CoverDeviceClass",
        Platform.EVENT: "EventDeviceClass",
        Platform.HUMIDIFIER: "HumidifierDeviceClass",
        Platform.INFRARED: "InfraredDeviceClass",
        Platform.MEDIA_PLAYER: "MediaPlayerDeviceClass",
        Platform.NUMBER: "NumberDeviceClass",
        Platform.SENSOR: "SensorDeviceClass",
        Platform.SWITCH: "SwitchDeviceClass",
        Platform.UPDATE: "UpdateDeviceClass",
        Platform.VALVE: "ValveDeviceClass",
    }

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Required("domain"): probatio.All(
                probatio.In(SUPPORTED_PLATFORMS), lambda val: Platform(val).value
            ),
            probatio.Optional("multiple", default=False): cv.boolean,
            probatio.Optional("context"): {
                probatio.Optional("filter_unit_of_measurement"): str,
            },
        }
    )

    def __init__(self, config: DeviceClassSelectorConfig) -> None:
        """Instantiate a device class selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        valid_options = _enum_options(
            self.config["domain"], self.SUPPORTED_PLATFORMS[self.config["domain"]]
        )
        options_schema = probatio.In(valid_options)

        if not self.config["multiple"]:
            return options_schema(probatio.Schema(str)(data))
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return [options_schema(probatio.Schema(str)(val)) for val in data]


class DeviceSelectorConfig(BaseSelectorConfig, DeviceFilterSelectorConfig, total=False):
    """Class to represent a device selector config."""

    entity: EntityFilterSelectorConfig | list[EntityFilterSelectorConfig]
    multiple: bool
    filter: DeviceFilterSelectorConfig | list[DeviceFilterSelectorConfig]


@SELECTORS.register("device")
class DeviceSelector(Selector[DeviceSelectorConfig]):
    """Selector of a single or list of devices."""

    selector_type = "device"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            **_LEGACY_DEVICE_SELECTOR_CONFIG_SCHEMA_DICT,
            # Device has to contain entities matching this selector
            probatio.Optional("entity"): probatio.All(
                probatio.EnsureList(), [ENTITY_FILTER_SELECTOR_CONFIG_SCHEMA]
            ),
            probatio.Optional("multiple", default=False): cv.boolean,
            probatio.Optional("filter"): probatio.All(
                probatio.EnsureList(),
                [DEVICE_FILTER_SELECTOR_CONFIG_SCHEMA],
            ),
        },
    )

    def __init__(self, config: DeviceSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str | list[str]:
        """Validate the passed selection."""
        if not self.config["multiple"]:
            device_id: str = probatio.Schema(str)(data)
            return device_id
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return [probatio.Schema(str)(val) for val in data]


class DurationSelectorMode(StrEnum):
    """Possible modes for a duration selector."""

    POSITIVE = "positive"
    SIGNED = "signed"
    OFFSET = "offset"


class DurationSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a duration selector config."""

    enable_day: bool
    enable_second: bool
    enable_millisecond: bool
    allow_negative: bool
    mode: DurationSelectorMode


def _validate_duration_selector_mode(config: dict[str, Any]) -> dict[str, Any]:
    if "allow_negative" not in config or "mode" not in config:
        return config
    if (config["mode"] == DurationSelectorMode.POSITIVE) == config["allow_negative"]:
        raise probatio.Invalid(f"allow_negative conflicts with mode {config['mode']}")
    return config


@SELECTORS.register("duration")
class DurationSelector(Selector[DurationSelectorConfig]):
    """Selector for a duration."""

    selector_type = "duration"

    CONFIG_SCHEMA = probatio.All(
        make_selector_config_schema(
            {
                # Enable day field in frontend. A selection with `days` set is allowed
                # even if `enable_day` is not set
                probatio.Optional("enable_day"): cv.boolean,
                # Enable seconds field in frontend.
                probatio.Optional("enable_second", default=True): cv.boolean,
                # Enable millisecond field in frontend.
                probatio.Optional("enable_millisecond"): cv.boolean,
                # Legacy alias of mode signed, provided for backwards compatibility
                # and feature frozen. New configs should use `mode` instead.
                probatio.Optional("allow_negative"): cv.boolean,
                probatio.Optional("mode"): probatio.All(
                    probatio.Coerce(DurationSelectorMode), lambda val: val.value
                ),
            }
        ),
        _validate_duration_selector_mode,
    )

    def __init__(self, config: DurationSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    @property
    def allows_negative(self) -> bool:
        """Return whether the selector allows a negative duration."""
        mode = self.config.get("mode", DurationSelectorMode.POSITIVE)
        return mode != DurationSelectorMode.POSITIVE or bool(
            self.config.get("allow_negative", False)
        )

    def __call__(self, data: Any) -> dict[str, float]:
        """Validate the passed selection."""
        if self.allows_negative:
            cv.time_period_dict(data)
        else:
            cv.positive_time_period_dict(data)
        return cast(dict[str, float], data)


class EntitySelectorConfig(
    BaseSelectorConfig, _LegacyEntityFilterSelectorConfig, total=False
):
    """Class to represent an entity selector config."""

    # Note: The class inherits _LegacyEntityFilterSelectorConfig to keep
    # support for legacy entity filter at top level for backwards compatibility,
    # new entity filter options should be added under the `filter` key instead.

    exclude_entities: list[str]
    include_entities: list[str]
    multiple: bool
    reorder: bool
    filter: (
        EntityWithDeviceFilterSelectorConfig
        | list[EntityWithDeviceFilterSelectorConfig]
    )


@SELECTORS.register("entity")
class EntitySelector(Selector[EntitySelectorConfig]):
    """Selector of a single or list of entities."""

    selector_type = "entity"

    CONFIG_SCHEMA = probatio.All(
        make_selector_config_schema(
            {
                **_LEGACY_ENTITY_SELECTOR_CONFIG_SCHEMA_DICT,
                probatio.Optional("exclude_entities"): [str],
                probatio.Optional("include_entities"): [str],
                probatio.Optional("multiple", default=False): cv.boolean,
                probatio.Optional("reorder", default=False): cv.boolean,
                probatio.Optional("filter"): probatio.All(
                    probatio.EnsureList(),
                    [ENTITY_WITH_DEVICE_FILTER_SELECTOR_CONFIG_SCHEMA],
                ),
            }
        ),
        _validate_selector_reorder_config,
    )

    def __init__(self, config: EntitySelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str | list[str]:
        """Validate the passed selection."""

        include_entities = self.config.get("include_entities")
        exclude_entities = self.config.get("exclude_entities")

        def validate(e_or_u: str) -> str:
            e_or_u = cv.entity_id_or_uuid(e_or_u)
            if not valid_entity_id(e_or_u):
                return e_or_u
            if allowed_domains := probatio.EnsureList()(self.config.get("domain")):
                domain = split_entity_id(e_or_u)[0]
                if domain not in allowed_domains:
                    raise probatio.Invalid(
                        f"Entity {e_or_u} belongs to domain {domain}, "
                        f"expected {allowed_domains}"
                    )
            if include_entities:
                probatio.In(include_entities)(e_or_u)
            if exclude_entities:
                probatio.NotIn(exclude_entities)(e_or_u)
            return e_or_u

        if not self.config["multiple"]:
            return validate(data)
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return cast(list, probatio.Schema([validate])(data))  # Output is a list


class FileSelectorConfig(BaseSelectorConfig):
    """Class to represent a file selector config."""

    accept: str  # required


@SELECTORS.register("file")
class FileSelector(Selector[FileSelectorConfig]):
    """Selector of a file."""

    selector_type = "file"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            # https://developer.mozilla.org/en-US/docs/Web/HTML/Element/input/file#accept
            probatio.Required("accept"): str,
        }
    )

    def __init__(self, config: FileSelectorConfig) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        if not isinstance(data, str):
            raise probatio.Invalid("Value should be a string")

        UUID(data)

        return data


class FloorSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a floor selector config."""

    entity: EntityFilterSelectorConfig | list[EntityFilterSelectorConfig]
    device: DeviceFilterSelectorConfig | list[DeviceFilterSelectorConfig]
    multiple: bool


@SELECTORS.register("floor")
class FloorSelector(Selector[FloorSelectorConfig]):
    """Selector of a single or list of floors."""

    selector_type = "floor"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("entity"): probatio.All(
                probatio.EnsureList(),
                [ENTITY_FILTER_SELECTOR_CONFIG_SCHEMA],
            ),
            probatio.Optional("device"): probatio.All(
                probatio.EnsureList(),
                [DEVICE_FILTER_SELECTOR_CONFIG_SCHEMA],
            ),
            probatio.Optional("multiple", default=False): cv.boolean,
        }
    )

    def __init__(self, config: FloorSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str | list[str]:
        """Validate the passed selection."""
        if not self.config["multiple"]:
            floor_id: str = probatio.Schema(str)(data)
            return floor_id
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return [probatio.Schema(str)(val) for val in data]


class IconSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent an icon selector config."""

    placeholder: str


@SELECTORS.register("icon")
class IconSelector(Selector[IconSelectorConfig]):
    """Selector for an icon."""

    selector_type = "icon"

    CONFIG_SCHEMA = make_selector_config_schema(
        {probatio.Optional("placeholder"): str}
        # Frontend also has a fallbackPath option, this is not used by core
    )

    def __init__(self, config: IconSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        icon: str = probatio.Schema(str)(data)
        return icon


def _validate_image_region_selector_config(config: Any) -> Any:
    """Validate that max_points is not lower than min_points."""
    if config.get("max_points", config["min_points"]) < config["min_points"]:
        raise probatio.Invalid("max_points can not be lower than min_points")
    return config


class ImageRegionSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent an image region selector config."""

    entity_id: str
    min_points: int
    max_points: int


@SELECTORS.register("image_region")
class ImageRegionSelector(Selector[ImageRegionSelectorConfig]):
    """Selector for a region of an image, as polygon corners in percent.

    The corners are in percent of the image width and height from the top
    left. The polygon is closed implicitly, the first corner is not repeated.
    """

    selector_type = "image_region"

    allowed_context_keys = ReadOnlyDict(
        {
            # Draws on the image of the selected entity
            "filter_entity": frozenset({EntitySelector.selector_type})
        }
    )

    CONFIG_SCHEMA = probatio.All(
        make_selector_config_schema(
            {
                # The image source, if not given by the context
                probatio.Optional("entity_id"): cv.entity_domain("camera"),
                probatio.Optional("min_points", default=3): probatio.All(
                    probatio.Coerce(int), probatio.Range(min=3)
                ),
                probatio.Optional("max_points"): probatio.All(
                    probatio.Coerce(int), probatio.Range(min=3)
                ),
            }
        ),
        _validate_image_region_selector_config,
    )

    DATA_SCHEMA = probatio.Schema(
        {
            probatio.Required("x"): probatio.All(
                probatio.Coerce(float), probatio.Range(min=0, max=100)
            ),
            probatio.Required("y"): probatio.All(
                probatio.Coerce(float), probatio.Range(min=0, max=100)
            ),
        }
    )

    def __init__(self, config: ImageRegionSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> list[dict[str, float]]:
        """Validate the passed selection."""
        points: list[dict[str, float]] = probatio.All(
            [self.DATA_SCHEMA],
            probatio.Length(
                min=self.config["min_points"], max=self.config.get("max_points")
            ),
        )(data)
        return points


class LabelSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a label selector config."""

    multiple: bool


@SELECTORS.register("label")
class LabelSelector(Selector[LabelSelectorConfig]):
    """Selector of a single or list of labels."""

    selector_type = "label"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("multiple", default=False): cv.boolean,
        }
    )

    def __init__(self, config: LabelSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str | list[str]:
        """Validate the passed selection."""
        if not self.config["multiple"]:
            label_id: str = probatio.Schema(str)(data)
            return label_id
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return [probatio.Schema(str)(val) for val in data]


class LanguageSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a language selector config."""

    languages: list[str]
    native_name: bool
    no_sort: bool


@SELECTORS.register("language")
class LanguageSelector(Selector[LanguageSelectorConfig]):
    """Selector for a language."""

    selector_type = "language"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("languages"): [str],
            probatio.Optional("native_name", default=False): cv.boolean,
            probatio.Optional("no_sort", default=False): cv.boolean,
        }
    )

    def __init__(self, config: LanguageSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        language: str = probatio.Schema(str)(data)
        if "languages" in self.config and language not in self.config["languages"]:
            raise probatio.Invalid(f"Value {language} is not a valid option")
        return language


class LocationSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a location selector config."""

    radius: bool
    icon: str


@SELECTORS.register("location")
class LocationSelector(Selector[LocationSelectorConfig]):
    """Selector for a location."""

    selector_type = "location"

    CONFIG_SCHEMA = make_selector_config_schema(
        {probatio.Optional("radius"): bool, probatio.Optional("icon"): str}
    )
    DATA_SCHEMA = probatio.Schema(
        {
            probatio.Required("latitude"): cv.latitude,
            probatio.Required("longitude"): cv.longitude,
            probatio.Optional("radius"): probatio.Coerce(float),
        }
    )

    def __init__(self, config: LocationSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> dict[str, float]:
        """Validate the passed selection."""
        location: dict[str, float] = self.DATA_SCHEMA(data)
        return location


class MediaSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a media selector config."""

    accept: list[str]
    multiple: bool
    image_upload: bool


@SELECTORS.register("media")
class MediaSelector(Selector[MediaSelectorConfig]):
    """Selector for media."""

    selector_type = "media"

    allowed_context_keys = ReadOnlyDict(
        {
            # Filters the available media based on the selected entity
            "filter_entity": frozenset({EntitySelector.selector_type})
        }
    )

    CONFIG_SCHEMA = probatio.All(
        make_selector_config_schema(
            {
                probatio.Optional("accept"): [str],
                probatio.Optional("multiple", default=False): cv.boolean,
                probatio.Optional("image_upload", default=False): cv.boolean,
            }
        ),
        _validate_media_selector_config,
    )
    DATA_SCHEMA = probatio.Schema(
        {
            # If accept is set, the entity_id field will not be present
            probatio.Optional("entity_id"): cv.entity_id_or_uuid,
            # Although marked as optional in frontend, this field is required
            probatio.Required("media_content_id"): str,
            # Although marked as optional in frontend, this field is required
            probatio.Required("media_content_type"): str,
            # Data used by frontend for decoration.
            probatio.Optional("metadata"): dict,
        }
    )

    def __init__(self, config: MediaSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> dict[str, Any] | list[dict[str, Any]]:
        """Validate the passed selection."""
        item_schema_dict = {
            key: value
            for key, value in self.DATA_SCHEMA.schema.items()
            if key != "entity_id"
        }

        if "accept" not in self.config:
            # If accept is not set, the entity_id field is required
            item_schema_dict[probatio.Required("entity_id")] = cv.entity_id_or_uuid

        item_schema = probatio.Schema(item_schema_dict)

        if not self.config["multiple"]:
            media: dict[str, Any] = item_schema(data)
            return media

        # Backwards compatibility for places that now accept multiple items
        if not isinstance(data, list):
            data = [data]

        return [item_schema(item) for item in data]


class NumberSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a number selector config."""

    min: float
    max: float
    step: float | Literal["any"]
    unit_of_measurement: str
    mode: NumberSelectorMode
    translation_key: str


class NumberSelectorMode(StrEnum):
    """Possible modes for a number selector."""

    BOX = "box"
    SLIDER = "slider"


def validate_slider(data: Any) -> Any:
    """Validate configuration."""
    has_min_max = "min" in data and "max" in data

    if "mode" not in data:
        data["mode"] = "slider" if has_min_max else "box"

    if data["mode"] == "slider" and not has_min_max:
        raise probatio.Invalid("min and max are required in slider mode")

    data.setdefault("step", 1.0 if data["mode"] == "slider" else "any")

    return data


@SELECTORS.register("number")
class NumberSelector(Selector[NumberSelectorConfig]):
    """Selector of a numeric value."""

    selector_type = "number"

    CONFIG_SCHEMA = probatio.All(
        make_selector_config_schema(
            {
                probatio.Optional("min"): probatio.Coerce(float),
                probatio.Optional("max"): probatio.Coerce(float),
                # Controls slider steps, and up/down keyboard binding for the box
                # user input is not rounded
                probatio.Optional("step"): probatio.Any(
                    "any",
                    probatio.All(probatio.Coerce(float), probatio.Range(min=1e-3)),
                ),
                probatio.Optional(CONF_UNIT_OF_MEASUREMENT): str,
                probatio.Optional(CONF_MODE): probatio.All(
                    probatio.Coerce(NumberSelectorMode), lambda val: val.value
                ),
                probatio.Optional("translation_key"): str,
            }
        ),
        validate_slider,
    )

    def __init__(self, config: NumberSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> float:
        """Validate the passed selection."""
        value: float = probatio.Coerce(float)(data)

        if "min" in self.config and value < self.config["min"]:
            raise probatio.Invalid(f"Value {value} is too small")

        if "max" in self.config and value > self.config["max"]:
            raise probatio.Invalid(f"Value {value} is too large")

        return value


class NumericThresholdSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a numeric threshold selector config."""

    mode: Required[NumericThresholdMode]
    unit_of_measurement: list[str | None]
    number: NumberSelectorConfig
    entity: EntityFilterSelectorConfig | list[EntityFilterSelectorConfig]


class NumericThresholdMode(StrEnum):
    """Possible modes for a numeric threshold selector."""

    CROSSED = "crossed"  # value crossed a threshold
    CHANGED = "changed"  # value changed and is matching the threshold
    IS = "is"  # value is matching the threshold


class NumericThresholdType(StrEnum):
    """Possible threshold types for a numeric threshold selector."""

    ABOVE = "above"
    BELOW = "below"
    BETWEEN = "between"
    OUTSIDE = "outside"
    ANY = "any"


class NumericThresholdActiveChoice(StrEnum):
    """Possible active choices for a numeric threshold value entry."""

    NUMBER = "number"
    ENTITY = "entity"


def _extract_numeric_threshold_entry(data: dict[str, Any]) -> dict[str, Any]:
    """Extract only the relevant fields from a threshold value entry.

    When active_choice is present, keep only the chosen field and
    unit_of_measurement (only for the number choice), then drop active_choice.
    """
    active_choice = data.get("active_choice")
    if active_choice is None:
        return data
    if active_choice == NumericThresholdActiveChoice.ENTITY:
        return {"entity": data["entity"]}
    result: dict[str, Any] = {"number": data["number"]}
    if "unit_of_measurement" in data:
        result["unit_of_measurement"] = data["unit_of_measurement"]
    return result


def _validate_numeric_threshold_active_choice(
    data: dict[str, Any],
) -> dict[str, Any]:
    """Validate that active_choice matches an existing key in the entry."""
    if "active_choice" not in data and "number" in data and "entity" in data:
        raise probatio.Invalid(
            "Value entry contains both 'number' and 'entity';"
            " set 'active_choice' to disambiguate"
        )
    if "active_choice" not in data:
        return data
    active_choice = data["active_choice"]
    if active_choice not in data:
        raise probatio.Invalid(
            f"active_choice is '{active_choice}' but '{active_choice}' key is missing"
        )
    return data


_NUMERIC_THRESHOLD_VALUE_ENTRY_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Optional("active_choice"): probatio.All(
                probatio.Coerce(NumericThresholdActiveChoice), lambda val: val.value
            ),
            probatio.Optional("number"): probatio.Coerce(float),
            probatio.Optional("entity"): cv.entity_id,
            probatio.Optional("unit_of_measurement"): probatio.Any(str, None),
        }
    ),
    probatio.Any(
        probatio.Schema(
            {probatio.Required("number"): object}, extra=probatio.ALLOW_EXTRA
        ),
        probatio.Schema(
            {probatio.Required("entity"): object}, extra=probatio.ALLOW_EXTRA
        ),
        msg="Value entry must contain at least one of 'number' or 'entity'",
    ),
    _validate_numeric_threshold_active_choice,
    _extract_numeric_threshold_entry,
)


def _validate_numeric_threshold_range[_T: dict[str, Any]](value: _T) -> _T:
    """Validate that value_min is not greater than value_max for numeric entries."""
    threshold_type = value.get("type")
    if threshold_type not in (
        NumericThresholdType.BETWEEN,
        NumericThresholdType.OUTSIDE,
    ):
        return value
    min_entry = value.get("value_min", {})
    max_entry = value.get("value_max", {})
    min_number = min_entry.get("number")
    max_number = max_entry.get("number")
    if min_number is not None and max_number is not None and min_number > max_number:
        raise probatio.Invalid(
            f"value_min ({min_number}) must not be greater than"
            f" value_max ({max_number})"
        )
    return value


_NUMERIC_THRESHOLD_VALUE_SCHEMA = probatio.All(
    probatio.Any(
        probatio.Schema(
            {
                probatio.Required("type"): probatio.In(
                    [NumericThresholdType.ABOVE, NumericThresholdType.BELOW]
                ),
                probatio.Required("value"): _NUMERIC_THRESHOLD_VALUE_ENTRY_SCHEMA,
            }
        ),
        probatio.Schema(
            {
                probatio.Required("type"): probatio.In(
                    [NumericThresholdType.BETWEEN, NumericThresholdType.OUTSIDE]
                ),
                probatio.Required("value_min"): _NUMERIC_THRESHOLD_VALUE_ENTRY_SCHEMA,
                probatio.Required("value_max"): _NUMERIC_THRESHOLD_VALUE_ENTRY_SCHEMA,
            }
        ),
        probatio.Schema(
            {
                probatio.Required("type"): probatio.In([NumericThresholdType.ANY]),
            }
        ),
    ),
    _validate_numeric_threshold_range,
)


def _validate_numeric_threshold_unit[_T: dict[str, Any]](
    allowed_units: list[str | None],
) -> Callable[[_T], _T]:
    """Generate a validator that checks unit_of_measurement against an allowed list."""

    def _validate(value: _T) -> _T:
        threshold_type = value.get("type")
        if threshold_type in (
            NumericThresholdType.ABOVE,
            NumericThresholdType.BELOW,
        ):
            entries: tuple[dict[str, Any], ...] = (value.get("value", {}),)
        else:
            entries = (value.get("value_min", {}), value.get("value_max", {}))
        for entry in entries:
            if "number" not in entry:
                continue
            if "unit_of_measurement" not in entry:
                raise probatio.Invalid(
                    f"Missing unit_of_measurement, expected one of {allowed_units}"
                )
            unit = entry["unit_of_measurement"]
            if unit not in allowed_units:
                raise probatio.Invalid(
                    f"Invalid unit_of_measurement '{unit}',"
                    f" expected one of {allowed_units}"
                )
        return value

    return _validate


def _validate_numeric_threshold_not_any[_T: dict[str, Any]](value: _T) -> _T:
    """Validate that the threshold type is not 'any'."""
    if value.get("type") == NumericThresholdType.ANY:
        raise probatio.Invalid(
            "Threshold type 'any' is only allowed when mode is 'changed'"
        )
    return value


def _validate_numeric_threshold_number_range[_T: dict[str, Any]](
    number_config: dict[str, Any],
) -> Callable[[_T], _T]:
    """Generate a validator that checks numeric values against min/max config."""
    min_value: float | None = number_config.get("min")
    max_value: float | None = number_config.get("max")

    def _validate(value: _T) -> _T:
        threshold_type = value.get("type")
        if threshold_type in (
            NumericThresholdType.ABOVE,
            NumericThresholdType.BELOW,
        ):
            entries: tuple[dict[str, Any], ...] = (value.get("value", {}),)
        else:
            entries = (value.get("value_min", {}), value.get("value_max", {}))
        for entry in entries:
            if "number" not in entry:
                continue
            number = entry["number"]
            if min_value is not None and number < min_value:
                raise probatio.Invalid(
                    f"Value {number} is less than the minimum {min_value}"
                )
            if max_value is not None and number > max_value:
                raise probatio.Invalid(
                    f"Value {number} is greater than the maximum {max_value}"
                )
        return value

    return _validate


@SELECTORS.register("numeric_threshold")
class NumericThresholdSelector(Selector[NumericThresholdSelectorConfig]):
    """Selector of a numeric threshold condition."""

    selector_type = "numeric_threshold"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Required("mode"): probatio.All(
                probatio.Coerce(NumericThresholdMode), lambda val: val.value
            ),
            probatio.Optional("unit_of_measurement"): [probatio.Any(str, None)],
            probatio.Optional("number"): NumberSelector.CONFIG_SCHEMA,
            probatio.Optional("entity"): probatio.All(
                probatio.EnsureList(), [ENTITY_FILTER_SELECTOR_CONFIG_SCHEMA]
            ),
        }
    )

    def __init__(self, config: NumericThresholdSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        validators: list[Callable[[Any], Any]] = [_NUMERIC_THRESHOLD_VALUE_SCHEMA]
        mode = self.config["mode"]
        if mode != NumericThresholdMode.CHANGED:
            validators.append(_validate_numeric_threshold_not_any)
        if allowed_units := self.config.get("unit_of_measurement"):
            validators.append(_validate_numeric_threshold_unit(allowed_units))
        if number_config := cast(dict[str, Any] | None, self.config.get("number")):
            validators.append(_validate_numeric_threshold_number_range(number_config))
        return probatio.All(*validators)(data)


class ObjectSelectorField(TypedDict, total=False):
    """Class to represent an object selector fields dict."""

    default: Any
    label: str
    required: bool
    selector: Required[Selector | dict[str, Any]]


class ObjectSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent an object selector config."""

    fields: dict[str, ObjectSelectorField]
    multiple: bool
    label_field: str
    description_field: str
    translation_key: str


@SELECTORS.register("object")
class ObjectSelector(Selector[ObjectSelectorConfig]):
    """Selector for an arbitrary object."""

    selector_type = "object"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("fields"): {
                str: {
                    probatio.Required("selector"): probatio.Any(
                        Selector, validate_selector
                    ),
                    probatio.Optional("default"): cv.match_all,
                    probatio.Optional("required"): bool,
                    probatio.Optional("label"): str,
                }
            },
            probatio.Optional("multiple", default=False): bool,
            probatio.Optional("label_field"): str,
            probatio.Optional("description_field"): str,
            probatio.Optional("translation_key"): str,
        }
    )

    def __init__(self, config: ObjectSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    @override
    def serialize(self) -> dict[str, dict[str, ObjectSelectorConfig]]:
        """Serialize ObjectSelector for to_field_list."""
        _config = deepcopy(self.config)
        if "fields" in _config:
            for field_items in _config["fields"].values():
                if isinstance(field_items["selector"], Selector):
                    field_items["selector"] = field_items["selector"].serialize()[
                        "selector"
                    ]
        return {"selector": {self.selector_type: _config}}

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        if "fields" not in self.config:
            # Return data if no fields are defined
            return data

        if not isinstance(data, (list, dict)):
            raise probatio.Invalid("Value should be a dict or a list of dicts")
        if isinstance(data, list) and not self.config["multiple"]:
            raise probatio.Invalid("Value should not be a list")
        if not isinstance(data, list) and self.config["multiple"]:
            raise probatio.Invalid("Value should be a list")

        test_data = data if isinstance(data, list) else [data]

        for _config in test_data:
            for field, field_data in self.config["fields"].items():
                if field_data.get("required") and field not in _config:
                    raise probatio.Invalid(f"Field {field} is required")
                if field in _config:
                    field_selector = field_data["selector"]
                    if isinstance(field_selector, Selector):
                        field_selector(_config[field])  # type: ignore[operator]
                    else:
                        selector(field_selector)(_config[field])  # type: ignore[operator]

            for key in _config:
                if key not in self.config["fields"]:
                    raise probatio.Invalid(f"Field {key} is not allowed")

        return data


class QrErrorCorrectionLevel(StrEnum):
    """Possible error correction levels for QR code selector."""

    LOW = "low"
    MEDIUM = "medium"
    QUARTILE = "quartile"
    HIGH = "high"


class QrCodeSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a QR code selector config."""

    data: str
    scale: int
    error_correction_level: QrErrorCorrectionLevel


@SELECTORS.register("qr_code")
class QrCodeSelector(Selector[QrCodeSelectorConfig]):
    """QR code selector."""

    selector_type = "qr_code"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Required("data"): str,
            probatio.Optional("scale"): int,
            probatio.Optional("error_correction_level"): probatio.All(
                probatio.Coerce(QrErrorCorrectionLevel), lambda val: val.value
            ),
        }
    )

    def __init__(self, config: QrCodeSelectorConfig) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        probatio.Schema(probatio.Any(str, None))(data)
        return self.config["data"]


select_option = probatio.All(
    dict,
    probatio.Schema(
        {
            probatio.Required("value"): str,
            probatio.Required("label"): str,
        }
    ),
)


class SelectOptionDict(TypedDict):
    """Class to represent a select option dict."""

    value: str
    label: str


class SelectSelectorMode(StrEnum):
    """Possible modes for a select selector."""

    LIST = "list"
    DROPDOWN = "dropdown"


class SelectSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a select selector config."""

    options: Required[Sequence[SelectOptionDict] | Sequence[str]]
    multiple: bool
    custom_value: bool
    mode: SelectSelectorMode
    translation_key: str
    sort: bool


@SELECTORS.register("select")
class SelectSelector(Selector[SelectSelectorConfig]):
    """Selector for a single-choice input select."""

    selector_type = "select"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Required("options"): probatio.All(
                probatio.Any([str], [select_option])
            ),
            probatio.Optional("multiple", default=False): cv.boolean,
            probatio.Optional("custom_value", default=False): cv.boolean,
            probatio.Optional("mode"): probatio.All(
                probatio.Coerce(SelectSelectorMode), lambda val: val.value
            ),
            probatio.Optional("translation_key"): cv.string,
            probatio.Optional("sort", default=False): cv.boolean,
        }
    )

    def __init__(self, config: SelectSelectorConfig) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        options: Sequence[str] = []
        if config_options := self.config["options"]:
            if isinstance(config_options[0], str):
                options = cast(Sequence[str], config_options)
            else:
                options = [
                    option["value"]
                    for option in cast(Sequence[SelectOptionDict], config_options)
                ]

        parent_schema: probatio.In | probatio.Any = probatio.In(options)
        if self.config["custom_value"]:
            parent_schema = probatio.Any(parent_schema, str)

        if not self.config["multiple"]:
            return parent_schema(probatio.Schema(str)(data))
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return [parent_schema(probatio.Schema(str)(val)) for val in data]


class SerialPortSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a serial port selector config."""

    extra_recommended_domains: list[str]


@SELECTORS.register("serial_port")
class SerialPortSelector(Selector[SerialPortSelectorConfig]):
    """Selector for a serial port."""

    selector_type = "serial_port"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("extra_recommended_domains"): [str],
        }
    )

    def __init__(self, config: SerialPortSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        serial: str = probatio.Schema(str)(data)
        return serial


class StateClassSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a sensor state class selector config."""

    multiple: bool
    state_classes: Sequence[str | SensorStateClass]


@SELECTORS.register("state_class")
class StateClassSelector(Selector[StateClassSelectorConfig]):
    """Selector for sensor state class."""

    selector_type = "state_class"

    @staticmethod
    def _valid_state_classes(options: list[str]) -> list[str]:
        """Validate state classes and raise if invalid."""
        probatio.In(_enum_options(Platform.SENSOR, "SensorStateClass"))(options)
        return options

    CONFIG_SCHEMA = probatio.All(
        make_selector_config_schema(
            {
                probatio.Optional("multiple", default=False): cv.boolean,
                probatio.Optional("state_classes"): probatio.All(
                    probatio.EnsureList(), [str], [_valid_state_classes]
                ),
            },
        ),
    )

    def __init__(self, config: StateClassSelectorConfig | None = None) -> None:
        """Instantiate a state class selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        state_classes_filter = self.config.get("state_classes")
        valid_options = [
            option
            for option in _enum_options(Platform.SENSOR, "SensorStateClass")
            if state_classes_filter is None or option in state_classes_filter
        ]
        options_schema = probatio.In(valid_options)

        if not self.config["multiple"]:
            return options_schema(probatio.Schema(str)(data))
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return [options_schema(probatio.Schema(str)(val)) for val in data]


class StateSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a state selector config."""

    entity_id: str
    hide_states: list[str]
    attribute: str
    multiple: bool


@SELECTORS.register("state")
class StateSelector(Selector[StateSelectorConfig]):
    """Selector for an entity state."""

    selector_type = "state"

    allowed_context_keys = ReadOnlyDict(
        {
            # Filters the available states based on the selected entity
            "filter_entity": frozenset({EntitySelector.selector_type}),
            # Filters the available states based on the selected target
            "filter_target": frozenset({"target"}),
            # Only show the attribute values of a specific attribute
            "filter_attribute": frozenset({AttributeSelector.selector_type}),
        }
    )

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("entity_id"): cv.entity_id,
            probatio.Optional("hide_states"): [str],
            probatio.Optional("attribute"): str,
            probatio.Optional("multiple", default=False): cv.boolean,
        }
    )

    def __init__(self, config: StateSelectorConfig) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str | list[str]:
        """Validate the passed selection."""
        if not self.config["multiple"]:
            state: str = probatio.Schema(str)(data)
            return state
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return [probatio.Schema(str)(val) for val in data]


class StatisticSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a statistic selector config."""

    multiple: bool


@SELECTORS.register("statistic")
class StatisticSelector(Selector[StatisticSelectorConfig]):
    """Selector of a single or list of statistics."""

    selector_type = "statistic"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("multiple", default=False): cv.boolean,
        }
    )

    def __init__(self, config: StatisticSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str | list[str]:
        """Validate the passed selection."""

        if not self.config["multiple"]:
            stat: str = probatio.Schema(str)(data)
            return stat
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return [probatio.Schema(str)(val) for val in data]


class TargetSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a target selector config."""

    entity: EntityFilterSelectorConfig | list[EntityFilterSelectorConfig]
    device: DeviceFilterSelectorConfig | list[DeviceFilterSelectorConfig]
    primary_entities_only: bool


# The IDs of one key of a target selection, which may contain templates
type _TargetSelectionIds = str | Template | list[str | Template]


@SELECTORS.register("target")
class TargetSelector(Selector[TargetSelectorConfig]):
    """Selector of a target value (area ID, device ID, entity ID etc).

    Value should follow cv.TARGET_SERVICE_FIELDS format.
    """

    selector_type = "target"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("entity"): probatio.All(
                probatio.EnsureList(),
                [ENTITY_FILTER_SELECTOR_CONFIG_SCHEMA],
            ),
            probatio.Optional("device"): probatio.All(
                probatio.EnsureList(),
                [DEVICE_FILTER_SELECTOR_CONFIG_SCHEMA],
            ),
            probatio.Optional("primary_entities_only"): cv.boolean,
        }
    )

    # We want to transition to not including templates in the target selector.
    TARGET_SELECTION_SCHEMA = probatio.Schema(cv._TARGET_SERVICE_FIELDS_TEMPLATED)  # noqa: SLF001

    def __init__(self, config: TargetSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(
        self, data: Any
    ) -> dict[str, _TargetSelectionIds | dict[str, _TargetSelectionIds]]:
        """Validate the passed selection."""
        target: dict[str, _TargetSelectionIds | dict[str, _TargetSelectionIds]] = (
            self.TARGET_SELECTION_SCHEMA(data)
        )
        return target


class TemplateSelectorConfig(BaseSelectorConfig):
    """Class to represent a template selector config."""


@SELECTORS.register("template")
class TemplateSelector(Selector[TemplateSelectorConfig]):
    """Selector for a template."""

    selector_type = "template"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: TemplateSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        template = cv.template(data)
        return template.template


class TextSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a text selector config."""

    multiline: bool
    prefix: str
    suffix: str
    type: TextSelectorType
    autocomplete: str
    multiple: bool


class TextSelectorType(StrEnum):
    """Enum for text selector types."""

    COLOR = "color"
    DATE = "date"
    DATETIME_LOCAL = "datetime-local"
    EMAIL = "email"
    MONTH = "month"
    NUMBER = "number"
    PASSWORD = "password"
    SEARCH = "search"
    TEL = "tel"
    TEXT = "text"
    TIME = "time"
    URL = "url"
    WEEK = "week"


@SELECTORS.register("text")
class TextSelector(Selector[TextSelectorConfig]):
    """Selector for a multi-line text string."""

    selector_type = "text"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("multiline", default=False): bool,
            probatio.Optional("prefix"): str,
            probatio.Optional("suffix"): str,
            # The "type" controls the input field in the browser, the resulting
            # data can be any string so we don't validate it.
            probatio.Optional("type"): probatio.All(
                probatio.Coerce(TextSelectorType), lambda val: val.value
            ),
            probatio.Optional("autocomplete"): str,
            probatio.Optional("multiple", default=False): bool,
        }
    )

    def __init__(self, config: TextSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str | list[str]:
        """Validate the passed selection."""
        if not self.config["multiple"]:
            text: str = probatio.Schema(str)(data)
            return text
        if not isinstance(data, list):
            raise probatio.Invalid("Value should be a list")
        return [probatio.Schema(str)(val) for val in data]


class ThemeSelectorConfig(BaseSelectorConfig):
    """Class to represent a theme selector config."""


@SELECTORS.register("theme")
class ThemeSelector(Selector[ThemeSelectorConfig]):
    """Selector for a theme."""

    selector_type = "theme"

    CONFIG_SCHEMA = make_selector_config_schema(
        {
            probatio.Optional("include_default", default=False): cv.boolean,
        }
    )

    def __init__(self, config: ThemeSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        theme: str = probatio.Schema(str)(data)
        return theme


class TimeSelectorConfig(BaseSelectorConfig):
    """Class to represent a time selector config."""


@SELECTORS.register("time")
class TimeSelector(Selector[TimeSelectorConfig]):
    """Selector of a time value."""

    selector_type = "time"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: TimeSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str:
        """Validate the passed selection."""
        cv.time(data)
        return cast(str, data)


class TriggerSelectorConfig(BaseSelectorConfig):
    """Class to represent a trigger selector config."""


@SELECTORS.register("trigger")
class TriggerSelector(Selector[TriggerSelectorConfig]):
    """Selector of a trigger sequence (script syntax)."""

    selector_type = "trigger"

    CONFIG_SCHEMA = make_selector_config_schema()

    def __init__(self, config: TriggerSelectorConfig | None = None) -> None:
        """Instantiate a selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> Any:
        """Validate the passed selection."""
        return probatio.Schema(cv.TRIGGER_SCHEMA)(data)


dumper.add_representer(
    Selector,
    lambda dumper, value: dumper.represent_odict(
        dumper, "tag:yaml.org,2002:map", value.serialize()
    ),
)


@cache
def _units_set(dict_name: str, keys: tuple[str, ...]) -> set[str | None] | None:
    """Return a cached lookup of the units allowed for any of the keys.

    Returns None if one of the keys does not limit the units.
    This will import a module from disk and is run from an executor when
    loading the services schema files.
    """
    module = importlib.import_module("homeassistant.components.sensor")
    units_dict: dict[str, set[str | None]] = getattr(module, dict_name)
    non_numeric_device_classes: set[str] = module.NON_NUMERIC_DEVICE_CLASSES

    units: set[str | None] = set()
    for key in keys:
        if key in units_dict:
            units |= units_dict[key]
        elif key in non_numeric_device_classes:
            units.add(None)
        else:
            return None
    return units


class UnitOfMeasurementSelectorContext(TypedDict, total=False):
    """Class to represent a unit of measurement selector context."""

    filter_device_class: str
    filter_state_class: str


class UnitOfMeasurementSelectorConfig(BaseSelectorConfig, total=False):
    """Class to represent a unit of measurement selector config."""

    device_classes: str | list[str] | None
    state_classes: str | list[str] | None
    # Maps context keys to the names of the fields providing their value
    context: UnitOfMeasurementSelectorContext


@SELECTORS.register("unit_of_measurement")
class UnitOfMeasurementSelector(Selector[UnitOfMeasurementSelectorConfig]):
    """Selector for unit of measurement."""

    selector_type = "unit_of_measurement"
    allowed_context_keys = ReadOnlyDict(
        {
            # Filters the available units based on the device class
            "filter_device_class": frozenset({DeviceClassSelector.selector_type}),
            # Filters the available units based on the state class
            "filter_state_class": frozenset({StateClassSelector.selector_type}),
        }
    )

    @staticmethod
    def _valid_state_class(option: str) -> str:
        """Validate state class and raise if invalid."""
        probatio.In(_enum_options(Platform.SENSOR, "SensorStateClass"))(option)
        return option

    @staticmethod
    def _valid_device_class(option: str) -> str:
        """Validate device class and raise if invalid."""
        probatio.In(_enum_options(Platform.SENSOR, "SensorDeviceClass"))(option)
        return option

    @staticmethod
    def _valid_context(
        config: UnitOfMeasurementSelectorConfig,
    ) -> UnitOfMeasurementSelectorConfig:
        """Validate the context does not filter on a fixed option and raise if so."""
        context = config.get("context", {})
        for option, context_key in (
            ("device_classes", "filter_device_class"),
            ("state_classes", "filter_state_class"),
        ):
            if config.get(option) and context_key in context:
                raise probatio.Invalid(
                    f"Context key {context_key} can not be used with {option}"
                )
        return config

    CONFIG_SCHEMA = probatio.All(
        make_selector_config_schema(
            {
                probatio.Optional("device_classes"): probatio.Any(
                    None, probatio.All(probatio.EnsureList(), [_valid_device_class])
                ),
                probatio.Optional("state_classes"): probatio.Any(
                    None, probatio.All(probatio.EnsureList(), [_valid_state_class])
                ),
                probatio.Optional("context"): {
                    probatio.Optional("filter_device_class"): str,
                    probatio.Optional("filter_state_class"): str,
                },
            },
        ),
        _valid_context,
    )

    def __init__(self, config: UnitOfMeasurementSelectorConfig | None = None) -> None:
        """Instantiate a unit of measurement selector."""
        super().__init__(config)

    def __call__(self, data: Any) -> str | None:
        """Validate the passed selection."""

        valid_units_set: set[str | None] | None = None
        # The config schema ensures a list
        if device_classes := cast(list[str] | None, self.config.get("device_classes")):
            valid_units_set = _units_set("DEVICE_CLASS_UNITS", tuple(device_classes))
        if (
            state_classes := cast(list[str] | None, self.config.get("state_classes"))
        ) and (
            state_class_units := _units_set("STATE_CLASS_UNITS", tuple(state_classes))
        ) is not None:
            valid_units_set = (
                state_class_units
                if valid_units_set is None
                else valid_units_set & state_class_units
            )

        unit: str | None
        if valid_units_set is None:
            # If there is no device class or state class units limitation,
            # any (custom) unit is accepted
            unit = probatio.Any(None, str)(data)
            return unit  # type: ignore[no-any-return]

        units_schema = probatio.In(valid_units_set)
        unit = units_schema(data)
        return unit  # type: ignore[no-any-return]
