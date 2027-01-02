"""Thread datasets of Matter border routers.

A router with the Thread Border Router Management cluster hands its active
dataset to a fabric member with the Manage privilege. An administrator imports
it through matter/import_thread_dataset; the stored dataset of a network
imported that way is kept in step with its border routers. The thread
integration manages the networks of the border routers registered with it.
"""

from base64 import b64decode
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, override

from chip.clusters import Objects as clusters
from chip.clusters.Types import NullValue
from matter_server.client.exceptions import MatterClientException
from matter_server.common.errors import MatterError, NodeNotExists
from matter_server.common.helpers.util import create_attribute_path
from matter_server.common.models import EventType

from homeassistant.components.thread import (
    DOMAIN as THREAD_DOMAIN,
    BorderRouterFeature,
    DatasetAddResult,
    ThreadBorderRouter,
    async_add_dataset,
    async_follow_pending_dataset,
    async_get_dataset_source,
    async_register_border_router,
    async_update_dataset,
    dataset_extended_pan_id,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

from .const import BORDER_ROUTER_DEVICE_TYPES, DOMAIN, LOGGER

if TYPE_CHECKING:
    from matter_server.client import MatterClient
    from matter_server.client.models.node import MatterEndpoint, MatterNode

    from .helpers import MatterConfigEntry

THREAD_DATASET_RETRY_DELAY = 30  # seconds
THREAD_DATASET_READ_ATTEMPTS = 3
# Once the quick attempts are used up
THREAD_DATASET_SLOW_RETRY_DELAY = 900  # seconds
# Covers writing a dataset and completing
FAIL_SAFE_EXPIRY = 120  # seconds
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
    matter_client: MatterClient, endpoint: MatterEndpoint, *, pending: bool = False
) -> bytes:
    """Read the active or pending dataset from a border router; empty when it has none."""
    commands = clusters.ThreadBorderRouterManagement.Commands
    response: Any = await matter_client.send_device_command(
        node_id=endpoint.node.node_id,
        endpoint_id=endpoint.endpoint_id,
        command=(
            commands.GetPendingDatasetRequest()
            if pending
            else commands.GetActiveDatasetRequest()
        ),
    )
    return _dataset_from_response(response)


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
) -> None:
    """Add a border router's dataset to the store and set Thread up.

    With `preferred`, the router becomes the network's preferred border agent
    if the network has none yet.
    """
    pair = _border_agent(endpoint, dataset) if preferred else {}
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
    if result is DatasetAddResult.DISCARDED:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="thread_dataset_not_newer"
        )
    # Stored first: the caller's checks hold only until here.
    await async_ensure_thread_setup(hass)

    LOGGER.debug(
        "Imported Thread dataset from node %s endpoint %s",
        endpoint.node.node_id,
        endpoint.endpoint_id,
    )


def _border_agent(endpoint: MatterEndpoint, dataset: bytes) -> dict[str, str]:
    """Return the router's border agent ID and extended address, or neither.

    Neither if it reports another network than the one of the dataset.
    """
    if get_extended_pan_id(endpoint) not in (None, dataset_extended_pan_id(dataset)):
        return {}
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


