"""Coordinator for the Anova BLE integration."""

from collections.abc import Awaitable
import logging
from typing import override

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.match import ADDRESS, BluetoothCallbackMatcher
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import (
    AnovaBLE,
    AnovaBLEError,
    AnovaDeviceInfo,
    AnovaState,
    TemperatureUnit,
)
from .const import DOMAIN, IDLE_UPDATE_INTERVAL, RUNNING_UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type AnovaBLEConfigEntry = ConfigEntry[AnovaBLECoordinator]


class AnovaBLECoordinator(DataUpdateCoordinator[AnovaState]):
    """Poll the cooker, keeping the connection open only while it is cooking.

    While stopped, each poll connects, reads the state and disconnects, so the
    Bluetooth proxy slot is free between polls. While running, the connection
    stays open and polls are more frequent.
    """

    config_entry: AnovaBLEConfigEntry
    device_details: AnovaDeviceInfo

    def __init__(
        self, hass: HomeAssistant, config_entry: AnovaBLEConfigEntry, client: AnovaBLE
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=IDLE_UPDATE_INTERVAL,
        )
        self.client = client
        self._recovering = False

    @callback
    def async_start(self) -> None:
        """Follow the cooker's advertisements."""
        self.config_entry.async_on_unload(
            bluetooth.async_register_callback(
                self.hass,
                self._async_handle_bluetooth_event,
                BluetoothCallbackMatcher({ADDRESS: self.client.address}),
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )
        # The cooker's advertisement is the same after a power cycle, so the
        # change-driven callback above does not fire when it is plugged back in.
        self.config_entry.async_on_unload(
            bluetooth.async_register_advertisement_callback(
                self.hass, self._async_handle_advertisement, self.client.address
            )
        )

    @callback
    def _async_handle_bluetooth_event(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        self.client.set_ble_device(service_info.device)

    @callback
    def _async_handle_advertisement(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        if self.last_update_success or self._recovering:
            return
        self._recovering = True
        self.hass.async_create_task(self._async_recover(), eager_start=False)

    async def _async_recover(self) -> None:
        try:
            await self.async_request_refresh()
        finally:
            self._recovering = False

    @override
    async def _async_setup(self) -> None:
        try:
            self.device_details = await self.client.async_get_device_info()
        except AnovaBLEError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from err

    @override
    async def _async_update_data(self) -> AnovaState:
        if not self.client.is_connected and not bluetooth.async_address_present(
            self.hass, self.client.address, connectable=True
        ):
            self.update_interval = IDLE_UPDATE_INTERVAL
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="device_not_in_range",
                translation_placeholders={"address": self.client.address},
            )
        try:
            state = await self.client.async_get_state()
        except AnovaBLEError as err:
            self.update_interval = IDLE_UPDATE_INTERVAL
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from err
        if state.running:
            self.update_interval = RUNNING_UPDATE_INTERVAL
        else:
            self.update_interval = IDLE_UPDATE_INTERVAL
            await self.client.async_disconnect()
        return state

    async def async_start_cooking(self) -> None:
        """Start the cooker."""
        await self._async_command(self.client.async_start())

    async def async_stop_cooking(self) -> None:
        """Stop the cooker."""
        await self._async_command(self.client.async_stop())

    async def async_set_target_temperature(
        self, temperature: float, unit: TemperatureUnit
    ) -> None:
        """Set the target temperature."""
        await self._async_command(
            self.client.async_set_target_temperature(temperature, unit)
        )

    async def async_set_unit(self, unit: TemperatureUnit) -> None:
        """Switch the cooker's temperature unit."""
        await self._async_command(self.client.async_set_unit(unit))

    async def _async_command(self, command: Awaitable[None]) -> None:
        try:
            await command
        finally:
            # Read back the new state; this also opens or closes the
            # long-lived connection when the cooker starts or stops.
            await self.async_refresh()

    @override
    async def async_shutdown(self) -> None:
        """Close the connection."""
        await super().async_shutdown()
        await self.client.async_disconnect()
