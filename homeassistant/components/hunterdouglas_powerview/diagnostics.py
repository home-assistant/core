"""Diagnostics support for Powerview Hunter Douglas."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import (
    async_redact_data,
    device_entry_as_dict,
    entity_entry_as_dict,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import AnyDeviceEntry

from .model import PowerviewConfigEntry

REDACT_CONFIG = {
    CONF_HOST,
    "configuration_url",
    "hub_address",
    "mac_address",
    "serial_number",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: PowerviewConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    data = _async_get_diagnostics(hass, entry)
    device_registry = dr.async_get(hass)
    data.update(
        device_info=[
            _async_device_as_dict(hass, device)
            for device in dr.async_entries_for_config_entry(
                device_registry, entry.entry_id
            )
        ],
    )
    return data


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: PowerviewConfigEntry, device: AnyDeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for a device entry."""
    data = _async_get_diagnostics(hass, entry)
    data["device_info"] = _async_device_as_dict(hass, device)
    # try to match on name to restrict to shade if we can
    # otherwise just return all shade data
    # shade name is unique in powerview
    shade_data = data["shade_data"]
    for shade in shade_data:
        if shade_data[shade]["name_unicode"] == device.name:
            data["shade_data"] = shade_data[shade]
    return data


@callback
def _async_get_diagnostics(
    hass: HomeAssistant,
    entry: PowerviewConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    pv_entry = entry.runtime_data
    shade_data = pv_entry.shade_coordinator.data.get_all_raw_data()
    automation_data = (
        {
            schedule_id: automation.raw_data
            for schedule_id, automation in pv_entry.schedule_coordinator.data.items()
        }
        if pv_entry.schedule_coordinator is not None
        else {}
    )
    scene_data = {
        scene_id: scene.raw_data for scene_id, scene in pv_entry.scene_data.items()
    }
    hub_info = async_redact_data(asdict(pv_entry.device_info), REDACT_CONFIG)
    return {
        "hub_info": hub_info,
        "shade_data": shade_data,
        "scene_data": scene_data,
        "automation_data": automation_data,
    }


@callback
def _async_device_as_dict(
    hass: HomeAssistant, device: AnyDeviceEntry
) -> dict[str, Any]:
    """Represent a Powerview device as a dictionary."""

    # Gather information how this device is represented in Home Assistant
    entity_registry = er.async_get(hass)

    data = async_redact_data(device_entry_as_dict(device), REDACT_CONFIG)
    data["entities"] = []
    entities: list[dict[str, Any]] = data["entities"]

    entries = er.async_entries_for_device(
        entity_registry,
        device_id=device.id,
        include_disabled_entities=True,
    )

    for entity_entry in entries:
        state = hass.states.get(entity_entry.entity_id)
        state_dict = None
        if state:
            state_dict = dict(state.as_dict())
            state_dict.pop("context", None)

        entity = entity_entry_as_dict(entity_entry)
        entity["state"] = state_dict
        entities.append(entity)

    return data