class MatterBorderRouter(ThreadBorderRouter):
    """A border router with the Thread Border Router Management cluster."""

    def __init__(
        self,
        matter_client: MatterClient,
        node_id: int,
        endpoint_id: int,
        network_set: Callable[[bytes], None],
    ) -> None:
        """Initialize the border router.

        network_set is called with the dataset of a network it was given.
        """
        self._client = matter_client
        self._node_id = node_id
        self._endpoint_id = endpoint_id
        self._network_set = network_set

    @property
    def _endpoint(self) -> MatterEndpoint:
        """Return the endpoint of the border router."""
        with suppress(NodeNotExists):
            node = self._client.get_node(self._node_id)
            if node.available and (endpoint := node.endpoints.get(self._endpoint_id)):
                return endpoint
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="thread_border_router_unavailable",
        )

    def _supports_pan_change(self) -> bool:
        """Return if the border router takes a pending dataset."""
        feature_map = self._endpoint.get_attribute_value(
            None, clusters.ThreadBorderRouterManagement.Attributes.FeatureMap
        )
        return bool(
            (feature_map or 0)
            & clusters.ThreadBorderRouterManagement.Bitmaps.Feature.kPANChange
        )

    async def _async_read_dataset(self, *, pending: bool = False) -> bytes | None:
        """Read a dataset, None if the border router has none."""
        try:
            dataset = await async_read_dataset(
                self._client, self._endpoint, pending=pending
            )
        except (MatterError, MatterClientException, ValueError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="thread_dataset_read_failed"
            ) from err
        return dataset or None

    async def _async_send(self, endpoint_id: int, command: Any) -> None:
        """Send a command which changes the border router."""
        timeout = TIMED_REQUEST_TIMEOUT_MS if command.must_use_timed_invoke else None
        try:
            response = await self._client.send_device_command(
                node_id=self._endpoint.node.node_id,
                endpoint_id=endpoint_id,
                command=command,
                timed_request_timeout_ms=timeout,
            )
        except (MatterError, MatterClientException) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="thread_dataset_write_failed"
            ) from err
        # The fail-safe commands report an error in their response
        if isinstance(response, dict) and response.get("errorCode"):
            LOGGER.debug("%s failed: %s", type(command).__name__, response)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="thread_dataset_write_failed"
            )

    @override
    async def async_get_supported_features(self) -> BorderRouterFeature:
        features = BorderRouterFeature(0)
        if get_active_dataset_timestamp(self._endpoint) in (None, NullValue):
            features |= BorderRouterFeature.SET_ACTIVE_DATASET
        if self._supports_pan_change():
            features |= BorderRouterFeature.SET_PENDING_DATASET
        return features

    @override
    async def async_get_border_agent_id(self) -> bytes:
        border_agent_id: bytes | None = self._endpoint.get_attribute_value(
            None, clusters.ThreadBorderRouterManagement.Attributes.BorderAgentID
        )
        if not border_agent_id:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="thread_border_router_unavailable",
            )
        return border_agent_id

    @override
    async def async_get_extended_address(self) -> bytes | None:
        extended_address = _uint64_hex(get_extended_address(self._endpoint))
        return bytes.fromhex(extended_address) if extended_address else None

    @override
    async def async_get_active_dataset_tlvs(self) -> bytes | None:
        return await self._async_read_dataset()

    @override
    async def async_get_pending_dataset_tlvs(self) -> bytes | None:
        return await self._async_read_dataset(pending=True)

    @override
    async def async_set_pending_dataset_tlvs(self, dataset: bytes) -> None:
        if not self._supports_pan_change():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="thread_pending_dataset_unsupported",
            )
        if await self.async_get_pending_dataset_tlvs():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="thread_dataset_pending"
            )
        await self._async_send(
            self._endpoint_id,
            clusters.ThreadBorderRouterManagement.Commands.SetPendingDatasetRequest(
                pendingDataset=dataset
            ),
        )

    @override
    async def async_validate_active_dataset_tlvs(self, dataset: bytes) -> None:
        """Leave it to the border router, which tells only when it is written."""

    @override
    async def async_set_active_dataset_tlvs(self, dataset: bytes) -> None:
        commissioning = clusters.GeneralCommissioning.Commands
        await self._async_send(
            0, commissioning.ArmFailSafe(expiryLengthSeconds=FAIL_SAFE_EXPIRY)
        )
        try:
            await self._async_send(
                self._endpoint_id,
                clusters.ThreadBorderRouterManagement.Commands.SetActiveDatasetRequest(
                    activeDataset=dataset
                ),
            )
            await self._async_send(0, commissioning.CommissioningComplete())
        except HomeAssistantError:
            # Reverts the border router now, not when the fail-safe expires
            with suppress(HomeAssistantError):
                await self._async_send(
                    0, commissioning.ArmFailSafe(expiryLengthSeconds=0)
                )
            raise
        self._network_set(dataset)


@dataclass
class _Router:
    """Bookkeeping for one border router endpoint."""

    unsubscribe: Callable[[], None]
    # (active dataset timestamp, extended address, extended PAN ID) last read from
    state: tuple[Any, Any, str | None] | None = None
    # Extended PAN ID of the network its own import stored, or it was given, gone
    # by while it reports none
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
        await async_store_dataset(self.hass, endpoint, dataset, preferred=not moved)
        # An endpoint removed and added again during the read starts afresh.
        if router is not None and self._routers.get(key) is router:
            # The read started from `state`; a change since then is read now.
            router.imported_network = dataset_extended_pan_id(dataset)
            router.state = state
            router.failures = 0
            router.cancel_pending_retry()
            self._schedule(endpoint.node, only=key)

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
                        _border_agent(endpoint, dataset)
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
            retry_delay = (
                THREAD_DATASET_RETRY_DELAY
                if router.failures < THREAD_DATASET_READ_ATTEMPTS
                else THREAD_DATASET_SLOW_RETRY_DELAY
            )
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

    async def _async_follow_pending(self, border_router: MatterBorderRouter) -> None:
        """Follow a change which is under way: a restart ends the wait for it."""
        try:
            dataset = await border_router.async_get_pending_dataset_tlvs()
        except HomeAssistantError as err:
            LOGGER.debug("Failed to read a pending Thread dataset: %s", err)
        else:
            if dataset:
                async_follow_pending_dataset(self.hass, dataset)

    async def _async_followed(self, router: _Router, endpoint: MatterEndpoint) -> bool:
        """Return whether the router's network is one imported here."""
        network = get_extended_pan_id(endpoint) or router.imported_network
        if network is None:
            return False
        return await async_get_dataset_source(self.hass, network) == DOMAIN

    def _subscribe(self, node_id: int, endpoint: MatterEndpoint) -> Callable[[], None]:
        """Register the router, and read it again when its dataset or identity changes."""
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

        @callback
        def network_set(dataset: bytes) -> None:
            # Gone by while the router reports no network, as after an import
            if router := self._routers.get(key):
                router.imported_network = dataset_extended_pan_id(dataset)

        border_router = MatterBorderRouter(self.matter_client, *key, network_set)
        unsubscribes.append(
            async_register_border_router(self.hass, DOMAIN, border_router)
        )
        if endpoint.get_attribute_value(
            None,
            clusters.ThreadBorderRouterManagement.Attributes.PendingDatasetTimestamp,
        ) not in (None, NullValue):
            self.entry.async_create_background_task(
                self.hass,
                self._async_follow_pending(border_router),
                name=f"matter_thread_pending_dataset_{key[0]}_{key[1]}",
            )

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
