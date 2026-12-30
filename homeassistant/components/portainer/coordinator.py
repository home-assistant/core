"""Data Update Coordinator for Portainer."""

from abc import abstractmethod
import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
import dataclasses
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import time
from typing import Any, override

from aiohttp import ClientResponseError
from pyportainer import (
    DockerContainerState,
    EndpointStatus,
    Portainer,
    PortainerAuthenticationError,
    PortainerConnectionError,
    PortainerError,
    PortainerEventListener,
    PortainerEventListenerResult,
    PortainerTimeoutError,
)
from pyportainer.exceptions import PortainerNotFoundError
from pyportainer.models.docker import (
    DockerContainer,
    DockerContainerStats,
    DockerSystemDF,
    DockerVolume,
    LocalImageInformation,
    PortainerImageUpdateStatus,
)
from pyportainer.models.docker_inspect import DockerInfo, DockerInspect, DockerVersion
from pyportainer.models.portainer import Endpoint, PortainerSystemVersion
from pyportainer.models.stacks import Stack
from pyportainer.watcher import PortainerImageWatcher
from yarl import URL

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
import homeassistant.helpers.device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.util import dt as dt_util

from .const import CONTAINER_STATE_ACTIONS, DEFAULT_NAME, DOCKER_ENDPOINT_TYPES, DOMAIN
from .util import sanitize_container_name

type PortainerConfigEntry = ConfigEntry[PortainerCoordinator]

_LOGGER = logging.getLogger(__name__)

DEFAULT_SCAN_INTERVAL = timedelta(seconds=60)
DEFAULT_DF_SCAN_INTERVAL = timedelta(minutes=30)
# Portainer checks GitHub for the latest release on every version request
DEFAULT_VERSION_SCAN_INTERVAL = timedelta(hours=6)


@dataclass
class PortainerCoordinatorData:
    """Data class for Portainer Coordinator."""

    id: int
    name: str | None
    endpoint: Endpoint
    containers: dict[str, PortainerContainerData]
    docker_version: DockerVersion
    docker_info: DockerInfo
    stacks: dict[str, PortainerStackData]
    volumes: dict[str, PortainerVolumeData]


@dataclass(slots=True, frozen=True)
class ContainerDockerEvent:
    """A classified Docker event applied to a single container."""

    action: str
    occurred_at: datetime


@dataclass(slots=True)
class PortainerContainerData:
    """Container data held by the Portainer coordinator."""

    container: DockerContainer
    container_inspect: DockerInspect
    local_image: LocalImageInformation
    stack: Stack | None
    stats: DockerContainerStats | None
    stats_pre: DockerContainerStats | None
    image_status: PortainerImageUpdateStatus | None = None
    last_docker_event: ContainerDockerEvent | None = None
    # The inspect data is from an earlier poll
    inspect_outdated: bool = False


@dataclass(slots=True)
class PortainerStackData:
    """Stack data held by the Portainer coordinator."""

    stack: Stack
    container_count: int = 0


@dataclass(slots=True)
class PortainerVolumeData:
    """Volume data held by the Portainer coordinator."""

    volume: DockerVolume


@dataclass(slots=True)
class PortainerDockerDiskSpaceData:
    """Docker disk space data of an endpoint."""

    system_df: DockerSystemDF
    volumes: dict[str, dict[str, Any]]


