"""Diagnostics support for WeatherFlow."""

from typing import Any

from pint import Quantity
from pyweatherflowudp.device import (
    HubDevice,
    TempestDevice,
    WeatherFlowDevice,
    WeatherFlowSensorDevice,
)

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .coordinator import WeatherFlowConfigEntry, WeatherFlowCoordinator

TO_REDACT = {"hub_sn", "serial_number"}


def _magnitude(value: Quantity | None) -> Any:
    """Return the magnitude of a unit-aware value."""
    return None if value is None else value.magnitude


def _device_diagnostics(
    coordinator: WeatherFlowCoordinator, device: WeatherFlowDevice
) -> dict[str, Any]:
    """Return diagnostics for a single WeatherFlow device."""
    data: dict[str, Any] = {
        "serial_number": device.serial_number,
        "model": device.model,
        "firmware_revision": device.firmware_revision,
        "available": coordinator.is_device_available(device.serial_number),
        "load_complete": device.load_complete,
        "rssi": _magnitude(device.rssi),
        "uptime": _magnitude(device.uptime),
        "timestamp": device.timestamp,
    }
    if isinstance(device, HubDevice):
        data["reset_flags"] = device.reset_flags
    if isinstance(device, WeatherFlowSensorDevice):
        data |= {
            "hub_sn": device.hub_sn,
            "hub_rssi": _magnitude(device.hub_rssi),
            "battery": _magnitude(device.battery),
            "last_report": device.last_report,
            "report_interval": _magnitude(device.report_interval),
            "sensor_status": device.sensor_status,
        }
    if isinstance(device, TempestDevice):
        data["power_save_mode"] = device.power_save_mode.name
    return data


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: WeatherFlowConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    return async_redact_data(
        {
            "entry": entry.as_dict(),
            "listening": coordinator.client.is_listening,
            "devices": [
                _device_diagnostics(coordinator, device)
                for device in coordinator.devices
            ],
        },
        TO_REDACT,
    )
