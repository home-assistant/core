"""Push updates for the Bring! integration."""

from collections.abc import Coroutine
from datetime import datetime, timedelta
from functools import partial
import logging
import random
from typing import Any

from bring_api import (
    BringPushListener,
    BringPushMessage,
    BringPushState,
    BringUserNotificationMessage,
)

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .const import CONF_INSTALLATION_ID, SIGNAL_NOTIFICATION
from .coordinator import BringConfigEntry, BringCoordinators

_LOGGER = logging.getLogger(__name__)

LIST_REFRESH_COOLDOWN = 3
RECONNECT_REFRESH_MIN_OUTAGE = timedelta(minutes=2)
RECONNECT_REFRESH_MAX_DELAY = 300


class BringPushHandler:
    """Refresh lists on push messages and poll only as a safety net while connected."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: BringConfigEntry,
        coordinators: BringCoordinators,
    ) -> None:
        """Initialize the push handler."""
        self.hass = hass
        self.config_entry = config_entry
        self.coordinators = coordinators
        self.listener = BringPushListener(
            coordinators.data.bring,
            config_entry.data[CONF_INSTALLATION_ID],
            on_message=self._handle_message,
            on_state_change=self._handle_state_change,
        )
        self._debouncers: dict[str, Debouncer[Coroutine[Any, Any, None]]] = {}
        # Setup has just refreshed everything, count from there
        self._disconnected_since: datetime | None = dt_util.utcnow()
        self._cancel_refresh: CALLBACK_TYPE | None = None

    @callback
    def async_start(self) -> None:
        """Start listening until the config entry is unloaded."""
        self.config_entry.async_on_unload(self._async_shutdown)
        self.config_entry.async_create_background_task(
            self.hass, self.listener.run(), "bring push listener"
        )

    @callback
    def _async_shutdown(self) -> None:
        """Cancel pending refreshes."""
        for debouncer in self._debouncers.values():
            debouncer.async_shutdown()
        if self._cancel_refresh:
            self._cancel_refresh()

    @callback
    def _handle_state_change(self, state: BringPushState) -> None:
        """Switch between push with a safety poll and polling."""
        connected = state is BringPushState.CONNECTED
        self.coordinators.data.async_set_push_connected(connected)
        self.coordinators.activity.async_set_push_connected(connected)
        if not connected:
            if self._disconnected_since is None:
                self._disconnected_since = dt_util.utcnow()
            return

        disconnected_since, self._disconnected_since = self._disconnected_since, None
        if (
            disconnected_since is None
            or dt_util.utcnow() - disconnected_since <= RECONNECT_REFRESH_MIN_OUTAGE
        ):
            # Short gaps are left to the safety poll
            return
        if self._cancel_refresh:
            self._cancel_refresh()
        # Spread the refreshes of all installations after a broker-wide outage
        self._cancel_refresh = async_call_later(
            self.hass,
            random.uniform(0, RECONNECT_REFRESH_MAX_DELAY),
            self._async_refresh_after_outage,
        )

    @callback
    def _async_refresh_after_outage(self, _now: datetime) -> None:
        """Refresh what may have been missed while push was not connected."""
        self._cancel_refresh = None
        self.config_entry.async_create_background_task(
            self.hass, self._async_refresh_all(), "bring push refresh"
        )

    async def _async_refresh_all(self) -> None:
        """Refresh all lists and their activity."""
        await self.coordinators.data.async_refresh()
        await self.coordinators.activity.async_refresh()

    @callback
    def _handle_message(self, message: BringPushMessage) -> None:
        """Dispatch a notification or refresh the changed list after a short delay."""
        if isinstance(message, BringUserNotificationMessage):
            async_dispatcher_send(
                self.hass,
                SIGNAL_NOTIFICATION.format(self.config_entry.entry_id),
                message,
            )
            return
        if (debouncer := self._debouncers.get(message.listUuid)) is None:
            debouncer = self._debouncers[message.listUuid] = Debouncer(
                self.hass,
                _LOGGER,
                cooldown=LIST_REFRESH_COOLDOWN,
                immediate=False,
                function=partial(self._async_refresh_list, message.listUuid),
                background=True,
            )
        debouncer.async_schedule_call()

    async def _async_refresh_list(self, list_uuid: str) -> None:
        """Refresh the items and activity of a changed list."""
        await self.coordinators.data.async_refresh_list(list_uuid)
        await self.coordinators.activity.async_refresh_list(list_uuid)
