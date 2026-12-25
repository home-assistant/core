"""Validation helpers for KNX config schemas."""

from collections.abc import Callable, Mapping
from enum import Enum
import ipaddress
import math
from typing import Any, cast

import probatio
from xknx.dpt import DPTBase, DPTDate, DPTDateTime, DPTEnum, DPTNumeric, DPTString
from xknx.exceptions import CouldNotParseAddress
from xknx.telegram.address import IndividualAddress, parse_device_group_address

from homeassistant.components.number import (
    DEVICE_CLASS_UNITS as NUMBER_DEVICE_CLASS_UNITS,
)
from homeassistant.components.sensor import (
    CONF_STATE_CLASS as CONF_SENSOR_STATE_CLASS,
    DEVICE_CLASS_STATE_CLASSES,
    DEVICE_CLASS_UNITS,
    STATE_CLASS_UNITS,
    SensorDeviceClass,
)
from homeassistant.const import (
    CONF_DEVICE_CLASS,
    CONF_UNIT_OF_MEASUREMENT,
    EntityCategory,
    Platform,
)
from homeassistant.helpers import config_validation as cv

from .const import PLATFORMS_WITHOUT_CONFIG_CATEGORY, NumberConf
from .dpt import DPTInfo, get_supported_dpts

# Device and state classes arrive as plain strings from the UI selectors and as
# their StrEnum from YAML - both look up the same StrEnum keyed entries.
_NUMBER_DEVICE_CLASS_UNITS = cast(Mapping[str, set[Any]], NUMBER_DEVICE_CLASS_UNITS)
_SENSOR_DEVICE_CLASS_UNITS = cast(Mapping[str, set[Any]], DEVICE_CLASS_UNITS)
_SENSOR_DEVICE_CLASS_STATE_CLASSES = cast(
    Mapping[str, set[Any]], DEVICE_CLASS_STATE_CLASSES
)
_SENSOR_STATE_CLASS_UNITS = cast(Mapping[str, set[Any]], STATE_CLASS_UNITS)


def dpt_subclass_validator(dpt_base_class: type[DPTBase]) -> Callable[[Any], str | int]:
    """Validate that value is parsable as given sensor type."""

    def dpt_value_validator(value: Any) -> str | int:
        """Validate that value is parsable as sensor type."""
        if (
            isinstance(value, (str, int))
            and dpt_base_class.parse_transcoder(value) is not None
        ):
            return value
        raise probatio.Invalid(
            f"type '{value}' is not a valid DPT identifier for"
            f" {dpt_base_class.__name__}."
        )

    return dpt_value_validator


dpt_base_type_validator = dpt_subclass_validator(DPTBase)  # type: ignore[type-abstract]
numeric_type_validator = dpt_subclass_validator(DPTNumeric)  # type: ignore[type-abstract]
string_type_validator = dpt_subclass_validator(DPTString)
sensor_type_validator = probatio.Any(numeric_type_validator, string_type_validator)


def _sensor_enum_type_validator(value: Any) -> str | int:
    """Validate that value is an enum DPT supported by sensor entities."""
    if isinstance(value, (str, int)):
        transcoder: type[DPTBase] | None = DPTEnum.parse_transcoder(value)
        if (
            transcoder is not None
            and get_supported_dpts()[transcoder.dpt_number_str()]["sensor_device_class"]
            is SensorDeviceClass.ENUM
        ):
            return value
    raise probatio.Invalid(f"type '{value}' is not a valid enum DPT for sensors.")


# sensor entities additionally support date, datetime and enum values
sensor_entity_type_validator = probatio.Any(
    sensor_type_validator,
    dpt_subclass_validator(DPTDate),
    dpt_subclass_validator(DPTDateTime),
    _sensor_enum_type_validator,
)


def parse_entity_category(value: Any) -> EntityCategory | None:
    """Parse an entity category; `None` and "" (the UI clears with it) mean none."""
    if value is None or value == "":
        return None
    try:
        return EntityCategory(value)
    except ValueError:
        raise probatio.Invalid(
            f"'{value}' is not a valid entity category",
            translation_key="invalid_entity_category",
            placeholders={"value": str(value)},
        ) from None


