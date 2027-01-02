"""Push-based data update coordinator for the Repetier-Server integration."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
import logging
from typing import override

from aiorepetier import (
    PrinterData,
    RepetierAuthenticationError,
    RepetierClient,
    RepetierCommandError,
    RepetierConnectionError,
    RepetierResponseError,
    ServerInfo,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

type RepetierConfigEntry = ConfigEntry[RepetierDataUpdateCoordinator]


@dataclass(frozen=True, slots=True)
class RepetierCoordinatorData:
    """Data exposed by the Repetier-Server coordinator."""

    server: ServerInfo
    printers: dict[str, PrinterData]


class RepetierDataUpdateCoordinator(DataUpdateCoordinator[RepetierCoordinatorData]):
    """Coordinator managing a persistent Repetier-Server WebSocket connection."""

    config_entry: RepetierConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: RepetierConfigEntry) -> None:
        """Initialize the Repetier-Server coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=None,
        )
        use_ssl: bool = config_entry.data[CONF_SSL]
        self.verify_ssl: bool = config_entry.data[CONF_VERIFY_SSL]
        self.client = RepetierClient(
            config_entry.data[CONF_HOST],
            port=config_entry.data[CONF_PORT],
            api_key=config_entry.data[CONF_API_KEY],
            use_ssl=use_ssl,
            verify_ssl=self.verify_ssl,
            session=async_get_clientsession(hass, verify_ssl=self.verify_ssl),
        )
        self.configuration_url = self.client.http_base_url
        self.hub_device_id: str | None = None
        self._unsub_client: Callable[[], None] | None = None
        self._unsub_stop: Callable[[], None] | None = None
        self._listen_task: asyncio.Task[None] | None = None
        self._unavailable_logged = False

    @override
    async def _async_update_data(self) -> RepetierCoordinatorData:
        """Connect over WebSocket (if needed) and fetch server and printer data."""
        try:
            if not self.client.connected:
                await self.client.async_connect()
            else:
                await self.client.async_refresh()
        except RepetierAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except RepetierConnectionError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err
        except (RepetierResponseError, RepetierCommandError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_response",
            ) from err

        server_info = self.client.server_info
        if server_info is None:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_response",
            )

        if self._unavailable_logged:
            _LOGGER.info("Connection to Repetier-Server %s restored", self.client.host)
            self._unavailable_logged = False

        return RepetierCoordinatorData(
            server=server_info,
            printers=self.client.printers,
        )

    def start_listening(self) -> None:
        """Start receiving live WebSocket push updates with auto-reconnect."""
        self._unsub_client = self.client.add_update_listener(self._handle_client_update)
        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_handle_stop
        )
        self._listen_task = self.config_entry.async_create_background_task(
            self.hass,
            self._async_run_listener(),
            f"repetier-ws-{self.config_entry.entry_id}",
        )

    async def _async_handle_stop(self, _event: Event) -> None:
        """Shut down the WebSocket listener cleanly when Home Assistant stops."""
        self._unsub_stop = None
        await self.async_shutdown()

    async def _async_run_listener(self) -> None:
        """Run the client WebSocket listener and trigger reauth on auth failure."""
        try:
            await self.client.start_listening()
        except RepetierAuthenticationError:
            self.config_entry.async_start_reauth(self.hass)

    @callback
    def _handle_client_update(self) -> None:
        """Push WebSocket updates or connectivity transitions to Home Assistant."""
        if self.client.connected and self.client.server_info is not None:
            if self._unavailable_logged:
                _LOGGER.info(
                    "Connection to Repetier-Server %s restored", self.client.host
                )
                self._unavailable_logged = False
            self.async_set_updated_data(
                RepetierCoordinatorData(
                    server=self.client.server_info,
                    printers=self.client.printers,
                )
            )
            return

        if not self._unavailable_logged:
            _LOGGER.warning(
                "Connection to Repetier-Server %s lost; reconnecting", self.client.host
            )
            self._unavailable_logged = True
        self.last_update_success = False
        self.async_update_listeners()

    @override
    async def async_shutdown(self) -> None:
        """Stop the WebSocket listener and close the connection."""
        if self._unsub_stop is not None:
            self._unsub_stop()
            self._unsub_stop = None
        if self._unsub_client is not None:
            self._unsub_client()
            self._unsub_client = None
        await self.client.async_close()
        if self._listen_task is not None and not self._listen_task.done():
            self._listen_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._listen_task
        self._listen_task = None
        await super().async_shutdown()
