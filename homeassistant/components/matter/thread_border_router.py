"""Thread datasets of Matter border routers.

A router with the Thread Border Router Management cluster hands its active
dataset to a fabric member with the Manage privilege. An administrator imports
it through matter/import_thread_dataset; the stored dataset of a network
imported that way is kept in step with its border routers.
"""

import asyncio
from base64 import b64decode
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, override

from chip.clusters import Objects as clusters
from chip.clusters.Types import NullValue
from matter_server.client.exceptions import MatterClientException
from matter_server.common.errors import MatterError, NodeNotExists
from matter_server.common.helpers.util import create_attribute_path
from matter_server.common.models import EventType
from python_otbr_api import tlv_parser

from homeassistant.components.thread import (
    DOMAIN as THREAD_DOMAIN,
    BorderRouterManager,
    BorderRoutersUnread,
    DatasetAddResult,
    ManagedBorderRouter,
    async_add_dataset,
    async_get_dataset_source,
    async_update_dataset,
    dataset_extended_pan_id,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later

from .const import BORDER_ROUTER_DEVICE_TYPES, DOMAIN, LOGGER
from .helpers import get_node_device_identifier

if TYPE_CHECKING:
    from matter_server.client import MatterClient
    from matter_server.client.models.node import MatterEndpoint, MatterNode

    from .helpers import MatterConfigEntry

THREAD_DATASET_RETRY_DELAY = 30  # seconds
THREAD_DATASET_READ_ATTEMPTS = 3
# Once the quick attempts are used up
THREAD_DATASET_SLOW_RETRY_DELAY = 900  # seconds

# How long a pending dataset write may take to be answered.
PENDING_DATASET_WRITE_TIMEOUT = 60  # seconds
# How long listing waits for a router to name its network.
ROUTER_READ_TIMEOUT = 10  # seconds
# How long a router has to take a timed request, as the dataset writes are.
TIMED_REQUEST_TIMEOUT_MS = 10000


def get_dataset_attribute_paths(endpoint: MatterEndpoint) -> list[str]:
    """Return the paths of the attributes whose change calls for a new read."""
    return [
        create_attribute_path(
            endpoint.endpoint_id,
            clusters.ThreadBorderRouterManagement.id,
            clusters.ThreadBorderRouterManagement.Attributes.ActiveDatasetTimestamp.attribute_id,
        ),
        create_attribute_path(
            endpoint.endpoint_id,
            clusters.ThreadNetworkDiagnostics.id,
            clusters.ThreadNetworkDiagnostics.Attributes.ExtAddress.attribute_id,
        ),
        create_attribute_path(
            endpoint.endpoint_id,
            clusters.ThreadNetworkDiagnostics.id,
            clusters.ThreadNetworkDiagnostics.Attributes.ExtendedPanId.attribute_id,
        ),
    ]


def get_border_router_endpoints(node: MatterNode) -> list[MatterEndpoint]:
    """Return the endpoints of a node that expose a Thread border router."""
    return [
        endpoint
        for endpoint in node.endpoints.values()
        if endpoint.has_cluster(clusters.ThreadBorderRouterManagement)
        and any(
            device_type in BORDER_ROUTER_DEVICE_TYPES
            for device_type in endpoint.device_types
        )
    ]


def get_extended_address(endpoint: MatterEndpoint) -> Any:
    """Return the ExtAddress attribute: NullValue without a Thread stack, None when absent."""
    return endpoint.get_attribute_value(
        None, clusters.ThreadNetworkDiagnostics.Attributes.ExtAddress
    )


def get_active_dataset_timestamp(endpoint: MatterEndpoint) -> int | None:
    """Return the active dataset timestamp, which changes when the dataset does."""
    timestamp: int | None = endpoint.get_attribute_value(
        None, clusters.ThreadBorderRouterManagement.Attributes.ActiveDatasetTimestamp
    )
    return timestamp


def get_extended_pan_id(endpoint: MatterEndpoint) -> str | None:
    """Return the router's extended PAN ID as hex, None when it reports none."""
    return _uint64_hex(
        endpoint.get_attribute_value(
            None, clusters.ThreadNetworkDiagnostics.Attributes.ExtendedPanId
        )
    )


def _uint64_hex(value: Any) -> str | None:
    """Return an 8-byte identifier as hex; None when absent, null or out of range."""
    if not isinstance(value, int) or not 0 <= value < 1 << 64:
        return None
    return value.to_bytes(8, "big").hex()


def _dataset_from_response(response: Any) -> bytes:
    """Return the dataset of a DatasetResponse; raise ValueError without one."""
    raw = response.get("dataset") if isinstance(response, dict) else None
    if isinstance(raw, str):
        return b64decode(raw, validate=True)
    raise ValueError("response carries no dataset payload")


async def async_read_dataset(
    matter_client: MatterClient, endpoint: MatterEndpoint
) -> bytes:
    """Read the active dataset from a border router; empty when it has none."""
    response: Any = await matter_client.send_device_command(
        node_id=endpoint.node.node_id,
        endpoint_id=endpoint.endpoint_id,
        command=clusters.ThreadBorderRouterManagement.Commands.GetActiveDatasetRequest(),
    )
    return _dataset_from_response(response)


async def async_read_dataset_timestamps(
    matter_client: MatterClient, endpoint: MatterEndpoint
) -> tuple[Any, Any]:
    """Read a router's active and pending dataset timestamps from it.

    Never from the cache: it lags a dataset just written, and another
    controller may have scheduled a change the router has not reported yet.
    """
    attributes = clusters.ThreadBorderRouterManagement.Attributes
    paths = [
        create_attribute_path(
            endpoint.endpoint_id,
            clusters.ThreadBorderRouterManagement.id,
            attribute.attribute_id,
        )
        for attribute in (
            attributes.ActiveDatasetTimestamp,
            attributes.PendingDatasetTimestamp,
        )
    ]
    values = await matter_client.read_attribute(endpoint.node.node_id, paths)
    return values.get(paths[0]), values.get(paths[1])


def _supports_pan_change(endpoint: MatterEndpoint) -> bool:
    """Return whether a router takes a pending dataset for its running network."""
    feature_map = endpoint.get_attribute_value(
        None, clusters.ThreadBorderRouterManagement.Attributes.FeatureMap
    )
    return isinstance(feature_map, int) and bool(
        feature_map & clusters.ThreadBorderRouterManagement.Bitmaps.Feature.kPANChange
    )


async def _async_running_network(
    matter_client: MatterClient, endpoint: MatterEndpoint, *, live: bool = False
) -> str | None:
    """Return the extended PAN ID of the network a router runs, None for none.

    Read from the active dataset when live, or when Thread Network
    Diagnostics reports none: Network Infrastructure Manager requires it from
    revision 2 only, and what it reported last may lag a change.
    """
    if not live and (extended_pan_id := get_extended_pan_id(endpoint)) is not None:
        return extended_pan_id
    try:
        dataset = await async_read_dataset(matter_client, endpoint)
        extended_pan_id_tlv = (
            tlv_parser.parse_tlv(dataset.hex()).get(tlv_parser.MeshcopTLVType.EXTPANID)
            if dataset
            else None
        )
    except (
        MatterError,
        MatterClientException,
        ValueError,
        tlv_parser.TLVError,
    ) as err:
        raise dataset_read_failed(endpoint, err) from err
    return None if extended_pan_id_tlv is None else extended_pan_id_tlv.data.hex()


class _NotSent(HomeAssistantError):
    """A pending dataset write that failed before the dataset was sent."""


def dataset_read_failed(endpoint: MatterEndpoint, err: Exception) -> HomeAssistantError:
    """Return the failure of a dataset read; its cause goes to the log."""
    LOGGER.debug(
        "Could not read the Thread dataset of node %s endpoint %s: %r",
        endpoint.node.node_id,
        endpoint.endpoint_id,
        err,
    )
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key="thread_dataset_read_failed"
    )