def entity_category_supported(
    platform: Platform,
) -> Callable[[EntityCategory | None], EntityCategory | None]:
    """Validate a parsed entity category is supported by the platform."""
    valid_categories = set(EntityCategory)
    if platform in PLATFORMS_WITHOUT_CONFIG_CATEGORY:
        valid_categories -= {EntityCategory.CONFIG}

    def validate(entity_category: EntityCategory | None) -> EntityCategory | None:
        """Validate the entity category."""
        if entity_category is not None and entity_category not in valid_categories:
            _options = ", ".join(sorted(valid_categories))
            raise probatio.Invalid(
                f"Entity category '{entity_category}' is not supported by the"
                f" {platform} platform. Valid options are: {_options}",
                translation_key="entity_category_not_supported",
                placeholders={
                    "entity_category": str(entity_category),
                    "platform": str(platform),
                    "options": _options,
                },
            )
        return entity_category

    return validate


def entity_category_validator(platform: Platform) -> probatio.All:
    """Validate the entity category is supported by the platform.

    Works for both, UI and YAML configuration schema.
    """
    return probatio.All(parse_entity_category, entity_category_supported(platform))


def ga_validator(value: Any) -> str | int:
    """Validate that value is parsable as GroupAddress or InternalGroupAddress."""
    if not isinstance(value, (str, int)):
        raise probatio.Invalid(
            f"'{value}' is not a valid KNX group address:"
            f" Invalid type '{type(value).__name__}'",
            translation_key="invalid_group_address",
            placeholders={"value": str(value)},
        )
    try:
        parse_device_group_address(value)
    except CouldNotParseAddress as exc:
        raise probatio.Invalid(
            f"'{value}' is not a valid KNX group address: {exc.message}",
            translation_key="invalid_group_address",
            placeholders={"value": str(value)},
        ) from exc
    return value


def maybe_ga_validator(value: Any) -> str | int | None:
    """Validate a group address or None."""
    # this is a version of probatio.Maybe(ga_validator) that delivers the
    # error message of ga_validator if validation fails.
    return ga_validator(value) if value is not None else None


ga_list_validator = probatio.All(
    probatio.EnsureList(),
    [ga_validator],
    probatio.IsTrue(
        "value must be a group address or a list containing group addresses"
    ),
)

ga_list_validator_optional = probatio.Maybe(
    probatio.All(
        probatio.EnsureList(),
        [ga_validator],
        probatio.Any(
            probatio.IsTrue(), probatio.SetTo(None)
        ),  # avoid empty lists -> None
    )
)

ia_validator = probatio.Any(
    probatio.All(
        str, str.strip, cv.matches_regex(IndividualAddress.ADDRESS_RE.pattern)
    ),
    probatio.All(probatio.Coerce(int), probatio.Range(min=1, max=65535)),
    msg=(
        "value does not match pattern for KNX individual address"
        " '<area>.<line>.<device>' (eg.'1.1.100')"
    ),
)


def ip_v4_validator(value: Any, multicast: bool | None = None) -> str:
    """Validate that value is parsable as IPv4 address.

    Optionally check if address is in a reserved multicast block or is explicitly not.
    """
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError as ex:
        raise probatio.Invalid(
            f"value '{value}' is not a valid IPv4 address: {ex}"
        ) from ex
    if multicast is not None and address.is_multicast != multicast:
        raise probatio.Invalid(
            f"value '{value}' is not a valid IPv4"
            f" {'multicast' if multicast else 'unicast'} address"
        )
    return str(address)


sync_state_validator = probatio.Any(
    probatio.All(probatio.Coerce(int), probatio.Range(min=2, max=1440)),
    cv.boolean,
    cv.matches_regex(r"^(init|expire|every)( \d*)?$"),
)

# entities having a writable group address can omit the state address
# instead of disabling state updates entirely
sync_state_no_false_validator = probatio.All(
    sync_state_validator,
    probatio.IsTrue("Sync state can not be disabled for this platform"),
)


