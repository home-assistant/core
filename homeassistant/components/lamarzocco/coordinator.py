"""Coordinator for La Marzocco API."""

from abc import abstractmethod
import asyncio
from asyncio import Task
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
import logging
from typing import Any, cast, override

from bleak.exc import BleakError
from pylamarzocco import LaMarzoccoMachine
from pylamarzocco.const import MachineMode, WidgetType
from pylamarzocco.exceptions import (
    AuthFail,
    BluetoothConnectionFailed,
    PolicyAcceptanceRequired,
    RequestNotSuccessful,
)
from pylamarzocco.models import BluetoothMachineTelemetry, MachineStatus

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.redact import async_redact_data
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import CONF_OFFLINE_MODE, DOMAIN, TO_REDACT

SCAN_INTERVAL = timedelta(seconds=60)
SETTINGS_UPDATE_INTERVAL = timedelta(hours=8)
SCHEDULE_UPDATE_INTERVAL = timedelta(minutes=30)
STATISTICS_UPDATE_INTERVAL = timedelta(minutes=15)
SHOT_TIMER_RETRY_DELAYS = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
)
_LOGGER = logging.getLogger(__name__)


@dataclass
class LaMarzoccoRuntimeData:
    """Runtime data for La Marzocco."""

    config_coordinator: LaMarzoccoConfigUpdateCoordinator
    settings_coordinator: LaMarzoccoSettingsUpdateCoordinator
    schedule_coordinator: LaMarzoccoScheduleUpdateCoordinator
    statistics_coordinator: LaMarzoccoStatisticsUpdateCoordinator
    bluetooth_coordinator: LaMarzoccoBluetoothUpdateCoordinator | None = None


type LaMarzoccoConfigEntry = ConfigEntry[LaMarzoccoRuntimeData]


class LaMarzoccoUpdateCoordinator(DataUpdateCoordinator[None]):
    """Base class for La Marzocco coordinators."""

    _default_update_interval: timedelta | None = SCAN_INTERVAL
    _ignore_offline_mode = False
    config_entry: LaMarzoccoConfigEntry
    update_success = False

    def __init__(
        self,
        hass: HomeAssistant,
        entry: LaMarzoccoConfigEntry,
        device: LaMarzoccoMachine,
    ) -> None:
        """Initialize coordinator."""
        update_interval = self._default_update_interval
        if not self._ignore_offline_mode and entry.options.get(
            CONF_OFFLINE_MODE, False
        ):
            update_interval = None
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=update_interval,
        )
        self.device = device
        self._websocket_task: Task | None = None

    @property
    def websocket_terminated(self) -> bool:
        """Return True if the websocket task is terminated or not running."""
        if self._websocket_task is None:
            return True
        return self._websocket_task.done()

    async def __handle_internal_update(
        self, func: Callable[[], Coroutine[Any, Any, None]]
    ) -> None:
        """Handle update with error handling."""
        try:
            await func()
        except AuthFail as ex:
            _LOGGER.debug("Authentication failed", exc_info=True)
            self.update_success = False
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="authentication_failed"
            ) from ex
        except PolicyAcceptanceRequired as ex:
            _LOGGER.debug("Privacy policy acceptance required", exc_info=True)
            self.update_success = False
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="policy_acceptance_required",
            ) from ex
        except RequestNotSuccessful as ex:
            _LOGGER.debug(ex, exc_info=True)
            self.update_success = False
            # if no bluetooth coordinator, this is a fatal error
            # otherwise, bluetooth may still work
            if not self.device.bluetooth_client_available:
                raise UpdateFailed(
                    translation_domain=DOMAIN, translation_key="api_error"
                ) from ex
        except BluetoothConnectionFailed as err:
            self.update_success = False
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="bluetooth_connection_failed",
            ) from err
        else:
            self.update_success = True
        _LOGGER.debug(
            "Current status: %s",
            async_redact_data(self.device.dashboard.to_dict(), TO_REDACT),
        )

    @override
    async def _async_setup(self) -> None:
        """Set up coordinator."""
        await self.__handle_internal_update(self._internal_async_setup)

    @override
    async def _async_update_data(self) -> None:
        """Do the data update."""
        await self.__handle_internal_update(self._internal_async_update_data)

    async def _internal_async_setup(self) -> None:
        """Actual setup logic."""

    @abstractmethod
    async def _internal_async_update_data(self) -> None:
        """Actual data update logic."""


