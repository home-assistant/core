"""SwitchBot Cloud coordinator."""

from asyncio import timeout
from logging import getLogger
from typing import TYPE_CHECKING, Any, override

from switchbot_api import (
    Device,
    Remote,
    SwitchBotAPI,
    SwitchBotAuthenticationError,
    SwitchBotConnectionError,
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
    _manageable_by_webhook: bool
    _webhooks_connected: bool = False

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
        if not self._poll_with_webhook:
            self.async_set_updated_data(data)
            return
        self.data = data
        self.last_update_success = True
        self.async_update_listeners()

    def manageable_by_webhook(self) -> bool:
        """Return update_by_webhook value."""
        return self._manageable_by_webhook

    @override
    async def _async_update_data(self) -> Status:
        """Fetch data from API endpoint."""
        if not self._should_poll:
            return None
        try:
            _LOGGER.debug("Refreshing %s", self._device_id)
            async with timeout(10):
                status: Status = await self._api.get_status(self._device_id)
                _LOGGER.debug("Refreshing %s with %s", self._device_id, status)
                if status and self.data:
                    # Keep the last warnings until a webhook changes them.
                    status = {
                        key: self.data[key]
                        for key in WEBHOOK_ONLY_KEYS
                        if key in self.data
                    } | status
                return status
        except SwitchBotAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except SwitchBotConnectionError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_connection_error",
            ) from err
