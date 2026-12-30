"""Diagnostics support for Insteon."""

from enum import Enum
from typing import Any

from pyinsteon import devices
from pyinsteon.managers.device_health import get_health
from pyinsteon.x10_address import X10Address

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.util import dt as dt_util

from .const import DOMAIN

# A PLM's device can be a network address, such as socket://host:port
TO_REDACT = {CONF_DEVICE, CONF_HOST, CONF_PASSWORD, CONF_USERNAME}


def _value(value: Any) -> Any:
    """Return a value as JSON-friendly data."""
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, (list, tuple)):
        return [_value(item) for item in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _health(device: Any) -> dict[str, Any]:
    """Return when a device was last heard and how many commands failed.

    pyinsteon keeps this for Insteon devices only, not X10 devices.
    """
    if isinstance(device.address, X10Address):
        return {"last_heard": None, "consecutive_failures": None}
    health = get_health(device.address)
    return {
        "last_heard": (
            dt_util.utc_from_timestamp(health.last_heard).isoformat()
            if health.last_heard is not None
            else None
        ),
        "consecutive_failures": health.consecutive_failures,
    }


def _device_summary(device: Any) -> dict[str, Any]:
    """Return what identifies a device and how it is doing."""
    return {
        "address": str(device.address),
        "description": device.description,
        "model": device.model,
        "cat": f"0x{device.cat:02x}",
        "category": _value(device.cat),
        "subcat": f"0x{device.subcat:02x}",
        "firmware": f"0x{device.firmware:02x}",
        "engine_version": _value(device.engine_version),
        "is_battery": device.is_battery,
        "aldb_status": _value(device.aldb.status),
        "aldb_records_in_use": sum(
            1 for _, record in device.aldb.items() if record.is_in_use
        ),
        **_health(device),
    }


def _device_details(device: Any) -> dict[str, Any]:
    """Return a device's summary, settings and link database."""
    return {
        **_device_summary(device),
        # Settings not read from the device yet are None, not a default value
        "configuration": {
            name: _value(config.value) if config.is_loaded else None
            for name, config in device.configuration.items()
        },
        "aldb": [
            {
                "mem_addr": f"0x{mem_addr:04x}",
                "in_use": record.is_in_use,
                "is_controller": record.is_controller,
                "high_water_mark": record.is_high_water_mark,
                "group": record.group,
                "target": _value(record.target),
                "data1": record.data1,
                "data2": record.data2,
                "data3": record.data3,
            }
            for mem_addr, record in device.aldb.items()
        ],
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    return {
        "entry_data": async_redact_data(entry.data, TO_REDACT),
        "entry_options": dict(entry.options),
        "modem": _device_details(devices.modem) if devices.modem else None,
        "devices": [_device_summary(devices[address]) for address in devices],
    }


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry, device: AnyDeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for a device."""
    address = next(
        identifier for domain, identifier in device.identifiers if domain == DOMAIN
    )
    if (insteon_device := devices[address]) is None:
        # Known to Home Assistant but no longer to pyinsteon
        return {"address": address, "found": False}
    return _device_details(insteon_device)