class PortainerBaseCoordinator[_DataT](DataUpdateCoordinator[_DataT]):
    """Base coordinator for Portainer."""

    config_entry: PortainerConfigEntry
    _update_interval: timedelta

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: PortainerConfigEntry,
        portainer: Portainer,
    ) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=self._update_interval,
        )
        self.portainer = portainer

        self.known_endpoints: set[int] = set()
        self.known_containers: set[tuple[int, str]] = set()
        self.known_stacks: set[tuple[int, str, int]] = set()
        self.known_volumes: set[tuple[int, str]] = set()

        self.new_endpoints_callbacks: list[
            Callable[[list[PortainerCoordinatorData]], None]
        ] = []
        self.new_containers_callbacks: list[
            Callable[
                [list[tuple[PortainerCoordinatorData, PortainerContainerData]]], None
            ]
        ] = []
        self.new_stacks_callbacks: list[
            Callable[[list[tuple[PortainerCoordinatorData, PortainerStackData]]], None]
        ] = []
        self.new_volumes_callbacks: list[
            Callable[[list[tuple[PortainerCoordinatorData, PortainerVolumeData]]], None]
        ] = []

    @override
    async def _async_setup(self) -> None:
        """Set up the Portainer Data Update Coordinator."""
        try:
            await self.portainer.portainer_system_status()
        except PortainerAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except PortainerConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err
        except PortainerTimeoutError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="timeout_connect",
            ) from err

    def subentry_id_for_endpoint(self, endpoint_id: int) -> str | None:
        """Return the subentry ID an endpoint belongs to, if any."""
        return next(
            (
                subentry_id
                for subentry_id, subentry in self.config_entry.subentries.items()
                if subentry.unique_id == str(endpoint_id)
            ),
            None,
        )

    @abstractmethod
    async def update_data(self) -> _DataT:
        """Update coordinator data."""

    @override
    async def _async_update_data(self) -> _DataT:
        """Fetch per coordinator specific data."""
        try:
            return await self.update_data()
        except PortainerAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except PortainerConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err
        except PortainerTimeoutError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="timeout_connect",
            ) from err

    async def async_call_portainer(self, coroutine: Awaitable[Any]) -> None:
        """Await a Portainer call, mapping library errors to HomeAssistantError."""
        try:
            await coroutine
        except PortainerAuthenticationError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except PortainerConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err
        except PortainerTimeoutError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="timeout_connect",
            ) from err