class LaMarzoccoConfigUpdateCoordinator(LaMarzoccoUpdateCoordinator):
    """Class to handle fetching data from the La Marzocco API centrally."""

    dashboard_loaded = False

    @override
    async def _internal_async_setup(self) -> None:
        """Set up the coordinator."""
        await self.device.ensure_token_valid()
        await self.device.get_dashboard()
        self.dashboard_loaded = True

    @override
    async def _internal_async_update_data(self) -> None:
        """Fetch data from API endpoint."""

        # ensure token stays valid; does nothing if token is still valid
        await self.device.ensure_token_valid()

        # Only skip websocket reconnection if it's currently
        # connected and the task is still running
        if self.device.websocket.connected and not self.websocket_terminated:
            return

        self._websocket_task = self.config_entry.async_create_background_task(
            hass=self.hass,
            target=self.connect_websocket(),
            name="lm_websocket_task",
        )

        async def websocket_close(_: Any | None = None) -> None:
            await self.device.websocket.disconnect()

        self.config_entry.async_on_unload(
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, websocket_close)
        )
        self.config_entry.async_on_unload(websocket_close)

    async def connect_websocket(self) -> None:
        """Connect to the websocket."""

        _LOGGER.debug("Init WebSocket in background task")

        self.async_update_listeners()

        @callback
        def update_callback(_: Any | None = None) -> None:
            _LOGGER.debug(
                "Current status: %s",
                async_redact_data(self.device.dashboard.to_dict(), TO_REDACT),
            )
            self.async_set_updated_data(None)

        await self.device.connect_dashboard_websocket(
            update_callback=update_callback,
            connect_callback=self.async_update_listeners,
            disconnect_callback=self.async_update_listeners,
        )

        self.async_update_listeners()


class LaMarzoccoSettingsUpdateCoordinator(LaMarzoccoUpdateCoordinator):
    """Coordinator for La Marzocco settings."""

    _default_update_interval = SETTINGS_UPDATE_INTERVAL

    @override
    async def _internal_async_update_data(self) -> None:
        """Fetch data from API endpoint."""
        await self.device.get_settings()
        _LOGGER.debug(
            "Current settings: %s",
            async_redact_data(self.device.settings.to_dict(), TO_REDACT),
        )


class LaMarzoccoScheduleUpdateCoordinator(LaMarzoccoUpdateCoordinator):
    """Coordinator for La Marzocco schedule."""

    _default_update_interval = SCHEDULE_UPDATE_INTERVAL

    @override
    async def _internal_async_update_data(self) -> None:
        """Fetch data from API endpoint."""
        await self.device.get_schedule()
        _LOGGER.debug(
            "Current schedule: %s",
            async_redact_data(self.device.schedule.to_dict(), TO_REDACT),
        )


class LaMarzoccoStatisticsUpdateCoordinator(LaMarzoccoUpdateCoordinator):
    """Coordinator for La Marzocco statistics."""

    _default_update_interval = STATISTICS_UPDATE_INTERVAL

    @override
    async def _internal_async_update_data(self) -> None:
        """Fetch data from API endpoint."""
        await self.device.get_coffee_and_flush_counter()
        _LOGGER.debug(
            "Current statistics: %s",
            async_redact_data(self.device.statistics.to_dict(), TO_REDACT),
        )


