"""The LoRaWAN integration."""

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.service_info.lorawan import LoRaWANDiscoveryInfo
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_lorawan

from . import websocket_api
from .connection import DATA_REGISTRY, ConnectionRegistry, async_register_connection
from .const import DOMAIN
from .device_manager import DeviceManager, device_identifier
from .entity import LoRaWANEntity
from .metadata import MetadataStore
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
        await async_get_lorawan(hass), MetadataStore(hass)
    )

    @callback
    def entry_changed(change: ConfigEntryChange, entry: ConfigEntry) -> None:
        if change is ConfigEntryChange.REMOVED:
            registry.metadata.async_remove_entry(entry.entry_id)

    unsubscribe_entries = async_dispatcher_connect(
        hass, SIGNAL_CONFIG_ENTRY_CHANGED, entry_changed
    )

    websocket_api.async_setup(hass)

    @callback
    def shutdown(event: Event) -> None:
        for registered in tuple(registry.connections.values()):
            registered.unsubscribe()
        registry.connection_change_listeners.clear()
        unsubscribe_entries()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown)
    return True