class PortainerCoordinator(
    PortainerBaseCoordinator[dict[int, PortainerCoordinatorData]]
):
    """Data Update Coordinator for Portainer."""

    config_entry: PortainerConfigEntry
    docker_disk_space: PortainerDockerDiskSpaceCoordinator | None = None
    system_version: PortainerSystemVersionCoordinator | None = None
    watcher: PortainerImageWatcher | None = None
    _update_interval = DEFAULT_SCAN_INTERVAL

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: PortainerConfigEntry,
        portainer: Portainer,
    ) -> None:
        """Initialize."""
        super().__init__(hass, config_entry, portainer)
        self._image_cache: dict[
            tuple[int, str], tuple[float, LocalImageInformation]
        ] = {}
        self._image_status_cache: dict[
            tuple[int, str], tuple[float, PortainerImageUpdateStatus | None]
        ] = {}
        self._event_listeners: dict[int, PortainerEventListener] = {}
        self._event_listeners_enabled = False
        self._container_ids_by_endpoint: dict[int, dict[str, str]] = {}
        # Last successful fetch per endpoint, kept across failed polls
        self._last_endpoint_data: dict[int, PortainerCoordinatorData] = {}
        self._unavailable_endpoints: set[int] = set()
        self._uninspectable_containers: set[tuple[int, str]] = set()

    @override
    async def update_data(self) -> dict[int, PortainerCoordinatorData]:
        """Fetch data from Portainer API."""
        _LOGGER.debug(
            "Fetching data from Portainer API: %s", self.config_entry.data[CONF_URL]
        )

        try:
            endpoints = await self.portainer.get_endpoints()
        except PortainerAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except PortainerConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err

        subentry_endpoint_ids = {
            subentry.unique_id
            for subentry in self.config_entry.subentries.values()
            if subentry.unique_id
        }
        endpoints = [
            endpoint
            for endpoint in endpoints
            if str(endpoint.id) in subentry_endpoint_ids
            and endpoint.type in DOCKER_ENDPOINT_TYPES
        ]

        # Forget failures of endpoints that no longer exist
        endpoint_ids = {endpoint.id for endpoint in endpoints}
        self._uninspectable_containers = {
            key for key in self._uninspectable_containers if key[0] in endpoint_ids
        }

        mapped_endpoints: dict[int, PortainerCoordinatorData] = {}
        unavailable_endpoints: set[int] = set()
        skipped_containers: set[tuple[int, str]] = set()
        for endpoint in endpoints:
            if endpoint.status == EndpointStatus.DOWN:
                _LOGGER.debug(
                    "Skipping offline endpoint: %s (ID: %d)",
                    endpoint.name,
                    endpoint.id,
                )
                if endpoint.id not in self._unavailable_endpoints:
                    _LOGGER.info(
                        "Endpoint %s (ID: %d) is unavailable: status is down",
                        endpoint.name,
                        endpoint.id,
                    )
                unavailable_endpoints.add(endpoint.id)
                continue

            try:
                containers, docker_version, docker_info, volumes = await asyncio.gather(
                    self.portainer.get_containers(endpoint.id),
                    self.portainer.docker_version(endpoint.id),
                    self.portainer.docker_info(endpoint.id),
                    self.portainer.get_volumes(endpoint.id),
                )

                stack_requests = [self.portainer.get_stacks(endpoint_id=endpoint.id)]
                swarm_id = (
                    docker_info.swarm.cluster.get("ID")
                    if docker_info.swarm
                    and docker_info.swarm.control_available
                    and docker_info.swarm.cluster
                    else None
                )
                if swarm_id:
                    stack_requests.append(
                        self.portainer.get_stacks(
                            endpoint_id=endpoint.id, swarm_id=swarm_id
                        )
                    )

                stacks = [
                    stack
                    for result in await asyncio.gather(*stack_requests)
                    for stack in result
                ]

                prev_endpoint = self._last_endpoint_data.get(endpoint.id)
                container_map: dict[str, PortainerContainerData] = {}
                stack_map: dict[str, PortainerStackData] = {
                    stack.name: PortainerStackData(stack=stack, container_count=0)
                    for stack in stacks
                }

                container_names = [
                    sanitize_container_name(container.names[0])
                    for container in containers
                ]
                # Forget failures of containers that no longer exist
                container_ids = {container.id for container in containers}
                self._uninspectable_containers = {
                    key
                    for key in self._uninspectable_containers
                    if key[0] != endpoint.id or key[1] in container_ids
                }
                container_inspects = {
                    container_name: inspect
                    for container_name, inspect in zip(
                        container_names,
                        await asyncio.gather(
                            *(
                                self._inspect_container(
                                    endpoint.id,
                                    container,
                                    prev_endpoint.containers.get(container_name)
                                    if prev_endpoint
                                    else None,
                                )
                                for container_name, container in zip(
                                    container_names, containers, strict=True
                                )
                            )
                        ),
                        strict=True,
                    )
                    if inspect is not None
                }
                local_images = dict(
                    zip(
                        container_inspects,
                        await asyncio.gather(
                            *(
                                self._get_local_image(
                                    endpoint.id, str(container_inspect.image)
                                )
                                for container_inspect in container_inspects.values()
                            )
                        ),
                        strict=False,
                    )
                )

                # Map containers, started and stopped
                for container in containers:
                    container_name = sanitize_container_name(container.names[0])
                    prev_container = (
                        prev_endpoint.containers.get(container_name)
                        if prev_endpoint
                        else None
                    )

                    # Check if container belongs to a stack via docker compose label
                    stack_name: str | None = (
                        container.labels.get("com.docker.compose.project")
                        or container.labels.get("com.docker.stack.namespace")
                        if container.labels
                        else None
                    )
                    container_inspect = container_inspects.get(container_name)
                    if (
                        stack_name
                        and (stack_data := stack_map.get(stack_name))
                        # Not if it was removed since the containers were listed
                        and (
                            container_inspect is not None
                            or (endpoint.id, container.id)
                            in self._uninspectable_containers
                        )
                    ):
                        stack_data.container_count += 1

                    # Added as a new container once it can be inspected
                    if container_inspect is None:
                        skipped_containers.add((endpoint.id, container_name))
                        continue

                    image_status = await self._get_image_status(endpoint.id, container)

                    container_map[container_name] = PortainerContainerData(
                        container=container,
                        container_inspect=container_inspect,
                        local_image=local_images[container_name],
                        stats=None,
                        stats_pre=prev_container.stats if prev_container else None,
                        image_status=image_status,
                        inspect_outdated=(endpoint.id, container.id)
                        in self._uninspectable_containers,
                        stack=stack_map[stack_name].stack
                        if stack_name and stack_name in stack_map
                        else None,
                    )

                volume_map = {
                    volume.name: PortainerVolumeData(volume=volume)
                    for volume in volumes
                }

                # Separately fetch stats for active containers
                active_containers = [
                    container
                    for container in containers
                    if container.state
                    in (DockerContainerState.RUNNING, DockerContainerState.PAUSED)
                    and sanitize_container_name(container.names[0]) in container_map
                ]
                if active_containers:
                    container_stats = dict(
                        zip(
                            (
                                sanitize_container_name(container.names[0])
                                for container in active_containers
                            ),
                            await asyncio.gather(
                                *(
                                    self.portainer.container_stats(
                                        endpoint_id=endpoint.id,
                                        container_id=container.id,
                                    )
                                    for container in active_containers
                                )
                            ),
                            strict=False,
                        )
                    )

                    # Now assign stats to the containers
                    for container_name, stats in container_stats.items():
                        container_map[container_name].stats = stats

                self._container_ids_by_endpoint[endpoint.id] = {
                    data.container.id: name for name, data in container_map.items()
                }

                mapped_endpoints[endpoint.id] = PortainerCoordinatorData(
                    id=endpoint.id,
                    name=endpoint.name,
                    endpoint=endpoint,
                    containers=container_map,
                    docker_version=docker_version,
                    docker_info=docker_info,
                    volumes=volume_map,
                    stacks=stack_map,
                )
            except PortainerAuthenticationError:
                raise
            except PortainerError as err:
                if endpoint.id not in self._unavailable_endpoints:
                    _LOGGER.info(
                        "Endpoint %s (ID: %d) is unavailable: %s",
                        endpoint.name,
                        endpoint.id,
                        err,
                    )
                unavailable_endpoints.add(endpoint.id)
                continue

        for endpoint_id in self._unavailable_endpoints & mapped_endpoints.keys():
            _LOGGER.info(
                "Endpoint %s (ID: %d) is available again",
                mapped_endpoints[endpoint_id].name,
                endpoint_id,
            )
        self._unavailable_endpoints = unavailable_endpoints
        # Retry the setup instead of loading without entities that keep polling
        if unavailable_endpoints and not mapped_endpoints:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="endpoints_unavailable",
            )

        self._last_endpoint_data = {
            endpoint_id: data
            for endpoint_id, data in self._last_endpoint_data.items()
            if endpoint_id in unavailable_endpoints
        } | mapped_endpoints
        self._async_add_remove_endpoints(
            mapped_endpoints, unavailable_endpoints, skipped_containers
        )
        self._async_sync_event_listeners(mapped_endpoints)

        return mapped_endpoints

    def async_register_endpoint_and_stack_devices(
        self,
        mapped_endpoints: dict[int, PortainerCoordinatorData],
        endpoint_ids: set[int],
        stack_keys: set[tuple[int, str, int]],
    ) -> None:
        """Register endpoint and stack devices.

        Must run for an endpoint/stack before any entity that resolves it
        as its via device is constructed, both during initial setup and
        when a later refresh discovers new endpoints or stacks.
        """
        device_registry = dr.async_get(self.hass)

        for endpoint_id in endpoint_ids:
            endpoint = mapped_endpoints[endpoint_id].endpoint
            device_registry.async_get_or_create(
                config_entry_id=self.config_entry.entry_id,
                config_subentry_id=self.subentry_id_for_endpoint(endpoint_id),
                identifiers={(DOMAIN, f"{self.config_entry.entry_id}_{endpoint_id}")},
                configuration_url=URL(
                    f"{self.config_entry.data[CONF_URL]}#!/{endpoint_id}/docker/dashboard"
                ),
                manufacturer=DEFAULT_NAME,
                model="Endpoint",
                name=endpoint.name,
                entry_type=DeviceEntryType.SERVICE,
            )

        for endpoint_id, stack_name, _stack_id in stack_keys:
            stack = mapped_endpoints[endpoint_id].stacks[stack_name].stack
            device_registry.async_get_or_create(
                config_entry_id=self.config_entry.entry_id,
                config_subentry_id=self.subentry_id_for_endpoint(endpoint_id),
                identifiers={
                    (
                        DOMAIN,
                        f"{self.config_entry.entry_id}_{endpoint_id}_stack_{stack.id}",
                    )
                },
                configuration_url=URL(
                    f"{self.config_entry.data[CONF_URL]}#!/{endpoint_id}/docker/stacks/{stack.name}"
                ),
                manufacturer=DEFAULT_NAME,
                model="Stack",
                name=stack.name,
                via_device_id=dr.async_get_device_id_by_identifier(
                    self.hass,
                    (DOMAIN, f"{self.config_entry.entry_id}_{endpoint_id}"),
                    config_entry_id=self.config_entry.entry_id,
                ),
            )

    def _async_add_remove_endpoints(
        self,
        mapped_endpoints: dict[int, PortainerCoordinatorData],
        unavailable_endpoints: set[int],
        skipped_containers: set[tuple[int, str]],
    ) -> None:
        """Add new endpoints, remove non-existing endpoints.

        Unavailable endpoints and skipped containers keep their known entities,
        so they aren't added again once they answer.
        """
        current_endpoints = {endpoint.id for endpoint in mapped_endpoints.values()}
        self.known_endpoints &= current_endpoints | unavailable_endpoints
        new_endpoints = current_endpoints - self.known_endpoints

        # The stack ID is part of the key because it is part of the stack device
        # identifier; a stack recreated with the same name but a new ID must be
        # detected as new so its device is (re)registered before entities resolve it.
        current_stacks = {
            (endpoint.id, stack_name, stack_data.stack.id)
            for endpoint in mapped_endpoints.values()
            for stack_name, stack_data in endpoint.stacks.items()
        }
        self.known_stacks = {
            stack
            for stack in self.known_stacks
            if stack in current_stacks or stack[0] in unavailable_endpoints
        }
        new_stacks = current_stacks - self.known_stacks

        if new_endpoints or new_stacks:
            # Register devices before any callback below constructs an
            # entity that resolves one of them as its via device.
            self.async_register_endpoint_and_stack_devices(
                mapped_endpoints, new_endpoints, new_stacks
            )

        if new_endpoints:
            _LOGGER.debug("New endpoints found: %s", new_endpoints)
            self.known_endpoints.update(new_endpoints)
            new_endpoint_data = [
                mapped_endpoints[endpoint_id] for endpoint_id in new_endpoints
            ]
            for endpoint_callback in self.new_endpoints_callbacks:
                endpoint_callback(new_endpoint_data)

        # Surprise, we also handle containers here :)
        current_containers = {
            (endpoint.id, container_name)
            for endpoint in mapped_endpoints.values()
            for container_name in endpoint.containers
        }
        # Prune departed containers so a recreated container is detected as new
        # and its entity is rebuilt with the fresh (ephemeral) Docker container ID.
        self.known_containers = {
            container
            for container in self.known_containers
            if container in current_containers
            or container in skipped_containers
            or container[0] in unavailable_endpoints
        }
        new_containers = current_containers - self.known_containers
        if new_containers:
            _LOGGER.debug("New containers found: %s", new_containers)
            self.known_containers.update(new_containers)
            new_container_data = [
                (
                    mapped_endpoints[endpoint_id],
                    mapped_endpoints[endpoint_id].containers[name],
                )
                for endpoint_id, name in new_containers
            ]
            for container_callback in self.new_containers_callbacks:
                container_callback(new_container_data)

        # Volume management
        current_volumes = {
            (endpoint.id, volume_name)
            for endpoint in mapped_endpoints.values()
            for volume_name in endpoint.volumes
        }

        self.known_volumes = {
            volume
            for volume in self.known_volumes
            if volume in current_volumes or volume[0] in unavailable_endpoints
        }
        new_volumes = current_volumes - self.known_volumes
        if new_volumes:
            _LOGGER.debug("New volumes found: %s", new_volumes)
            self.known_volumes.update(new_volumes)
            new_volume_data = [
                (
                    mapped_endpoints[endpoint_id],
                    mapped_endpoints[endpoint_id].volumes[name],
                )
                for endpoint_id, name in new_volumes
            ]
            for volume_callback in self.new_volumes_callbacks:
                volume_callback(new_volume_data)

        # Stack management
        if new_stacks:
            _LOGGER.debug("New stacks found: %s", new_stacks)
            self.known_stacks.update(new_stacks)
            new_stack_data = [
                (
                    mapped_endpoints[endpoint_id],
                    mapped_endpoints[endpoint_id].stacks[name],
                )
                for endpoint_id, name, _stack_id in new_stacks
            ]
            for stack_callback in self.new_stacks_callbacks:
                stack_callback(new_stack_data)

    async def _inspect_container(
        self,
        endpoint_id: int,
        container: DockerContainer,
        previous: PortainerContainerData | None,
    ) -> DockerInspect | None:
        """Inspect a container, returning None if there is nothing to show for it.

        Docker answers with a server error for a container with a missing layer,
        which keeps its last inspect data, and with not found for a container removed
        since the containers were listed.
        """
        key = (endpoint_id, container.id)
        name = sanitize_container_name(container.names[0])
        try:
            inspect = await self.portainer.inspect_container(endpoint_id, container.id)
        except PortainerNotFoundError:
            _LOGGER.debug("Container %s not found on endpoint %d", name, endpoint_id)
            self._uninspectable_containers.discard(key)
            return None
        except PortainerConnectionError as err:
            cause = err.__cause__
            # Also raised if Portainer is unreachable or denies access
            if not isinstance(cause, ClientResponseError) or cause.status < 500:
                raise
            if key not in self._uninspectable_containers:
                self._uninspectable_containers.add(key)
                _LOGGER.info(
                    "Unable to inspect container %s on endpoint %d: %s",
                    name,
                    endpoint_id,
                    err,
                )
            if previous and previous.container.id == container.id:
                return previous.container_inspect
            return None
        if key in self._uninspectable_containers:
            self._uninspectable_containers.discard(key)
            _LOGGER.info(
                "Container %s on endpoint %d can be inspected again", name, endpoint_id
            )
        return inspect

    async def _get_local_image(
        self, endpoint_id: int, image: str
    ) -> LocalImageInformation:
        """Fetch local image data, reusing the cache until the watcher checks again."""
        if cached := self._image_cache.get((endpoint_id, image)):
            cached_at, local_image = cached
            if (
                self.watcher is None
                or self.watcher.last_check is None
                or cached_at >= self.watcher.last_check
            ):
                _LOGGER.debug(
                    "Using cached local image for endpoint %d, image %s",
                    endpoint_id,
                    image,
                )
                return local_image

        try:
            local_image = await self.portainer.get_image(endpoint_id, image)
        except PortainerNotFoundError:
            # A container can outlive its image; not cached, so the next poll retries
            _LOGGER.debug("Image %s not found on endpoint %d", image, endpoint_id)
            return LocalImageInformation(id=image)
        self._image_cache[(endpoint_id, image)] = (
            time.monotonic(),
            local_image,
        )
        return local_image

    async def _get_image_status(
        self, endpoint_id: int, container: DockerContainer
    ) -> PortainerImageUpdateStatus | None:
        """Return the image update status, checking containers the watcher has not seen."""
        if self.watcher is None:
            return None

        if result := self.watcher.results.get((endpoint_id, container.id)):
            return result.status

        # A recreated container gets a new ID, which the watcher only picks up on
        # its next run. Check its image now instead of reporting unknown until then.
        if (
            self.watcher.last_check is None
            or container.state != DockerContainerState.RUNNING
            or not container.image
        ):
            return None

        cache_key = (endpoint_id, container.image)
        if cached := self._image_status_cache.get(cache_key):
            cached_at, image_status = cached
            if cached_at >= self.watcher.last_check:
                return image_status

        try:
            image_status = await self.portainer.container_image_status(
                endpoint_id, container.image
            )
        except PortainerError as err:
            _LOGGER.debug(
                "Failed to check image %s on endpoint %d: %s",
                container.image,
                endpoint_id,
                err,
            )
            # Cache the failure too, so it is retried with the watcher, not every poll
            image_status = None

        self._image_status_cache[cache_key] = (time.time(), image_status)
        return image_status

    def _async_sync_event_listeners(
        self, mapped_endpoints: dict[int, PortainerCoordinatorData]
    ) -> None:
        """Start/stop per-endpoint Docker event listeners to match up endpoints."""
        current_endpoints = set(mapped_endpoints)

        for endpoint_id in self._event_listeners.keys() - current_endpoints:
            self._event_listeners.pop(endpoint_id).stop()
            self._container_ids_by_endpoint.pop(endpoint_id, None)

        for endpoint_id in current_endpoints - self._event_listeners.keys():
            listener = PortainerEventListener(
                self.portainer,
                endpoint_id=endpoint_id,
                event_types=["container"],
            )
            listener.register_callback(self._async_handle_docker_event)
            self._event_listeners[endpoint_id] = listener
            if self._event_listeners_enabled:
                listener.start()

    @callback
    def async_start_event_listeners(self) -> None:
        """Start all tracked event listeners."""
        self._event_listeners_enabled = True
        for listener in self._event_listeners.values():
            listener.start()

    @callback
    def async_stop_event_listeners(self) -> None:
        """Stop all tracked event listeners."""
        for listener in self._event_listeners.values():
            listener.stop()

    async def _async_handle_docker_event(
        self, result: PortainerEventListenerResult
    ) -> None:
        """React to a single Docker event pushed by a per-endpoint listener."""
        event, endpoint_id = result.event, result.endpoint_id

        if event.action is None or (
            event.action not in CONTAINER_STATE_ACTIONS
            and not event.action.startswith("health_status")
        ):
            return

        _LOGGER.debug(
            "Received Docker event for endpoint %d: %s",
            endpoint_id,
            event,
        )

        actor_id = event.actor.id if event.actor else None
        container_name = (
            self._container_ids_by_endpoint.get(endpoint_id, {}).get(actor_id)
            if actor_id is not None
            else None
        )

        if (
            container_name is None
            or (endpoint_data := self.data.get(endpoint_id)) is None
            or (container_data := endpoint_data.containers.get(container_name)) is None
        ):
            return

        if (new_state := CONTAINER_STATE_ACTIONS.get(event.action)) is not None:
            container_data.container = dataclasses.replace(
                container_data.container, state=new_state
            )

        updated_containers = dict(endpoint_data.containers)
        updated_containers[container_name] = dataclasses.replace(
            container_data,
            container=container_data.container,
            last_docker_event=ContainerDockerEvent(
                action=(
                    f"health_status_{event.action.rsplit(': ', 1)[-1]}"
                    if event.action.startswith("health_status")
                    else event.action
                ),
                occurred_at=dt_util.utcnow(),
            ),
        )
        merged = dict(self.data)
        merged[endpoint_id] = dataclasses.replace(
            endpoint_data, containers=updated_containers
        )
        self.data = merged
        self.async_update_listeners()


