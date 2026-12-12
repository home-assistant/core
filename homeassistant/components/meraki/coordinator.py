"""Data update coordinator for the Meraki integration."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import Any, override

from meraki import APIError
from meraki.aio import AsyncDashboardAPI

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import is_auth_error
from .const import CONF_NETWORKS, CONF_ORGANIZATION_ID, CONF_VLANS, DOMAIN

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(minutes=1)

# A request can take 30 s with retries, and a 429 response can ask for a longer
# wait. This keeps an update shorter than the update interval.
UPDATE_TIMEOUT = 50

# Meraki allows 10 requests per second per organization. A request takes a few
# hundred milliseconds, so this many in parallel stays below that limit.
MAX_PARALLEL_REQUESTS = 3

# Clients seen in this window are returned, connected or not.
CLIENT_TIMESPAN = timedelta(hours=1)

# Networks with these products have clients.
CLIENT_PRODUCT_TYPES = frozenset({"appliance", "cellularGateway", "switch", "wireless"})

type MerakiConfigEntry = ConfigEntry[MerakiDataUpdateCoordinator]


@dataclass(frozen=True, kw_only=True)
class MerakiClient:
    """A Wi-Fi or wired client of a Meraki network."""

    mac: str
    network_id: str
    description: str | None
    ip: str | None
    # The VLAN ID as a string, or None for clients without one.
    vlan: str | None
    online: bool
    last_seen: datetime


@dataclass(frozen=True, kw_only=True)
class MerakiData:
    """The client networks and clients of a Meraki organization."""

    # Network names by ID.
    networks: dict[str, str]
    # Clients by MAC address.
    clients: dict[str, MerakiClient]


class MerakiDataUpdateCoordinator(DataUpdateCoordinator[MerakiData]):
    """Poll the clients of a Meraki organization's networks."""

    config_entry: MerakiConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MerakiConfigEntry,
        client: AsyncDashboardAPI,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self.organization_id: str = config_entry.data[CONF_ORGANIZATION_ID]
        self._request_limit = asyncio.Semaphore(MAX_PARALLEL_REQUESTS)
        self._networks = frozenset(config_entry.options.get(CONF_NETWORKS, ()))
        self._vlans = frozenset(config_entry.options.get(CONF_VLANS, ()))
        # The MAC addresses of the clients that have a tracker.
        self.tracked_macs: set[str] = set()

    def is_tracked(self, client: MerakiClient) -> bool:
        """Return True if the client is in the networks and VLANs to track."""
        return (not self._networks or client.network_id in self._networks) and (
            not self._vlans or client.vlan in self._vlans
        )

    @override
    async def _async_update_data(self) -> MerakiData:
        """Fetch the clients of all networks of the organization."""
        try:
            async with asyncio.timeout(UPDATE_TIMEOUT):
                return await self._async_fetch_clients()
        except TimeoutError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="update_timeout"
            ) from err

    async def _async_fetch_clients(self) -> MerakiData:
        networks = await self._async_call(
            partial(
                self.client.organizations.getOrganizationNetworks,
                self.organization_id,
                total_pages="all",
            )
        )
        client_networks = {
            network["id"]: network["name"]
            for network in networks
            if CLIENT_PRODUCT_TYPES.intersection(network["productTypes"])
        }
        timespan = int(CLIENT_TIMESPAN.total_seconds())
        # Let every request finish before raising, as they share the client.
        results = await asyncio.gather(
            *(
                self._async_call(
                    partial(
                        self.client.networks.getNetworkClients,
                        network_id,
                        total_pages="all",
                        perPage=5000,
                        timespan=timespan,
                    )
                )
                for network_id in client_networks
            ),
            return_exceptions=True,
        )
        client_lists: list[list[dict[str, Any]]] = []
        for result in results:
            if isinstance(result, BaseException):
                raise result
            client_lists.append(result)
        clients: dict[str, MerakiClient] = {}
        for network_id, items in zip(client_networks, client_lists, strict=True):
            for item in items:
                client = _parse_client(network_id, item)
                # A client that moved between networks is listed in both.
                if (known := clients.get(client.mac)) is None or _is_more_recent(
                    client, known
                ):
                    clients[client.mac] = client

        return MerakiData(networks=client_networks, clients=clients)

    async def _async_call[_T](self, request: Callable[[], Awaitable[_T]]) -> _T:
        """Send an API request and translate its errors."""
        try:
            async with self._request_limit:
                return await request()
        except APIError as err:
            if is_auth_error(err):
                raise ConfigEntryError(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from err
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err


def _parse_client(network_id: str, item: dict[str, Any]) -> MerakiClient:
    last_seen = item["lastSeen"]
    return MerakiClient(
        mac=item["mac"],
        network_id=network_id,
        description=item["description"],
        ip=item["ip"],
        vlan=None if (vlan := item["vlan"]) in (None, "") else str(vlan),
        online=item["status"] == "Online",
        # Meraki documents lastSeen as a Unix timestamp, but the API returned ISO
        # strings for every client during testing; both are accepted.
        last_seen=(
            dt_util.utc_from_timestamp(last_seen)
            if isinstance(last_seen, int | float)
            else dt_util.parse_datetime(last_seen, raise_on_error=True)
        ),
    )


def _is_more_recent(client: MerakiClient, other: MerakiClient) -> bool:
    """Return True if client is the more recent sighting of the same MAC."""
    return (client.online, client.last_seen) > (other.online, other.last_seen)
