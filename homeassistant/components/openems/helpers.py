"""Helper methods using HA classes, eg for Entity creation."""

from dataclasses import dataclass
from typing import Any

from openems_client.connection import ConnectionProperties
from openems_client.openems import OpenEMSBackend, OpenEMSComponent

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_TYPE,
    CONF_URL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store

from .const import DOMAIN

STORAGE_VERSION = 1


def component_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the store caching the edge configuration of a config entry."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


@dataclass
class RuntimeData:
    """Data class to store all relevant runtime data."""

    backend: OpenEMSBackend
    edge_device_id: str
    # components with an enabled device, the platforms create entities only for these
    enabled_components: list[OpenEMSComponent]


type OpenEMSConfigEntry = ConfigEntry[RuntimeData]


def component_identifier(component: OpenEMSComponent) -> tuple[str, str]:
    """Provide the device registry identifier of an OpenEMSComponent."""
    return (DOMAIN, component.unique_id)


def component_device(edge_device_id: str, component: OpenEMSComponent) -> dr.DeviceInfo:
    """Provide the device of an OpenEMSComponent."""
    return dr.DeviceInfo(
        name=component.edge.hostname + " " + component.name,
        model=component.alias,
        model_id=component.factory_id,
        identifiers={component_identifier(component)},
        via_device_id=edge_device_id,
    )


def map_user_input(user_input: dict[str, str]) -> ConnectionProperties:
    """Map user input to connection parameters."""
    return ConnectionProperties(
        host=user_input.get(CONF_HOST),
        password=user_input[CONF_PASSWORD],
        type=user_input[CONF_TYPE],
        url=user_input.get(CONF_URL),
        username=user_input[CONF_USERNAME],
    )
