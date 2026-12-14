"""Handle websocket api for Matter."""

from collections.abc import Callable, Coroutine
from functools import wraps
from typing import Any, Concatenate

from chip.clusters.Types import NullValue
from matter_server.client.exceptions import ServerVersionTooOld
from matter_server.client.models.node import MatterEndpoint, MatterNode
from matter_server.common.errors import MatterError
from matter_server.common.helpers.util import dataclass_to_dict
from matter_server.common.models import EventType, NetworkTopology
import probatio

from homeassistant.components import websocket_api
from homeassistant.components.websocket_api import ERR_NOT_SUPPORTED, ActiveConnection
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .adapter import MatterAdapter
from .const import DOMAIN
from .helpers import (
    MissingNode,
    get_device_endpoints,
    get_matter,
    get_node_device_identifier,
    node_from_ha_device_id,
)
from .thread_border_router import (
    async_push_dataset,
    async_run_on_entry,
    get_active_dataset_timestamp,
    get_border_router_endpoints,
)
from .wifi_credentials import async_import_credentials, is_wifi_network_manager

ID = "id"
TYPE = "type"
DEVICE_ID = "device_id"


ERROR_NODE_NOT_FOUND = "node_not_found"

# minimum server schema version that provides network topology
TOPOLOGY_SCHEMA_VERSION = 13


@callback
def async_register_api(hass: HomeAssistant) -> None:
    """Register all of our api endpoints."""
    websocket_api.async_register_command(hass, websocket_commission)
    websocket_api.async_register_command(hass, websocket_commission_on_network)
    websocket_api.async_register_command(hass, websocket_set_thread_dataset)
    websocket_api.async_register_command(hass, websocket_set_wifi_credentials)
    websocket_api.async_register_command(hass, websocket_node_diagnostics)
    websocket_api.async_register_command(hass, websocket_ping_node)
    websocket_api.async_register_command(hass, websocket_open_commissioning_window)
    websocket_api.async_register_command(hass, websocket_remove_matter_fabric)
    websocket_api.async_register_command(hass, websocket_interview_node)
    websocket_api.async_register_command(hass, websocket_network_topology)
    websocket_api.async_register_command(hass, websocket_subscribe_network_topology)
    websocket_api.async_register_command(hass, websocket_network_capabilities)
    websocket_api.async_register_command(hass, websocket_import_thread_dataset)
    websocket_api.async_register_command(hass, websocket_import_wifi_credentials)
    websocket_api.async_register_command(hass, websocket_adopt_thread_network)


def async_get_node(
    func: Callable[
        [HomeAssistant, ActiveConnection, dict[str, Any], MatterAdapter, MatterNode],
        Coroutine[Any, Any, None],
    ],
) -> Callable[
    [HomeAssistant, ActiveConnection, dict[str, Any], MatterAdapter],
    Coroutine[Any, Any, None],
]:
    """Decorate async function to get node."""

    @wraps(func)
    async def async_get_node_func(
        hass: HomeAssistant,
        connection: ActiveConnection,
        msg: dict[str, Any],
        matter: MatterAdapter,
    ) -> None:
        """Provide user specific data and store to function."""
        node = node_from_ha_device_id(hass, msg[DEVICE_ID])
        if not node:
            raise MissingNode(
                f"Could not resolve Matter node from device id {msg[DEVICE_ID]}"
            )
        await func(hass, connection, msg, matter, node)

    return async_get_node_func


