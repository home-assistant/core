"""Data update coordinator for ESP-Weaver integration."""

import asyncio
from collections.abc import Coroutine
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any, Final, override

from aioespweaver import (
    DeviceConnectionError,
    LocalPoller,
    ReconnectLogic,
    model_id_from_config,
)
from aioespweaver.profiles import DeviceIdentity

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import Undefined
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CONF_IDENTITY_ADVERTISED, DOMAIN

if TYPE_CHECKING:
    from aioespweaver import ESPWeaverApi

_LOGGER = logging.getLogger(__name__)

# How often a node is polled.
DEFAULT_UPDATE_INTERVAL: Final = timedelta(seconds=60)

# How long a node that has stopped answering is still shown as available.
# The device keeps one session, and closes ours when another client opens its
# own; the reconnection that follows takes a second or two, three when the
# other client is still mid-handshake. Shown as unavailable for that long, an
# entity refuses a command given in it and leaves an "unavailable" row in its
# history. A node that is really gone is shown as such this much later.
AVAILABILITY_GRACE_SECONDS: Final = 5


type ESPConfigEntry = ConfigEntry[ESPDataUpdateCoordinator]


class ESPDataUpdateCoordinator(DataUpdateCoordinator[None]):
    """The poll loop for one ESP-Weaver node.

    Publishes the node's reports to the entities over the dispatcher, and
    decides whether the node is shown as available. What the node is made
    of is read by setup, before this exists. A refresh carries no data of
    its own.

    Availability ownership (who decides what):

    - **This coordinator** is the authority for entity ``available``. Platforms
      read ``coordinator.is_available``; they do not invent their own online
      flag. What it shows follows what it knows at once when the node comes
      back, and ``AVAILABILITY_GRACE_SECONDS`` late when the node goes.
    - **The library** (``aioespweaver.reconnect.ReconnectLogic``) follows
      whether the node answers, and tries to reach it again, at growing
      intervals, when it does not. It is told of every poll and of every
      session opened or lost, and says when the answer changes.
    - **Local session** (registry client / ``is_device_available_async``) answers
      whether the current TCP session is usable. The poller and reconnect path
      consult it; they do not publish entity availability themselves.
    - **mDNS / TCP probes** (``AvailabilityManager``) find a moved or waking
      device and update ``device.ip``; reconnect then dials that address.
    """

    config_entry: ESPConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        api: ESPWeaverApi,
        node_id: str,
        device_name: str,
        config_entry: ESPConfigEntry,
        identity: DeviceIdentity,
    ) -> None:
        """Initialize the coordinator for one node.

        Args:
            identity: What the bound product claims the device is, written to
                the device page once the node's reported model confirms it.
        """
        self.api = api
        self.node_id = node_id
        self.device_name = device_name
        self.identity = identity

        self._poller = LocalPoller(api, node_id)

        # Entity caches keyed by platform name, filled in as each platform sets
        # itself up and dropped with the coordinator when the entry unloads.
        self.discovered_entities: dict[str, dict[str, Any]] = {}

        # Whether the node answers, and the attempts to reach it when it
        # does not. Starts as not answering until a poll proves otherwise.
        self._connection = ReconnectLogic(
            api,
            node_id,
            create_task=self._create_reconnect_task,
            on_change=self._availability_changed,
            on_reconnected=self._refresh_after_reconnect,
        )
        # What entities are told. Follows the above, except that a loss is
        # shown only once it has outlasted the grace period.
        self._shown_available = False
        self._cancel_grace: CALLBACK_TYPE | None = None

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{node_id}",
            update_interval=DEFAULT_UPDATE_INTERVAL,
            config_entry=config_entry,
        )

        config_entry.async_on_unload(
            api.on_connection(
                node_id,
                made=self._handle_connection_made,
                lost=self._handle_connection_error,
            )
        )

    @callback
    def _handle_connection_made(self) -> None:
        """Note a session to this node that has just been opened.

        By the library's reconnection, by a write that found the session
        gone, or by the node announcing itself. Entities are repainted here
        only if they were showing the node as gone; its state follows, read
        over the new session by whoever opened it.
        """
        was_shown = self._shown_available
        self._connection.answered()
        if not was_shown:
            self.async_update_listeners()

    @callback
    def _handle_connection_error(self) -> None:
        """Note a connection this node's client has just lost."""
        self._connection.connection_lost()

    def _create_reconnect_task(
        self, attempts: Coroutine[Any, Any, bool]
    ) -> asyncio.Task[bool]:
        """Start the library's run of reconnection attempts.

        A background task: a run lasts over a minute for a device that is
        switched off, and Home Assistant must not wait for it to finish
        starting up. ``async_shutdown`` stops it.
        """
        return self.hass.async_create_background_task(
            attempts, name=f"{DOMAIN}_reconnect_{self.node_id}"
        )

    @callback
    def _availability_changed(self, available: bool) -> None:
        """Follow the node starting or stopping to answer, without repainting.

        A recovery is shown from the next repaint on, which the end of a
        refresh or the caller sees to. A loss is shown only if the node is
        still gone when the grace period ends, so a session that is reopened
        within it never shows.
        """
        if available:
            self._stop_grace()
            self._shown_available = True
        elif self._shown_available and self._cancel_grace is None:
            self._cancel_grace = async_call_later(
                self.hass, AVAILABILITY_GRACE_SECONDS, self._grace_expired
            )

    @callback
    def _refresh_after_reconnect(self) -> None:
        """Refresh once the library has reached the node again.

        So that its entities hear about it. ``async_refresh`` logs its own
        failures rather than raising them.
        """
        self.hass.async_create_task(
            self.async_refresh(), name=f"{DOMAIN}_refresh_{self.node_id}"
        )

    def _stop_grace(self) -> None:
        """Drop the pending switch to showing the node as unavailable."""
        if self._cancel_grace is not None:
            self._cancel_grace()
            self._cancel_grace = None

    @callback
    def _grace_expired(self, _now: datetime) -> None:
        """Show the node as unavailable: it has stayed gone for the grace period.

        Nothing ends the grace sooner, a write that could not reopen the
        session included: while another controller keeps taking the session
        such a write fails with the device in order, and the session is
        reopened a moment later.
        """
        self._cancel_grace = None
        self._shown_available = False
        self.async_update_listeners()

    @override
    async def _async_update_data(self) -> None:
        """Run one poll of the device.

        The clients report failure by their return values, so a poll does not
        normally raise; one that does is read as the node being unreachable,
        so that entities go unavailable rather than keep a stale state.
        """
        try:
            await self._refresh_once()
        except DeviceConnectionError as err:
            _LOGGER.debug("Poll of %s raised: %s", self.node_id, err)
            self._connection.unanswered()

    async def _refresh_once(self) -> None:
        """Run one poll: read the device's state, if it is there to be read."""
        if not await self._poller.is_reachable() or not await self._poller.poll():
            self._connection.unanswered()
            return

        self._connection.answered()
        self._publish_reported_identity()

    def _publish_reported_identity(self) -> None:
        """Keep the device page current: the binding's side and the node's.

        Manufacturer and model are the bound product's vendor and label -
        what the device is treated as - and follow the binding. The firmware
        version and the model id are the node's own, from its config: the
        model the firmware set on purpose, or none. Every poll, not only the
        first: an OTA changes both, and the config read after the reboot is
        the only announcement. Written only when a value differs.
        """
        version = self.api.get_firmware_version(self.node_id)
        config = self.api.get_reported_config(self.node_id)[0]
        if not version and not config:
            return

        registry = dr.async_get(self.hass)
        device = registry.async_get_device_by_identifier(
            (DOMAIN, self.node_id), self.config_entry.entry_id
        )
        if device is None:
            return

        changes: dict[str, str | None] = {}
        if version and device.sw_version != version:
            changes["sw_version"] = version
        if config:
            identity = self.identity
            wanted = {
                "manufacturer": identity.manufacturer,
                "model": identity.model,
                "model_id": model_id_from_config(
                    config,
                    identity_advertised=self.config_entry.data.get(
                        CONF_IDENTITY_ADVERTISED, True
                    ),
                ),
            }
            changes |= {
                field: value
                for field, value in wanted.items()
                if getattr(device, field) != value
            }
        if not changes:
            return

        registry.async_update_device(
            device.id,
            sw_version=changes.get("sw_version", Undefined),
            manufacturer=changes.get("manufacturer", Undefined),
            model=changes.get("model", Undefined),
            model_id=changes.get("model_id", Undefined),
        )

    @property
    def is_available(self) -> bool:
        """Return True if entities are to show the device as available.

        Still True for ``AVAILABILITY_GRACE_SECONDS`` after the node stops
        answering. A command given in that time is sent: the write reopens
        the session, or fails with an error the user sees.
        """
        return self._shown_available

    @override
    async def async_shutdown(self) -> None:
        """Shutdown coordinator and cleanup resources.

        Event listeners are automatically cleaned up via config_entry.async_on_unload().
        """
        self._stop_grace()
        await self._connection.stop()

        # Call parent shutdown to cancel any pending refresh
        await super().async_shutdown()
