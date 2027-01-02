"""Helpers to help coordinate updates."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import random
from typing import TYPE_CHECKING, Any, override

from aiohttp import ClientConnectorError, ServerDisconnectedError
from pyoverkiz.client import OverkizClient
from pyoverkiz.enums import (
    APIType,
    EventName,
    ExecutionState,
    FailureType,
    OverkizCommandParam,
    OverkizState,
    Protocol,
)
from pyoverkiz.exceptions import (
    BadCredentialsError,
    BaseOverkizError,
    InvalidEventListenerIdError,
    MaintenanceError,
    NotAuthenticatedError,
    ServiceUnavailableError,
    SomfyServiceError,
    TooManyConcurrentRequestsError,
    TooManyRequestsError,
)
from pyoverkiz.models import (
    Action,
    Command,
    Device,
    DeviceEvent,
    DeviceRemovedEvent,
    DeviceStateChangedEvent,
    ExecutionRegisteredEvent,
    ExecutionStateChangedEvent,
    Gateway,
    GatewayEvent,
    Place,
)

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    OAuth2TokenRequestError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.util.decorator import Registry

from .const import (
    COMMAND_RETRY_DELAYS,
    COMMAND_RETRY_JITTER,
    COMMAND_RETRY_POSITION_TOLERANCE,
    COMMAND_RETRY_TIMEOUT,
    DOMAIN,
    IGNORED_OVERKIZ_DEVICES,
    LOGGER,
    MAX_COMMAND_FAILURES,
    RATE_LIMIT_RETRY_AFTER,
    UPDATE_INTERVAL,
    UPDATE_INTERVAL_EXECUTION,
)

if TYPE_CHECKING:
    from . import OverkizDataConfigEntry

# A cancelled or interrupted command says nothing about reaching the device
IGNORED_FAILURES = (
    FailureType.CMDCANCELLED.name,
    FailureType.COMMAND_INTERRUPTED.name,
)

# Only communication failures are retried. Anything else, such as a rain or wind
# lock, is the device declining the command
RETRYABLE_FAILURES = (
    FailureType.ACTUATORNOANSWER.name,
    FailureType.BUSY_RADIO_ERROR.name,
    "UNKNOWN_ERROR",
)

# Events are a discriminated union; each handler narrows to its own subtype.
EVENT_HANDLERS: Registry[
    str, Callable[[OverkizDataUpdateCoordinator, Any], Coroutine[Any, Any, None]]
] = Registry()


@dataclass(frozen=True, slots=True, kw_only=True)
class OverkizDeviceCommand:
    """A command sent to a device as part of an execution."""

    device_url: str
    command_name: str


@dataclass(eq=False)
class OverkizPendingSend:
    """Commands on their way to the API, which has not yet returned an id."""

    # Loop time of the original command, which retries inherit
    started: float
    # Executions registered for the device in the meantime, which may be ours
    registered: set[str] = field(default_factory=set)


@dataclass(eq=False)
class OverkizHeldResult:
    """A result which arrived while sends were waiting for their response."""

    event: ExecutionStateChangedEvent
    # Devices which have handled it, as several sends can share an execution
    handled: set[str] = field(default_factory=set)


@dataclass
class OverkizSentCommands:
    """The latest commands sent to a device, kept in case they need a retry."""

    exec_id: str
    commands: list[Command]
    attempt: int
    # Loop time of the original command, which retries inherit
    started: float
    # States which change when the device moves
    position_states: tuple[OverkizState, ...]
    cancel_retry: CALLBACK_TYPE | None = None
    # Their values while waiting to retry, to notice the device being moved
    positions: tuple[int | None, ...] | None = None


class OverkizDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Device]]):
    """Class to manage fetching data from Overkiz platform."""

    config_entry: OverkizDataConfigEntry
    _default_update_interval: timedelta

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: OverkizDataConfigEntry,
        logger: logging.Logger,
        *,
        client: OverkizClient,
        devices: list[Device],
        gateways: list[Gateway],
        places: Place | None,
    ) -> None:
        """Initialize global data updater."""
        super().__init__(
            hass,
            logger,
            config_entry=config_entry,
            name="device events",
            update_interval=UPDATE_INTERVAL,
        )

        self.data = {}
        self.client = client
        self.devices: dict[str, Device] = {d.device_url: d for d in devices}
        self.setup_device_urls = set(self.devices)
        self.executions: dict[str, set[OverkizDeviceCommand]] = {}
        # Failed commands in a row, by device URL
        self.command_failures: dict[str, int] = {}
        # The latest send in flight, and the latest commands which may be retried
        self.pending_sends: dict[str, OverkizPendingSend] = {}
        # Every send in flight, replaced ones included. Results which arrive in
        # the meantime are held, as they may be for an id not yet returned. The
        # action queue can return one id to several sends, so keep them until all
        # sends have their response
        self.sends_in_flight = 0
        self.sent_exec_ids: set[str] = set()
        self.held_results: dict[str, OverkizHeldResult] = {}
        self.sent_commands: dict[str, OverkizSentCommands] = {}
        config_entry.async_on_unload(self.async_drop_all_retries)
        # A gateway reports its devices' states from cache while it is
        # unreachable, so nothing in the device payload reveals the outage.
        self.unreachable_gateways: set[str] = {
            gateway.gateway_id for gateway in gateways if gateway.alive is False
        }
        self.areas = self._places_to_area(places) if places else None
        self._default_update_interval = UPDATE_INTERVAL
        self.reload_requested = False

        self.is_stateless = all(
            device.identifier.protocol in (Protocol.RTS, Protocol.INTERNAL)
            for device in devices
            if device.widget not in IGNORED_OVERKIZ_DEVICES
            and device.ui_class not in IGNORED_OVERKIZ_DEVICES
        )

    @override
    async def _async_update_data(self) -> dict[str, Device]:
        """Fetch Overkiz data via event listener."""
        try:
            events = await self.client.fetch_events()
        except (
            BadCredentialsError,
            NotAuthenticatedError,
            OAuth2TokenRequestReauthError,
        ) as exception:
            raise ConfigEntryAuthFailed("Invalid authentication.") from exception
        except OAuth2TokenRequestError as exception:
            raise UpdateFailed("Failed to refresh OAuth2 token.") from exception
        except TooManyConcurrentRequestsError as exception:
            raise UpdateFailed("Too many concurrent requests.") from exception
        except TooManyRequestsError as exception:
            # retry_after replaces the update interval rather than extending it.
            raise UpdateFailed(
                "Too many requests, try again later.",
                retry_after=max(
                    RATE_LIMIT_RETRY_AFTER, self._default_update_interval
                ).total_seconds(),
            ) from exception
        except MaintenanceError as exception:
            raise UpdateFailedUnreachable(
                "Server is down for maintenance."
            ) from exception
        except ServiceUnavailableError as exception:
            raise UpdateFailedUnreachable("Server is unavailable.") from exception
        except SomfyServiceError as exception:
            raise UpdateFailed("Somfy service error.") from exception
        except InvalidEventListenerIdError as exception:
            raise UpdateFailed(exception) from exception
        except TimeoutError as exception:
            LOGGER.debug("Failed to connect", exc_info=True)
            raise UpdateFailed("Failed to connect.") from exception
        except ClientConnectorError as exception:
            LOGGER.debug("Failed to connect", exc_info=True)
            raise UpdateFailedUnreachable("Failed to connect.") from exception
        except ServerDisconnectedError:
            self.executions = {}
            self.sent_exec_ids.clear()

            # During the relogin, similar exceptions can be thrown.
            try:
                await self.client.login()
                self.devices = await self._get_devices()
            except (BadCredentialsError, NotAuthenticatedError) as exception:
                raise ConfigEntryAuthFailed("Invalid authentication.") from exception
            except TooManyRequestsError as exception:
                raise UpdateFailed("Too many requests, try again later.") from exception

            return self.devices

        self.reload_requested = False
        for event in events:
            LOGGER.debug(event)

            if event_handler := EVENT_HANDLERS.get(event.name):
                await event_handler(self, event)

        # Taken after the whole batch, which includes states reported on failure
        self._async_record_positions()

        if self.reload_requested:
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

        # Restore the default update interval if no executions or retries are
        # pending. Polling stays fast before a retry to hear of newer commands
        if not self.executions and not any(
            sent.cancel_retry for sent in self.sent_commands.values()
        ):
            self.update_interval = self._default_update_interval

        return self.devices

    async def _get_devices(self) -> dict[str, Device]:
        """Fetch devices."""
        LOGGER.debug("Fetching all devices and state via /setup/devices")
        return {d.device_url: d for d in await self.client.get_devices(refresh=True)}

    def _places_to_area(self, place: Place) -> dict[str, str]:
        """Convert places with sub_places to a flat dictionary [placeoid, label])."""
        areas = {}
        if isinstance(place, Place):
            areas[place.oid] = place.label

        if isinstance(place.sub_places, list):
            for sub_place in place.sub_places:
                areas.update(self._places_to_area(sub_place))

        return areas

    async def async_send_commands(
        self,
        device_url: str,
        commands: list[Command],
        *,
        retry: bool,
        position_states: tuple[OverkizState, ...],
        attempt: int = 1,
        started: float | None = None,
    ) -> None:
        """Send commands to a device and track their execution."""
        actions = [Action(device_url=device_url, commands=commands)]
        pending = self.pending_sends[device_url] = OverkizPendingSend(
            self.hass.loop.time() if started is None else started
        )
        self.sends_in_flight += 1
        try:
            exec_id = await self.client.execute_action_group(
                label="Home Assistant", actions=actions
            )
            # A slow response must not replace what was sent to the device since
            if self.pending_sends.get(device_url) is pending:
                self._async_track_commands(
                    device_url,
                    exec_id,
                    commands,
                    pending,
                    retry=retry,
                    position_states=position_states,
                    attempt=attempt,
                )
            self._async_execution_started(exec_id, actions, pending)
        finally:
            if self.pending_sends.get(device_url) is pending:
                del self.pending_sends[device_url]
            self.sends_in_flight -= 1
            if not self.sends_in_flight and self.held_results:
                # What is left was not for one of these sends
                results, self.held_results = self.held_results, {}
                for exec_id, held in results.items():
                    if exec_id in self.executions:
                        self.async_handle_result(held.event)
                self.async_update_listeners()
            # States reported along with a held failure are already processed
            self._async_record_positions()

    @callback
    def _async_track_commands(
        self,
        device_url: str,
        exec_id: str,
        commands: list[Command],
        pending: OverkizPendingSend,
        *,
        retry: bool,
        position_states: tuple[OverkizState, ...],
        attempt: int,
    ) -> None:
        """Remember the latest commands of a device if they may be retried."""
        self.async_drop_retry(device_url)
        if not retry or self.client.server_config.api_type != APIType.LOCAL:
            return
        # A new command gets its full set of attempts
        if attempt == 1:
            self.command_failures.pop(device_url, None)
        # Something else was sent to the device while waiting for the response
        if pending.registered - {exec_id}:
            return
        self.sent_commands[device_url] = OverkizSentCommands(
            exec_id, commands, attempt, pending.started, position_states
        )

    @callback
    def _async_execution_started(
        self, exec_id: str, actions: list[Action], pending: OverkizPendingSend
    ) -> None:
        """Track a new execution, show its in-progress state and poll fast."""
        held = self.held_results.get(exec_id)
        if held:
            actions = [
                action for action in actions if action.device_url not in held.handled
            ]
        # ExecutionRegisteredEvent only arrives with the next event poll, so
        # track the execution now for entities to reflect it straight away.
        if actions:
            self.register_execution(exec_id, actions)
        if held:
            # Leave it to a newer send to the same device, which may be retried
            device_urls = {
                action.device_url
                for action in actions
                if self.pending_sends.get(action.device_url, pending) is pending
            }
            held.handled |= device_urls
            self.async_handle_result(held.event, device_urls)
        else:
            self.sent_exec_ids.add(exec_id)
        self.async_update_listeners()
        if not self.is_stateless and self.update_interval != UPDATE_INTERVAL_EXECUTION:
            self.update_interval = UPDATE_INTERVAL_EXECUTION
            self._schedule_refresh()

    @callback
    def async_handle_result(
        self, event: ExecutionStateChangedEvent, device_urls: set[str] | None = None
    ) -> None:
        """Handle the result of an execution, for all or some of its devices."""
        commands = self.executions.pop(event.exec_id, set())
        if device_urls is None:
            device_urls = {command.device_url for command in commands}
        _count_command_failures(self, event, device_urls)
        if remaining := {
            command for command in commands if command.device_url not in device_urls
        }:
            self.executions[event.exec_id] = remaining
        else:
            self.sent_exec_ids.discard(event.exec_id)

    @callback
    def _async_record_positions(self) -> None:
        """Record where devices are when they start waiting for a retry."""
        for device_url, sent in self.sent_commands.items():
            if sent.cancel_retry and sent.positions is None:
                sent.positions = self._positions(device_url, sent.position_states)

    def async_drop_retry(self, device_url: str) -> None:
        """Forget what was sent to a device, cancelling any pending retry."""
        if (sent := self.sent_commands.pop(device_url, None)) and sent.cancel_retry:
            sent.cancel_retry()

    @callback
    def async_drop_all_retries(self) -> None:
        """Cancel every pending retry."""
        for device_url in list(self.sent_commands):
            self.async_drop_retry(device_url)

    @callback
    def async_handle_failure(
        self, device_url: str, exec_id: str, failure_type: str | None
    ) -> None:
        """Schedule a retry if the failed commands are still the latest ones."""
        sent = self.sent_commands.get(device_url)
        if sent is None or sent.exec_id != exec_id:
            return

        if (
            failure_type not in RETRYABLE_FAILURES
            or sent.attempt > len(COMMAND_RETRY_DELAYS)
            or self.command_failures.get(device_url, 0) >= MAX_COMMAND_FAILURES
        ):
            self.async_drop_retry(device_url)
            return

        delay = COMMAND_RETRY_DELAYS[sent.attempt - 1] * random.uniform(
            1 - COMMAND_RETRY_JITTER, 1 + COMMAND_RETRY_JITTER
        )
        if self.hass.loop.time() + delay - sent.started > COMMAND_RETRY_TIMEOUT:
            self.async_drop_retry(device_url)
            return

        @callback
        def _retry(_: datetime) -> None:
            sent.cancel_retry = None
            self.config_entry.async_create_task(
                self.hass, self._async_retry(device_url, sent)
            )

        sent.positions = None
        sent.cancel_retry = async_call_later(self.hass, delay, _retry)

    def _positions(
        self, device_url: str, position_states: tuple[OverkizState, ...]
    ) -> tuple[int | None, ...]:
        """Return the positions a device reports, None where it is not known."""
        device = self.devices.get(device_url)
        positions: list[int | None] = []
        for name in position_states:
            state = device.states.get(name) if device else None
            value = state.value_as_int if state else None
            # Values above 100 stand for "my position" or an unknown position
            positions.append(value if value is not None and value <= 100 else None)
        return tuple(positions)

    def _moved(self, device_url: str, sent: OverkizSentCommands) -> bool:
        """Return if a device has moved since its retry was scheduled."""
        if sent.positions is None:
            return False
        return any(
            before is not None
            and now is not None
            and abs(now - before) > COMMAND_RETRY_POSITION_TOLERANCE
            for before, now in zip(
                sent.positions,
                self._positions(device_url, sent.position_states),
                strict=True,
            )
        )

    async def _async_retry(self, device_url: str, sent: OverkizSentCommands) -> None:
        """Send the commands to a device again."""
        # A newer command may have replaced these while the retry was waiting
        if self.sent_commands.get(device_url) is not sent:
            return

        # The device may have been removed, or its gateway may be down
        device = self.devices.get(device_url)
        if device is None or device.identifier.gateway_id in self.unreachable_gateways:
            LOGGER.debug("Not retrying, the device is gone or its gateway is down")
            self.async_drop_retry(device_url)
            return

        # A remote or app may move it without reporting an execution
        if self._moved(device_url, sent):
            LOGGER.debug("Not retrying, the device has moved")
            self.async_drop_retry(device_url)
            return

        # The retry may run much later than planned, such as after a suspend
        if self.hass.loop.time() - sent.started > COMMAND_RETRY_TIMEOUT:
            self.async_drop_retry(device_url)
            return

        LOGGER.debug("Retrying command, attempt %s", sent.attempt + 1)
        try:
            await self.async_send_commands(
                device_url,
                sent.commands,
                retry=True,
                position_states=sent.position_states,
                attempt=sent.attempt + 1,
                started=sent.started,
            )
        except (
            BaseOverkizError,
            TimeoutError,
            ClientConnectorError,
            ServerDisconnectedError,
        ) as exception:
            LOGGER.warning("Failed to retry command: %s", exception)

    def set_update_interval(self, update_interval: timedelta) -> None:
        """Set the update interval and store this value."""
        self.update_interval = update_interval
        self._default_update_interval = update_interval

    def register_execution(self, exec_id: str, actions: list[Action]) -> None:
        """Track the device commands of an execution until it completes or fails."""
        # The action queue can merge concurrent action groups under one
        # exec_id, so accumulate rather than overwrite.
        self.executions.setdefault(exec_id, set()).update(
            OverkizDeviceCommand(
                device_url=action.device_url, command_name=command.name
            )
            for action in actions
            for command in action.commands
        )


@EVENT_HANDLERS.register(EventName.GATEWAY_DOWN)
async def on_gateway_down(
    coordinator: OverkizDataUpdateCoordinator, event: GatewayEvent
) -> None:
    """Handle gateway down event."""
    coordinator.unreachable_gateways.add(event.gateway_id)


@EVENT_HANDLERS.register(EventName.GATEWAY_ALIVE)
async def on_gateway_alive(
    coordinator: OverkizDataUpdateCoordinator, event: GatewayEvent
) -> None:
    """Handle gateway alive event."""
    coordinator.unreachable_gateways.discard(event.gateway_id)


@EVENT_HANDLERS.register(EventName.DEVICE_AVAILABLE)
async def on_device_available(
    coordinator: OverkizDataUpdateCoordinator, event: DeviceEvent
) -> None:
    """Handle device available event."""
    if event.device_url in coordinator.devices:
        coordinator.devices[event.device_url].available = True
        # Commands from the TaHoma app may not be reported, so reset on recovery too
        coordinator.command_failures.pop(event.device_url, None)


@EVENT_HANDLERS.register(EventName.DEVICE_UNAVAILABLE)
@EVENT_HANDLERS.register(EventName.DEVICE_DISABLED)
async def on_device_unavailable_disabled(
    coordinator: OverkizDataUpdateCoordinator, event: DeviceEvent
) -> None:
    """Handle device unavailable / disabled event."""
    if event.device_url in coordinator.devices:
        coordinator.devices[event.device_url].available = False


@EVENT_HANDLERS.register(EventName.DEVICE_CREATED)
async def on_device_created(
    coordinator: OverkizDataUpdateCoordinator, event: DeviceEvent
) -> None:
    """Handle device created event."""
    # A rebooted gateway re-announces all its devices while it still reports
    # incomplete devices and placeholder labels, so only reload for a new one.
    if event.device_url not in coordinator.setup_device_urls:
        coordinator.reload_requested = True


@EVENT_HANDLERS.register(EventName.DEVICE_UPDATED)
async def on_device_updated(
    coordinator: OverkizDataUpdateCoordinator, event: DeviceEvent
) -> None:
    """Handle device updated event."""
    coordinator.reload_requested = True


@EVENT_HANDLERS.register(EventName.DEVICE_STATE_CHANGED)
async def on_device_state_changed(
    coordinator: OverkizDataUpdateCoordinator, event: DeviceStateChangedEvent
) -> None:
    """Handle device state changed event."""
    if event.device_url not in coordinator.devices:
        return

    # GATEWAY_ALIVE is the only other way out of unreachable_gateways, so a
    # missed one would strand every entity on that gateway indefinitely.
    coordinator.unreachable_gateways.discard(
        coordinator.devices[event.device_url].identifier.gateway_id
    )

    for state in event.device_states:
        device = coordinator.devices[event.device_url]
        # A change back to available is a recovery, like DeviceAvailableEvent. The
        # status may also have stayed available while every command failed
        if (
            state.name == OverkizState.CORE_STATUS
            and state.value == OverkizCommandParam.AVAILABLE
            and (
                device.states.get_value(state.name) != state.value
                or coordinator.command_failures.get(event.device_url, 0)
                >= MAX_COMMAND_FAILURES
            )
        ):
            coordinator.command_failures.pop(event.device_url, None)
        device.states[state.name] = state


@EVENT_HANDLERS.register(EventName.DEVICE_REMOVED)
async def on_device_removed(
    coordinator: OverkizDataUpdateCoordinator, event: DeviceRemovedEvent
) -> None:
    """Handle device removed event."""
    coordinator.setup_device_urls.discard(event.device_url)
    coordinator.async_drop_retry(event.device_url)
    coordinator.command_failures.pop(event.device_url, None)
    base_device_url = event.device_url.split("#")[0]
    registry = dr.async_get(coordinator.hass)

    if registered_device := registry.async_get_device_by_identifier(
        (DOMAIN, base_device_url), coordinator.config_entry.entry_id
    ):
        registry.async_remove_device(registered_device.id)

    if event.device_url in coordinator.devices:
        del coordinator.devices[event.device_url]


@EVENT_HANDLERS.register(EventName.EXECUTION_REGISTERED)
async def on_execution_registered(
    coordinator: OverkizDataUpdateCoordinator, event: ExecutionRegisteredEvent
) -> None:
    """Handle execution registered event."""
    # An execution started elsewhere replaces what Home Assistant was retrying
    ours = {
        command.device_url for command in coordinator.executions.get(event.exec_id, ())
    }
    for action in event.actions or []:
        if action.device_url in ours:
            continue
        # It may be our own, registered before the API returned its id
        if pending := coordinator.pending_sends.get(action.device_url):
            pending.registered.add(event.exec_id)
        else:
            coordinator.async_drop_retry(action.device_url)

    # Also covers executions started outside Home Assistant (e.g. the TaHoma app)
    coordinator.register_execution(event.exec_id, event.actions)

    if not coordinator.is_stateless:
        coordinator.update_interval = UPDATE_INTERVAL_EXECUTION


def _count_command_failures(
    coordinator: OverkizDataUpdateCoordinator,
    event: ExecutionStateChangedEvent,
    device_urls: set[str],
) -> None:
    """Track the failed commands in a row of devices in an execution."""
    failures = coordinator.command_failures

    if event.new_state is ExecutionState.COMPLETED:
        for device_url in device_urls:
            failures.pop(device_url, None)
            sent = coordinator.sent_commands.get(device_url)
            if sent and sent.exec_id == event.exec_id:
                coordinator.async_drop_retry(device_url)
    elif event.new_state is ExecutionState.FAILED:
        # An execution can cover several devices, of which only some failed
        # pyoverkiz passes this payload through as received. Its test data spells
        # the key deviceURL, but a TaHoma local API has been seen sending deviceUrl
        failed = {
            command.get("deviceURL") or command.get("deviceUrl"): command.get(
                "failureType"
            )
            for command in event.failed_commands or []
        }
        if not failed:
            if len(device_urls) != 1 or event.failure_type in IGNORED_FAILURES:
                return
            failed = dict.fromkeys(device_urls, event.failure_type)

        for device_url in device_urls:
            if device_url not in failed:
                failures.pop(device_url, None)
            elif failed[device_url] not in IGNORED_FAILURES:
                sent = coordinator.sent_commands.get(device_url)
                # A replaced command failing late says nothing about the new one
                if sent and sent.exec_id != event.exec_id:
                    continue
                failures[device_url] = failures.get(device_url, 0) + 1
                coordinator.async_handle_failure(
                    device_url, event.exec_id, failed[device_url]
                )


@EVENT_HANDLERS.register(EventName.EXECUTION_STATE_CHANGED)
async def on_execution_state_changed(
    coordinator: OverkizDataUpdateCoordinator, event: ExecutionStateChangedEvent
) -> None:
    """Handle execution changed event."""
    if event.new_state not in (ExecutionState.COMPLETED, ExecutionState.FAILED):
        return

    if not coordinator.sends_in_flight:
        coordinator.async_handle_result(event)
        return

    held = coordinator.held_results[event.exec_id] = OverkizHeldResult(event)
    # Do not let a slow response for one device delay the result of another, as
    # it could be moved in the meantime. Devices which still wait for a response
    # handle the result once they have it
    if event.exec_id in coordinator.sent_exec_ids:
        held.handled = {
            command.device_url
            for command in coordinator.executions.get(event.exec_id, ())
        } - coordinator.pending_sends.keys()
        coordinator.async_handle_result(event, held.handled)