class PortainerDockerDiskSpaceCoordinator(
    PortainerBaseCoordinator[dict[int, PortainerDockerDiskSpaceData]]
):
    """Data Update Coordinator for Docker disk space.

    Docker sums up every file of every volume for this, which can take long on
    slower hosts, so only endpoints with an enabled disk space entity are fetched.
    """

    config_entry: PortainerConfigEntry
    _update_interval = DEFAULT_DF_SCAN_INTERVAL

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: PortainerConfigEntry,
        portainer: Portainer,
    ) -> None:
        """Initialize."""
        super().__init__(hass, config_entry, portainer)
        self._entities_per_endpoint: Counter[int] = Counter()

    @callback
    def async_add_endpoint_entity(self, endpoint_id: int) -> Callable[[], None]:
        """Fetch an endpoint while it has an enabled entity; return the remover."""
        self._entities_per_endpoint[endpoint_id] += 1

        @callback
        def _async_remove() -> None:
            self._entities_per_endpoint[endpoint_id] -= 1
            if not self._entities_per_endpoint[endpoint_id]:
                del self._entities_per_endpoint[endpoint_id]

        return _async_remove

    @override
    async def update_data(self) -> dict[int, PortainerDockerDiskSpaceData]:
        """Fetch Docker disk space data independently from Portainer API."""
        if not self._entities_per_endpoint:
            return {}
        endpoints = await self.portainer.get_endpoints()
        subentry_endpoint_ids = {
            subentry.unique_id
            for subentry in self.config_entry.subentries.values()
            if subentry.unique_id
        }
        results: dict[int, PortainerDockerDiskSpaceData] = {}
        for endpoint in endpoints:
            if (
                endpoint.status == EndpointStatus.DOWN
                or str(endpoint.id) not in subentry_endpoint_ids
                or endpoint.id not in self._entities_per_endpoint
            ):
                continue
            try:
                system_df = await self.portainer.docker_system_df(
                    endpoint.id, verbose=True
                )
            except PortainerTimeoutError:
                _LOGGER.warning(
                    "Timed out fetching DF data for endpoint: %s (ID: %d). Skipping data fetch",
                    endpoint.name,
                    endpoint.id,
                )
                continue
            results[endpoint.id] = PortainerDockerDiskSpaceData(
                system_df=system_df,
                volumes={
                    item["Name"]: item
                    for item in system_df.volume_disk_usage.items or []
                },
            )
        return results


class PortainerSystemVersionCoordinator(
    PortainerBaseCoordinator[PortainerSystemVersion]
):
    """Data Update Coordinator for the Portainer version."""

    config_entry: PortainerConfigEntry
    _update_interval = DEFAULT_VERSION_SCAN_INTERVAL

    @override
    async def update_data(self) -> PortainerSystemVersion:
        """Fetch the Portainer version and the latest available release."""
        return await self.portainer.portainer_system_version()
