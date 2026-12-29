"""Helpers for the Evohome integration."""

import re

import evohomeasync2 as evo


def as_snake_case(mode: str) -> str:
    """Convert a CamelCase string to the snake_case used by the library."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", mode).lower()


def as_camel_case(mode: str) -> str:
    """Convert a snake_case string used by the library to CamelCase."""
    return "".join(word.capitalize() for word in mode.split("_"))


def unique_zone_id(evo_device: evo.Zone) -> str:
    """Return a unique identifier for a zone-based entity.

    Some systems assign the zone the same ID as its parent TCS; in that case
    we append 'z' so the zone entity doesn't collide with the controller entity.
    """
    if evo_device.id == evo_device.tcs.id:
        return f"{evo_device.id}z"
    return evo_device.id
