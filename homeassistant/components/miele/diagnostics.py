"""Diagnostics support for Miele."""

import hashlib
from typing import TYPE_CHECKING, Any, cast

from pymiele import completed_warnings

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import AnyDeviceEntry, DeviceEntry

from .coordinator import MieleConfigEntry

TO_REDACT = {"access_token", "id_token", "refresh_token", "fabNumber"}


def hash_identifier(key: str) -> str:
    """Hash the identifier string."""
    return f"**REDACTED_{hashlib.sha256(key.encode()).hexdigest()[:16]}"


def redact_identifiers(in_data: dict[str, Any]) -> dict[str, Any]:
    """Redact identifiers from the data."""
    out_data = {}
    for key, value in in_data.items():
        out_data[hash_identifier(key)] = value
    return out_data


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: MieleConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""

    aux_data = config_entry.runtime_data.aux_coordinator.data_or_none
    filling_levels = aux_data.filling_levels if aux_data else {}
    miele_data: dict[str, Any] = {
        "devices": redact_identifiers(
            {
                device_id: device_data.raw
                for device_id, device_data in (
                    config_entry.runtime_data.coordinator.data.devices.items()
                )
            }
        ),
        "filling_levels": redact_identifiers(
            {
                device_id: filling_level_data.raw
                for device_id, filling_level_data in filling_levels.items()
            }
        ),
        "actions": redact_identifiers(
            {
                device_id: action_data.raw
                for device_id, action_data in (
                    config_entry.runtime_data.coordinator.data.actions.items()
                )
            }
        ),
    }
    miele_data["missing_code_warnings"] = (
        sorted(completed_warnings) if len(completed_warnings) > 0 else ["None"]
    )

    return {
        "config_entry_data": async_redact_data(dict(config_entry.data), TO_REDACT),
        "miele_data": async_redact_data(miele_data, TO_REDACT),
    }


async def async_get_device_diagnostics(
    hass: HomeAssistant, config_entry: MieleConfigEntry, device: AnyDeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for a device."""
    if TYPE_CHECKING:
        # miele does not create child devices
        assert isinstance(device, DeviceEntry)

    info = {
        "manufacturer": device.manufacturer,
        "model": device.model,
        "model_id": device.model_id,
    }

    coordinator = config_entry.runtime_data.coordinator
    aux_coordinator = config_entry.runtime_data.aux_coordinator

    device_id = cast(str, device.serial_number)
    if (appliance := coordinator.data.devices.get(device_id)) is None:
        return {"info": info, "miele_data": {}}

    identifier = hash_identifier(device_id)
    actions = coordinator.data.actions.get(device_id)
    aux_data = aux_coordinator.data_or_none
    levels = aux_data.filling_levels.get(device_id) if aux_data else None
    miele_data: dict[str, Any] = {
        "devices": {identifier: appliance.raw},
        "filling_levels": {identifier: levels.raw} if levels else {},
        "actions": {identifier: actions.raw} if actions else {},
        "programs": "Not implemented",
    }
    miele_data["missing_code_warnings"] = (
        sorted(completed_warnings) if len(completed_warnings) > 0 else ["None"]
    )

    return {
        "info": async_redact_data(info, TO_REDACT),
        "data": async_redact_data(config_entry.data, TO_REDACT),
        "miele_data": async_redact_data(miele_data, TO_REDACT),
    }
