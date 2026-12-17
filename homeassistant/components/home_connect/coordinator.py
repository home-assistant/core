"""Coordinator for Home Connect."""

from asyncio import CancelledError, Task, current_task, sleep as asyncio_sleep
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import override

from aiohomeconnect.client import Client as HomeConnectClient
from aiohomeconnect.model import (
    CommandKey,
    Event,
    EventKey,
    EventMessage,
    EventType,
    GetSetting,
    HomeAppliance,
    OptionKey,
    ProgramKey,
    SettingKey,
    Status,
    StatusKey,
)
from aiohomeconnect.model.error import (
    EventStreamInterruptedError,
    HomeConnectApiError,
    HomeConnectError,
    HomeConnectRequestError,
    TooManyRequestsError,
    UnauthorizedError,
)
from aiohomeconnect.model.program import EnumerateProgram, ProgramDefinitionOption

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    OAuth2TokenRequestBaseError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import (
    API_DEFAULT_RETRY_AFTER,
    APPLIANCES_WITH_PROGRAMS,
    BSH_OPERATION_STATE_INACTIVE,
    BSH_OPERATION_STATE_PAUSE,
    BSH_OPERATION_STATE_READY,
    DOMAIN,
    FAVORITE_PROGRAMS,
    PROGRAM_PROGRESS_EVENT_KEYS,
)
from .utils import get_dict_from_home_connect_error

_LOGGER = logging.getLogger(__name__)

MAX_EXECUTIONS_TIME_WINDOW = 60 * 60  # 1 hour
MAX_EXECUTIONS = 8

FAILED_REFRESH_RETRY_INITIAL_INTERVAL = timedelta(minutes=1)
FAILED_REFRESH_RETRY_MAX_INTERVAL = timedelta(minutes=30)

type HomeConnectConfigEntry = ConfigEntry[HomeConnectRuntimeData]


@dataclass(frozen=True, kw_only=True)
class HomeConnectApplianceData:
    """Class to hold Home Connect appliance data."""

    commands: set[CommandKey]
    events: dict[EventKey, Event]
    info: HomeAppliance
    options: dict[OptionKey, ProgramDefinitionOption]
    programs: list[EnumerateProgram]
    settings: dict[SettingKey, GetSetting]
    status: dict[StatusKey, Status]

    def update(self, other: HomeConnectApplianceData) -> None:
        """Update data with data from other instance."""
        self.commands.clear()
        self.commands.update(other.commands)
        for event_key in PROGRAM_PROGRESS_EVENT_KEYS:
            if event_key not in other.events:
                self.events.pop(event_key, None)
        self.events.update(other.events)
        self.info.connected = other.info.connected
        self.options.clear()
        self.options.update(other.options)
        self.programs.clear()
        self.programs.extend(other.programs)
        self.settings.update(other.settings)
        self.status.update(other.status)

    @classmethod
    def empty(cls, appliance: HomeAppliance) -> HomeConnectApplianceData:
        """Return empty data."""
        return cls(
            commands=set(),
            events={},
            info=appliance,
            options={},
            programs=[],
            settings={},
            status={},
        )


