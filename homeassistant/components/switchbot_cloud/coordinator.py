"""SwitchBot Cloud coordinator."""

from asyncio import timeout
from json import JSONDecodeError
from logging import getLogger
from typing import TYPE_CHECKING, Any, override

from aiohttp import ClientError
from switchbot_api import (
    Device,
    Remote,
    SwitchBotAPI,
    SwitchBotAuthenticationError,
    SwitchBotConnectionError,
    SwitchBotError,
)

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DEFAULT_SCAN_INTERVAL, DOMAIN

if TYPE_CHECKING:
    from . import SwitchbotCloudConfigEntry

_LOGGER = getLogger(__name__)

type Status = dict[str, Any] | None

# Plug Mini warnings that only webhooks report, never the status API.
WEBHOOK_ONLY_KEYS = ("overload", "overTemperature")


class SwitchBotCoordinator(DataUpdateCoordinator[Status]):
    """SwitchBot Cloud coordinator."""

    config_entry: SwitchbotCloudConfigEntry
    _api: SwitchBotAPI
    _device_id: str
    _discard_stale_poll: bool
    _manageable_by_webhook: bool
    _webhooks_connected: bool = False
    _last_brightness: str | None = None
    _webhook_revision: int = 0
    _status_request_seq: int = 0
    _applied_status_seq: int = 0

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SwitchbotCloudConfigEntry,
        api: SwitchBotAPI,
        device: Device | Remote,
        manageable_by_webhook: bool,
        *,
        poll_with_webhook: bool = False,
    ) -> None:
        """Initialize SwitchBot Cloud."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        self._api = api
        self._device_id = device.device_id
        self._discard_stale_poll = device.device_type == "Motion Sensor"
        self._should_poll = not isinstance(device, Remote)
        self._manageable_by_webhook = manageable_by_webhook
        self._poll_with_webhook = poll_with_webhook

    def webhook_subscription_listener(self, connected: bool) -> None:
        """Call when webhook status changed."""
        if self._manageable_by_webhook:
            self._webhooks_connected = connected
            if connected and not self._poll_with_webhook:
                self.update_interval = None
            else:
                self.update_interval = DEFAULT_SCAN_INTERVAL

    @callback
    def async_set_webhook_data(self, data: Status) -> None:
        """Apply a webhook without postponing required status polling."""
        self._webhook_revision += 1
        if not self._poll_with_webhook:
            self.async_set_updated_data(data)
            return
        self.data = data
        self.last_update_success = True
        self.async_update_listeners()

    def manageable_by_webhook(self) -> bool:
        """Return update_by_webhook value."""
        return self._manageable_by_webhook

    @property
    def last_brightness(self) -> str | None:
        """Return the last brightness reported by the status API."""
        return self._last_brightness

    def _update_last_brightness(self, status: Status) -> None:
        """Update the cached brightness from a status response."""
        self._last_brightness = status.get("brightness") if status else None

    async def async_fetch_status(self) -> Status:
        """Fetch the current device status without updating the coordinator."""
        async with timeout(10):
            status: Status = await self._api.get_status(self._device_id)
            return status

    async def async_refresh_motion_brightness(self, context: dict[str, Any]) -> None:
        """Refresh Motion Sensor brightness and apply it if context is current."""
        self._status_request_seq += 1
        request_seq = self._status_request_seq
        request_webhook_revision = self._webhook_revision
        try:
            status = await self.async_fetch_status()
        except SwitchBotAuthenticationError as err:
            _LOGGER.debug("Authentication failed refreshing Motion Sensor: %s", err)
            self.config_entry.async_start_reauth(self.hass)
            return
        except (ClientError, JSONDecodeError, SwitchBotError, TimeoutError) as err:
            _LOGGER.debug("Could not refresh Motion Sensor status: %s", err)
            return
        if self._webhook_revision != request_webhook_revision:
            return
        if request_seq < self._applied_status_seq:
            return
        self._update_last_brightness(status)
        brightness = status.get("brightness") if status else None
        current = self.data if self.data is not None else context
        self._applied_status_seq = request_seq
        self.async_set_updated_data(current | {"brightness": brightness})

    @override
    async def _async_update_data(self) -> Status:
        """Fetch data from API endpoint."""
        if not self._should_poll:
            return None
        current = self.data
        current_revision = self._webhook_revision
        self._status_request_seq += 1
        request_seq = self._status_request_seq
        _LOGGER.debug("Refreshing %s", self._device_id)
        try:
            async with timeout(10):
                status: Status = await self._api.get_status(self._device_id)
        except SwitchBotAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except (ClientError, JSONDecodeError, SwitchBotError, TimeoutError) as err:
            if self._discard_stale_poll and self.data is not current:
                return self.data
            if isinstance(err, SwitchBotConnectionError):
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="update_connection_error",
                ) from err
            raise
        if status and self.data:
            # Keep the last warnings until a webhook changes them.
            status = {
                key: self.data[key] for key in WEBHOOK_ONLY_KEYS if key in self.data
            } | status
        if self._discard_stale_poll and self._webhook_revision != current_revision:
            return self.data
        if self._discard_stale_poll and request_seq < self._applied_status_seq:
            if status is None:
                return self.data
            return status | {"brightness": self._last_brightness}
        self._update_last_brightness(status)
        self._applied_status_seq = request_seq
        _LOGGER.debug("Refreshing %s with %s", self._device_id, status)
        return status