def async_get_matter_adapter(
    func: Callable[
        [HomeAssistant, ActiveConnection, dict[str, Any], MatterAdapter],
        Coroutine[Any, Any, None],
    ],
) -> Callable[
    [HomeAssistant, ActiveConnection, dict[str, Any]], Coroutine[Any, Any, None]
]:
    """Decorate function to get the MatterAdapter."""

    @wraps(func)
    async def _get_matter(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Provide the Matter client to the function."""
        matter = get_matter(hass)

        await func(hass, connection, msg, matter)

    return _get_matter


def async_handle_failed_command[**_P](
    func: Callable[
        Concatenate[HomeAssistant, ActiveConnection, dict[str, Any], _P],
        Coroutine[Any, Any, None],
    ],
) -> Callable[
    Concatenate[HomeAssistant, ActiveConnection, dict[str, Any], _P],
    Coroutine[Any, Any, None],
]:
    """Decorate function to handle MatterError and send relevant error."""

    @wraps(func)
    async def async_handle_failed_command_func(
        hass: HomeAssistant,
        connection: ActiveConnection,
        msg: dict[str, Any],
        *args: _P.args,
        **kwargs: _P.kwargs,
    ) -> None:
        """Handle MatterError within function and send relevant error."""
        try:
            await func(hass, connection, msg, *args, **kwargs)
        except MatterError as err:
            connection.send_error(msg[ID], str(err.error_code), err.args[0])
        except MissingNode as err:
            connection.send_error(msg[ID], ERROR_NODE_NOT_FOUND, err.args[0])
        except ServerVersionTooOld as err:
            connection.send_error(msg[ID], ERR_NOT_SUPPORTED, err.args[0])

    return async_handle_failed_command_func


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/commission",
        probatio.Required("code"): str,
        probatio.Optional("network_only"): bool,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
async def websocket_commission(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
) -> None:
    """Add a device to the network and commission the device."""
    await matter.matter_client.commission_with_code(
        msg["code"], network_only=msg.get("network_only", True)
    )
    connection.send_result(msg[ID])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/commission_on_network",
        probatio.Required("pin"): int,
        probatio.Optional("ip_addr"): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
async def websocket_commission_on_network(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
) -> None:
    """Commission a device already on the network."""
    await matter.matter_client.commission_on_network(
        msg["pin"], ip_addr=msg.get("ip_addr")
    )
    connection.send_result(msg[ID])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/set_thread",
        probatio.Required("thread_operation_dataset"): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
async def websocket_set_thread_dataset(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
) -> None:
    """Set thread dataset."""
    await matter.matter_client.set_thread_operational_dataset(
        msg["thread_operation_dataset"]
    )
    connection.send_result(msg[ID])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/set_wifi_credentials",
        probatio.Required("network_name"): str,
        probatio.Required("password"): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
async def websocket_set_wifi_credentials(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
) -> None:
    """Set WiFi credentials for a device."""
    await matter.matter_client.set_wifi_credentials(
        ssid=msg["network_name"], credentials=msg["password"]
    )
    connection.send_result(msg[ID])


@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/node_diagnostics",
        probatio.Required(DEVICE_ID): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
@async_get_node
async def websocket_node_diagnostics(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
    node: MatterNode,
) -> None:
    """Gather diagnostics for the given node."""
    result = await matter.matter_client.node_diagnostics(node_id=node.node_id)
    connection.send_result(msg[ID], dataclass_to_dict(result))


@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/ping_node",
        probatio.Required(DEVICE_ID): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
@async_get_node
async def websocket_ping_node(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
    node: MatterNode,
) -> None:
    """Ping node on the currently known IP address(es)."""
    result = await matter.matter_client.ping_node(node_id=node.node_id)
    connection.send_result(msg[ID], result)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/open_commissioning_window",
        probatio.Required(DEVICE_ID): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
@async_get_node
async def websocket_open_commissioning_window(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
    node: MatterNode,
) -> None:
    """Open a commissioning window to commission a device to another."""
    result = await matter.matter_client.open_commissioning_window(node_id=node.node_id)
    connection.send_result(msg[ID], dataclass_to_dict(result))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/remove_matter_fabric",
        probatio.Required(DEVICE_ID): str,
        probatio.Required("fabric_index"): int,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
@async_get_node
async def websocket_remove_matter_fabric(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
    node: MatterNode,
) -> None:
    """Remove Matter fabric from a device."""
    await matter.matter_client.remove_matter_fabric(
        node_id=node.node_id, fabric_index=msg["fabric_index"]
    )
    connection.send_result(msg[ID])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/interview_node",
        probatio.Required(DEVICE_ID): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
@async_get_node
async def websocket_interview_node(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
    node: MatterNode,
) -> None:
    """Interview a node."""
    await matter.matter_client.interview_node(node_id=node.node_id)
    connection.send_result(msg[ID])


@callback
def _topology_supported(
    connection: ActiveConnection, msg: dict[str, Any], matter: MatterAdapter
) -> bool:
    """Check if the server supports network topology, send an error if not."""
    server_info = matter.matter_client.server_info
    if server_info is None or server_info.schema_version < TOPOLOGY_SCHEMA_VERSION:
        connection.send_error(
            msg[ID],
            ERR_NOT_SUPPORTED,
            "The Matter server does not support network topology "
            f"(requires schema version {TOPOLOGY_SCHEMA_VERSION}).",
        )
        return False
    return True


@callback
def _serialize_topology(
    hass: HomeAssistant, matter: MatterAdapter, topology: NetworkTopology
) -> dict[str, Any]:
    """Serialize a topology snapshot, annotating nodes with HA device ids."""
    server_info = matter.matter_client.server_info
    dev_reg = dr.async_get(hass)
    result: dict[str, Any] = dataclass_to_dict(topology)
    for node in result["nodes"]:
        device = None
        if (node_id := node.get("node_id")) is not None and server_info is not None:
            device = dev_reg.async_get_device_by_identifier(
                get_node_device_identifier(server_info, node_id),
                matter.config_entry.entry_id,
            )
        node["ha_device_id"] = device.id if device else None
    return result


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/network_topology",
        probatio.Optional("refresh", default=False): bool,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
async def websocket_network_topology(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
) -> None:
    """Get the network topology graph."""
    if not _topology_supported(connection, msg, matter):
        return
    topology = await matter.matter_client.get_network_topology(refresh=msg["refresh"])
    connection.send_result(msg[ID], _serialize_topology(hass, matter, topology))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/subscribe_network_topology",
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
async def websocket_subscribe_network_topology(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
) -> None:
    """Subscribe to network topology updates."""
    if not _topology_supported(connection, msg, matter):
        return

    initial_sent = False
    # updates are full snapshots, so only the newest buffered one matters
    buffered: NetworkTopology | None = None

    @callback
    def forward_topology(event: EventType, topology: NetworkTopology) -> None:
        nonlocal buffered
        if not initial_sent:
            buffered = topology
            return
        connection.send_message(
            websocket_api.event_message(
                msg[ID], _serialize_topology(hass, matter, topology)
            )
        )

    # subscribe before the fetch: the fetch opts this client in server-side,
    # and an update may arrive before the command result does
    unsubscribe = matter.matter_client.subscribe_events(
        callback=forward_topology,
        event_filter=EventType.NETWORK_TOPOLOGY_UPDATED,
    )
    try:
        topology = await matter.matter_client.get_network_topology()
    except Exception:
        unsubscribe()
        raise
    connection.subscriptions[msg[ID]] = unsubscribe
    connection.send_result(msg[ID])
    connection.send_message(
        websocket_api.event_message(
            msg[ID], _serialize_topology(hass, matter, topology)
        )
    )
    if buffered is not None:
        connection.send_message(
            websocket_api.event_message(
                msg[ID], _serialize_topology(hass, matter, buffered)
            )
        )
    initial_sent = True


def _border_routers(
    node: MatterNode, endpoints: list[MatterEndpoint]
) -> list[MatterEndpoint]:
    """Return the Thread border router endpoints among those of a device."""
    return [
        endpoint
        for endpoint in get_border_router_endpoints(node)
        if endpoint in endpoints
    ]


def _border_router(hass: HomeAssistant, ha_device_id: str) -> MatterEndpoint:
    """Return the Thread border router endpoint a device stands for."""
    routers = _border_routers(*get_device_endpoints(hass, ha_device_id))
    if len(routers) != 1:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="not_a_border_router"
        )
    return routers[0]


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/network_capabilities",
        probatio.Required(DEVICE_ID): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
async def websocket_network_capabilities(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
) -> None:
    """Return which of the network commands apply to a device, for the frontend.

    A border router is imported from while it reports a network, and
    adopted while it reports none.
    """
    node, endpoints = get_device_endpoints(hass, msg[DEVICE_ID])
    routers = _border_routers(node, endpoints)
    has_network = len(routers) == 1 and get_active_dataset_timestamp(
        routers[0]
    ) not in (None, NullValue)
    connection.send_result(
        msg[ID],
        {
            "import_thread_dataset": has_network,
            "adopt_thread_network": len(routers) == 1 and not has_network,
            "import_wifi_credentials": len(_wifi_network_managers(endpoints)) == 1,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/import_thread_dataset",
        probatio.Required(DEVICE_ID): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
async def websocket_import_thread_dataset(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
) -> None:
    """Import the Thread dataset of a border router into the Thread dataset store.

    For administrators only: the dataset holds the network key.
    """
    endpoint = _border_router(hass, msg[DEVICE_ID])
    await matter.config_entry.runtime_data.thread_datasets.async_import(endpoint)
    connection.send_result(msg[ID])


def _wifi_network_managers(endpoints: list[MatterEndpoint]) -> list[MatterEndpoint]:
    """Return the Wi-Fi network manager endpoints among those of a device."""
    return [endpoint for endpoint in endpoints if is_wifi_network_manager(endpoint)]


def _wifi_network_manager(hass: HomeAssistant, ha_device_id: str) -> MatterEndpoint:
    """Return the Wi-Fi network manager endpoint a device stands for."""
    managers = _wifi_network_managers(get_device_endpoints(hass, ha_device_id)[1])
    if len(managers) != 1:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="not_a_wifi_network_manager"
        )
    return managers[0]


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/import_wifi_credentials",
        probatio.Required(DEVICE_ID): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
async def websocket_import_wifi_credentials(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
) -> None:
    """Hand the Wi-Fi credentials of a network manager to the Matter server.

    For administrators only, like matter/set_wifi_credentials: they replace
    the server's.
    """
    endpoint = _wifi_network_manager(hass, msg[DEVICE_ID])
    await async_import_credentials(matter.matter_client, endpoint)
    connection.send_result(msg[ID])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "matter/adopt_thread_network",
        probatio.Required(DEVICE_ID): str,
    }
)
@websocket_api.async_response
@async_handle_failed_command
@async_get_matter_adapter
async def websocket_adopt_thread_network(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    matter: MatterAdapter,
) -> None:
    """Adopt a border router without a Thread network into the preferred one.

    A router with a network is left alone: it would take its whole network
    along. matter.push_thread_dataset moves one.
    """
    endpoint = _border_router(hass, msg[DEVICE_ID])
    await async_run_on_entry(
        hass,
        matter.config_entry,
        async_push_dataset(hass, matter.matter_client, endpoint, None, adopt_only=True),
        f"matter_adopt_thread_network_{endpoint.node.node_id}",
    )
    connection.send_result(msg[ID])