def _push_failed(
    err: MatterError | MatterClientException, *, sent: bool = True
) -> HomeAssistantError:
    # The error carries the translated message only.
    LOGGER.debug("Could not hand the Thread network over: %r", err)
    return (HomeAssistantError if sent else _NotSent)(
        translation_domain=DOMAIN,
        translation_key="thread_dataset_push_failed",
    )


async def _async_send(
    matter_client: MatterClient,
    endpoint: MatterEndpoint,
    endpoint_id: int,
    command: Any,
) -> Any:
    try:
        return await matter_client.send_device_command(
            node_id=endpoint.node.node_id,
            endpoint_id=endpoint_id,
            command=command,
            timed_request_timeout_ms=TIMED_REQUEST_TIMEOUT_MS
            if command.must_use_timed_invoke
            else None,
        )
    except (MatterError, MatterClientException) as err:
        raise _push_failed(err) from err


async def _async_send_pending(
    hass: HomeAssistant,
    matter_client: MatterClient,
    endpoint: MatterEndpoint,
    dataset: bytes,
    check: Callable[[], Awaitable[None]],
) -> None:
    """Write a pending dataset to a router with a network.

    check, awaited right before it is sent, raises to call it off.
    """
    if not _supports_pan_change(endpoint):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="thread_pan_change_unsupported",
        )
    await check()
    await _async_send(
        matter_client,
        endpoint,
        endpoint.endpoint_id,
        clusters.ThreadBorderRouterManagement.Commands.SetPendingDatasetRequest(
            pendingDataset=dataset
        ),
    )


