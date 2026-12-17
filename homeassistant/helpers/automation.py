"""Helpers for automation."""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Any, Final, Self

import probatio

from homeassistant.const import CONF_OPTIONS
from homeassistant.core import HomeAssistant, split_entity_id

from .entity import get_device_class_or_undefined
from .typing import ConfigType, Undefined

CONF_UNIT: Final = "unit"


class AnyDeviceClassType(Enum):
    """Singleton type for matching any device class."""

    _singleton = 0


ANY_DEVICE_CLASS = AnyDeviceClassType._singleton  # noqa: SLF001


@dataclass(frozen=True, slots=True)
class DomainSpec:
    """Describes how to match and extract a value from an entity.

    Used by triggers and conditions.
    """

    device_class: str | AnyDeviceClassType | None = ANY_DEVICE_CLASS
    value_source: str | None = None
    """Attribute name to extract the value from, or None for state.state."""


def filter_by_domain_specs(
    hass: HomeAssistant,
    domain_specs: Mapping[str, DomainSpec],
    entities: set[str],
) -> set[str]:
    """Filter entities matching any of the domain specs."""
    result: set[str] = set()
    for entity_id in entities:
        if not (domain_spec := domain_specs.get(split_entity_id(entity_id)[0])):
            continue
        if (
            domain_spec.device_class is not ANY_DEVICE_CLASS
            and get_device_class_or_undefined(hass, entity_id)
            != domain_spec.device_class
        ):
            continue
        result.add(entity_id)
    return result


def get_absolute_description_key(domain: str, key: str) -> str:
    """Return the absolute description key."""
    if not key.startswith("_"):
        return f"{domain}.{key}"
    key = key[1:]  # Remove leading underscore
    if not key:
        return domain
    return key


def get_relative_description_key(domain: str, key: str) -> str:
    """Return the relative description key."""
    platform, *subtype = key.split(".", 1)
    if platform != domain:
        return f"_{key}"
    if not subtype:
        return "_"
    return subtype[0]


def move_top_level_schema_fields_to_options(
    config: ConfigType, options_schema_dict: dict[probatio.Marker, Any]
) -> ConfigType:
    """Move top-level fields to options.

    This function is used to help migrating old-style configs to new-style configs
    for triggers and conditions.
    If options is already present, the config is returned as-is.
    """
    if CONF_OPTIONS in config:
        return config

    config = config.copy()
    options = config.setdefault(CONF_OPTIONS, {})

    # Move top-level fields to options
    for key_marked in options_schema_dict:
        key = key_marked.schema
        if key in config:
            options[key] = config.pop(key)

    return config


def _base_schema_keys(base_schema: probatio.Schema) -> set[Any]:
    """Return the keys of a base schema."""
    return {
        key.schema if isinstance(key, probatio.Marker) else key
        for key in base_schema.schema
    }


def move_options_fields_to_top_level(
    config: ConfigType, base_schema: probatio.Schema
) -> ConfigType:
    """Move options fields to top-level.

    This function is used to provide backwards compatibility for new-style configs
    for triggers and conditions.

    The config is returned as-is, if any of the following is true:
    - options is not present
    - options is not a dict
    - the config has a key other than options which is not a key of the base_schema

    Those conditions are checked to make it so that only configs that have the structure
    of the new-style are modified, whereas valid old-style configs are preserved.

    The base fields are returned as written for the caller to validate.
    """
    options = config.get(CONF_OPTIONS)

    if not isinstance(options, dict):
        return config

    new_config: ConfigType = config.copy()
    new_config.pop(CONF_OPTIONS)

    base_keys = _base_schema_keys(base_schema)
    if any(key not in base_keys for key in new_config):
        return config

    new_config.update(options)

    return new_config


def _iter_errors(err: probatio.Invalid) -> Generator[probatio.Invalid]:
    """Iterate over the errors of a validation error."""
    if not isinstance(err, probatio.MultipleInvalid):
        yield err
        return
    for sub_err in err.errors:
        yield from _iter_errors(sub_err)


@contextmanager
def validate_top_level_schema_fields_in_options(
    config: ConfigType, options_schema_dict: dict[probatio.Marker, Any]
) -> Generator[ConfigType]:
    """Move top-level fields to options for validation.

    Yields the config returned by move_top_level_schema_fields_to_options. Errors
    raised in the context about options are reported at the top-level, unless
    options was set in the config.
    """
    moved_config = move_top_level_schema_fields_to_options(config, options_schema_dict)
    try:
        yield moved_config
    except probatio.Invalid as err:
        if moved_config is not config:
            for sub_err in _iter_errors(err):
                path = sub_err.path
                if path and path[0] == CONF_OPTIONS:
                    del path[0]
        raise


@contextmanager
def validate_options_fields_at_top_level(
    config: ConfigType, base_schema: probatio.Schema
) -> Generator[ConfigType]:
    """Move options fields to top-level for validation.

    Yields the config returned by move_options_fields_to_top_level. Errors raised
    in the context about a field are reported in options, unless the field was
    set at the top-level.

    The fields of the base schema are not valid in options: they are not moved,
    and an error is raised for each of them when the context exits.
    """
    moved_config = move_options_fields_to_top_level(config, base_schema)
    if moved_config is config:
        yield moved_config
        return

    options = config[CONF_OPTIONS]
    base_keys = _base_schema_keys(base_schema)
    base_key_errors: list[probatio.Invalid] = []
    for key in options:
        if key not in base_keys:
            continue
        if key in config:
            moved_config[key] = config[key]
        else:
            del moved_config[key]
        base_key_errors.append(
            probatio.ExtraKeysInvalid(
                path=[CONF_OPTIONS, key], translation_key="not_a_valid_option"
            )
        )

    try:
        yield moved_config
    except probatio.Invalid as err:
        for sub_err in _iter_errors(err):
            path = sub_err.path
            if (
                path
                and path[0] not in base_keys
                and (path[0] in options or path[0] not in config)
            ):
                sub_err.prepend([CONF_OPTIONS])
        if not base_key_errors:
            raise
        raise probatio.MultipleInvalid([*_iter_errors(err), *base_key_errors]) from err
    if base_key_errors:
        raise probatio.MultipleInvalid(base_key_errors)


@dataclass(frozen=True, kw_only=True)
class ThresholdConfig:
    """Configuration for threshold conditions and triggers."""

    numerical: bool
    entity: str | None
    number: float | None
    unit: str | Undefined | None

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> Self | None:
        """Create ThresholdConfig from config dict."""
        if config is None:
            return None

        entity: str | None = None
        number: float | None = None
        unit: str | Undefined | None = Undefined
        numerical = "number" in config
        if numerical:
            number = config["number"]
            unit = config.get("unit_of_measurement", Undefined)
        else:
            entity = config["entity"]

        return cls(numerical=numerical, number=number, entity=entity, unit=unit)