def backwards_compatible_xknx_climate_enum_member(
    enumClass: type[Enum],
) -> probatio.All:
    """Transform a string to an enum member.

    Backwards compatible with member names of xknx 2.x climate DPT Enums
    due to unintentional breaking change in HA 2024.8.
    """

    def _string_transform(value: Any) -> str:
        """Upper and slugify string and substitute old member names.

        Previously this was checked against Enum values instead of names. These
        looked like `FAN_ONLY = "Fan only"`, therefore the upper & replace part.
        """
        if not isinstance(value, str):
            raise probatio.Invalid("value should be a string")
        name = value.upper().replace(" ", "_")
        match name:
            case "NIGHT":
                return "ECONOMY"
            case "FROST_PROTECTION":
                return "BUILDING_PROTECTION"
            case "DRY":
                return "DEHUMIDIFICATION"
            case _:
                return name

    return probatio.All(
        _string_transform,
        probatio.In(enumClass.__members__),
        enumClass.__getitem__,
    )


def validate_number_attributes(
    transcoder: type[DPTNumeric],
    *,
    min_config: float | None,
    max_config: float | None,
    step_config: float | None,
    device_class: str | None,
    unit_of_measurement: str | None,
) -> None:
    """Validate a number entity configurations dependent on configured value type.

    Works for both, UI and YAML configuration schema. `None` means not configured.
    """
    _dpt_error_str = f"DPT {transcoder.dpt_number_str()} '{transcoder.value_type}'"
    dpt_placeholders = {
        "dpt": transcoder.dpt_number_str(),
        "value_type": str(transcoder.value_type),
    }

    # Infinity is not supported by Home Assistant frontend so user defined
    # config is required if xknx DPTNumeric subclass defines it as limit.
    if min_config is None and transcoder.value_min == -math.inf:
        raise probatio.Invalid(
            f"'min' key required for {_dpt_error_str}",
            path=[NumberConf.MIN],
            translation_key="number_min_required",
            placeholders=dpt_placeholders,
        )
    if min_config is not None and min_config < transcoder.value_min:
        raise probatio.Invalid(
            f"'min: {min_config}' undercuts possible minimum"
            f" of {_dpt_error_str}: {transcoder.value_min}",
            path=[NumberConf.MIN],
            translation_key="number_min_below_dpt_min",
            placeholders={
                **dpt_placeholders,
                "min": min_config,
                "dpt_min": transcoder.value_min,
            },
        )
    if max_config is None and transcoder.value_max == math.inf:
        raise probatio.Invalid(
            f"'max' key required for {_dpt_error_str}",
            path=[NumberConf.MAX],
            translation_key="number_max_required",
            placeholders=dpt_placeholders,
        )
    if max_config is not None and max_config > transcoder.value_max:
        raise probatio.Invalid(
            f"'max: {max_config}' exceeds possible maximum"
            f" of {_dpt_error_str}: {transcoder.value_max}",
            path=[NumberConf.MAX],
            translation_key="number_max_above_dpt_max",
            placeholders={
                **dpt_placeholders,
                "max": max_config,
                "dpt_max": transcoder.value_max,
            },
        )
    if step_config is not None and step_config < transcoder.resolution:
        raise probatio.Invalid(
            f"'step: {step_config}' undercuts possible minimum step"
            f" of {_dpt_error_str}: {transcoder.resolution}",
            path=[NumberConf.STEP],
            translation_key="number_step_below_dpt_resolution",
            placeholders={
                **dpt_placeholders,
                "step": step_config,
                "resolution": transcoder.resolution,
            },
        )

    # Validate device class and unit of measurement compatibility
    dpt_metadata = get_supported_dpts()[transcoder.dpt_number_str()]
    effective_device_class = (
        device_class
        if device_class is not None
        else dpt_metadata["sensor_device_class"]
    )
    effective_unit = (
        unit_of_measurement if unit_of_measurement is not None else dpt_metadata["unit"]
    )
    if (
        effective_device_class
        and (d_c_units := _NUMBER_DEVICE_CLASS_UNITS.get(effective_device_class))
        is not None
        and effective_unit not in d_c_units
    ):
        _options = ", ".join(sorted(map(str, d_c_units), key=str.casefold))
        raise probatio.Invalid(
            f"Unit of measurement '{effective_unit}'"
            f" is not valid for device class"
            f" '{effective_device_class}'."
            f" Valid options are: {_options}",
            path=(
                [CONF_DEVICE_CLASS]
                if device_class is not None
                else [CONF_UNIT_OF_MEASUREMENT]
            ),
            translation_key="unit_invalid_for_device_class",
            placeholders={
                "unit_of_measurement": str(effective_unit),
                "device_class": str(effective_device_class),
                "options": _options,
            },
        )