async def async_set_pending_dataset(
    hass: HomeAssistant,
    matter_client: MatterClient,
    endpoint: MatterEndpoint,
    dataset: bytes,
    check: Callable[[], Awaitable[None]],
) -> None:
    """Write a pending dataset its caller stamped to a router with a network.

    Refused when the router holds a pending dataset already or runs no
    network; check, awaited right before the dataset is sent, raises to call
    it off.
    """
    try:
        active, pending = await async_read_dataset_timestamps(matter_client, endpoint)
    except (MatterError, MatterClientException) as err:
        raise _push_failed(err, sent=False) from err
    if pending not in (None, NullValue):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="thread_dataset_pending"
        )
    if active in (None, NullValue):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="thread_network_missing"
        )
    await _async_send_pending(hass, matter_client, endpoint, dataset, check)


class MatterBorderRouterManager(BorderRouterManager):
    """The border routers of a Matter server, for changing their Thread network.

    A router without the PAN change feature takes no pending dataset for its
    running network, but reports one, so it counts for the checks and
    read-backs.
    """

    integration = DOMAIN
    write_timeout = PENDING_DATASET_WRITE_TIMEOUT

    def __init__(
        self, hass: HomeAssistant, entry_id: str, matter_client: MatterClient
    ) -> None:
        """Initialize for the server of a config entry."""
        self._hass = hass
        self._entry_id = entry_id
        self._client = matter_client

    def _endpoints(
        self, *, available: bool = True, unprovisioned: bool = False
    ) -> dict[tuple[int, int], MatterEndpoint]:
        """Return the routers that reported a network last, of available nodes or not.

        With unprovisioned, those that reported none too.
        """
        return {
            (node.node_id, endpoint.endpoint_id): endpoint
            for node in self._client.get_nodes()
            if node.available == available
            for endpoint in get_border_router_endpoints(node)
            if unprovisioned
            or get_active_dataset_timestamp(endpoint) not in (None, NullValue)
        }

    def _name(self, endpoint: MatterEndpoint) -> str:
        if (server_info := self._client.server_info) is not None and (
            device := dr.async_get(self._hass).async_get_device_by_identifier(
                get_node_device_identifier(server_info, endpoint.node.node_id),
                self._entry_id,
            )
        ):
            return device.name_by_user or device.name or str(endpoint.node.node_id)
        return f"Matter node {endpoint.node.node_id}"

    def _endpoint(self, router: ManagedBorderRouter) -> MatterEndpoint:
        key = router.key
        if (
            endpoint := self._endpoints(unprovisioned=True).get(key)
            if isinstance(key, tuple)
            else None
        ) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="thread_router_unavailable"
            )
        return endpoint

    @override
    async def async_get_routers(
        self, *, unreadable_raises: bool = False
    ) -> list[ManagedBorderRouter]:
        """Return the routers, from what they reported last.

        With unreadable_raises, each is listed for the network its active
        dataset names, read live: what it reported may lag a move, and another
        controller may have provisioned one that reported none. A router whose
        diagnostics report no network is asked for its dataset too, all of
        them side by side; one that does not answer in time is left out, or
        with unreadable_raises counts as one that cannot be read, as does one
        of an unavailable node that reported a network.
        """
        endpoints = self._endpoints(unprovisioned=unreadable_raises)
        networks = await asyncio.gather(
            *(
                self._async_network(endpoint, unreadable_raises)
                for endpoint in endpoints.values()
            ),
            return_exceptions=True,
        )
        routers: list[ManagedBorderRouter] = []
        unread: list[str] = []
        for (key, endpoint), extended_pan_id in zip(
            endpoints.items(), networks, strict=True
        ):
            if isinstance(extended_pan_id, HomeAssistantError):
                unread.append(str(extended_pan_id))
                continue
            if isinstance(extended_pan_id, BaseException):
                raise extended_pan_id
            if extended_pan_id is None:
                continue
            border_agent_id: bytes | None = endpoint.get_attribute_value(
                None, clusters.ThreadBorderRouterManagement.Attributes.BorderAgentID
            )
            routers.append(
                ManagedBorderRouter(
                    key=key,
                    extended_pan_id=extended_pan_id,
                    name=self._name(endpoint),
                    integration=DOMAIN,
                    border_agent_id=border_agent_id.hex()
                    if isinstance(border_agent_id, bytes)
                    else None,
                    takes_pending_dataset=_supports_pan_change(endpoint),
                )
            )
        if unreadable_raises:
            unread.extend(
                f"Matter node {node_id} unavailable"
                for node_id, _ in self._endpoints(available=False)
            )
        if unread:
            raise BorderRoutersUnread(routers, ", ".join(unread))
        return routers

    async def _async_network(
        self, endpoint: MatterEndpoint, unreadable_raises: bool
    ) -> str | None:
        try:
            async with asyncio.timeout(ROUTER_READ_TIMEOUT):
                return await _async_running_network(
                    self._client, endpoint, live=unreadable_raises
                )
        except (HomeAssistantError, TimeoutError) as err:
            if unreadable_raises:
                raise HomeAssistantError(
                    f"Matter node {endpoint.node.node_id} not read: {err}"
                ) from err
            LOGGER.debug("Skipping Matter node %s: %s", endpoint.node.node_id, err)
            return None

    @override
    async def async_get_active_dataset(
        self, router: ManagedBorderRouter
    ) -> bytes | None:
        """Read the active dataset from the router."""
        try:
            dataset = await async_read_dataset(self._client, self._endpoint(router))
        except (MatterError, MatterClientException, ValueError) as err:
            raise dataset_read_failed(self._endpoint(router), err) from err
        return dataset or None

    @override
    async def async_has_pending_dataset(self, router: ManagedBorderRouter) -> bool:
        """Return whether the router says it holds a pending dataset."""
        try:
            _, pending = await async_read_dataset_timestamps(
                self._client, self._endpoint(router)
            )
        except (MatterError, MatterClientException) as err:
            raise dataset_read_failed(self._endpoint(router), err) from err
        return pending not in (None, NullValue)

    @override
    async def async_set_pending_dataset(
        self,
        router: ManagedBorderRouter,
        dataset: bytes,
        check: Callable[[], Awaitable[None]],
    ) -> None:
        """Write the pending dataset."""
        await async_set_pending_dataset(
            self._hass, self._client, self._endpoint(router), dataset, check
        )

    @override
    async def async_write_in_flight(
        self, router: ManagedBorderRouter, err: HomeAssistantError
    ) -> bool:
        """Return whether a failed write got as far as the router.

        Refusals here come before the write, as does a failed read before it;
        a failed command may have been taken with its answer lost.
        """
        return not isinstance(err, _NotSent) and isinstance(
            err.__cause__, (MatterError, MatterClientException)
        )


