"""Provides the switchbot DataUpdateCoordinator."""

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any, cast, override

from bleak.exc import BleakError
import switchbot
from switchbot import SwitchbotModel, SwitchbotOperationError

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.active_update_coordinator import (
    ActiveBluetoothDataUpdateCoordinator,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

if TYPE_CHECKING:
    from bleak.backends.device import BLEDevice


_LOGGER = logging.getLogger(__name__)

DEVICE_STARTUP_TIMEOUT = 30

type SwitchbotConfigEntry = ConfigEntry[SwitchbotDataUpdateCoordinator]


class SwitchbotDataUpdateCoordinator(ActiveBluetoothDataUpdateCoordinator[None]):
    """Class to manage fetching switchbot data."""

    def __init__(
        self,
        hass: HomeAssistant,
        logger: logging.Logger,
        ble_device: BLEDevice,
        device: switchbot.SwitchbotDevice,
        base_unique_id: str,
        device_name: str,
        connectable: bool,
        model: SwitchbotModel,
        config_entry: SwitchbotConfigEntry,
    ) -> None:
        """Initialize global switchbot data updater."""
        super().__init__(
            hass=hass,
            logger=logger,
            address=ble_device.address,
            needs_poll_method=self._needs_poll,
            poll_method=self._async_update,
            mode=bluetooth.BluetoothScanningMode.ACTIVE,
            connectable=connectable,
        )
        self.ble_device = ble_device
        self.device = device
        self.device_name = device_name
        self.base_unique_id = base_unique_id
        self.model = model
        self.config_entry = config_entry
        self._ready_event = asyncio.Event()
        self._was_unavailable = True
        self.quick_key_settings: dict[str, Any] | None = None
        self.quick_key_available = True
        self._quick_key_read_lock = asyncio.Lock()

    async def async_read_quick_key(self) -> None:
        """Read the Quick Key settings once for all Quick Key entities.

        A caller that arrives while a read is in flight waits for it and uses
        its result instead of opening another connection to the lock.
        """
        if self._quick_key_read_lock.locked():
            async with self._quick_key_read_lock:
                return
        async with self._quick_key_read_lock:
            await self._async_read_quick_key()

    async def _async_read_quick_key(self) -> None:
        """Read the Quick Key settings from the lock and share the result."""
        if not bluetooth.async_ble_device_from_address(
            self.hass, self.ble_device.address, connectable=True
        ):
            _LOGGER.debug(
                "No connectable path to %s, skipping Quick Key read",
                self.ble_device.address,
            )
            self.async_set_quick_key_unavailable()
            return
        device = cast(switchbot.SwitchbotLockUltra, self.device)
        try:
            settings = await device.get_quick_key()
        except SwitchbotOperationError, BleakError, TimeoutError:
            _LOGGER.debug(
                "Failed to read the Quick Key settings from %s",
                self.ble_device.address,
                exc_info=True,
            )
            self.async_set_quick_key_unavailable()
            return
        if settings is None:
            self.async_set_quick_key_unavailable()
            return
        self.async_set_quick_key_settings(settings)

    @callback
    def async_set_quick_key_settings(self, settings: dict[str, Any]) -> None:
        """Store the latest Quick Key settings and notify listeners."""
        self.quick_key_settings = settings
        if not self.quick_key_available:
            self.quick_key_available = True
            _LOGGER.info("Quick Key settings of %s can be read again", self.device_name)
        self.async_update_listeners()

    @callback
    def async_set_quick_key_unavailable(self) -> None:
        """Mark the Quick Key settings unreadable and notify listeners once."""
        if not self.quick_key_available:
            return
        self.quick_key_available = False
        _LOGGER.info("Quick Key settings of %s cannot be read", self.device_name)
        self.async_update_listeners()

    @callback
    def _needs_poll(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        seconds_since_last_poll: float | None,
    ) -> bool:
        # Only poll if hass is running, we need to poll,
        # and we actually have a way to connect to the device
        return (
            self.hass.state is CoreState.running
            and self.connectable
            and self.device.poll_needed(seconds_since_last_poll)
            and bool(
                bluetooth.async_ble_device_from_address(
                    self.hass, service_info.device.address, connectable=True
                )
            )
        )

    async def _async_update(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        """Poll the device."""
        await self.device.update()

    @callback
    def async_update_device_registry_versions(self) -> None:
        """Update the device registry with firmware/hardware versions, if known."""
        # The 2PM keeps its common data, firmware included, under channel 1
        parsed_data = (
            self.device.get_parsed_data(1)
            if isinstance(self.device, switchbot.SwitchbotRelaySwitch2PM)
            else self.device.parsed_data
        )
        # soc_version (vacuums only) is the full app-displayed version,
        # parsed from the advertisement; firmware is the BLE radio's own
        # version, read over an active connection.
        sw_version = parsed_data.get("soc_version") or parsed_data.get("firmware")
        hw_version = parsed_data.get("hardware")
        if sw_version is None and hw_version is None:
            return
        device_registry = dr.async_get(self.hass)
        device_entry = device_registry.async_get_device_by_connection(
            (dr.CONNECTION_BLUETOOTH, self.ble_device.address),
            self.config_entry.entry_id,
        )
        if not device_entry:
            return
        new_sw_version = str(sw_version) if sw_version is not None else None
        new_hw_version = str(hw_version) if hw_version is not None else None
        if (
            device_entry.sw_version == new_sw_version
            and device_entry.hw_version == new_hw_version
        ):
            return
        device_registry.async_update_device(
            device_entry.id,
            sw_version=new_sw_version,
            hw_version=new_hw_version,
        )

    @callback
    @override
    def _async_handle_unavailable(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        """Handle the device going unavailable."""
        super()._async_handle_unavailable(service_info)
        self._was_unavailable = True
        _LOGGER.info("Device %s is unavailable", self.device_name)

    @callback
    @override
    def _async_handle_bluetooth_event(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        """Handle a Bluetooth event."""
        self.ble_device = service_info.device
        if not (
            adv := switchbot.parse_advertisement_data(
                service_info.device, service_info.advertisement, self.model
            )
        ):
            return
        if "modelName" in adv.data:
            self._ready_event.set()
        _LOGGER.debug(
            "%s: Switchbot data: %s", self.ble_device.address, self.device.data
        )
        if not self.device.advertisement_changed(adv) and not self._was_unavailable:
            return
        self._was_unavailable = False
        _LOGGER.info("Device %s is online", self.device_name)
        self.device.update_from_advertisement(adv)
        self.async_update_device_registry_versions()
        super()._async_handle_bluetooth_event(service_info, change)

    async def async_wait_ready(self) -> bool:
        """Wait for the device to be ready."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(DEVICE_STARTUP_TIMEOUT):
                await self._ready_event.wait()
                return True
        return False
