"""Helpers to help coordinate updates."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any, override

from aiohttp import ClientConnectorError, ClientError, ServerDisconnectedError
from pyoverkiz.client import OverkizClient
from pyoverkiz.enums import EventName, ExecutionState, Protocol
from pyoverkiz.exceptions import (
    BadCredentialsError,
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

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    OAuth2TokenRequestError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.decorator import Registry

from .const import (
    DOMAIN,
    IGNORED_OVERKIZ_DEVICES,
    LOGGER,
    RATE_LIMIT_RETRY_AFTER,
    UPDATE_INTERVAL,
    UPDATE_INTERVAL_EXECUTION,
)

if TYPE_CHECKING:
    from . import OverkizDataConfigEntry

# The cloud sometimes rejects valid credentials; retry for this long before reauth
AUTH_RETRY_WINDOW = timedelta(minutes=15)

# Events are a discriminated union; each handler narrows to its own subtype.
EVENT_HANDLERS: Registry[
    str, Callable[[OverkizDataUpdateCoordinator, Any], Coroutine[Any, Any, None]]
] = Registry()


@dataclass(frozen=True, slots=True, kw_only=True)
class OverkizDeviceCommand:
    """A command sent to a device as part of an execution."""

    device_url: str
    command_name: str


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
        # A gateway reports its devices' states from cache while it is
        # unreachable, so nothing in the device payload reveals the outage.
        self.unreachable_gateways: set[str] = {
            gateway.gateway_id for gateway in gateways if gateway.alive is False
        }
        self.areas = self._places_to_area(places) if places else None
        self._default_update_interval = UPDATE_INTERVAL
        self.reload_requested = False
        self._auth_failed_since: datetime | None = None
        # Set once a rejected login works again, until the devices are fetched.
        self._resync_pending = False
        self._refreshed_once = False

        self.is_stateless = all(
            device.identifier.protocol in (Protocol.RTS, Protocol.INTERNAL)
            for device in devices
            if device.widget not in IGNORED_OVERKIZ_DEVICES
            and device.ui_class not in IGNORED_OVERKIZ_DEVICES
        )

    @override
    async def _async_update_data(self) -> dict[str, Device]:
        """Fetch Overkiz data via event listener."""
        if self._resync_pending:
            try:
                return await self._async_resync()
            except (BadCredentialsError, NotAuthenticatedError) as exception:
                return await self._async_retry_or_reauth(exception)
            except OAuth2TokenRequestReauthError as exception:
                raise ConfigEntryAuthFailed("Invalid authentication.") from exception
            except TooManyRequestsError as exception:
                raise UpdateFailed(
                    "Too many requests, try again later.",
                    retry_after=max(
                        RATE_LIMIT_RETRY_AFTER, self._default_update_interval
                    ).total_seconds(),
                ) from exception
            except (
                MaintenanceError,
                ServiceUnavailableError,
                SomfyServiceError,
                TimeoutError,
                ClientError,
            ) as exception:
                raise UpdateFailed(
                    "Failed to refresh the devices, retrying.",
                    retry_after=RATE_LIMIT_RETRY_AFTER.total_seconds(),
                ) from exception

        try:
            events = await self.client.fetch_events()
        except (BadCredentialsError, NotAuthenticatedError) as exception:
            return await self._async_retry_or_reauth(exception)
        except OAuth2TokenRequestReauthError as exception:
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

            self._auth_failed_since = None
            self._refreshed_once = True
            return self.devices

        self.reload_requested = False
        for event in events:
            LOGGER.debug(event)

            if event_handler := EVENT_HANDLERS.get(event.name):
                await event_handler(self, event)

        if self.reload_requested:
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

        self._auth_failed_since = None
        self._refreshed_once = True

        # Restore the default update interval if no executions are pending
        if not self.executions:
            self.update_interval = self._default_update_interval

        return self.devices

    async def _async_retry_or_reauth(self, exception: Exception) -> dict[str, Device]:
        """Retry a rejected login for a while before asking for new credentials.

        The cloud sometimes answers "bad credentials" for valid ones, so log in
        again and only start the reauth flow when it keeps failing.
        """
        # Setup and its retries build a new coordinator each time, so only retry
        # once a refresh has worked, otherwise the window would never elapse.
        if not self._refreshed_once:
            raise ConfigEntryAuthFailed("Invalid authentication.") from exception

        now = dt_util.utcnow()
        if self._auth_failed_since is None:
            self._auth_failed_since = now
        if now - self._auth_failed_since >= AUTH_RETRY_WINDOW:
            raise ConfigEntryAuthFailed("Invalid authentication.") from exception

        # Retry on its own schedule: an all-assumed-state hub polls hourly, which
        # would leave the entities unavailable and overrun the window.
        retry_after = RATE_LIMIT_RETRY_AFTER
        try:
            await self.client.login()
            self._resync_pending = True
            return await self._async_resync()
        except OAuth2TokenRequestReauthError as err:
            raise ConfigEntryAuthFailed("Invalid authentication.") from err
        except TooManyRequestsError:
            LOGGER.debug("Login rate limited, retrying", exc_info=True)
            retry_after = max(RATE_LIMIT_RETRY_AFTER, self._default_update_interval)
        except (
            BadCredentialsError,
            NotAuthenticatedError,
            MaintenanceError,
            ServiceUnavailableError,
            SomfyServiceError,
            TimeoutError,
            ClientError,
        ):
            LOGGER.debug("Login still failing, retrying", exc_info=True)
        raise UpdateFailed(
            "Invalid authentication, retrying.",
            retry_after=retry_after.total_seconds(),
        ) from exception

    async def _async_resync(self) -> dict[str, Device]:
        """Catch up on the events missed while the login was rejected."""
        # Commands tracked while the devices are fetched are kept, including
        # those the action queue adds to an execution known from before.
        missed_executions = {
            exec_id: set(commands) for exec_id, commands in self.executions.items()
        }
        devices = await self._get_devices()

        reload = bool(devices.keys() - self.setup_device_urls)
        returned_bases = {url.split("#", maxsplit=1)[0] for url in devices}
        for device_url in self.devices.keys() - devices.keys():
            # Entities read their device from the data: keep it until they are
            # removed and the reload drops it.
            devices[device_url] = self.devices[device_url]
            reload = True
            if device_url.split("#", maxsplit=1)[0] in returned_bases:
                # Only a subdevice is gone: its physical device stays with the
                # other subdevices, so remove only the subdevice's entities.
                self._async_remove_entities(device_url)
            else:
                self.async_remove_device(device_url)
        if reload:
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

        self.devices = devices
        for exec_id, commands in missed_executions.items():
            if remaining := self.executions.get(exec_id, set()) - commands:
                self.executions[exec_id] = remaining
            else:
                self.executions.pop(exec_id, None)
        if not self.executions:
            self.update_interval = self._default_update_interval

        self._resync_pending = False
        self._auth_failed_since = None
        self._refreshed_once = True
        return self.devices

    @callback
    def _async_remove_entities(self, device_url: str) -> None:
        """Remove the registered entities of one (sub)device."""
        self.setup_device_urls.discard(device_url)
        registry = er.async_get(self.hass)
        for entity in er.async_entries_for_config_entry(
            registry, self.config_entry.entry_id
        ):
            # Entity unique ids are the device URL, alone or followed by - or _
            if entity.unique_id == device_url or entity.unique_id.startswith(
                (f"{device_url}-", f"{device_url}_")
            ):
                registry.async_remove(entity.entity_id)

    @callback
    def async_remove_device(self, device_url: str) -> None:
        """Remove a device the hub no longer has, with its registry entry."""
        self.setup_device_urls.discard(device_url)
        base_device_url = device_url.split("#", maxsplit=1)[0]
        registry = dr.async_get(self.hass)

        if registered_device := registry.async_get_device_by_identifier(
            (DOMAIN, base_device_url), self.config_entry.entry_id
        ):
            registry.async_remove_device(registered_device.id)

        self.devices.pop(device_url, None)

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
    def async_execution_started(self, exec_id: str, actions: list[Action]) -> None:
        """Track a new execution, show its in-progress state and poll fast."""
        # ExecutionRegisteredEvent only arrives with the next event poll, so
        # track the execution now for entities to reflect it straight away.
        self.register_execution(exec_id, actions)
        self.async_update_listeners()
        if not self.is_stateless and self.update_interval != UPDATE_INTERVAL_EXECUTION:
            self.update_interval = UPDATE_INTERVAL_EXECUTION
            self._schedule_refresh()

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
    coordinator.async_remove_device(event.device_url)


@EVENT_HANDLERS.register(EventName.EXECUTION_REGISTERED)
async def on_execution_registered(
    coordinator: OverkizDataUpdateCoordinator, event: ExecutionRegisteredEvent
) -> None:
    """Handle execution registered event."""
    # Also covers executions started outside Home Assistant (e.g. the TaHoma app)
    coordinator.register_execution(event.exec_id, event.actions)

    if not coordinator.is_stateless:
        coordinator.update_interval = UPDATE_INTERVAL_EXECUTION


@EVENT_HANDLERS.register(EventName.EXECUTION_STATE_CHANGED)
async def on_execution_state_changed(
    coordinator: OverkizDataUpdateCoordinator, event: ExecutionStateChangedEvent
) -> None:
    """Handle execution changed event."""
    if event.exec_id in coordinator.executions and event.new_state in [
        ExecutionState.COMPLETED,
        ExecutionState.FAILED,
    ]:
        del coordinator.executions[event.exec_id]
