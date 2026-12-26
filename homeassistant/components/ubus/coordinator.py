"""DataUpdateCoordinator for the OpenWrt (ubus) integration."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from ipaddress import ip_address
import logging
from typing import Any, override

from aioubus import (
    Capabilities,
    CapabilityReason,
    PresenceInput,
    PresenceSource,
    UbusClient,
    UbusError,
)
from yarl import URL

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_SCOPE,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    SIGNAL_CLIENTS_UPDATED,
    Scope,
)

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=30)
SCOPE_SOURCES = {
    Scope.WIFI: frozenset({PresenceSource.WIFI}),
    Scope.LAN: frozenset(PresenceSource),
}
# Without this source, clients would wrongly be reported as away.
REQUIRED_SOURCE = {
    Scope.WIFI: PresenceSource.WIFI,
    Scope.LAN: PresenceSource.NEIGHBOR,
}

type UbusConfigEntry = ConfigEntry[UbusDataUpdateCoordinator]


@dataclass
class UbusData:
    """Clients seen by all loaded entries, so a roaming client keeps one tracker."""

    hass: HomeAssistant
    coordinators: dict[str, UbusDataUpdateCoordinator] = field(default_factory=dict)
    # MAC address -> ID of the entry which created its tracker.
    owners: dict[str, str] = field(default_factory=dict)
    # MAC address -> hostname of the clients connected to any loaded entry.
    clients: dict[str, str | None] = field(default_factory=dict)
    # Whether every enabled entry is loaded and has current data.
    complete: bool = True

    @callback
    def async_update(self) -> None:
        """Merge the clients of all loaded entries and notify the trackers."""
        clients: dict[str, str | None] = {}
        for coordinator in self.coordinators.values():
            if not coordinator.last_update_success:
                continue
            for mac, name in coordinator.data.items():
                if name or mac not in clients:
                    clients[mac] = name
        self.clients = clients
        self.complete = all(
            (entry_coordinator := self.coordinators.get(entry.entry_id)) is not None
            and entry_coordinator.last_update_success
            for entry in self.hass.config_entries.async_entries(
                DOMAIN, include_ignore=False, include_disabled=False
            )
        )
        async_dispatcher_send(self.hass, SIGNAL_CLIENTS_UPDATED)


DATA_UBUS: HassKey[UbusData] = HassKey(DOMAIN)


@callback
def async_get_ubus_data(hass: HomeAssistant) -> UbusData:
    """Return the data shared by all entries of the domain."""
    if (data := hass.data.get(DATA_UBUS)) is None:
        data = hass.data[DATA_UBUS] = UbusData(hass)
    return data


def get_scope_error(capabilities: Capabilities, scope: Scope) -> str | None:
    """Return the translation key of why the scope can't be tracked, if so."""
    status = capabilities.sources[REQUIRED_SOURCE[scope]]
    if status.usable:
        return None
    if status.reason is CapabilityReason.MISSING_DEPENDENCY:
        status = capabilities.inputs[PresenceInput.NETWORK_DEVICES]
    if status.reason is CapabilityReason.NOT_APPLICABLE:
        return "no_access_points"
    if status.reason in (CapabilityReason.ACL_DENIED, CapabilityReason.NOT_INSTALLED):
        return f"{scope}_{status.reason}"
    return f"{scope}_error"


def async_create_client(hass: HomeAssistant, data: Mapping[str, Any]) -> UbusClient:
    """Create a ubus client for the configured router.

    The host may carry a port or a bracketed IPv6 address. Raises ValueError
    if it is not a valid host.
    """
    host: str = data[CONF_HOST]
    port: int | None = None
    try:
        ip_address(host)
    except ValueError:
        url = URL(f"http://{host}")
        host, port = url.host or host, url.explicit_port
    use_ssl: bool = data.get(CONF_SSL, DEFAULT_SSL)
    return UbusClient(
        host,
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
        scheme="https" if use_ssl else "http",
        port=port,
        session=async_get_clientsession(hass),
        verify_ssl=data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
    )


class UbusDataUpdateCoordinator(DataUpdateCoordinator[dict[str, str | None]]):
    """Fetch the clients in the entry's scope from an OpenWrt router over ubus."""

    config_entry: UbusConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: UbusConfigEntry) -> None:
        """Initialize the coordinator from a config entry."""
        self.host: str = config_entry.data[CONF_HOST]
        self.scope = Scope(config_entry.data[CONF_SCOPE])
        self.client = async_create_client(hass, config_entry.data)
        self._names: dict[str, str] = {}

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} - {self.host}",
            update_interval=UPDATE_INTERVAL,
        )

    @override
    async def _async_update_data(self) -> dict[str, str | None]:
        """Return the currently connected devices keyed by MAC address."""
        try:
            presence = await self.client.get_presence(sources=SCOPE_SOURCES[self.scope])
        except UbusError as err:
            raise UpdateFailed(f"Error querying ubus at {self.host}: {err}") from err
        if error := get_scope_error(presence.status, self.scope):
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=error,
                translation_placeholders={"host": self.host},
            )
        # A lease can expire while its client stays connected.
        self._names.update(
            (mac, client.hostname)
            for mac, client in presence.clients.items()
            if client.hostname
        )
        return {mac: self._names.get(mac) for mac in sorted(presence.clients)}