class HomeConnectRuntimeData:
    """Class to manage Home Connect's integration runtime data.

    It also handles the API server-sent events.
    """

    config_entry: HomeConnectConfigEntry
    appliance_coordinators: dict[str, HomeConnectApplianceCoordinator]

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: HomeConnectConfigEntry,
        client: HomeConnectClient,
    ) -> None:
        """Initialize."""
        self.hass = hass
        self.config_entry = config_entry
        self.client = client
        self.global_listeners: dict[
            CALLBACK_TYPE, tuple[CALLBACK_TYPE, tuple[EventKey, ...]]
        ] = {}
        self.device_registry = dr.async_get(self.hass)
        self.appliance_coordinators = {}

    @callback
    def start_event_listener(self) -> None:
        """Start event listener."""
        self.config_entry.async_create_background_task(
            self.hass,
            self._event_listener(),
            f"home_connect-events_listener_task-{self.config_entry.entry_id}",
        )

    async def _event_listener(self) -> None:
        """Match event with listener for event type."""
        retry_time = 10
        while True:
            try:
                async for event_message in self.client.stream_all_events():
                    if event_message is None:
                        # Event message is None when the connection is established successfully
                        if retry_time > 10:
                            # We want to refresh all appliances' data if it isn't the first time
                            # we connect to the event stream (i.e. after a stream error)
                            retry_time = 10
                            for (
                                appliance_coordinator
                            ) in self.appliance_coordinators.values():
                                await appliance_coordinator.attempt_refresh_and_call_listeners()
                        continue
                    event_message_ha_id = event_message.ha_id
                    if event_message_ha_id in self.appliance_coordinators:
                        if event_message.type == EventType.DEPAIRED:
                            appliance_coordinator = self.appliance_coordinators.pop(
                                event_message.ha_id
                            )
                            await appliance_coordinator.async_shutdown()
                        else:
                            appliance_coordinator = self.appliance_coordinators[
                                event_message.ha_id
                            ]
                            if (
                                # Shows the stored data, unless it disconnects
                                event_message.type != EventType.DISCONNECTED
                                and not appliance_coordinator.data.info.connected
                            ):
                                appliance_coordinator.set_connected_by_event()

                    elif event_message.type == EventType.PAIRED:
                        appliance_coordinator = HomeConnectApplianceCoordinator(
                            self.hass,
                            self.config_entry,
                            self.client,
                            self.global_listeners,
                            await self.client.get_specific_appliance(
                                event_message_ha_id
                            ),
                        )
                        await appliance_coordinator.async_register_shutdown()
                        self.appliance_coordinators[event_message.ha_id] = (
                            appliance_coordinator
                        )

                    await appliance_coordinator.event_listener(event_message)

            except (HomeConnectApiError, OAuth2TokenRequestReauthError) as error:
                _LOGGER.error("Error while listening for events: %s", error)
                self.hass.config_entries.async_schedule_reload(
                    self.config_entry.entry_id
                )
                break
            except (
                EventStreamInterruptedError,
                HomeConnectRequestError,
                OAuth2TokenRequestBaseError,
                # The token request leaves a bare TimeoutError unmapped
                TimeoutError,
            ) as error:
                _LOGGER.debug(
                    "Non-breaking error (%s) while listening for events,"
                    " continuing in %s seconds",
                    error,
                    retry_time,
                )
                await asyncio_sleep(retry_time)
                retry_time = min(retry_time * 2, 3600)
            except Exception:
                _LOGGER.exception(
                    "Unexpected error while listening for events,"
                    " continuing in %s seconds",
                    retry_time,
                )
                await asyncio_sleep(retry_time)
                retry_time = min(retry_time * 2, 3600)

    @callback
    def async_add_global_listener(
        self,
        update_callback: CALLBACK_TYPE,
        context: tuple[EventKey, ...],
    ) -> Callable[[], None]:
        """Listen for special data updates.

        These listeners will not be called on refresh.
        """

        @callback
        def remove_listener() -> None:
            """Remove update listener."""
            self.global_listeners.pop(remove_listener)

        self.global_listeners[remove_listener] = (update_callback, context)

        return remove_listener

    async def setup_appliance_coordinators(self) -> None:
        """Set up the coordinators for each appliance."""
        try:
            appliances = await self.client.get_home_appliances()
        except UnauthorizedError as error:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_error",
                translation_placeholders=get_dict_from_home_connect_error(error),
            ) from error
        except HomeConnectError as error:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="fetch_api_error",
                translation_placeholders=get_dict_from_home_connect_error(error),
            ) from error

        for appliance in appliances.homeappliances:
            self.device_registry.async_get_or_create(
                config_entry_id=self.config_entry.entry_id,
                identifiers={(DOMAIN, appliance.ha_id)},
                manufacturer=appliance.brand,
                name=appliance.name,
                model=appliance.vib,
            )
            new_coordinator = HomeConnectApplianceCoordinator(
                self.hass,
                self.config_entry,
                self.client,
                self.global_listeners,
                appliance,
            )
            await new_coordinator.async_register_shutdown()
            self.appliance_coordinators[appliance.ha_id] = new_coordinator


