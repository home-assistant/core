"""Helpers to help coordinate updates."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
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


@dataclass
class OverkizSentCommands:
    """The latest commands sent to a device, kept in case they need a retry."""

    exec_id: str
    commands: list[Command]
    attempt: int
    # Loop time of the original command, which retries inherit
    started: float
    cancel_retry: CALLBACK_TYPE | None = None
    # Position while waiting to retry, to notice the device being moved
    position: int | None = None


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
        # Devices whose failed commands may be sent again, and what was last sent
        self.retryable_device_urls: set[str] = set()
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
        for device_url, sent in self.sent_commands.items():
            if sent.cancel_retry and sent.position is None:
                sent.position = self._position(device_url)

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

    @callback
    def async_execution_started(
        self,
        exec_id: str,
        actions: list[Action],
        attempt: int = 1,
        started: float | None = None,
    ) -> None:
        """Track a new execution, show its in-progress state and poll fast."""
        for action in actions:
            self.async_drop_retry(action.device_url)
            if (
                self.client.server_config.api_type == APIType.LOCAL
                and action.device_url in self.retryable_device_urls
            ):
                # A new command gets its full set of attempts
                if attempt == 1:
                    self.command_failures.pop(action.device_url, None)
                self.sent_commands[action.device_url] = OverkizSentCommands(
                    exec_id,
                    action.commands,
                    attempt,
                    self.hass.loop.time() if started is None else started,
                )
        # ExecutionRegisteredEvent only arrives with the next event poll, so
        # track the execution now for entities to reflect it straight away.
        self.register_execution(exec_id, actions)
        self.async_update_listeners()
        if not self.is_stateless and self.update_interval != UPDATE_INTERVAL_EXECUTION:
            self.update_interval = UPDATE_INTERVAL_EXECUTION
            self._schedule_refresh()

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

        sent.position = None
        sent.cancel_retry = async_call_later(self.hass, delay, _retry)

    def _position(self, device_url: str) -> int | None:
        """Return how far a device is closed or deployed, if it reports it."""
        if device := self.devices.get(device_url):
            for name in (OverkizState.CORE_CLOSURE, OverkizState.CORE_DEPLOYMENT):
                if state := device.states.get(name):
                    return state.value_as_int
        return None

    def _moved(self, device_url: str, sent: OverkizSentCommands) -> bool:
        """Return if a device has moved since its retry was scheduled."""
        position = self._position(device_url)
        if position is None or sent.position is None:
            return False
        return abs(position - sent.position) > COMMAND_RETRY_POSITION_TOLERANCE

    async def _async_retry(self, device_url: str, sent: OverkizSentCommands) -> None:
        """Send the commands to a device again."""
        # A newer command may have replaced these while the retry was waiting
        if self.sent_commands.get(device_url) is not sent:
            return

        # A remote or app may move it without reporting an execution
        if self._moved(device_url, sent):
            LOGGER.debug(
                "Not retrying, moved from %s to %s",
                sent.position,
                self._position(device_url),
            )
            self.async_drop_retry(device_url)
            return

        LOGGER.debug("Retrying command, attempt %s", sent.attempt + 1)
        actions = [Action(device_url=device_url, commands=sent.commands)]
        try:
            exec_id = await self.client.execute_action_group(
                label="Home Assistant", actions=actions
            )
        except (
            BaseOverkizError,
            TimeoutError,
            ClientConnectorError,
            ServerDisconnectedError,
        ) as exception:
            LOGGER.warning("Failed to retry command: %s", exception)
            return

        if self.sent_commands.get(device_url) is sent:
            self.async_execution_started(
                exec_id, actions, sent.attempt + 1, sent.started
            )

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
        device.states[state.name] = state


@EVENT_HANDLERS.register(EventName.DEVICE_REMOVED)
async def on_device_removed(
    coordinator: OverkizDataUpdateCoordinator, event: DeviceRemovedEvent
) -> None:
    """Handle device removed event."""
    coordinator.setup_device_urls.discard(event.device_url)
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
    if event.exec_id not in coordinator.executions:
        for action in event.actions or []:
            coordinator.async_drop_retry(action.device_url)

    # Also covers executions started outside Home Assistant (e.g. the TaHoma app)
    coordinator.register_execution(event.exec_id, event.actions)

    if not coordinator.is_stateless:
        coordinator.update_interval = UPDATE_INTERVAL_EXECUTION


def _count_command_failures(
    coordinator: OverkizDataUpdateCoordinator, event: ExecutionStateChangedEvent
) -> None:
    """Track the failed commands in a row of each device in an execution."""
    device_urls = {
        command.device_url for command in coordinator.executions.get(event.exec_id, ())
    }
    failures = coordinator.command_failures

    if event.new_state is ExecutionState.COMPLETED:
        for device_url in device_urls:
            failures.pop(device_url, None)
            sent = coordinator.sent_commands.get(device_url)
            if sent and sent.exec_id == event.exec_id:
                coordinator.async_drop_retry(device_url)
    elif event.new_state is ExecutionState.FAILED:
        # An execution can cover several devices, of which only some failed
        failed = {
            command.get("deviceUrl"): command.get("failureType")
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
    _count_command_failures(coordinator, event)

    if event.exec_id in coordinator.executions and event.new_state in [
        ExecutionState.COMPLETED,
        ExecutionState.FAILED,
    ]:
        del coordinator.executions[event.exec_id]