async def async_ensure_thread_setup(hass: HomeAssistant) -> None:
    """Set up the Thread integration unless it has a config entry already."""
    if hass.config_entries.async_entries(THREAD_DOMAIN):
        return
    await hass.config_entries.flow.async_init(
        THREAD_DOMAIN, context={"source": SOURCE_IMPORT}
    )


async def async_store_dataset(
    hass: HomeAssistant,
    endpoint: MatterEndpoint,
    dataset: bytes,
    *,
    preferred: bool = True,
) -> DatasetAddResult:
    """Add a border router's dataset to the store and set Thread up.

    With `preferred`, the router becomes the network's preferred border agent
    if the network has none yet.
    """
    pair = _border_agent(endpoint) if preferred else {}
    try:
        result = await async_add_dataset(hass, DOMAIN, dataset.hex(), **pair)
    except HomeAssistantError as err:
        LOGGER.debug(
            "Thread dataset from node %s endpoint %s not stored",
            endpoint.node.node_id,
            endpoint.endpoint_id,
            exc_info=True,
        )
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="thread_dataset_unusable"
        ) from err
    # Stored first: the caller's checks hold only until here.
    await async_ensure_thread_setup(hass)

    LOGGER.debug(
        "Imported Thread dataset from node %s endpoint %s",
        endpoint.node.node_id,
        endpoint.endpoint_id,
    )
    return result