class HomeConnectApplianceCoordinator(DataUpdateCoordinator[HomeConnectApplianceData]):
    """Class to manage fetching Home Connect appliance data."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: HomeConnectConfigEntry,
        client: HomeConnectClient,
        global_listeners: dict[
            CALLBACK_TYPE, tuple[CALLBACK_TYPE, tuple[EventKey, ...]]
        ],
        appliance: HomeAppliance,
    ) -> None:
        """Initialize."""
        # Don't set config_entry attribute to avoid default behavior.
        # HomeConnectApplianceCoordinator doesn't follow the
        # config entry lifecycle so we can't use the default behavior.
        self._config_entry = config_entry
        super().__init__(
            hass,
            _LOGGER,
            config_entry=None,
            name=f"{self._config_entry.entry_id}-{appliance.ha_id}",
        )
        self.client = client
        self.device_registry = dr.async_get(self.hass)
        self.global_listeners = global_listeners
        self.data = HomeConnectApplianceData.empty(appliance)
        self._execution_tracker: list[float] = []
        self._refresh_task: Task[None] | None = None
        self._disconnected_by_event = False
        self._reading_data = False
        self._reconnected_while_reading = False
        # A rate limit that a retry got holds off every refresh until then
        self._rate_limited_until = 0.0
        self._rate_limit_placeholders: dict[str, str] | None = None
        self.last_fetched_program: tuple[EventKey, ProgramKey] | None = None

    @override
    async def async_shutdown(self) -> None:
        """Cancel any scheduled call, ignore new runs and stop a running refresh."""
        await super().async_shutdown()
        if self._refresh_task:
            self._refresh_task.cancel()

    @override
    async def _async_refresh(
        self,
        log_failures: bool = True,
        raise_on_auth_failed: bool = False,
        scheduled: bool = False,
        raise_on_entry_error: bool = False,
    ) -> None:
        """Refresh in a task of its own, which shutting down stops alone."""
        if scheduled and (
            self.update_interval is None
            # A newer refresh already scheduled the next retry
            or self._unsub_refresh
            or self._config_entry.pref_disable_polling
        ):
            return
        self._refresh_task = self._config_entry.async_create_background_task(
            self.hass,
            super()._async_refresh(
                log_failures, raise_on_auth_failed, scheduled, raise_on_entry_error
            ),
            f"home_connect-refresh-{self.name}",
        )
        try:
            # Cancelling the caller cancels the refresh and waits until it ends
            await self._refresh_task
        except CancelledError:
            # Shutting down cancels the refresh, not its caller
            if (task := current_task()) and task.cancelling():
                raise
        finally:
            if (
                self._reconnected_while_reading
                and self.data.info.connected
                and not self._shutdown_requested
            ):
                self.call_all_event_listeners()
            self._reading_data = self._reconnected_while_reading = False

    def _get_listeners_for_event_key(self, event_key: EventKey) -> list[CALLBACK_TYPE]:
        return [
            listener
            for listener, context in list(self._listeners.values())
            if context == event_key
        ]

    async def attempt_refresh_and_call_listeners(self) -> None:
        """Attempt to refresh the appliance data.

        Check if the appliance data has been refreshed too often recently to avoid
        hitting the API rate limit. Once refreshed, call all global listeners
        that are not listening for the DEPAIRED event.
        """
        if self.refreshed_too_often_recently():
            return

        await self.async_refresh()
        for (
            listener,
            context,
        ) in self.global_listeners.values():
            if EventKey.BSH_COMMON_APPLIANCE_DEPAIRED not in context:
                listener()
        self.call_all_event_listeners()

    async def event_listener(self, event_message: EventMessage) -> None:
        """Match event with listener for event type."""
        if event_message.type != EventType.DISCONNECTED:
            # Any newer event tells that the appliance is connected
            self._disconnected_by_event = False
        # Clear before storing the items, as the message can
        # already contain the progress of the new program run.

        (
            operation_state_finished,
            operation_state_changed,
            program_finished,
            active_program_changed,
        ) = self._get_program_finished_info(event_message)
        cleared_event_keys = self._clear_progress_of_ended_program_run(
            (operation_state_finished and operation_state_changed)
            or program_finished
            or active_program_changed is not None
        )
        await self._fetch_selected_program_if_just_finished(
            operation_state_finished
            and program_finished
            and (operation_state_changed or active_program_changed) is True,
            event_message,
        )

        match event_message.type:
            case EventType.STATUS:
                statuses = self.data.status
                for event in event_message.data.items:
                    status_key = StatusKey(event.key)
                    status_value = event.value
                    if status_key in statuses:
                        statuses[status_key].value = status_value
                    else:
                        statuses[status_key] = Status(
                            key=status_key,
                            raw_key=status_key.value,
                            value=status_value,
                        )
                    if (
                        status_key == StatusKey.BSH_COMMON_OPERATION_STATE
                        and status_value == BSH_OPERATION_STATE_PAUSE
                        and CommandKey.BSH_COMMON_RESUME_PROGRAM
                        not in (commands := self.data.commands)
                    ):
                        # All the appliances that can be paused
                        # should have the resume command available.
                        commands.add(CommandKey.BSH_COMMON_RESUME_PROGRAM)
                        for (
                            listener,
                            context,
                        ) in self.global_listeners.values():
                            if EventKey.BSH_COMMON_APPLIANCE_DEPAIRED not in context:
                                listener()

                self._call_event_listener(event_message)

            case EventType.NOTIFY:
                settings = self.data.settings
                events = self.data.events
                program_update_event_value = None
                for event in event_message.data.items:
                    event_key = event.key
                    if event_key in SettingKey.__members__.values():  # type: ignore[comparison-overlap]
                        setting_key = SettingKey(event_key)
                        if setting_key in settings:
                            settings[setting_key].value = event.value
                        else:
                            settings[setting_key] = GetSetting(
                                key=setting_key,
                                raw_key=setting_key.value,
                                value=event.value,
                            )
                    else:
                        event_value = event.value
                        if event_key in (
                            EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
                            EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
                        ) and isinstance(event_value, str):
                            program_update_event_value = (
                                event_key,
                                ProgramKey(event_value),
                            )

                        events[event_key] = event

                # Process program update after all events to ensure
                # BSH_COMMON_OPTION_BASE_PROGRAM event is available for
                # favorite program resolution.
                # Also avoid redundant program fetches if the
                # program hasn't changed since the last fetch.
                if program_update_event_value:
                    await self.update_options(program_update_event_value[1])
                    self.last_fetched_program = program_update_event_value
                self._call_event_listener(event_message)

            case EventType.EVENT:
                events = self.data.events
                for event in event_message.data.items:
                    events[event.key] = event
                self._call_event_listener(event_message)

            case EventType.CONNECTED | EventType.PAIRED:
                await self.attempt_refresh_and_call_listeners()

            case EventType.DISCONNECTED:
                self.data.info.connected = False
                # The CONNECTED event refreshes again, so stop retrying
                self._disconnected_by_event = True
                self.update_interval = None
                self._unschedule_refresh()
                self.call_all_event_listeners()

            case EventType.DEPAIRED:
                device = self.device_registry.async_get_device_by_identifier(
                    (DOMAIN, self.data.info.ha_id), self._config_entry.entry_id
                )
                if device:
                    self.device_registry.async_remove_device(device.id)
                for (
                    listener,
                    context,
                ) in self.global_listeners.values():
                    assert isinstance(context, tuple)
                    if EventKey.BSH_COMMON_APPLIANCE_DEPAIRED in context:
                        listener()

        # Notify after storing the message to avoid writing intermediate states
        self._call_listeners_for_missing_event_keys(cleared_event_keys)

    @callback
    def _call_event_listener(self, event_message: EventMessage) -> None:
        """Call listener for event."""
        for event in event_message.data.items:
            for listener in self._get_listeners_for_event_key(event.key):
                listener()

    def _get_program_finished_info(
        self, event_message: EventMessage
    ) -> tuple[bool, bool | None, bool, bool | None]:
        """Return information to know if a program just finished.

        A program is truly finished when the operation state is INACTIVE or READY
        and the active program is cleared.
        Then the old stuff from the active program can be cleared.
        To verify if it just finished, we need check the previous operation state
        and the previous active program.
        """
        operation_state_status: Status | Event | None = None
        prev_operation_state = (
            operation_state_status.value
            if (
                operation_state_status := self.data.status.get(
                    StatusKey.BSH_COMMON_OPERATION_STATE
                )
            )
            else None
        )
        operation_state_truly_finished = (
            (prev_operation_state := operation_state_status.value)
            in (BSH_OPERATION_STATE_INACTIVE, BSH_OPERATION_STATE_READY)
            if operation_state_status is not None
            else False
        )
        operation_state = None

        prev_program = (
            prev_program_event.value
            if (
                prev_program_event := self.data.events.get(
                    EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM
                )
            )
            else None
        )
        active_program_finished = prev_program is None
        program = None

        match event_message.type:
            case EventType.STATUS:
                operation_state_status = next(
                    (
                        status
                        for status in event_message.data.items
                        if status.key == EventKey.BSH_COMMON_STATUS_OPERATION_STATE
                    ),
                    None,
                )
                if operation_state_status:
                    operation_state = operation_state_status.value
                    operation_state_truly_finished = operation_state in (
                        BSH_OPERATION_STATE_INACTIVE,
                        BSH_OPERATION_STATE_READY,
                    )
            case EventType.NOTIFY:
                program_event = next(
                    (
                        event
                        for event in event_message.data.items
                        if event.key == EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM
                    ),
                    None,
                )
                if program_event is not None and (
                    program := program_event.value is None
                ):
                    active_program_finished = True
        return (
            operation_state_truly_finished,
            operation_state != prev_operation_state
            if operation_state is not None
            else None,
            active_program_finished,
            program != prev_program if program is not None else None,
        )

    def _clear_progress_of_ended_program_run(
        self, program_finished: bool
    ) -> list[EventKey]:
        """Remove the progress events of a program run that has ended."""
        if not program_finished:
            return []
        events = self.data.events
        return [
            event_key
            for event_key in PROGRAM_PROGRESS_EVENT_KEYS
            if events.pop(event_key, None) is not None
        ]

    async def _fetch_selected_program_if_just_finished(
        self, program_just_finished: bool, event_message: EventMessage
    ) -> None:
        """Fetch the selected program if the active program just finished.

        Except for the case where the selected program is changes already in the event message,
        in which case we don't need to fetch it.
        """
        if not (
            program_just_finished
            and (
                selected_program_event := self.data.events.get(
                    EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM
                )
            )
            and isinstance(selected_program := selected_program_event.value, str)
            and self.last_fetched_program
            != (
                EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
                program := ProgramKey(selected_program),
            )
            and all(  # If there's already a select program event, don't fetch
                event.key != EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM
                for event in event_message.data.items
            )
        ):
            return
        # When the active program is cleared, refresh options from the selected
        # program so the UI doesn't keep showing the completed program's options.
        # Wait for READY; earlier requests fail.
        await self.update_options(program)
        self.last_fetched_program = (
            EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
            program,
        )
        # Notify listeners to discover entities for the refreshed options.
        for listener in self._get_listeners_for_event_key(
            EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM
        ):
            listener()

    @callback
    def _call_listeners_for_missing_event_keys(
        self, event_keys: list[EventKey]
    ) -> None:
        """Call the listeners of the event keys that are no longer available."""
        for event_key in event_keys:
            if event_key not in self.data.events:
                for listener in self._get_listeners_for_event_key(event_key):
                    listener()

    @callback
    def call_all_event_listeners(self) -> None:
        """Call all listeners."""
        for listener, _ in self._listeners.values():
            listener()

    @override
    @callback
    def async_update_listeners(self) -> None:
        """Update all listeners, which shows any deferred reconnection."""
        # Called only as a refresh ends, so nothing is left to defer
        self._reading_data = self._reconnected_while_reading = False
        super().async_update_listeners()

    @callback
    def set_connected_by_event(self) -> None:
        """Mark the appliance as connected and show its stored data."""
        self.data.info.connected = True
        if self._reading_data:
            # The refresh notifies once it ends, with the fetched data if any
            self._reconnected_while_reading = True
        else:
            self.call_all_event_listeners()

    @override
    async def _async_update_data(self) -> HomeConnectApplianceData:
        """Fetch data from Home Connect."""
        # Events keep the data up to date, poll only to retry a failed refresh
        previous_retry_interval = (
            None if self._config_entry.pref_disable_polling else self.update_interval
        )
        self.update_interval = None
        self._disconnected_by_event = False
        ha_id = self.data.info.ha_id
        connected = False
        while True:
            if (
                not self._disconnected_by_event
                and (wait := self._rate_limited_until - self.hass.loop.time()) > 0
            ):
                if connected and self._set_connected(True):
                    # Consecutive failures don't notify the reconnection
                    self.async_update_listeners()
                retry_after = None
                if not self._config_entry.pref_disable_polling:
                    # Retry once the rate limit is over, without calling the API before
                    self.update_interval = (
                        previous_retry_interval or FAILED_REFRESH_RETRY_INITIAL_INTERVAL
                    )
                    # The timer can fire up to a second early
                    retry_after = wait + 1
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="fetch_api_error",
                    translation_placeholders=self._rate_limit_placeholders,
                    retry_after=retry_after,
                )
            try:
                try:
                    # No new lookup after a disconnected event
                    connected = (
                        not self._disconnected_by_event
                        and (await self.client.get_specific_appliance(ha_id)).connected
                    )
                except TooManyRequestsError:
                    # A rate limit says nothing about the connection
                    raise
                except HomeConnectError:
                    if self._set_connected(False):
                        self.async_update_listeners()
                    raise
                # A disconnected event supersedes an answer requested before it
                connected = connected and not self._disconnected_by_event
                if not connected:
                    self.data.info.connected = False

                self._reading_data = True
                try:
                    await self.get_appliance_data(connected)
                except UpdateFailedUnreachable:
                    if not self.last_update_success:
                        # Consecutive failures don't notify the cleared data
                        self.async_update_listeners()
                    raise
            except TooManyRequestsError as err:
                delay = err.retry_after or API_DEFAULT_RETRY_AFTER
                _LOGGER.warning(
                    "Rate limit exceeded, retrying in %s seconds: %s",
                    delay,
                    err,
                )
                polling = not self._config_entry.pref_disable_polling
                if (previous_retry_interval and polling) or self._disconnected_by_event:
                    # Hold off the next refresh instead of the refresh lock, only
                    # when a retry follows it
                    if polling:
                        self._rate_limited_until = self.hass.loop.time() + delay
                        self._rate_limit_placeholders = (
                            get_dict_from_home_connect_error(err)
                        )
                    continue
                await asyncio_sleep(delay)
            except CancelledError:
                if not (self._shutdown_requested or self._disconnected_by_event):
                    # The retry stays due when the caller is cancelled
                    self.update_interval = previous_retry_interval
                raise
            except UnauthorizedError as error:
                # Reauth flow need to be started explicitly as
                # we don't use the default config entry coordinator.
                self._config_entry.async_start_reauth(self.hass)
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="auth_error",
                    translation_placeholders=get_dict_from_home_connect_error(error),
                ) from error
            except HomeConnectError as error:
                self._schedule_failed_refresh_retry(previous_retry_interval)
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="fetch_api_error",
                    translation_placeholders=get_dict_from_home_connect_error(error),
                ) from error
            except OAuth2TokenRequestReauthError:
                # Reauthentication has been started and retrying can't help
                raise
            except (
                OAuth2TokenRequestBaseError,
                # The token request leaves a bare TimeoutError unmapped
                TimeoutError,
            ):
                self._schedule_failed_refresh_retry(previous_retry_interval)
                raise
            else:
                break

        for (
            listener,
            context,
        ) in self.global_listeners.values():
            assert isinstance(context, tuple)
            if EventKey.BSH_COMMON_APPLIANCE_PAIRED in context:
                listener()

        return self.data

    @callback
    def _set_connected(self, connected: bool) -> bool:
        """Store the connection state and return whether to notify the listeners."""
        changed = self.data.info.connected != connected
        self.data.info.connected = connected
        # Consecutive failures don't notify a change after an event or a retry
        return changed and not self.last_update_success

    def _schedule_failed_refresh_retry(
        self, previous_retry_interval: timedelta | None
    ) -> None:
        """Poll with backoff, as no event tells when the API can be reached again."""
        # The base class only checks the polling preference with a config entry
        if self._disconnected_by_event or self._config_entry.pref_disable_polling:
            return
        self.update_interval = (
            min(previous_retry_interval * 2, FAILED_REFRESH_RETRY_MAX_INTERVAL)
            if previous_retry_interval
            else FAILED_REFRESH_RETRY_INITIAL_INTERVAL
        )

    async def get_appliance_data(self, connected: bool) -> None:
        """Get appliance data."""
        appliance = self.data.info
        self.device_registry.async_get_or_create(
            config_entry_id=self._config_entry.entry_id,
            identifiers={(DOMAIN, appliance.ha_id)},
            manufacturer=appliance.brand,
            name=appliance.name,
            model=appliance.vib,
        )
        self._raise_if_disconnected(connected)
        try:
            settings = {
                setting.key: setting
                for setting in (
                    await self.client.get_settings(appliance.ha_id)
                ).settings
            }
        except TooManyRequestsError:
            raise
        except HomeConnectError as error:
            _LOGGER.debug(
                "Error fetching settings for %s: %s",
                appliance.ha_id,
                error,
            )
            settings = {}
        self._raise_if_disconnected()
        try:
            status = {
                status.key: status
                for status in (await self.client.get_status(appliance.ha_id)).status
            }
        except TooManyRequestsError:
            raise
        except HomeConnectError as error:
            _LOGGER.debug(
                "Error fetching status for %s: %s",
                appliance.ha_id,
                error,
            )
            status = {}

        programs = []
        events = {}
        options = {}
        fetched_program = self.last_fetched_program
        self._raise_if_disconnected()
        if appliance.type in APPLIANCES_WITH_PROGRAMS:  # pylint: disable=too-many-nested-blocks
            try:
                all_programs = await self.client.get_all_programs(appliance.ha_id)
            except TooManyRequestsError:
                raise
            except HomeConnectError as error:
                _LOGGER.debug(
                    "Error fetching programs for %s: %s",
                    appliance.ha_id,
                    error,
                )
            else:
                programs.extend(all_programs.programs)
                current_program_key = None
                program_options = None
                for program, event_key in (
                    (
                        all_programs.selected,
                        EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
                    ),
                    (
                        all_programs.active,
                        EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
                    ),
                ):
                    if program and program.key:
                        events[event_key] = Event(
                            event_key,
                            event_key.value,
                            0,
                            "",
                            "",
                            program.key,
                        )
                        current_program_key = program.key
                        program_options = program.options
                        if current_program_key in FAVORITE_PROGRAMS and program_options:
                            # The API doesn't allow to fetch the
                            # options from the favorite program.
                            # We can attempt to get the base program and get the options
                            for option in program_options:
                                if option.key == OptionKey.BSH_COMMON_BASE_PROGRAM:
                                    current_program_key = ProgramKey(option.value)
                                    break
                        fetched_program = (event_key, current_program_key)

                if current_program_key:
                    self._raise_if_disconnected()
                    options = await self.get_options_definitions(current_program_key)
                    for option in program_options or []:
                        option_event_key = EventKey(option.key)
                        events[option_event_key] = Event(
                            option_event_key,
                            option.key,
                            0,
                            "",
                            "",
                            option.value,
                            option.name,
                            display_value=option.display_value,
                            unit=option.unit,
                        )

        self._raise_if_disconnected()
        try:
            commands = {
                command.key
                for command in (
                    await self.client.get_available_commands(appliance.ha_id)
                ).commands
            }
        except TooManyRequestsError:
            raise
        except HomeConnectError:
            commands = set()

        self._raise_if_disconnected()
        # Published with the fetched data, not before
        appliance.connected = True
        self.last_fetched_program = fetched_program
        self.data.update(
            HomeConnectApplianceData(
                commands=commands,
                events=events,
                info=appliance,
                options=options,
                programs=programs,
                settings=settings,
                status=status,
            )
        )

    @callback
    def _raise_if_disconnected(self, connected: bool = True) -> None:
        """Clear the data and fail, also when disconnected during the refresh."""
        appliance = self.data.info
        if not connected or self._disconnected_by_event:
            self.data.update(HomeConnectApplianceData.empty(appliance))
            # The cleared options must be fetched again
            self.last_fetched_program = None
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="appliance_disconnected",
                translation_placeholders={
                    "appliance_name": appliance.name,
                    "ha_id": appliance.ha_id,
                },
            )

    async def get_options_definitions(
        self, program_key: ProgramKey
    ) -> dict[OptionKey, ProgramDefinitionOption]:
        """Get options with constraints for appliance."""
        if program_key is ProgramKey.UNKNOWN:
            return {}
        try:
            return {
                option.key: option
                for option in (
                    await self.client.get_available_program(
                        self.data.info.ha_id, program_key=program_key
                    )
                ).options
                or []
            }
        except TooManyRequestsError:
            raise
        except HomeConnectError as error:
            _LOGGER.debug(
                "Error fetching options for %s: %s",
                self.data.info.ha_id,
                error,
            )
            return {}

    async def update_options(self, program_key: ProgramKey) -> None:
        """Update options for appliance."""
        options = self.data.options
        events = self.data.events
        options_to_notify = options.copy()
        options.clear()
        if (
            program_key in FAVORITE_PROGRAMS
            and (event := events.get(EventKey.BSH_COMMON_OPTION_BASE_PROGRAM))
            and isinstance(event.value, str)
        ):
            # The API doesn't allow to fetch the options from the favorite program.
            # We can attempt to get the base program and get the options
            resolved_program_key = ProgramKey(event.value)
        else:
            resolved_program_key = program_key

        options.update(await self.get_options_definitions(resolved_program_key))

        for option in options.values():
            option_event_key = EventKey(option.key)
            if (
                option_event_key not in events
                and option.constraints
                and (option_default_value := option.constraints.default) is not None
            ):
                events[option_event_key] = Event(
                    option_event_key,
                    option.key.value,
                    0,
                    "",
                    "",
                    option_default_value,
                    option.name,
                    unit=option.unit,
                )
        options_to_notify.update(options)
        for option_key in options_to_notify:
            for listener in self._get_listeners_for_event_key(EventKey(option_key)):
                listener()

    def refreshed_too_often_recently(self) -> bool:
        """Check if the appliance data hasn't been refreshed too often recently."""

        now = self.hass.loop.time()

        execution_tracker = self._execution_tracker
        initial_len = len(execution_tracker)

        execution_tracker = self._execution_tracker = [
            timestamp
            for timestamp in execution_tracker
            if now - timestamp < MAX_EXECUTIONS_TIME_WINDOW
        ]

        execution_tracker.append(now)

        if len(execution_tracker) >= MAX_EXECUTIONS:
            if initial_len < MAX_EXECUTIONS:
                _LOGGER.warning(
                    'Too many connected/paired events for appliance "%s" '
                    "(%s times in less than %s minutes), updates have been disabled "
                    "and they will be enabled again whenever "
                    "the connection stabilizes. "
                    "Consider trying to unplug the appliance "
                    "for a while to perform a soft reset",
                    self.data.info.name,
                    MAX_EXECUTIONS,
                    MAX_EXECUTIONS_TIME_WINDOW // 60,
                )
            return True
        if initial_len >= MAX_EXECUTIONS:
            _LOGGER.info(
                'Connected/paired events from the appliance "%s" have stabilized,'
                " updates have been re-enabled",
                self.data.info.name,
            )

        return False
