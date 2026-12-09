"""Diagnostics support for HomeKit."""

from typing import Any

from pyhap.accessory_driver import AccessoryDriver
from pyhap.state import State

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import ATTR_CODE
from homeassistant.core import HomeAssistant

from .accessories import HomeAccessory, HomeBridge
from .const import CONF_STREAM_SOURCE, DATA_MANAGER
from .models import HomeKitConfigEntry

# Lock and alarm codes, and camera stream sources that can hold credentials
TO_REDACT = {"access_token", "entity_picture", ATTR_CODE, CONF_STREAM_SOURCE}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: HomeKitConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    homekit = entry.runtime_data.homekit
    data: dict[str, Any] = {
        "status": homekit.status,
        "config-entry": {
            "title": entry.title,
            "version": entry.version,
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        # Apple Home keeps them for every bridge and accessory
        "entity_config": hass.data[DATA_MANAGER].data.entity_config,
        "entity_config_overrides": hass.data[DATA_MANAGER].data.entity_config_overrides,
    }
    if homekit.iid_storage:
        data["iid_storage"] = homekit.iid_storage.allocations
    if not homekit.driver:  # not started yet or startup failed
        return async_redact_data(data, TO_REDACT)
    driver: AccessoryDriver = homekit.driver
    if driver.accessory:
        if isinstance(driver.accessory, HomeBridge):
            data["bridge"] = _get_bridge_diagnostics(hass, driver.accessory)
        else:
            data["accessory"] = _get_accessory_diagnostics(hass, driver.accessory)
    data.update(driver.get_accessories())
    state: State = driver.state
    data.update(
        {
            "client_properties": {
                str(client): props for client, props in state.client_properties.items()
            },
            "config_version": state.config_version,
            "pairing_id": state.mac,
        }
    )
    return async_redact_data(data, TO_REDACT)


def _get_bridge_diagnostics(hass: HomeAssistant, bridge: HomeBridge) -> dict[int, Any]:
    """Return diagnostics for a bridge."""
    return {
        aid: _get_accessory_diagnostics(hass, accessory)
        for aid, accessory in bridge.accessories.items()
    }


def _get_accessory_diagnostics(
    hass: HomeAssistant, accessory: HomeAccessory
) -> dict[str, Any]:
    """Return diagnostics for an accessory."""
    entity_state = None
    if accessory.entity_id:
        entity_state = hass.states.get(accessory.entity_id)
    data = {
        "aid": accessory.aid,
        "config": accessory.config,
        "category": accessory.category,
        "name": accessory.display_name,
        "entity_id": accessory.entity_id,
    }
    if entity_state:
        data["entity_state"] = async_redact_data(entity_state, TO_REDACT)
    data.update(accessory.diagnostics())
    return data
