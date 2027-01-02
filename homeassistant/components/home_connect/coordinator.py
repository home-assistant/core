"""Coordinator for Home Connect."""

from asyncio import Future, sleep as asyncio_sleep
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
import logging
from typing import Literal, override

from aiohomeconnect.client import Client as HomeConnectClient
from aiohomeconnect.model import (
    CommandKey,
    Event,
    EventKey,
    EventMessage,
    EventType,
    GetSetting,
    HomeAppliance,
    Option,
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
    HomeConnectResponseError,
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
    FAILED_REFRESH_RETRY_INITIAL_INTERVAL,
    FAILED_REFRESH_RETRY_MAX_INTERVAL,
    FAVORITE_PROGRAMS,
    PROGRAM_PROGRESS_EVENT_KEYS,
    UNKNOWN_APPLIANCE_RETRY_AFTER,
)
from .utils import get_dict_from_home_connect_error

_LOGGER = logging.getLogger(__name__)

MAX_EXECUTIONS_TIME_WINDOW = 60 * 60  # 1 hour
MAX_EXECUTIONS = 8

type HomeConnectConfigEntry = ConfigEntry[HomeConnectRuntimeData]


@dataclass(kw_only=True)
class HomeConnectApplianceData:
    """Class to hold Home Connect appliance data."""

    commands: set[CommandKey]
    events: dict[EventKey, Event]
    info: HomeAppliance
    options: dict[OptionKey, Option]
    options_definitions: dict[OptionKey, ProgramDefinitionOption]
    available_options: set[OptionKey] | None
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
        self.options_definitions.clear()
        self.options_definitions.update(other.options_definitions)
        if other.available_options is None:
            self.available_options = None
        else:
            self.available_options = other.available_options.copy()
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
            options_definitions={},
            available_options=None,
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
        # Loop time when an unknown appliance may be fetched again after a failed fetch
        self._unknown_appliance_retry_times: dict[str, float] = {}
        # A rate limit is for the account, so it applies to all unknown appliances
        self._unknown_appliances_rate_limit_time = 0.0

    async def async_start_event_listener(self) -> None:
        """Start the event listener and wait until the event stream is connected."""
        connected: Future[None] = self.hass.loop.create_future()
        task = self.config_entry.async_create_background_task(
            self.hass,
            self._event_listener(connected),
            f"home_connect-events_listener_task-{self.config_entry.entry_id}",
        )
        # Stop waiting if the task ends without resolving the future,
        # e.g. when it is cancelled
        task.add_done_callback(lambda _: connected.cancel())
        try:
            await connected
        except TooManyRequestsError as error:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="fetch_api_error",
                translation_placeholders=get_dict_from_home_connect_error(error),
                retry_after=error.retry_after or API_DEFAULT_RETRY_AFTER,
            ) from error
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
        # The token request leaves a bare TimeoutError unmapped
        except TimeoutError as error:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="fetch_api_error",
                translation_placeholders={"error": repr(error)},
            ) from error

    async def _event_listener(self, connected: Future[None]) -> None:
        """Match event with listener for event type."""
        event_stream: AsyncGenerator[EventMessage | None] | None
        try:
            event_stream = self.client.stream_all_events()
            # The first message is None when the connection is established
            await anext(event_stream)
        except Exception as error:  # noqa: BLE001
            # Errors before the first connection make the config entry setup
            # fail, so that the config entry retries the setup with back-off
            connected.set_exception(error)
            return
        connected.set_result(None)

        retry_time = 10
        while True:
            try:
                if event_stream is None:
                    event_stream = self.client.stream_all_events()
                async for event_message in event_stream:
                    if event_message is None:
                        # Event message is None when the connection is established successfully
                        if retry_time > 10:
                            # We want to refresh all appliances' data if it isn't the first time
                            # we connect to the event stream (i.e. after a stream error)
                            retry_time = 10
                            await self._refresh_all_appliances()
                        continue
                    event_message_ha_id = event_message.ha_id
                    if (
                        event_message_ha_id in self.appliance_coordinators
                        and event_message.type == EventType.DEPAIRED
                    ):
                        appliance_coordinator = self.appliance_coordinators.pop(
                            event_message.ha_id
                        )
                        await appliance_coordinator.async_shutdown()
                    elif event_message_ha_id in self.appliance_coordinators:
                        appliance_coordinator = self.appliance_coordinators[
                            event_message.ha_id
                        ]
                        if not appliance_coordinator.data.info.connected:
                            appliance_coordinator.data.info.connected = True
                            appliance_coordinator.call_all_event_listeners()

                    elif event_message.type != EventType.DEPAIRED:
                        # The paired event can be missed,
                        # e.g. while the event stream is disconnected
                        if self.hass.loop.time() < max(
                            self._unknown_appliances_rate_limit_time,
                            self._unknown_appliance_retry_times.get(
                                event_message_ha_id, 0
                            ),
                        ):
                            _LOGGER.debug(
                                "Ignoring %s event from unknown appliance %s,"
                                " waiting to fetch the appliance again",
                                event_message.type,
                                event_message_ha_id,
                            )
                            continue
                        try:
                            appliance = await self.client.get_specific_appliance(
                                event_message_ha_id
                            )
                        except UnauthorizedError:
                            raise
                        except HomeConnectError as error:
                            # The first event after the delay tries again
                            delay: float = UNKNOWN_APPLIANCE_RETRY_AFTER
                            if isinstance(error, TooManyRequestsError):
                                delay = error.retry_after or delay
                                self._unknown_appliances_rate_limit_time = (
                                    self.hass.loop.time() + delay
                                )
                            else:
                                self._unknown_appliance_retry_times[
                                    event_message_ha_id
                                ] = self.hass.loop.time() + delay
                            _LOGGER.debug(
                                "Ignoring %s event from unknown appliance %s,"
                                " fetching the appliance failed,"
                                " not trying again for %s seconds: %s",
                                event_message.type,
                                event_message_ha_id,
                                delay,
                                error,
                            )
                            continue
                        self._unknown_appliance_retry_times.pop(
                            event_message_ha_id, None
                        )
                        appliance_coordinator = HomeConnectApplianceCoordinator(
                            self.hass,
                            self.config_entry,
                            self.client,
                            self.global_listeners,
                            appliance,
                        )
                        await appliance_coordinator.async_register_shutdown()
                        self.appliance_coordinators[event_message.ha_id] = (
                            appliance_coordinator
                        )
                        if event_message.type not in (
                            EventType.CONNECTED,
                            EventType.PAIRED,
                        ):
                            # The other event types don't refresh the data
                            await appliance_coordinator.attempt_refresh_and_call_listeners()
                            if (
                                event_message.type != EventType.DISCONNECTED
                                and not appliance_coordinator.data.info.connected
                            ):
                                appliance_coordinator.data.info.connected = True
                                appliance_coordinator.call_all_event_listeners()

                    else:
                        _LOGGER.debug(
                            "Ignoring %s event from unknown appliance %s",
                            event_message.type,
                            event_message_ha_id,
                        )
                        continue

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
                HomeConnectResponseError,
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
            event_stream = None

    async def _refresh_all_appliances(self) -> None:
        """Refresh all appliances' data and call their listeners."""
        for appliance_coordinator in self.appliance_coordinators.values():
            await appliance_coordinator.attempt_refresh_and_call_listeners()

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
        self.last_fetched_program: tuple[EventKey, ProgramKey] | None = None

    def _get_listeners_for_event_key(self, event_key: EventKey) -> list[CALLBACK_TYPE]:
        return [
            listener
            for listener, context in list(self._listeners.values())
            if context == event_key
        ]

    def call_new_event_found_listeners(self) -> None:
        """Call the listeners that are listening for new events.

        These listeners are called when we find new events that we haven't seen
        already or it is the first time we see them when the appliance is connected.
        """
        for listener, context in list(self._listeners.values()):
            if context == EventKey:
                listener()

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

        potential_new_entity = False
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
                        potential_new_entity = True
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
                            potential_new_entity = True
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
                    await self.update_options(*program_update_event_value)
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

        if potential_new_entity:
            self.call_new_event_found_listeners()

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
        await self.update_options(EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM, program)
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
    def _async_refresh_finished(self) -> None:
        """Update the entities also after repeated failures.

        An event can have made them available again after the previous failure.
        """
        if not self.last_update_success:
            self.async_update_listeners()

    @override
    async def _async_update_data(self) -> HomeConnectApplianceData:
        """Fetch data from Home Connect."""
        # Events keep the data up to date, so only a failed refresh is retried
        retry_interval = self.update_interval
        self.update_interval = None
        while True:
            try:
                try:
                    self.data.info.connected = (
                        await self.client.get_specific_appliance(self.data.info.ha_id)
                    ).connected
                except HomeConnectError:
                    self.data.info.connected = False
                    raise

                await self.get_appliance_data()
            except TooManyRequestsError as err:
                delay = err.retry_after or API_DEFAULT_RETRY_AFTER
                _LOGGER.warning(
                    "Rate limit exceeded, retrying in %s seconds: %s",
                    delay,
                    err,
                )
                await asyncio_sleep(delay)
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
                if not self._config_entry.pref_disable_polling:
                    self.update_interval = (
                        min(retry_interval * 2, FAILED_REFRESH_RETRY_MAX_INTERVAL)
                        if retry_interval
                        else FAILED_REFRESH_RETRY_INITIAL_INTERVAL
                    )
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="fetch_api_error",
                    translation_placeholders=get_dict_from_home_connect_error(error),
                ) from error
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

    async def get_appliance_data(self) -> None:
        """Get appliance data."""
        appliance = self.data.info
        self.device_registry.async_get_or_create(
            config_entry_id=self._config_entry.entry_id,
            identifiers={(DOMAIN, appliance.ha_id)},
            manufacturer=appliance.brand,
            name=appliance.name,
            model=appliance.vib,
        )
        if not appliance.connected:
            self.data.update(HomeConnectApplianceData.empty(appliance))
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="appliance_disconnected",
                translation_placeholders={
                    "appliance_name": appliance.name,
                    "ha_id": appliance.ha_id,
                },
            )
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
        available_options: dict[OptionKey, ProgramDefinitionOption] | None = None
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
                options_data = []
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
                        options_data = program.options or []
                        options = {option.key: option for option in options_data}
                        if current_program_key in FAVORITE_PROGRAMS and options:
                            # The API doesn't allow to fetch the
                            # options from the favorite program.
                            # We can attempt to get the base program and get the options
                            for option in options_data:
                                if option.key == OptionKey.BSH_COMMON_BASE_PROGRAM:
                                    current_program_key = ProgramKey(option.value)
                                    break
                        self.last_fetched_program = (event_key, current_program_key)

                if current_program_key:
                    available_options = await self.get_options_definitions(
                        current_program_key
                    )
                    # In theory, available options should be always a subset of options,
                    # but we add them to options anyway just to be safe.
                    options.update(
                        {
                            option_key: Option(
                                key=option_key,
                                value=None,
                                name=available_option.name,
                                display_value=None,
                                unit=available_option.unit,
                            )
                            for option_key, available_option in (
                                available_options or {}
                            ).items()
                        }
                    )
                    for option in options_data:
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

        self.data.update(
            HomeConnectApplianceData(
                commands=commands,
                events=events,
                info=appliance,
                options=options,
                options_definitions=available_options or {},
                available_options=set(available_options.keys())
                if available_options is not None
                else None,
                programs=programs,
                settings=settings,
                status=status,
            )
        )

    async def get_options_definitions(
        self, program_key: ProgramKey
    ) -> dict[OptionKey, ProgramDefinitionOption] | None:
        """Get options with constraints for appliance."""
        if program_key is ProgramKey.UNKNOWN:
            return None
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
            self.last_fetched_program = None
            return None

    async def update_options(
        self,
        program_type: Literal[
            EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
            EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
        ],
        program_key: ProgramKey,
    ) -> None:
        """Update options for appliance."""
        options = self.data.options
        available_options = self.data.available_options
        events = self.data.events
        options_to_notify = {
            *options.keys(),
            # In theory, available options should be always a subset of options,
            # but we add them to options anyway just to be safe.
            *(available_options or set()),
        }

        options.clear()
        if available_options is not None:
            available_options.clear()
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

        _available_options = await self.get_options_definitions(resolved_program_key)
        if _available_options is not None:
            if available_options is None:
                self.data.available_options = available_options = set()
            available_options.update(_available_options.keys())
            self.data.options_definitions.update(_available_options)
        else:
            self.data.available_options = available_options = None
        try:
            _options = (
                await (
                    self.client.get_active_program_options(self.data.info.ha_id)
                    if program_type == EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM
                    else self.client.get_selected_program_options(self.data.info.ha_id)
                )
            ).options
        except TooManyRequestsError:
            raise
        except HomeConnectError as error:
            self.last_fetched_program = None
            _LOGGER.debug(
                "Error fetching active/selected program options for %s: %s",
                self.data.info.ha_id,
                error,
            )
            _options = []
        else:
            self.last_fetched_program = (program_type, program_key)

        options.update({option.key: option for option in _options})

        for option in _options:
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
        for option_key, available_option in (_available_options or {}).items():
            option_event_key = EventKey(available_option.key)
            option_default_value = None
            if (
                option_event_key not in events
                and available_option.constraints
                and (option_default_value := available_option.constraints.default)
                is not None
            ):
                events[option_event_key] = Event(
                    option_event_key,
                    available_option.key.value,
                    0,
                    "",
                    "",
                    option_default_value,
                    available_option.name,
                    unit=available_option.unit,
                )
            if option_key not in options:
                # In theory, available options should be always a subset of options,
                # but we add them to options anyway just to be safe.
                options[option_key] = Option(
                    key=option_key,
                    value=option_default_value,
                    name=available_option.name,
                    display_value=None,
                    unit=available_option.unit,
                )
        options_to_notify.update(options.keys())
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
