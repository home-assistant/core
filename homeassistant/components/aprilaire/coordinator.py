"""The Aprilaire coordinator."""

from collections.abc import Awaitable, Callable
import logging
from typing import Any, override

import pyaprilaire.client
from pyaprilaire.client import (
    AprilaireResponseError,
    ConnectionLostError,
    NackError,
    ResponseTimeoutError,
)
from pyaprilaire.const import MODELS, Attribute

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import BaseDataUpdateCoordinatorProtocol

from .const import DOMAIN, WAIT_TIMEOUT

RECONNECT_INTERVAL = 60 * 60
RETRY_CONNECTION_INTERVAL = 10

_LOGGER = logging.getLogger(__name__)

type AprilaireConfigEntry = ConfigEntry[AprilaireCoordinator]


class AprilaireCoordinator(BaseDataUpdateCoordinatorProtocol):
    """Coordinator for interacting with the thermostat."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: AprilaireConfigEntry | None,
        host: str,
        port: int,
    ) -> None:
        """Initialize the coordinator."""

        self.hass = hass
        self.config_entry = config_entry
        self.unique_id = config_entry.unique_id if config_entry else None
        self.data: dict[str, Any] = {}

        self._listeners: dict[CALLBACK_TYPE, tuple[CALLBACK_TYPE, object | None]] = {}

        self.client = pyaprilaire.client.AprilaireClient(
            host,
            port,
            self.async_set_updated_data,
            RECONNECT_INTERVAL,
            RETRY_CONNECTION_INTERVAL,
        )

        if hasattr(self.client, "data") and self.client.data:
            self.data = self.client.data

    @callback
    @override
    def async_add_listener(
        self, update_callback: CALLBACK_TYPE, context: Any = None
    ) -> Callable[[], None]:
        """Listen for data updates."""

        @callback
        def remove_listener() -> None:
            """Remove update listener."""
            self._listeners.pop(remove_listener)

        self._listeners[remove_listener] = (update_callback, context)

        return remove_listener

    @callback
    def async_update_listeners(self) -> None:
        """Update all registered listeners."""
        for update_callback, _ in list(self._listeners.values()):
            update_callback()

    def async_set_updated_data(self, data: Any) -> None:
        """Manually update data, notify listeners and reset refresh interval."""

        old_device_info = self.create_device_info(self.data)

        self.data = self.data | data

        self.async_update_listeners()

        new_device_info = self.create_device_info(self.data)

        if (
            self.config_entry is not None
            and old_device_info is not None
            and new_device_info is not None
            and old_device_info != new_device_info
        ):
            dr.async_get(self.hass).async_get_or_create_from_info(
                config_entry_id=self.config_entry.entry_id, device_info=new_device_info
            )

    async def start_listen(self):
        """Start listening for data."""
        await self.client.start_listen()

    def stop_listen(self):
        """Stop listening for data."""
        self.client.stop_listen()

    async def wait_for_ready(
        self, ready_callback: Callable[[bool], Awaitable[None]]
    ) -> bool:
        """Wait for the client to be ready."""

        if not self.data or Attribute.MAC_ADDRESS not in self.data:
            try:
                data = await self.client.read_mac_address_and_wait(WAIT_TIMEOUT)
            except ResponseTimeoutError:
                _LOGGER.error(
                    "Timed out after %d seconds waiting for the MAC address",
                    WAIT_TIMEOUT,
                )
                await ready_callback(False)

                return False
            except NackError as err:
                _LOGGER.error("Thermostat rejected the MAC address request: %s", err)
                await ready_callback(False)

                return False
            except ConnectionLostError as err:
                _LOGGER.error(
                    "Connection lost while waiting for the MAC address: %s", err
                )
                await ready_callback(False)

                return False

            if not data or Attribute.MAC_ADDRESS not in data:
                _LOGGER.error("MAC address missing from the thermostat response")
                await ready_callback(False)

                return False

        if not self.data or Attribute.THERMOSTAT_MODES not in self.data:
            try:
                await self.client.read_thermostat_iaq_available_and_wait(WAIT_TIMEOUT)
            except ConnectionLostError as err:
                _LOGGER.error(
                    "Connection lost while waiting for IAQ availability: %s", err
                )
                await ready_callback(False)

                return False
            except AprilaireResponseError as err:
                _LOGGER.debug("Failed to read thermostat/IAQ available: %s", err)

        if (
            not self.data
            or Attribute.INDOOR_TEMPERATURE_CONTROLLING_SENSOR_STATUS not in self.data
        ):
            try:
                await self.client.read_sensors_and_wait(WAIT_TIMEOUT)
            except ConnectionLostError as err:
                _LOGGER.error(
                    "Connection lost while waiting for the sensor data: %s", err
                )
                await ready_callback(False)

                return False
            except AprilaireResponseError as err:
                _LOGGER.debug("Failed to read sensors: %s", err)

        await self.client.read_thermostat_status()

        await self.client.read_iaq_status()

        await ready_callback(True)

        return True

    @property
    def device_name(self) -> str:
        """Get the name of the thermostat."""

        return self.create_device_name(self.data)

    def create_device_name(self, data: dict[str, Any] | None) -> str:
        """Create the name of the thermostat."""

        name = data.get(Attribute.NAME) if data else None

        return name or "Aprilaire"

    def get_hw_version(self, data: dict[str, Any]) -> str:
        """Get the hardware version."""

        if hardware_revision := data.get(Attribute.HARDWARE_REVISION):
            return (
                f"Rev. {chr(hardware_revision)}"
                if hardware_revision > ord("A")
                else str(hardware_revision)
            )

        return "Unknown"

    @property
    def device_info(self) -> DeviceInfo | None:
        """Get the device info for the thermostat."""
        return self.create_device_info(self.data)

    def create_device_info(self, data: dict[str, Any]) -> DeviceInfo | None:
        """Create the device info for the thermostat."""

        if data is None or Attribute.MAC_ADDRESS not in data or self.unique_id is None:
            return None

        device_info = DeviceInfo(
            identifiers={(DOMAIN, self.unique_id)},
            connections={(dr.CONNECTION_NETWORK_MAC, data[Attribute.MAC_ADDRESS])},
            name=self.create_device_name(data),
            manufacturer="Aprilaire",
            hw_version=self.get_hw_version(data),
        )

        model_number = data.get(Attribute.MODEL_NUMBER)
        if model_number is not None:
            device_info.model = MODELS.get(model_number, f"Unknown ({model_number})")

        firmware_major_revision = data.get(Attribute.FIRMWARE_MAJOR_REVISION)
        firmware_minor_revision = data.get(Attribute.FIRMWARE_MINOR_REVISION)
        if firmware_major_revision is not None:
            device_info.sw_version = (
                str(firmware_major_revision)
                if firmware_minor_revision is None
                else f"{firmware_major_revision}.{firmware_minor_revision:02}"
            )

        return device_info
