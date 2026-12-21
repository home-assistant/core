"""Utility functions used by the Electrolux integration."""

from datetime import datetime, timedelta

from electrolux_group_developer_sdk.client.appliances.so_appliance import SOAppliance

from homeassistant.helpers.entity import EntityDescription


def compact_option(option: str) -> str:
    """Return an Electrolux option without underscores."""
    return option.replace("_", "")


def get_cavity_capability_program(appliance: SOAppliance, cavity: str) -> str:
    """Return the current cavity program as it is spelled in the capabilities.

    Some appliances report the current program without the underscores used in
    their capabilities, e.g. GUIDED_SOUSVIDE for GUIDED_SOUS_VIDE.
    """
    program = appliance.get_current_cavity_program(cavity)
    supported_programs = appliance.get_cavity_supported_programs(cavity)
    if program in supported_programs:
        return program
    compact_program = compact_option(program)
    for supported_program in supported_programs:
        if compact_option(supported_program) == compact_program:
            return supported_program
    return program


def round_to_multiple_of_step(value: float, step: float) -> float:
    """Utility function for rounding a value to the closest multiple of a step."""
    if step == 0:
        # A step of 0 means the value is fixed and cannot be adjusted
        return value
    return round(value / step) * step


def round_to_valid_step_int(value: float, minimum: int, step: int) -> int:
    """Utility function for rounding a value to the closest multiple of a step."""
    return round((value - minimum) / step) * step + minimum


def round_to_minute(timestamp: datetime) -> datetime:
    """Utility function for rounding a timestamp to the closest minute."""
    rounded_timestamp = timestamp.replace(second=0, microsecond=0)
    if timestamp.second >= 30:
        rounded_timestamp += timedelta(minutes=1)
    return rounded_timestamp


def convert_to_snake_case(x: str) -> str:
    """Converts a string to snake case."""
    lower_case = x.lower()
    return "".join([_convert_char_to_snake_case(char) for char in lower_case])


def _convert_char_to_snake_case(char: str) -> str:
    if char.isspace():
        return "_"
    return char


def get_submodule_entity_key(submodule: str, description: EntityDescription) -> str:
    """Get the entity key for a submodule."""
    return f"{convert_to_snake_case(submodule)}_{description.key}"


def get_submodule_translation_key(
    submodule: str, description: EntityDescription
) -> str:
    """Get the translation key for a submodule."""
    return f"{convert_to_snake_case(submodule)}_{description.translation_key}"
