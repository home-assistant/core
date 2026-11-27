"""Update coordinator and WebSocket listener(s) for the Bang & Olufsen integration."""

import logging
from typing import TYPE_CHECKING

from mozart_api.const import BaseWebSocketResponse, WebSocketEventTypes
from mozart_api.models import (
    BatteryState,
    BeoRemoteButton,
    ButtonEvent,
    ListeningModeProps,
    PlaybackContentMetadata,
    PlaybackError,
    PlaybackProgress,
    RenderingState,
    SoftwareUpdateState,
    Source,
    VolumeState,
    WebsocketNotificationTag,
)
from mozart_api.mozart_client import MozartClient

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util.enum import try_parse_enum

from .const import (
    BEO_WEBSOCKET_EVENT,
    CONNECTION_STATUS,
    DOMAIN,
    EVENT_TRANSLATION_MAP,
    BeoModel,
    WebsocketSubNotification,
)
from .entity import BeoBase
from .util import get_device, get_remotes

if TYPE_CHECKING:
    from . import BeoConfigEntry

_LOGGER = logging.getLogger(__name__)


class BeoWebsocket(BeoBase):
    """The WebSocket listeners."""

    def __init__(
        self, hass: HomeAssistant, entry: BeoConfigEntry, client: MozartClient
    ) -> None:
        """Initialize the WebSocket listeners."""

        BeoBase.__init__(self, entry, client)

        self.hass = hass
        self._device = get_device(hass, self._unique_id, self.entry.entry_id)

        # WebSocket callbacks
        self._client.get_notification_notifications(self.on_notification_notification)
        self._client.get_on_connection_lost(self.on_connection_lost)
        self._client.get_on_connection(self.on_connection)
        self._client.get_active_listening_mode_notifications(
            self.on_active_listening_mode
        )
        self._client.get_battery_notifications(self.on_battery_notification)
        self._client.get_beo_remote_button_notifications(
            self.on_beo_remote_button_notification
        )
        self._client.get_button_notifications(self.on_button_notification)

        self._client.get_playback_error_notifications(
            self.on_playback_error_notification
        )
        self._client.get_playback_metadata_notifications(
            self.on_playback_metadata_notification
        )
        self._client.get_playback_progress_notifications(
            self.on_playback_progress_notification
        )
        self._client.get_playback_source_notifications(
            self.on_playback_source_notification
        )
        self._client.get_playback_state_notifications(
            self.on_playback_state_notification
        )
        self._client.get_software_update_state_notifications(
            self.on_software_update_state
        )
        self._client.get_source_change_notifications(self.on_source_change_notification)
        self._client.get_volume_notifications(self.on_volume_notification)

        # Used for firing events and debugging
        self._client.get_all_notifications_raw(self.on_all_notifications_raw)

    def _update_connection_status(self) -> None:
        """Update all entities of the connection status."""
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{CONNECTION_STATUS}",
            self._client.websocket_connected,
        )

    def on_connection(self) -> None:
        """Handle WebSocket connection made."""
        _LOGGER.debug("Connected to the %s notification channel", self.entry.title)
        self._update_connection_status()

    def on_connection_lost(self) -> None:
        """Handle WebSocket connection lost."""
        _LOGGER.error("Lost connection to the %s", self.entry.title)
        self._update_connection_status()

    def on_active_listening_mode(self, notification: ListeningModeProps) -> None:
        """Send active_listening_mode dispatch."""
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.ACTIVE_LISTENING_MODE}",
            notification,
        )

    def on_battery_notification(self, notification: BatteryState) -> None:
        """Send battery dispatch."""
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.BATTERY}",
            notification,
        )

    def on_beo_remote_button_notification(self, notification: BeoRemoteButton) -> None:
        """Send beo_remote_button dispatch."""
        if TYPE_CHECKING:
            assert notification.type

        # Send to event entity
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.BEO_REMOTE_BUTTON}_{notification.key}",
            EVENT_TRANSLATION_MAP[notification.type],
        )

    def on_button_notification(self, notification: ButtonEvent) -> None:
        """Send button dispatch."""
        # State is expected to always be available.
        if TYPE_CHECKING:
            assert notification.state

        # Send to event entity
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.BUTTON}_{notification.button}",
            EVENT_TRANSLATION_MAP[notification.state],
        )

    async def on_notification_notification(
        self, notification: WebsocketNotificationTag
    ) -> None:
        """Send notification dispatch."""
        # Try to match the notification type with available
        # WebsocketSubNotification members
        notification_type = try_parse_enum(WebsocketSubNotification, notification.value)

        if notification_type in (
            WebsocketSubNotification.BEOLINK_PEERS,
            WebsocketSubNotification.BEOLINK_LISTENERS,
            WebsocketSubNotification.BEOLINK_AVAILABLE_LISTENERS,
        ):
            async_dispatcher_send(
                self.hass,
                f"{DOMAIN}_{self._unique_id}_{WebsocketSubNotification.BEOLINK}",
            )
        elif notification_type is WebsocketSubNotification.CONFIGURATION:
            async_dispatcher_send(
                self.hass,
                f"{DOMAIN}_{self._unique_id}_{WebsocketSubNotification.CONFIGURATION}",
            )
        elif notification_type is WebsocketSubNotification.REMOTE_MENU_CHANGED:
            async_dispatcher_send(
                self.hass,
                f"{DOMAIN}_{self._unique_id}_{WebsocketSubNotification.REMOTE_MENU_CHANGED}",
            )

        # This notification is triggered by a remote pairing,
        # unpairing and connecting to a device.
        # So the current remote devices have to be compared
        # to available remotes to determine action
        elif notification_type is WebsocketSubNotification.REMOTE_CONTROL_DEVICES:
            device_registry = dr.async_get(self.hass)
            # Get remote devices connected to the device from Home Assistant
            device_serial_numbers = [
                device.serial_number
                for device in dr.async_entries_for_config_entry(
                    device_registry, self.entry.entry_id
                )
                if device.serial_number is not None
                and device.model == BeoModel.BEOREMOTE_ONE
            ]
            # Get paired remotes from device
            remote_serial_numbers = [
                remote.serial_number
                for remote in await get_remotes(self._client)
                if remote.serial_number is not None
            ]
            # Check if number of remote devices correspond to number of paired remotes
            if len(remote_serial_numbers) != len(device_serial_numbers):
                _LOGGER.info(
                    "A Beoremote One has been paired or unpaired"
                    " to %s. Reloading config entry to add"
                    " device and entities",
                    self.entry.title,
                )
                self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    def on_playback_error_notification(self, notification: PlaybackError) -> None:
        """Send playback_error dispatch."""
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.PLAYBACK_ERROR}",
            notification,
        )

    def on_playback_metadata_notification(
        self, notification: PlaybackContentMetadata
    ) -> None:
        """Send playback_metadata dispatch."""
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.PLAYBACK_METADATA}",
            notification,
        )

    def on_playback_progress_notification(self, notification: PlaybackProgress) -> None:
        """Send playback_progress dispatch."""
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.PLAYBACK_PROGRESS}",
            notification,
        )

    def on_playback_state_notification(self, notification: RenderingState) -> None:
        """Send playback_state dispatch."""
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.PLAYBACK_STATE}",
            notification,
        )

    def on_playback_source_notification(self, notification: Source) -> None:
        """Send playback_source dispatch."""
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.PLAYBACK_SOURCE}",
            notification,
        )

    def on_source_change_notification(self, notification: Source) -> None:
        """Send source_change dispatch."""
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.SOURCE_CHANGE}",
            notification,
        )

    def on_volume_notification(self, notification: VolumeState) -> None:
        """Send volume dispatch."""
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_{self._unique_id}_{WebSocketEventTypes.VOLUME}",
            notification,
        )

    async def on_software_update_state(self, notification: SoftwareUpdateState) -> None:
        """Check device sw version."""
        software_status = await self._client.get_softwareupdate_status()

        # Update the HA device if the sw version does not match
        if software_status.software_version != self._device.sw_version:
            device_registry = dr.async_get(self.hass)

            device_registry.async_update_device(
                device_id=self._device.id,
                sw_version=software_status.software_version,
            )

    def on_all_notifications_raw(self, notification: BaseWebSocketResponse) -> None:
        """Receive all notifications."""
        debug_notification = {
            "device_id": self._device.id,
            "serial_number": int(self._unique_id),
            **notification,
        }

        _LOGGER.debug("%s", debug_notification)
        self.hass.bus.async_fire(BEO_WEBSOCKET_EVENT, debug_notification)
