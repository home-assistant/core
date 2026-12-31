"""JustNimbus coordinators."""

from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import timedelta
import logging
from typing import override

import justnimbus

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_HOST,
    CONF_PORT,
    EVENT_HOMEASSISTANT_STOP,
    MAX_LENGTH_STATE_STATE,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_ZIP_CODE, DOMAIN

_LOGGER = logging.getLogger(__name__)

type JustNimbusModelData = justnimbus.JustNimbusModel | justnimbus.JustNimbusLocalModel
type JustNimbusDataCoordinator = JustNimbusCoordinator | JustNimbusLocalCoordinator
type JustNimbusConfigEntry = ConfigEntry[JustNimbusDataCoordinator]


class JustNimbusBaseCoordinator[_DataT: JustNimbusModelData](
    DataUpdateCoordinator[_DataT], ABC
):
    """Base coordinator exposing shared device identity and metadata."""

    config_entry: JustNimbusConfigEntry
    device_id: str

    @property
    @abstractmethod
    def device_info(self) -> DeviceInfo:
        """Return device metadata for this coordinator."""


class JustNimbusCoordinator(JustNimbusBaseCoordinator[justnimbus.JustNimbusModel]):
    """Data update coordinator for the cloud JustNimbus API."""

    def __init__(
        self, hass: HomeAssistant, config_entry: JustNimbusConfigEntry
    ) -> None:
        """Initialize the cloud coordinator."""
        self.device_id = config_entry.data[CONF_CLIENT_ID]
        self._client = justnimbus.JustNimbusClient(
            client_id=self.device_id,
            zip_code=config_entry.data[CONF_ZIP_CODE],
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=1),
        )

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device metadata for the cloud controller."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.device_id)},
            name="JustNimbus Sensor",
            manufacturer="JustNimbus",
            sw_version=self.data.api_version,
        )

    @override
    async def _async_update_data(self) -> justnimbus.JustNimbusModel:
        """Fetch the latest data from the source."""
        try:
            return await self.hass.async_add_executor_job(self._client.get_data)
        except justnimbus.JustNimbusConnectionError as err:
            raise UpdateFailed("Error communicating with JustNimbus API") from err


class JustNimbusLocalCoordinator(
    JustNimbusBaseCoordinator[justnimbus.JustNimbusLocalModel]
):
    """Push-based data update coordinator for the local JustNimbus MQTT API."""

    def __init__(
        self, hass: HomeAssistant, config_entry: JustNimbusConfigEntry
    ) -> None:
        """Initialize the local coordinator."""
        self.device_id = config_entry.entry_id
        self._client = justnimbus.JustNimbusLocalClient(
            host=config_entry.data[CONF_HOST],
            port=config_entry.data[CONF_PORT],
            max_payload_bytes=MAX_LENGTH_STATE_STATE,
        )
        self._unsubs: list[Callable[[], None]] = []
        self._unsub_stop: Callable[[], None] | None = None
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=None,
        )

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device metadata for the local controller."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.device_id)},
            name="JustNimbus",
            manufacturer="JustNimbus",
        )

    @override
    async def _async_setup(self) -> None:
        """Connect to the local MQTT broker and listen for pushed updates."""

        async def _async_stop(_: Event) -> None:
            self._unsub_stop = None
            await self.async_shutdown()

        # Register stop handling before connect() so shutdown aborts in-flight handshakes.
        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, _async_stop
        )
        self._unsubs.extend(
            (
                self._client.add_listener(self.async_set_updated_data),
                self._client.add_connection_listener(self._handle_connection_change),
            )
        )
        try:
            await self._client.connect()
        except justnimbus.JustNimbusConnectionError as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={
                    "host": self._client.host,
                    "port": str(self._client.port),
                },
            ) from err

    @override
    async def _async_update_data(self) -> justnimbus.JustNimbusLocalModel:
        """Return the latest pushed state snapshot."""
        if not self._client.connected:
            raise UpdateFailed("Not connected to JustNimbus broker")
        return self._client.state

    @override
    async def async_shutdown(self) -> None:
        """Disconnect from the local MQTT broker and clean up listeners."""
        if self._unsub_stop is not None:
            self._unsub_stop()
            self._unsub_stop = None
        while self._unsubs:
            self._unsubs.pop()()
        try:
            await self._client.disconnect()
        finally:
            await super().async_shutdown()

    @callback
    def _handle_connection_change(self, connected: bool) -> None:
        """Handle broker connection state transitions."""
        if connected:
            if not self.last_update_success:
                _LOGGER.info(
                    "Reconnected to JustNimbus broker at %s:%s",
                    self._client.host,
                    self._client.port,
                )
            self.async_set_updated_data(self._client.state)
            return

        self.async_set_update_error(
            justnimbus.JustNimbusConnectionError(
                f"Disconnected from JustNimbus broker at "
                f"{self._client.host}:{self._client.port}"
            )
        )
