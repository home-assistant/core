"""Helpers for Bluetooth LE Tracker."""

import re
from uuid import UUID

from homeassistant.helpers.device_registry import format_mac


def normalize_address(address: str | None) -> str | None:
    """Return a normalized Bluetooth address for identity comparisons."""
    if address is None:
        return None
    address = address.strip()
    if re.fullmatch(r"(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}", address):
        return format_mac(address.replace("-", ":")).upper()
    try:
        return str(UUID(address)).upper()
    except ValueError:
        return None
