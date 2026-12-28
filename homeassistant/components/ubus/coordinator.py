"""DataUpdateCoordinator for the OpenWrt (ubus) integration."""

from collections.abc import Mapping
from datetime import timedelta
from ipaddress import ip_address
import logging
from typing import Any, override

from aioubus import CapabilityReason, PresenceSource, UbusClient, UbusError
from yarl import URL

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DEFAULT_SSL, DEFAULT_VERIFY_SSL, DOMAIN

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=30)
WIFI_ERRORS = {
    CapabilityReason.NOT_APPLICABLE: "no_access_points",
    CapabilityReason.ACL_DENIED: "wifi_acl_denied",
}

type UbusConfigEntry = ConfigEntry[UbusDataUpdateCoordinator]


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
            presence = await self.client.get_presence(sources={PresenceSource.WIFI})
        except UbusError as err:
            raise UpdateFailed(f"Error querying ubus at {self.host}: {err}") from err
        status = presence.status.sources[PresenceSource.WIFI]
        if not status.usable:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=WIFI_ERRORS.get(status.reason, "wifi_error"),
                translation_placeholders={"host": self.host},
            )
        # A lease can expire while its client stays connected.
        self._names.update(
            (mac, client.hostname)
            for mac, client in presence.clients.items()
            if client.hostname
        )
        return {mac: self._names.get(mac) for mac in sorted(presence.clients)}
