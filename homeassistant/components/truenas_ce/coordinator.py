"""Data update coordinator for the TrueNAS integration."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, override

from aiotruenas import (
    NetworkInterface,
    SystemInfo,
    SystemStats,
    TrueNASAuthenticationError,
    TrueNASCallError,
    TrueNASClient,
    TrueNASConnectionClosedError,
    TrueNASConnectionRefusedError,
    TrueNASError,
    TrueNASHostUnknownError,
    TrueNASSystem,
    TrueNASTemporaryDnsError,
    TrueNASTimeoutError,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DOMAIN, ERRNAME_PERMISSION_DENIED

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=60)

# Failures that mean TrueNAS cannot be reached right now, for example because it
# is switched off or rebooting. They are logged at info level instead of error.
UNREACHABLE_ERRORS = (
    TrueNASConnectionClosedError,
    TrueNASConnectionRefusedError,
    TrueNASHostUnknownError,
    TrueNASTemporaryDnsError,
    TrueNASTimeoutError,
)

type TrueNASConfigEntry = ConfigEntry[TrueNASCoordinator]


@dataclass(frozen=True, slots=True)
class TrueNASData:
    """Result of one TrueNAS poll."""

    info: SystemInfo
    interfaces: Mapping[str, NetworkInterface]
    stats: SystemStats


class TrueNASCoordinator(DataUpdateCoordinator[TrueNASData]):
    """Poll system information, network interfaces and statistics."""

    config_entry: TrueNASConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TrueNASConfigEntry,
        client: TrueNASClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        # The config flow always sets the unique_id to system.global.id.
        if TYPE_CHECKING:
            assert config_entry.unique_id is not None
        self.system_id = config_entry.unique_id
        self.client = client
        self.system = TrueNASSystem(client)

    @override
    async def _async_update_data(self) -> TrueNASData:
        """Fetch the latest data from TrueNAS."""
        try:
            # Reconnects after the client dropped the connection (e.g. a timeout).
            await self.client.connect()
            self._async_store_username()
            info = await self.system.get_system_info()
            interfaces = await self.system.get_network_interfaces()
            stats = await self.system.get_system_stats(info)
        except TrueNASAuthenticationError as err:
            # There is no reauth flow yet: a failure while running keeps polling,
            # so the sensors recover once the key works again.
            if self.data is not None:
                raise UpdateFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from err
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except TrueNASError as err:
            if (
                isinstance(err, TrueNASCallError)
                and err.errname == ERRNAME_PERMISSION_DENIED
            ):
                raise ConfigEntryError(
                    translation_domain=DOMAIN, translation_key="permission_denied"
                ) from err
            failure = (
                UpdateFailedUnreachable
                if isinstance(err, UNREACHABLE_ERRORS)
                else UpdateFailed
            )
            raise failure(
                translation_domain=DOMAIN,
                translation_key="update_failed",
            ) from err
        self._async_update_device_version(info.version)
        return TrueNASData(info=info, interfaces=interfaces, stats=stats)

    def _async_update_device_version(self, version: str | None) -> None:
        """Show the version TrueNAS reports now, e.g. after an update."""
        if version is None:
            # Writing None would clear the version the device page still shows.
            return
        registry = dr.async_get(self.hass)
        device = registry.async_get_device_by_identifier(
            (DOMAIN, self.system_id), self.config_entry.entry_id
        )
        if device is not None and device.sw_version != version:
            registry.async_update_device(device.id, sw_version=version)

    def _async_store_username(self) -> None:
        """Keep the key's owner that the client looked up, for later logins."""
        username = self.client.username
        if username and not self.config_entry.data.get(CONF_USERNAME):
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={**self.config_entry.data, CONF_USERNAME: username},
            )