def _border_agent(endpoint: MatterEndpoint) -> dict[str, str]:
    """Return the router's border agent ID and extended address, or neither."""
    border_agent_id: bytes | None = endpoint.get_attribute_value(
        None, clusters.ThreadBorderRouterManagement.Attributes.BorderAgentID
    )
    # The store takes both or neither.
    if border_agent_id and (ext_address := _uint64_hex(get_extended_address(endpoint))):
        return {
            "preferred_border_agent_id": border_agent_id.hex(),
            "preferred_extended_address": ext_address,
        }
    return {}


@dataclass
class _Router:
    """Bookkeeping for one border router endpoint."""

    unsubscribe: Callable[[], None]
    # (active dataset timestamp, extended address, extended PAN ID) last read from
    state: tuple[Any, Any, str | None] | None = None
    # Extended PAN ID of the network its own import stored, gone by while it
    # reports none
    imported_network: str | None = None
    reading: bool = False
    read_again: bool = False
    failures: int = 0
    cancel_retry: Callable[[], None] | None = None

    def cancel_pending_retry(self) -> None:
        """Drop a retry that has not fired yet."""
        if self.cancel_retry:
            self.cancel_retry()
            self.cancel_retry = None

    def release(self) -> None:
        """Stop listening and drop a pending retry."""
        self.unsubscribe()
        self.cancel_pending_retry()


