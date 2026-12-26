"""Data update coordinator for Hisense ConnectLife."""

from datetime import timedelta
import logging
from typing import Any, override

from connectlife_cloud import DeviceInfo, HisenseApiClient
from connectlife_cloud.exceptions import (
    ConnectLifeCloudAuthError,
    ConnectLifeCloudConnectionError,
    ConnectLifeCloudError,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DOMAIN, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type HisenseConnectLifeConfigEntry = ConfigEntry[HisenseDataUpdateCoordinator]


class HisenseDataUpdateCoordinator(DataUpdateCoordinator[dict[str, DeviceInfo]]):
    """Class to manage fetching ConnectLife device data."""

    config_entry: HisenseConnectLifeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: HisenseConnectLifeConfigEntry,
        api_client: HisenseApiClient,
    ) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )
        self.api_client = api_client
        self._unavailable_devices: set[str] = set()

    def _log_availability(self, devices: dict[str, DeviceInfo]) -> None:
        """Log once when a device becomes unavailable or returns."""
        previous = self.data or {}
        for device_id in set(previous) - set(devices):
            if device_id in self._unavailable_devices:
                continue
            _LOGGER.info(
                "Device %s is unavailable because it is no longer reported", device_id
            )
            self._unavailable_devices.add(device_id)

        for device_id, device in devices.items():
            if device.is_online:
                if device_id not in self._unavailable_devices:
                    continue
                _LOGGER.info("Device %s is available again", device_id)
                self._unavailable_devices.discard(device_id)
                continue
            if device_id in self._unavailable_devices:
                continue
            _LOGGER.info("Device %s is unavailable because it is offline", device_id)
            self._unavailable_devices.add(device_id)

    @override
    async def _async_update_data(self) -> dict[str, DeviceInfo]:
        """Fetch devices from the API."""
        try:
            devices = await self.api_client.async_get_devices()
        except ConnectLifeCloudAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="config_entry_auth_failed",
            ) from err
        except ConnectLifeCloudConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="update_failed",
            ) from err
        except ConnectLifeCloudError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
            ) from err
        self._log_availability(devices)
        return devices

    @callback
    @override
    def async_set_updated_data(self, data: dict[str, DeviceInfo]) -> None:
        """Apply a pushed device list and log availability changes."""
        self._log_availability(data)
        super().async_set_updated_data(data)

    async def async_setup_websocket(self) -> None:
        """Start the WebSocket; polling continues if it cannot connect."""
        try:
            await self.api_client.async_setup_websocket(self._handle_ws_message)
        except ConnectLifeCloudError:
            _LOGGER.warning(
                "WebSocket connection failed; falling back to polling every %s seconds",
                UPDATE_INTERVAL,
            )

    async def async_control_device(
        self, puid: str, properties: dict[str, Any]
    ) -> dict[str, Any]:
        """Send a control command to a device."""
        try:
            return await self.api_client.async_control_device(
                puid=puid, properties=properties
            )
        except ConnectLifeCloudAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="config_entry_auth_failed",
            ) from err
        except ConnectLifeCloudError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="control_failed",
            ) from err

    def get_device(self, device_id: str) -> DeviceInfo | None:
        """Return a device by device_id or puid."""
        if not self.data:
            return None
        if device := self.data.get(device_id):
            return device
        for device in self.data.values():
            if device.puid == device_id:
                return device
        return None

    @override
    async def async_shutdown(self) -> None:
        """Stop the coordinator. The API client is closed via async_on_unload."""
        await super().async_shutdown()

    @callback
    def _handle_ws_message(self, message: dict[str, Any]) -> None:
        """Apply a WebSocket payload and notify listeners."""
        if self.api_client.apply_websocket_message(message):
            self.async_set_updated_data(self.api_client.devices)
