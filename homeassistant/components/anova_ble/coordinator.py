"""Coordinator for the Anova BLE integration."""

from collections.abc import Awaitable
import logging
from typing import override

from pyanova_ble import AnovaBLE, AnovaBLEError, AnovaDeviceInfo, AnovaState

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.match import ADDRESS, BluetoothCallbackMatcher
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DOMAIN, IDLE_UPDATE_INTERVAL, RUNNING_UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

# Reads to try on advertisements after a failure, before waiting for the
# next scheduled poll; the cooker can advertise without answering.
MAX_RECOVERY_ATTEMPTS = 3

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
        self._failed_reads = 0
        self._unsub_stop: CALLBACK_TYPE | None = None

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
        self.config_entry.async_on_unload(
            bluetooth.async_track_unavailable(
                self.hass, self._async_handle_unavailable, self.client.address
            )
        )
        # Config entries are not unloaded when Home Assistant stops.
        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_handle_stop
        )
        self.config_entry.async_on_unload(self._async_remove_stop_listener)

    @callback
    def _async_remove_stop_listener(self) -> None:
        if self._unsub_stop is not None:
            self._unsub_stop()
            self._unsub_stop = None

    async def _async_handle_stop(self, event: Event) -> None:
        # A one-time listener is already removed once it fires.
        self._unsub_stop = None
        await self.async_shutdown()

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
        if (
            self.last_update_success
            or self._recovering
            or self._failed_reads > MAX_RECOVERY_ATTEMPTS
        ):
            return
        self._recovering = True
        self.hass.async_create_task(self._async_recover(), eager_start=False)

    @callback
    def _async_handle_unavailable(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        # Out of range ends the outage: retry a returning cooker right away.
        self._failed_reads = 0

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
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="device_not_in_range",
                translation_placeholders={"address": self.client.address},
            )
        try:
            state = await self.client.async_get_state()
        except AnovaBLEError as err:
            self._failed_reads += 1
            self.update_interval = IDLE_UPDATE_INTERVAL
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from err
        self._failed_reads = 0
        if state.running:
            self.update_interval = RUNNING_UPDATE_INTERVAL
        else:
            self.update_interval = IDLE_UPDATE_INTERVAL
            await self.client.async_disconnect()
        return state

    async def async_execute(self, command: Awaitable[None]) -> None:
        """Run a command, then read back the new state."""
        try:
            await command
        finally:
            # This also opens or closes the long-lived connection when the
            # cooker starts or stops.
            await self.async_refresh()

    @override
    async def async_shutdown(self) -> None:
        """Close the connection."""
        await super().async_shutdown()
        await self.client.async_disconnect()
