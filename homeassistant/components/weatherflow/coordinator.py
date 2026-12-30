"""Coordinator for the WeatherFlow integration."""

from datetime import datetime, timedelta

from pyweatherflowudp.client import EVENT_DEVICE_DISCOVERED, WeatherFlowListener
from pyweatherflowudp.const import EVENT_RAIN_START, EVENT_RAPID_WIND, EVENT_STRIKE
from pyweatherflowudp.device import (
    EVENT_LOAD_COMPLETE,
    EVENT_OBSERVATION,
    EVENT_STATUS_UPDATE,
    WeatherFlowDevice,
    WeatherFlowSensorDevice,
)
from pyweatherflowudp.errors import ListenerError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.start import async_at_started

from .const import DOMAIN, LOGGER

type WeatherFlowConfigEntry = ConfigEntry[WeatherFlowCoordinator]

DEVICE_TIMEOUT = timedelta(minutes=5)
DEVICE_ACTIVITY_EVENTS = (
    EVENT_OBSERVATION,
    EVENT_RAIN_START,
    EVENT_RAPID_WIND,
    EVENT_STATUS_UPDATE,
    EVENT_STRIKE,
)


class WeatherFlowCoordinator:
    """Manage the WeatherFlow UDP listener and discovered devices."""

    def __init__(
        self, hass: HomeAssistant, config_entry: WeatherFlowConfigEntry
    ) -> None:
        """Initialize the coordinator."""
        self.hass = hass
        self.config_entry = config_entry
        self.client = WeatherFlowListener()
        self.signal_device_add = f"{DOMAIN}_{config_entry.entry_id}_add"
        self._device_available: dict[str, bool] = {}
        self._device_timeout_unsubs: dict[str, CALLBACK_TYPE] = {}

    @property
    def devices(self) -> list[WeatherFlowDevice]:
        """Return discovered WeatherFlow devices."""
        return self.client.devices

    def is_device_available(self, serial_number: str) -> bool:
        """Return whether a discovered device is currently available."""
        return self._device_available.get(serial_number, True)

    def signal_device_availability(self, serial_number: str) -> str:
        """Return the dispatcher signal for a device's availability changes."""
        return f"{DOMAIN}_{self.config_entry.entry_id}_availability_{serial_number}"

    async def async_start(self) -> None:
        """Start listening for WeatherFlow UDP broadcasts."""
        self.config_entry.async_on_unload(self._async_cancel_device_timeouts)
        self.config_entry.async_on_unload(
            self.client.on(EVENT_DEVICE_DISCOVERED, self._async_device_discovered)
        )
        try:
            await self.client.start_listening()
        except ListenerError as ex:
            raise ConfigEntryNotReady from ex

    async def async_stop(self) -> None:
        """Stop listening for WeatherFlow UDP broadcasts."""
        self._async_cancel_device_timeouts()
        await self.client.stop_listening()

    @callback
    def _async_cancel_device_timeouts(self) -> None:
        """Cancel all pending device availability timers."""
        for unsub in self._device_timeout_unsubs.values():
            unsub()
        self._device_timeout_unsubs.clear()

    def _get_device_timeout(self, device: WeatherFlowDevice) -> timedelta:
        """Return the inactivity timeout for a device."""
        if (
            isinstance(device, WeatherFlowSensorDevice)
            and device.report_interval.magnitude > 0
        ):
            return max(
                DEVICE_TIMEOUT,
                timedelta(minutes=int(device.report_interval.magnitude) * 3),
            )
        return DEVICE_TIMEOUT

    @callback
    def _async_reset_device_timeout(self, device: WeatherFlowDevice) -> None:
        """Reset the unavailability watchdog timer for a device."""
        serial = device.serial_number
        if (unsub := self._device_timeout_unsubs.pop(serial, None)) is not None:
            unsub()

        @callback
        def _async_timeout(_: datetime) -> None:
            self._async_mark_device_unavailable(device)

        self._device_timeout_unsubs[serial] = async_call_later(
            self.hass,
            self._get_device_timeout(device),
            _async_timeout,
        )

    @callback
    def _async_mark_device_unavailable(self, device: WeatherFlowDevice) -> None:
        """Mark a device unavailable after missing broadcasts."""
        serial = device.serial_number
        self._device_timeout_unsubs.pop(serial, None)
        self._device_available[serial] = False
        LOGGER.info("WeatherFlow device %s is unavailable", serial)
        async_dispatcher_send(self.hass, self.signal_device_availability(serial))

    async def _async_notify_device_available(self, serial: str) -> None:
        """Notify entities that a device is back online."""
        async_dispatcher_send(self.hass, self.signal_device_availability(serial))

    @callback
    def _async_handle_device_activity(self, device: WeatherFlowDevice) -> None:
        """Record activity from a device and restore availability if needed."""
        serial = device.serial_number
        self._async_reset_device_timeout(device)
        if not self._device_available.get(serial, True):
            self._device_available[serial] = True
            LOGGER.info("WeatherFlow device %s is back online", serial)
            # Defer so entity listeners for this event refresh their cached
            # values before remaining entities are notified of recovery.
            self.config_entry.async_create_task(
                self.hass,
                self._async_notify_device_available(serial),
                eager_start=False,
            )

    @callback
    def _async_device_discovered(self, device: WeatherFlowDevice) -> None:
        """Handle a newly discovered WeatherFlow device."""
        LOGGER.debug("Found a device: %s", device)

        @callback
        def _async_add_device_if_started(_: object) -> None:
            self._device_available[device.serial_number] = True
            self._async_reset_device_timeout(device)
            for event_name in DEVICE_ACTIVITY_EVENTS:
                self.config_entry.async_on_unload(
                    device.on(
                        event_name,
                        lambda _, dev=device: self._async_handle_device_activity(dev),
                    )
                )
            async_at_started(
                self.hass,
                callback(
                    lambda _: async_dispatcher_send(
                        self.hass, self.signal_device_add, device
                    )
                ),
            )

        self.config_entry.async_on_unload(
            device.on(EVENT_LOAD_COMPLETE, _async_add_device_if_started)
        )