class ThreadDatasetImporter:
    """Import border routers' datasets on request and follow the networks imported.

    A router is read when an administrator imports it, and again whenever it
    reports a new active dataset timestamp, extended address or extended PAN ID
    while its network is one the store holds from such an import. A router that
    reports no extended PAN ID goes by the network its own import stored,
    until the integration is reloaded. A follow read only updates the dataset
    of a network imported here: it adds no network and sets no preferred
    border agent. A failed read is tried again a few times, then every 15
    minutes.
    """

    def __init__(
        self, hass: HomeAssistant, matter_client: MatterClient, entry: MatterConfigEntry
    ) -> None:
        """Initialize the importer."""
        self.hass = hass
        self.matter_client = matter_client
        self.entry = entry
        self._routers: dict[tuple[int, int], _Router] = {}

    @callback
    def async_setup(self) -> None:
        """Track the border routers of all nodes, now and as they come and go."""
        subscribe = self.matter_client.subscribe_events
        for event, handler in (
            (EventType.NODE_ADDED, self._node_event),
            (EventType.NODE_UPDATED, self._node_event),
            (EventType.ENDPOINT_ADDED, self._endpoint_added),
            (EventType.ENDPOINT_REMOVED, self._endpoint_removed),
            (EventType.NODE_REMOVED, self._node_removed),
        ):
            self.entry.async_on_unload(subscribe(callback=handler, event_filter=event))
        self.entry.async_on_unload(self._release_all)
        for node in self.matter_client.get_nodes():
            self._schedule(node)

    async def async_import(self, endpoint: MatterEndpoint) -> None:
        """Import a border router's dataset now."""
        key = (endpoint.node.node_id, endpoint.endpoint_id)
        router = self._routers.get(key)
        state = _state_of(endpoint)
        try:
            dataset = await async_read_dataset(self.matter_client, endpoint)
        except (MatterError, MatterClientException) as err:
            # The websocket error carries the translated message only.
            LOGGER.debug("Could not read the Thread dataset of %s: %r", key, err)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="thread_dataset_read_failed",
            ) from err
        except ValueError as err:
            LOGGER.debug("Unusable Thread dataset from %s: %r", key, err)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="thread_dataset_unusable"
            ) from err
        if not dataset:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="thread_network_missing"
            )
        # A router that changed meanwhile may have answered for another network.
        moved = _state_of(endpoint)[1:] != state[1:]
        result = await async_store_dataset(
            self.hass, endpoint, dataset, preferred=not moved
        )
        # An endpoint removed and added again during the read starts afresh.
        if router is not None and self._routers.get(key) is router:
            # The read started from `state`; a change since then is read now.
            router.imported_network = dataset_extended_pan_id(dataset)
            router.state = state
            router.failures = 0
            router.cancel_pending_retry()
            self._schedule(endpoint.node, only=key)
        if result is DatasetAddResult.DISCARDED:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="thread_dataset_not_newer"
            )

    @callback
    def _node_event(self, event: EventType, node: MatterNode) -> None:
        self._schedule(node)

    @callback
    def _endpoint_added(self, event: EventType, data: dict[str, int]) -> None:
        try:
            node = self.matter_client.get_node(data["node_id"])
        except NodeNotExists:
            return
        self._schedule(node)

    @callback
    def _endpoint_removed(self, event: EventType, data: dict[str, int]) -> None:
        if router := self._routers.pop((data["node_id"], data["endpoint_id"]), None):
            router.release()

    @callback
    def _node_removed(self, event: EventType, node_id: int) -> None:
        for key in [key for key in self._routers if key[0] == node_id]:
            self._routers.pop(key).release()

    @callback
    def _release_all(self) -> None:
        while self._routers:
            self._routers.popitem()[1].release()

    @callback
    def _schedule(
        self,
        node: MatterNode,
        *,
        only: tuple[int, int] | None = None,
        retrying: bool = False,
    ) -> None:
        """Read the border routers of a node whose dataset may have changed.

        `only` limits this to one endpoint. `retrying`, for its retry timer,
        reads it although nothing changed and keeps its count of attempts.
        """
        if not node.available:
            return
        for endpoint in get_border_router_endpoints(node):
            key = (node.node_id, endpoint.endpoint_id)
            if only not in (None, key):
                continue
            if (router := self._routers.get(key)) is None:
                router = self._routers[key] = _Router(
                    self._subscribe(node.node_id, endpoint)
                )
            state = _state_of(endpoint)
            if router.state == state and not retrying:
                continue
            router.state = state
            if router.reading:
                # The read in flight may answer with the dataset just replaced.
                router.read_again = True
                continue
            router.cancel_pending_retry()
            if not retrying:
                router.failures = 0
            router.reading = True
            router.read_again = False
            self.entry.async_create_background_task(
                self.hass,
                self._read(key, router, endpoint),
                name=f"matter_thread_dataset_{key[0]}_{key[1]}",
            )

    async def _read(
        self, key: tuple[int, int], router: _Router, endpoint: MatterEndpoint
    ) -> None:
        """Read a border router's dataset into the store if it follows its network."""
        retry_delay: int | None = None
        try:
            if await self._async_followed(router, endpoint):
                identity = _state_of(endpoint)[1:]
                dataset = await async_read_dataset(self.matter_client, endpoint)
                # Dropped once the router went away; one that changed is not paired.
                if dataset and self._routers.get(key) is router:
                    pair = (
                        _border_agent(endpoint)
                        if _state_of(endpoint)[1:] == identity
                        else {}
                    )
                    await async_update_dataset(self.hass, DOMAIN, dataset.hex(), **pair)
            else:
                # Not followed; the next event looks the network up again.
                router.state = None
        except (MatterError, MatterClientException) as err:
            # Left to the retry timer: an unchanged update keeps its attempts.
            router.failures += 1
            if router.failures < THREAD_DATASET_READ_ATTEMPTS:
                retry_delay = THREAD_DATASET_RETRY_DELAY
            else:
                retry_delay = THREAD_DATASET_SLOW_RETRY_DELAY
            if router.failures == THREAD_DATASET_READ_ATTEMPTS:
                LOGGER.warning(
                    "Could not read the Thread dataset of node %s endpoint %s,"
                    " trying again every %s minutes: %s",
                    *key,
                    THREAD_DATASET_SLOW_RETRY_DELAY // 60,
                    err,
                )
            else:
                LOGGER.debug(
                    "Reading the Thread dataset of node %s endpoint %s failed,"
                    " trying again: %s",
                    *key,
                    err,
                )
        except (HomeAssistantError, ValueError) as err:
            # An unusable response or dataset; the next change reads again.
            router.state = None
            router.failures = 0
            LOGGER.warning(
                "Could not import the Thread dataset of node %s endpoint %s: %s",
                *key,
                err,
            )
        except Exception:  # noqa: BLE001
            # The next event reads again.
            router.state = None
            router.failures = 0
            LOGGER.exception(
                "Unexpected error reading the Thread dataset of node %s endpoint %s",
                *key,
            )
        else:
            router.failures = 0
        finally:
            router.reading = False
        if self._routers.get(key) is not router:
            return
        if router.read_again:
            router.read_again = False
            router.state = None
            try:
                node = self.matter_client.get_node(key[0])
            except NodeNotExists:
                return
            self._schedule(node, only=key)
        elif retry_delay is not None:

            @callback
            def _retry(_now: datetime) -> None:
                router.cancel_retry = None
                try:
                    node = self.matter_client.get_node(key[0])
                except NodeNotExists:
                    return
                if not node.available:
                    # Read once the node is back.
                    router.state = None
                    return
                self._schedule(node, only=key, retrying=True)

            router.cancel_retry = async_call_later(self.hass, retry_delay, _retry)

    async def _async_followed(self, router: _Router, endpoint: MatterEndpoint) -> bool:
        """Return whether the router's network is one imported here."""
        network = get_extended_pan_id(endpoint) or router.imported_network
        if network is None:
            return False
        return await async_get_dataset_source(self.hass, network) == DOMAIN

    def _subscribe(self, node_id: int, endpoint: MatterEndpoint) -> Callable[[], None]:
        """Schedule a read when the router's dataset timestamp, address or network changes."""
        key = (node_id, endpoint.endpoint_id)

        def updated_callback(event: EventType, data: Any) -> None:
            try:
                node = self.matter_client.get_node(node_id)
            except NodeNotExists:
                return
            self._schedule(node, only=key)

        unsubscribes = [
            self.matter_client.subscribe_events(
                callback=updated_callback,
                event_filter=EventType.ATTRIBUTE_UPDATED,
                node_filter=node_id,
                attr_path_filter=path,
            )
            for path in get_dataset_attribute_paths(endpoint)
        ]

        def unsubscribe() -> None:
            for unsubscribe_path in unsubscribes:
                unsubscribe_path()

        return unsubscribe


def _state_of(endpoint: MatterEndpoint) -> tuple[Any, Any, str | None]:
    """Return what a read of this router depends on."""
    return (
        get_active_dataset_timestamp(endpoint),
        get_extended_address(endpoint),
        get_extended_pan_id(endpoint),
    )
