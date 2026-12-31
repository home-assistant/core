"""The LoRaWAN integration."""

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service_info.lorawan import LoRaWANDiscoveryInfo
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_lorawan

from . import websocket_api
from .connection import DATA_REGISTRY, ConnectionRegistry, async_register_connection
from .const import DOMAIN
from .device_manager import DeviceManager, device_identifier
from .entity import LoRaWANEntity
from .llm_api import async_register_llm_api
from .validation import (
    NoConnectionsError,
    NoSupportedDevicesError,
    async_validate_devices,
)

__all__ = [
    "DeviceManager",
    "LoRaWANDiscoveryInfo",
    "LoRaWANEntity",
    "NoConnectionsError",
    "NoSupportedDevicesError",
    "async_register_connection",
    "async_validate_devices",
    "device_identifier",
]

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the LoRaWAN integration."""
    registry = hass.data[DATA_REGISTRY] = ConnectionRegistry(
        await async_get_lorawan(hass)
    )

    websocket_api.async_setup(hass)
    async_register_llm_api(hass)

    @callback
    def shutdown(event: Event) -> None:
        for registered in tuple(registry.connections.values()):
            registered.unsubscribe()
        registry.connection_change_listeners.clear()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown)
    return True
