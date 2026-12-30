"""The connection of a Kodi config entry."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta
import logging
from typing import Any

from aiohttp import ClientError
from pykodi import (
    CannotConnectError,
    InvalidAuthError,
    Kodi,
    ProtocolError,
    TransportError,
    is_error_response,
)
from pykodi.kodi import KodiHTTPConnection, KodiWSConnection

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started

_LOGGER = logging.getLogger(__name__)


def _error_text(error: BaseException) -> str:
    """Return a short text of the error behind a failed Kodi request."""
    if isinstance(error, TransportError) and error.args:
        # jsonrpc passes the network error after the text
        if isinstance(error.args[-1], (ClientError, TimeoutError)):
            error = error.args[-1]
        else:
            return str(error.args[0])
    elif isinstance(error, ProtocolError) and is_error_response(error):
        # An error response from Kodi: code, message and the whole response
        return f"{error.args[1]} ({error.args[0]})"
    return str(error) or type(error).__name__


def _version_text(version: dict[str, Any]) -> str:
    """Return the Kodi version, like 21.3 or 23.0-ALPHA1."""
    text = f"{version['major']}.{version['minor']}"
    if (tag := version["tag"]) == "stable":
        return text
    return f"{text}-{VERSION_SUFFIXES[tag]}{version.get('tagversion', '')}"


WEBSOCKET_WATCHDOG_INTERVAL = timedelta(seconds=10)
CREDENTIAL_CHECK_INTERVAL = timedelta(minutes=1)

SYSTEM_NOTIFICATIONS = ("System.OnQuit", "System.OnRestart", "System.OnSleep")
VERSION_SUFFIXES = {
    "alpha": "ALPHA",
    "beta": "BETA",
    "releasecandidate": "RC",
    # JSON-RPC drops any other suffix of the version
    "prealpha": "PREALPHA",
}

type KodiConfigEntry = ConfigEntry[KodiConnectionManager]


class KodiConnectionManager:
    """Keep the connection to Kodi open while the config entry is loaded.

    Over HTTP there is nothing to keep open. Over WebSocket a watchdog pings
    Kodi and connects again when the connection is lost.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: KodiConfigEntry,
        connection: KodiHTTPConnection | KodiWSConnection,
        kodi: Kodi,
        http_kodi: Kodi,
    ) -> None:
        """Initialize the connection manager."""
        self.hass = hass
        self.entry = entry
        self.connection = connection
        self.kodi = kodi
        self._http_kodi = http_kodi
        # Read after each connect, None until then and after Kodi quits or a
        # connect, ping or version request fails
        self.version: str | None = None
        self._listeners: list[CALLBACK_TYPE] = []
        self._unsubscribe: list[Callable[[], None]] = []
        self._watchdog_task: asyncio.Task[None] | None = None
        self._connect_error = False
        self._credential_check_task: asyncio.Task[None] | None = None
        self._last_credential_check: float | None = None

    @callback
    def async_add_listener(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call the listener when the watchdog or Kodi quitting updates the version."""
        self._listeners.append(listener)

        @callback
        def remove_listener() -> None:
            self._listeners.remove(listener)

        return remove_listener

    async def async_setup(self) -> None:
        """Connect to Kodi, an unreachable Kodi is not an error."""
        if self.connection.can_subscribe:
            self._unsubscribe = [
                self.connection.subscribe(notification, self._async_on_quit)
                for notification in SYSTEM_NOTIFICATIONS
            ]
        # The watchdog retries over WebSocket and logs if that fails too
        with suppress(CannotConnectError, TransportError, ProtocolError):
            await self._async_connect()

    async def async_credentials_rejected(self) -> bool:
        """Return whether Kodi rejects the login, and restart the check interval."""
        self._last_credential_check = self.hass.loop.time()
        try:
            await self._http_kodi.ping()
        except InvalidAuthError:
            return True
        except CannotConnectError, ProtocolError:
            # The credentials stay unchecked, as for a Kodi that is off
            pass
        return False

    @callback
    def _async_check_credentials(self) -> None:
        """Check the credentials in the background, at most once a minute."""
        if (
            self._credential_check_task is not None
            and not self._credential_check_task.done()
        ) or (
            self._last_credential_check is not None
            and self.hass.loop.time() - self._last_credential_check
            < CREDENTIAL_CHECK_INTERVAL.total_seconds()
        ):
            return
        self._credential_check_task = self.entry.async_create_background_task(
            self.hass, self._async_run_credential_check(), "kodi credential check"
        )

    async def _async_run_credential_check(self) -> None:
        if await self.async_credentials_rejected():
            self.async_start_reauth()

    @callback
    def async_start_reauth(self) -> None:
        """Ask for new credentials while the entry is loaded."""
        # The entry stays loaded while Home Assistant stops
        if self.entry.state is ConfigEntryState.LOADED and not self.hass.is_stopping:
            self.entry.async_start_reauth(self.hass)

    @callback
    def async_start(self) -> None:
        """Start the watchdog once Home Assistant has started."""
        if self.connection.can_subscribe:
            self.entry.async_on_unload(
                async_at_started(self.hass, self._async_start_watchdog)
            )

    async def async_stop(self, event: Event | None = None) -> None:
        """Stop the watchdog and close the connection."""
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        if self._watchdog_task is not None and not self._watchdog_task.done():
            # Otherwise a connect or ping cut short by the close is logged as a failure
            self._watchdog_task.cancel()
            await asyncio.wait([self._watchdog_task])
        await self.connection.close()

    @callback
    def _async_start_watchdog(self, hass: HomeAssistant) -> None:
        self._async_run_watchdog()
        self.entry.async_on_unload(
            async_track_time_interval(
                hass,
                self._async_run_watchdog,
                WEBSOCKET_WATCHDOG_INTERVAL,
                cancel_on_shutdown=True,
            )
        )

    @callback
    def _async_run_watchdog(self, now: datetime | None = None) -> None:
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = self.entry.async_create_background_task(
                self.hass, self._async_watchdog(), "kodi websocket watchdog"
            )

    async def _async_watchdog(self) -> None:
        """Ping Kodi, or connect again if the connection is lost."""
        if not self.connection.connected:
            try:
                await self._async_connect()
            except CannotConnectError, TransportError, ProtocolError:
                self._async_log_once("Unable to connect to Kodi via websocket")
                self._async_set_version(None)
                return
        else:
            message = "Unable to ping Kodi via websocket"
            try:
                await self.kodi.ping()
                if self.version is None:
                    message = "Unable to connect to Kodi via websocket"
                    await self.async_read_version()
            except CannotConnectError, TransportError, ProtocolError:
                self._async_log_once(message)
                self._async_set_version(None)
                await self.connection.close()
                return
        self._connect_error = False
        self._async_check_credentials()

    async def _async_connect(self) -> None:
        await self.connection.connect()
        if self.connection.can_subscribe:
            await self.async_read_version()

    async def async_read_version(self) -> None:
        """Read the version of Kodi."""
        version = (await self.kodi.get_application_properties(["version"]))["version"]
        self._async_set_version(_version_text(version))

    async def _async_on_quit(self, sender: str, data: Any) -> None:
        """Close the connection when Kodi quits, restarts or sleeps."""
        self._async_set_version(None)
        await self.connection.close()

    @callback
    def _async_set_version(self, version: str | None) -> None:
        self.version = version
        for listener in list(self._listeners):
            listener()

    @callback
    def _async_log_once(self, message: str) -> None:
        if not self._connect_error:
            self._connect_error = True
            _LOGGER.warning(message)
