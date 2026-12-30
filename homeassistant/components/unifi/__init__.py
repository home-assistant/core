"""Integration to UniFi Network and its various features."""

from aiounifi.models.client import Client

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, PLATFORMS, UNIFI_WIRELESS_CLIENTS
from .entity import async_device_supported_fn, async_firewall_policy_id_of_device
from .errors import AuthenticationRequired, CannotConnect
from .hub import UnifiHub, get_unifi_api
from .services import async_setup_services

type UnifiConfigEntry = ConfigEntry[UnifiHub]

SAVE_DELAY = 10
STORAGE_KEY = "unifi_data"
STORAGE_VERSION = 1

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Integration doesn't support configuration through configuration.yaml."""
    async_setup_services(hass)

    hass.data[UNIFI_WIRELESS_CLIENTS] = wireless_clients = UnifiWirelessClients(hass)
    await wireless_clients.async_load()

    return True


async def async_setup_entry(
    hass: HomeAssistant, config_entry: UnifiConfigEntry
) -> None:
    """Set up the UniFi Network integration."""
    try:
        api = await get_unifi_api(hass, config_entry.data)

    except CannotConnect as err:
        raise ConfigEntryNotReady from err

    except AuthenticationRequired as err:
        raise ConfigEntryAuthFailed from err

    hub = config_entry.runtime_data = UnifiHub(hass, config_entry, api)
    await hub.initialize()

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)
    hub.async_update_device_registry()
    hub.entity_loader.load_entities()

    if not hub.config.uses_api_key:
        hub.websocket.start()

    config_entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, hub.shutdown)
    )


async def async_unload_entry(
    hass: HomeAssistant, config_entry: UnifiConfigEntry
) -> None:
    """Unload a config entry."""
    if not await config_entry.runtime_data.async_reset():
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unload_failed",
        )


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: UnifiConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Remove config entry from a device."""
    if not isinstance(device_entry, dr.DeviceEntry):
        # A firewall policy's device can go once the policy is no longer listed.
        # Other child devices are retained until their removal can be confirmed.
        if config_entry.state is not ConfigEntryState.LOADED:
            return False
        policies = config_entry.runtime_data.api.firewall_policies
        policy_id = async_firewall_policy_id_of_device(device_entry)
        return (
            policy_id is not None
            and bool(policies.values())
            and policy_id not in policies
        )
    hub = config_entry.runtime_data
    if hub.config.uses_api_key:
        return not any(
            identifier in hub.api.network.devices
            for _, identifier in device_entry.connections
        )
    if any(
        identifier in hub.api.devices and async_device_supported_fn(hub, identifier)
        for _, identifier in device_entry.connections
    ):
        return False
    for _, identifier in device_entry.connections:
        hub.adoption.async_follow_if_unadopted(identifier)
    return True


class UnifiWirelessClients:
    """Class to store clients known to be wireless.

    This is needed since wireless devices going offline
    might get marked as wired by UniFi.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Set up client storage."""
        self.hass = hass
        self.data: dict[str, dict[str, list[str]] | list[str]] = {}
        self.wireless_clients: set[str] = set()
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY, owner=DOMAIN)

    async def async_load(self) -> None:
        """Load data from file."""
        if (data := await self._store.async_load()) is not None:
            self.data = data
            if "wireless_clients" not in data:
                data["wireless_clients"] = [
                    obj_id
                    for config_entry in data
                    for obj_id in data[config_entry]["wireless_devices"]
                ]
            self.wireless_clients.update(data["wireless_clients"])

    @callback
    def is_wireless(self, client: Client) -> bool:
        """Is client known to be wireless.

        Store if client is wireless and not known.
        """
        if not client.is_wired and client.mac not in self.wireless_clients:
            self.wireless_clients.add(client.mac)
            self._store.async_delay_save(self._data_to_save, SAVE_DELAY)

        return client.mac in self.wireless_clients

    @callback
    def update_clients(self, clients: set[Client]) -> None:
        """Update data and schedule to save to file."""
        self.wireless_clients.update(
            {client.mac for client in clients if not client.is_wired}
        )
        self._store.async_delay_save(self._data_to_save, SAVE_DELAY)

    @callback
    def _data_to_save(self) -> dict[str, dict[str, list[str]] | list[str]]:
        """Return data of UniFi wireless clients to store in a file."""
        self.data["wireless_clients"] = list(self.wireless_clients)
        return self.data

    def __contains__(self, obj_id: int | str) -> bool:
        """Validate membership of item ID."""
        return obj_id in self.wireless_clients