def validate_sensor_attributes(
    dpt_info: DPTInfo,
    *,
    state_class: str | None,
    device_class: str | None,
    unit_of_measurement: str | None,
) -> None:
    """Validate state_class, device_class and unit compatibility.

    Works for both, UI and YAML configuration schema. `None` means not configured.
    """
    if (dpt_device_class := dpt_info["sensor_device_class"]) in (
        SensorDeviceClass.DATE,
        SensorDeviceClass.ENUM,
        SensorDeviceClass.TIMESTAMP,
    ):
        # value type, state and options are bound to the device class of these DPTs
        for key, value in (
            (CONF_SENSOR_STATE_CLASS, state_class),
            (CONF_UNIT_OF_MEASUREMENT, unit_of_measurement),
            (CONF_DEVICE_CLASS, device_class),
        ):
            if value is None or (
                key == CONF_DEVICE_CLASS and value == dpt_device_class
            ):
                continue
            raise probatio.Invalid(
                f"'{key}' can not be set for DPT {dpt_info['main']}.{dpt_info['sub']:03}",
                path=[key],
                translation_key="sensor_attribute_fixed_for_dpt",
                placeholders={
                    "dpt": f"{dpt_info['main']}.{dpt_info['sub']:03}",
                },
            )
        return
    effective_state_class = (
        state_class if state_class is not None else dpt_info["sensor_state_class"]
    )
    effective_device_class = (
        device_class if device_class is not None else dpt_info["sensor_device_class"]
    )
    effective_unit = (
        unit_of_measurement if unit_of_measurement is not None else dpt_info["unit"]
    )
    if (
        effective_state_class
        and effective_device_class
        and (
            state_classes := _SENSOR_DEVICE_CLASS_STATE_CLASSES.get(
                effective_device_class
            )
        )
        is not None
        and effective_state_class not in state_classes
    ):
        _options = ", ".join(sorted(map(str, state_classes), key=str.casefold))
        raise probatio.Invalid(
            f"State class '{effective_state_class}' is not valid"
            f" for device class '{effective_device_class}'."
            f" Valid options are: {_options}",
            path=[CONF_SENSOR_STATE_CLASS],
            translation_key="state_class_invalid_for_device_class",
            placeholders={
                "state_class": str(effective_state_class),
                "device_class": str(effective_device_class),
                "options": _options,
            },
        )
    if (
        effective_device_class
        and (d_c_units := _SENSOR_DEVICE_CLASS_UNITS.get(effective_device_class))
        is not None
        and effective_unit not in d_c_units
    ):
        _options = ", ".join(sorted(map(str, d_c_units), key=str.casefold))
        raise probatio.Invalid(
            f"Unit of measurement '{effective_unit}'"
            f" is not valid for device class"
            f" '{effective_device_class}'."
            f" Valid options are: {_options}",
            path=(
                [CONF_DEVICE_CLASS]
                if device_class is not None
                else [CONF_UNIT_OF_MEASUREMENT]
            ),
            translation_key="unit_invalid_for_device_class",
            placeholders={
                "unit_of_measurement": str(effective_unit),
                "device_class": str(effective_device_class),
                "options": _options,
            },
        )
    if (
        effective_state_class
        and (s_c_units := _SENSOR_STATE_CLASS_UNITS.get(effective_state_class))
        is not None
        and effective_unit not in s_c_units
    ):
        _options = ", ".join(sorted(map(str, s_c_units), key=str.casefold))
        raise probatio.Invalid(
            f"Unit of measurement '{effective_unit}'"
            f" is not valid for state class"
            f" '{effective_state_class}'."
            f" Valid options are: {_options}",
            path=(
                [CONF_SENSOR_STATE_CLASS]
                if state_class is not None
                else [CONF_UNIT_OF_MEASUREMENT]
            ),
            translation_key="unit_invalid_for_state_class",
            placeholders={
                "unit_of_measurement": str(effective_unit),
                "state_class": str(effective_state_class),
                "options": _options,
            },
        )
