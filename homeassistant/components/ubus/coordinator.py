"""DataUpdateCoordinator for the OpenWrt (ubus) integration."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from ipaddress import ip_address
import logging
from typing import Any, override

from aioubus import DnsmasqLease, OdhcpdLease, UbusClient, UbusError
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
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_DHCP_SOFTWARE,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    SIGNAL_CLIENTS_UPDATED,
)

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=30)
LEASE_REREAD_INTERVAL = timedelta(minutes=10)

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
    """Fetch the authorized wireless clients from an OpenWrt router over ubus."""

    config_entry: UbusConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: UbusConfigEntry) -> None:
        """Initialize the coordinator from a config entry."""
        self.host: str = config_entry.data[CONF_HOST]
        self.dhcp_software: str = config_entry.data[CONF_DHCP_SOFTWARE]
        self.client = async_create_client(hass, config_entry.data)
        self._hostapd: tuple[str, ...] = ()
        self._mac2name: dict[str, str] | None = None
        self._unnamed: set[str] = set()
        self._last_lease_read = datetime.min.replace(tzinfo=dt_util.UTC)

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
            authorized = sorted(await self._async_fetch_authorized_clients())
        except UbusError as err:
            raise UpdateFailed(f"Error querying ubus at {self.host}: {err}") from err
        known = self._mac2name or {}
        unnamed = set(authorized) - known.keys()
        now = dt_util.utcnow()
        # Reread the leases for a new client without a hostname, and only
        # periodically for clients which never get one (e.g. static IPs).
        if (
            self._mac2name is None
            or unnamed - self._unnamed
            or (unnamed and now - self._last_lease_read >= LEASE_REREAD_INTERVAL)
        ):
            self._last_lease_read = now
            try:
                mac2name = await self._async_generate_mac2name()
            except UbusError as err:
                # Hostnames are optional; keep tracking and retry later.
                _LOGGER.debug("Error reading leases from %s: %s", self.host, err)
            else:
                # Merge, as an empty or partial read must not forget names.
                self._mac2name = {**known, **mac2name}
                self._unnamed = unnamed - mac2name.keys()
        mac2name = self._mac2name or {}
        return {mac: mac2name.get(mac) for mac in authorized}

    async def _async_fetch_authorized_clients(self) -> set[str]:
        """Return the MAC addresses of clients authorized on any interface.

        A client can be listed on several interfaces with a different
        authorization state while it roams between bands.
        """
        if not self._hostapd:
            if not (hostapd := await self.client.list_hostapd_interfaces()):
                raise UpdateFailed(f"No hostapd data from ubus at {self.host}")
            self._hostapd = hostapd
        authorized: set[str] = set()
        for interface in self._hostapd:
            result = await self.client.get_hostapd_clients(interface)
            authorized.update(
                mac for mac, client in result.clients.items() if client.authorized
            )
        return authorized

    async def _async_generate_mac2name(self) -> dict[str, str]:
        """Build the MAC-to-hostname map for the configured DHCP software."""
        leases: tuple[DnsmasqLease, ...] | tuple[OdhcpdLease, ...]
        if self.dhcp_software == "dnsmasq":
            leases = await self.client.get_dnsmasq_leases()
        elif self.dhcp_software == "odhcpd":
            leases = await self.client.get_odhcpd_ipv4_leases()
        else:
            return {}
        return {
            lease.mac: lease.hostname
            for lease in leases
            if lease.mac and lease.hostname
        }
