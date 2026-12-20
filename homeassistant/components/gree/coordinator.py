"""Manage a Gree device connection for each config entry."""

import asyncio
from contextlib import suppress
import copy
from datetime import datetime, timedelta
import logging
from typing import Any, override

from greeclimate.air_conditioner import AirConditionerDevice
from greeclimate.device import DeviceInfo
from greeclimate.exceptions import DeviceNotBoundError, DeviceTimeoutError
from greeclimate.network import Response

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import CALLBACK_TYPE, CoreState, Event, HomeAssistant, callback
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.dt import utcnow

from .const import (
    CONF_IDENTIFIER,
    DOMAIN,
    MAX_ERRORS,
    MAX_EXPECTED_RESPONSE_TIME_INTERVAL,
    UPDATE_INTERVAL,
)
from .discovery import async_get_discovery

_LOGGER = logging.getLogger(__name__)
INITIAL_STATE_TIMEOUT = 10


type GreeConfigEntry = ConfigEntry[DeviceDataUpdateCoordinator]


async def async_bind_device(hass: HomeAssistant, device: AirConditionerDevice) -> None:
    """Probe for firmware that needs discovery, then bind unless shutting down."""
    task = asyncio.current_task()

    @callback
    def _async_stop(_event: Event) -> None:
        if task is not None:
            task.cancel()

    unsub_stop = hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _async_stop)
    try:
        with suppress(OSError):
            await async_get_discovery(hass).async_scan(wait_for=0)
        if hass.state in (CoreState.stopping, CoreState.final_write, CoreState.stopped):
            raise asyncio.CancelledError
        await device.bind()
        if hass.state in (CoreState.stopping, CoreState.final_write, CoreState.stopped):
            raise asyncio.CancelledError
    finally:
        unsub_stop()


class DeviceDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll one device and publish state received in its replies."""

    config_entry: GreeConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: GreeConfigEntry) -> None:
        """Initialize the coordinator from the saved device endpoint."""
        data = config_entry.data
        self.device = AirConditionerDevice(
            DeviceInfo(
                ip=data[CONF_HOST],
                port=data[CONF_PORT],
                mac=data[CONF_IDENTIFIER],
                name=data[CONF_NAME],
                brand=data["brand"],
                model=data["model"],
                version=data["version"],
                mid=data["mid"],
            )
        )
        self._error_count = 0
        self._last_response_time: datetime = utcnow()
        self._last_error_time: datetime | None = None
        self._device_task: asyncio.Task | None = None
        self._initial_state_event = asyncio.Event()
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}-{self.device.device_info.name}",
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
            always_update=False,
        )
        self.device.add_handler(Response.RESULT, self.device_state_updated)
        self.device.add_handler(Response.DATA, self.device_state_updated)
        self._unsub_shutdown = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_hass_stop
        )

    async def _async_hass_stop(self, event: Event) -> None:
        """Retire the connection when Home Assistant stops."""
        self._unsub_shutdown = None
        await self.async_shutdown()

    @callback
    @override
    def async_add_listener(
        self, update_callback: CALLBACK_TYPE, context: Any = None
    ) -> CALLBACK_TYPE:
        """Initialize a listener from cached state before subscribing it."""
        if self.data is not None:
            update_callback()
        return super().async_add_listener(update_callback, context)

    @callback
    def device_state_updated(self, *args: Any) -> None:
        """Publish device replies and reset response freshness."""
        if self._shutdown_requested:
            return
        _LOGGER.debug("Device state updated: %s", json_dumps(args))
        self._error_count = 0
        self._last_response_time = utcnow()
        if self.device.has_valid_state:
            self._initial_state_event.set()
        self.async_set_updated_data(self.device.raw_properties)

    @override
    async def _async_setup(self) -> None:
        """Bind the fixed device before the first status request."""
        self._device_task = asyncio.current_task()
        try:
            await async_bind_device(self.hass, self.device)
        except (
            DeviceNotBoundError,
            DeviceTimeoutError,
            OSError,
            TimeoutError,
        ) as error:
            await self.async_shutdown()
            raise UpdateFailed(
                f"Unable to bind to {self.device.device_info}"
            ) from error
        except BaseException:
            await self.async_shutdown()
            raise
        else:
            if self._shutdown_requested:
                raise asyncio.CancelledError
        finally:
            self._device_task = None

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Wait for a valid first response before publishing device state."""
        _LOGGER.debug(
            "Updating device state: %s, error count: %d", self.name, self._error_count
        )
        self._device_task = asyncio.current_task()
        try:
            try:
                await self.device.update_state()
            except DeviceNotBoundError as error:
                raise UpdateFailed(
                    f"Device {self.name} is unavailable, device is not bound."
                ) from error
            except DeviceTimeoutError as error:
                self._error_count += 1

                if not self.device.has_valid_state:
                    raise UpdateFailed(
                        f"Device {self.name} has no valid state"
                    ) from error
                # Under normal conditions GREE units timeout every once in a while
                if self._error_count >= MAX_ERRORS:
                    raise UpdateFailed(
                        f"Device {self.name} at {self.device.device_info.ip} is"
                        " unavailable, could not send update request"
                    ) from error
            else:
                if not self.device.has_valid_state:
                    try:
                        async with asyncio.timeout(INITIAL_STATE_TIMEOUT):
                            await self._initial_state_event.wait()
                    except TimeoutError as error:
                        raise UpdateFailed(
                            f"Device {self.name} did not provide initial state"
                        ) from error

                # raise update failed if time for more than
                # MAX_ERRORS has passed since last update
                now = utcnow()
                elapsed_success = now - self._last_response_time
                if self.update_interval and elapsed_success >= timedelta(
                    seconds=MAX_EXPECTED_RESPONSE_TIME_INTERVAL
                ):
                    if not self._last_error_time or (
                        (now - self.update_interval) >= self._last_error_time
                    ):
                        self._last_error_time = now
                        self._error_count += 1

                    _LOGGER.warning(
                        "Device %s took an unusually long time to respond, %s seconds",
                        self.name,
                        elapsed_success,
                    )
                else:
                    self._error_count = 0
                if self._error_count >= MAX_ERRORS:
                    raise UpdateFailed(
                        f"Device {self.name} is unresponsive for"
                        " too long and now unavailable"
                    )

            return copy.deepcopy(self.device.raw_properties)
        finally:
            self._device_task = None

    @override
    async def async_shutdown(self) -> None:
        """Retire the device and cancel work without reopening its session."""
        if self._shutdown_requested:
            return
        await super().async_shutdown()
        if (
            self._device_task is not None
            and self._device_task is not asyncio.current_task()
        ):
            self._device_task.cancel()
        self.device.close()

    async def push_state_update(self):
        """Send state updates to the physical device."""
        try:
            return await self.device.push_state_update()
        except DeviceTimeoutError:
            _LOGGER.warning(
                "Timeout send state update to: %s (%s)",
                self.name,
                self.device.device_info,
            )