class LaMarzoccoBluetoothUpdateCoordinator(LaMarzoccoUpdateCoordinator):
    """Class to handle fetching data from the La Marzocco Bluetooth API centrally."""

    _ignore_offline_mode = True

    def __init__(
        self,
        hass: HomeAssistant,
        entry: LaMarzoccoConfigEntry,
        device: LaMarzoccoMachine,
        config_coordinator: LaMarzoccoConfigUpdateCoordinator,
    ) -> None:
        """Initialize the Bluetooth coordinator."""
        super().__init__(hass, entry, device)
        self._config_coordinator = config_coordinator
        self._shot_timer_task: Task | None = None
        self._shot_timer_supported = True
        self._shot_timer_started = False
        self._machine_could_brew = False
        self._shot_timer_connect_now = False
        # set by the disconnect button
        self._shot_timer_released = False
        self._shot_timer_retry_delays = iter(SHOT_TIMER_RETRY_DELAYS)
        self._shot_timer_retry_after = dt_util.utcnow()
        # cloud updates may switch the machine between standby and brewing mode
        entry.async_on_unload(
            config_coordinator.async_add_listener(self._async_update_shot_timer)
        )
        entry.async_on_unload(
            device.register_bluetooth_connection_callback(
                lambda _: self.async_update_listeners()
            )
        )

    @override
    async def _internal_async_setup(self) -> None:
        """Initial setup for Bluetooth coordinator."""
        # the cloud dashboard already holds the model and is more reliable
        if not self._config_coordinator.dashboard_loaded:
            await self.device.get_model_info_from_bluetooth()

    @property
    def _machine_can_brew(self) -> bool:
        """Return whether the machine is out of standby."""
        machine_status = self.device.dashboard.config.get(WidgetType.CM_MACHINE_STATUS)
        return (
            machine_status is not None
            and cast(MachineStatus, machine_status).mode is not MachineMode.STANDBY
        )

    @property
    def shot_timer_supported(self) -> bool:
        """Return whether the machine supports the Bluetooth shot timer."""
        return self._shot_timer_supported

    @property
    def _shot_timer_wanted(self) -> bool:
        """Return whether the shot timer should be connected."""
        # started once turned on, then kept in standby until disconnected
        return not self._shot_timer_released and (
            self._machine_can_brew
            or self._shot_timer_started
            or self._shot_timer_connect_now
        )

    async def async_keep_shot_timer_connected(self) -> None:
        """Connect the shot timer right away."""
        self._shot_timer_released = False
        self._shot_timer_connect_now = True
        self._async_update_shot_timer()
        err = await self._async_wait_for_shot_timer()
        if err is not None or not self._shot_timer_started:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="bluetooth_connection_failed",
            ) from err

    async def async_release_shot_timer(self) -> None:
        """Disconnect the shot timer until the machine is turned on again."""
        self._shot_timer_released = True
        self._async_update_shot_timer()
        if (err := await self._async_wait_for_shot_timer()) is not None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="bluetooth_disconnect_failed",
            ) from err

    async def _async_wait_for_shot_timer(self) -> BaseException | None:
        """Wait for the running task and its follow-ups, return the last error."""
        err: BaseException | None = None
        while (task := self._shot_timer_task) is not None and not task.done():
            await asyncio.wait([task])
            err = None if task.cancelled() else task.exception()
        return err

    @callback
    def _async_update_shot_timer(self) -> None:
        """Start the shot timer when turned on, stop it only when disconnected."""
        if not self._shot_timer_supported:
            return
        can_brew = self._machine_can_brew
        if can_brew != self._machine_could_brew:
            # connect right away once turned on, kept until a running task is done
            if can_brew:
                self._shot_timer_connect_now = True
                self._shot_timer_released = False
            self._machine_could_brew = can_brew
        if self._shot_timer_task is not None and not self._shot_timer_task.done():
            return
        connect = self._shot_timer_wanted
        connect_now, self._shot_timer_connect_now = self._shot_timer_connect_now, False
        if connect == self._shot_timer_started or (
            connect
            and not connect_now
            and dt_util.utcnow() < self._shot_timer_retry_after
        ):
            return
        if connect_now:
            self._shot_timer_retry_delays = iter(SHOT_TIMER_RETRY_DELAYS)
        # starting and stopping update the listeners, which call this again
        self._shot_timer_started = connect
        self._shot_timer_task = self.config_entry.async_create_background_task(
            self.hass,
            self._async_connect_shot_timer()
            if connect
            else self._async_disconnect_shot_timer(),
            "lm_shot_timer_task",
            eager_start=False,
        )
        self._shot_timer_task.add_done_callback(
            partial(self._async_shot_timer_task_done, connect=connect)
        )

    @callback
    def _async_shot_timer_task_done(self, task: Task, connect: bool) -> None:
        """Catch up if the wanted connection changed while the task was running."""
        if task.cancelled():
            return
        if (err := task.exception()) is not None:
            _LOGGER.error("Error in the Bluetooth shot timer", exc_info=err)
        if self._shot_timer_connect_now or self._shot_timer_wanted != connect:
            self._async_update_shot_timer()

    @callback
    def _async_update_all_listeners(self, _: Any = None) -> None:
        """Update the entities of both coordinators showing brewing data."""
        self._config_coordinator.async_update_listeners()
        self.async_update_listeners()

    @callback
    def _async_bluetooth_telemetry_received(
        self, telemetry: BluetoothMachineTelemetry
    ) -> None:
        """Refresh right away when the machine reports a new mode or temperature."""
        if telemetry.machine_mode is not None:
            # the mode updates the dashboard, which entities read from cloud or Bluetooth
            self._async_update_all_listeners()
        else:
            # the rest of the telemetry only comes from Bluetooth, so only entities
            # listening to the Bluetooth coordinator show it
            self.async_update_listeners()

    async def _async_connect_shot_timer(self) -> None:
        """Connect the Bluetooth shot timer, back off on failures."""
        connected = False
        try:
            connected = await self.device.connect_bluetooth_shot_counter(
                self._async_update_all_listeners,
                self._async_bluetooth_telemetry_received,
            )
        except (BleakError, BluetoothConnectionFailed, TimeoutError) as err:
            _LOGGER.debug("Could not start the shot timer: %s", err)
        else:
            # a missing characteristic is only final if the cloud agrees
            if not connected and not self.device.dashboard.shot_counter_supported:
                _LOGGER.info("Machine does not support the Bluetooth shot timer")
                self._shot_timer_supported = False
        finally:
            self._shot_timer_started = connected
            if connected:
                self._shot_timer_retry_delays = iter(SHOT_TIMER_RETRY_DELAYS)
            else:
                # back off, staying at the longest delay
                self._shot_timer_retry_after = dt_util.utcnow() + next(
                    self._shot_timer_retry_delays, SHOT_TIMER_RETRY_DELAYS[-1]
                )
        self._async_update_all_listeners()

    async def _async_disconnect_shot_timer(self) -> None:
        """Disconnect the Bluetooth shot timer."""
        try:
            await self.device.disconnect_bluetooth_shot_counter()
        finally:
            self._async_update_all_listeners()

    @override
    async def _internal_async_update_data(self) -> None:
        """Fetch data from Bluetooth endpoint."""
        # if the websocket is connected and the machine is connected to the cloud
        # skip bluetooth update, because we get push updates
        if not (self.device.websocket.connected and self.device.dashboard.connected):
            await self.device.get_dashboard_from_bluetooth()
        self._async_update_shot_timer()
