"""Thread border router backend of the Matter integration."""

from base64 import b64decode
from contextlib import suppress
from typing import TYPE_CHECKING, Any, override

from chip.clusters import Objects as clusters
from chip.clusters.Types import NullValue
from matter_server.client.exceptions import MatterClientException
from matter_server.common.errors import MatterError, NodeNotExists
from matter_server.common.models import EventType

from homeassistant.components.thread import (
    BorderRouterFeature,
    ThreadBorderRouter,
    async_register_border_router,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN, LOGGER

if TYPE_CHECKING:
    from matter_server.client import MatterClient
    from matter_server.client.models.node import MatterEndpoint, MatterNode

    from .helpers import MatterConfigEntry

# Covers writing a dataset and completing
FAIL_SAFE_EXPIRY = 120  # seconds
TIMED_REQUEST_TIMEOUT_MS = 10000


@callback
def async_setup_border_routers(
    hass: HomeAssistant, matter_client: MatterClient, entry: MatterConfigEntry
) -> None:
    """Register the border routers of all nodes, now and as they come and go."""
    registered: dict[tuple[int, int], CALLBACK_TYPE] = {}

    @callback
    def register(node: MatterNode) -> None:
        for endpoint_id, endpoint in node.endpoints.items():
            key = (node.node_id, endpoint_id)
            if key not in registered and endpoint.has_cluster(
                clusters.ThreadBorderRouterManagement
            ):
                registered[key] = async_register_border_router(
                    hass, DOMAIN, MatterBorderRouter(matter_client, *key)
                )

    @callback
    def node_changed(_event: EventType, node: MatterNode) -> None:
        register(node)

    @callback
    def endpoint_added(_event: EventType, data: dict[str, int]) -> None:
        with suppress(NodeNotExists):
            register(matter_client.get_node(data["node_id"]))

    @callback
    def endpoint_removed(_event: EventType, data: dict[str, int]) -> None:
        if unregister := registered.pop((data["node_id"], data["endpoint_id"]), None):
            unregister()

    @callback
    def node_removed(_event: EventType, node_id: int) -> None:
        for key in [key for key in registered if key[0] == node_id]:
            registered.pop(key)()

    @callback
    def unregister_all() -> None:
        while registered:
            registered.popitem()[1]()

    for event, handler in (
        (EventType.NODE_ADDED, node_changed),
        (EventType.NODE_UPDATED, node_changed),
        (EventType.NODE_REMOVED, node_removed),
        (EventType.ENDPOINT_ADDED, endpoint_added),
        (EventType.ENDPOINT_REMOVED, endpoint_removed),
    ):
        entry.async_on_unload(
            matter_client.subscribe_events(callback=handler, event_filter=event)
        )
    entry.async_on_unload(unregister_all)
    for node in matter_client.get_nodes():
        register(node)


class MatterBorderRouter(ThreadBorderRouter):
    """A border router with the Thread Border Router Management cluster."""

    def __init__(
        self, matter_client: MatterClient, node_id: int, endpoint_id: int
    ) -> None:
        """Initialize the border router."""
        self._client = matter_client
        self._node_id = node_id
        self._endpoint_id = endpoint_id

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

    async def _async_read_dataset(self, command: Any) -> bytes | None:
        """Read a dataset, None if the border router has none."""
        try:
            response: Any = await self._client.send_device_command(
                node_id=self._endpoint.node.node_id,
                endpoint_id=self._endpoint_id,
                command=command,
            )
            return b64decode(response["dataset"], validate=True) or None
        except (
            MatterError,
            MatterClientException,
            # A response without a readable dataset
            KeyError,
            TypeError,
            ValueError,
        ) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="thread_dataset_read_failed"
            ) from err

    async def _async_send(self, endpoint_id: int, command: Any) -> None:
        """Send a command which changes the border router."""
        timeout = TIMED_REQUEST_TIMEOUT_MS if command.must_use_timed_invoke else None
        try:
            response: Any = await self._client.send_device_command(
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
        if self._endpoint.get_attribute_value(
            None,
            clusters.ThreadBorderRouterManagement.Attributes.ActiveDatasetTimestamp,
        ) in (None, NullValue):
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
        extended_address = self._endpoint.get_attribute_value(
            None, clusters.ThreadNetworkDiagnostics.Attributes.ExtAddress
        )
        # Not every border router has the cluster, and it is null without a network
        if not isinstance(extended_address, int) or not 0 <= extended_address < 1 << 64:
            return None
        return extended_address.to_bytes(8, "big")

    @override
    async def async_get_active_dataset_tlvs(self) -> bytes | None:
        return await self._async_read_dataset(
            clusters.ThreadBorderRouterManagement.Commands.GetActiveDatasetRequest()
        )

    @override
    async def async_set_pending_dataset_tlvs(self, dataset: bytes) -> None:
        commands = clusters.ThreadBorderRouterManagement.Commands
        if not self._supports_pan_change():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="thread_pending_dataset_unsupported",
            )
        if await self._async_read_dataset(commands.GetPendingDatasetRequest()):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="thread_dataset_pending"
            )
        await self._async_send(
            self._endpoint_id, commands.SetPendingDatasetRequest(pendingDataset=dataset)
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
