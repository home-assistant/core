"""The thread websocket API."""

import asyncio
import logging
from typing import Any, cast

import probatio
from python_otbr_api import PENDING_DATASET_DELAY_TIMER, tlv_parser
from python_otbr_api.tlv_parser import DELAY_TIMER_EXTENDED, MeshcopTLVType, TLVError

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from . import dataset_store, discovery
from .border_router import (
    BorderRouterFeature,
    ThreadBorderRouter,
    async_change_channel,
    async_create_network,
    async_get_border_router,
    async_get_border_routers,
    async_merge_network,
    async_rotate_network_key,
    async_set_network,
)
from .const import DEFAULT_CHANNEL, MAX_CHANNEL, MIN_CHANNEL

BORDER_AGENT_ID_SCHEMA = probatio.All(str, bytes.fromhex)
CHANNEL_SCHEMA = probatio.All(int, probatio.Range(min=MIN_CHANNEL, max=MAX_CHANNEL))

_LOGGER = logging.getLogger(__name__)


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Set up the sensor websocket API."""
    websocket_api.async_register_command(hass, ws_add_dataset)
    websocket_api.async_register_command(hass, ws_create_network)
    websocket_api.async_register_command(hass, ws_delete_dataset)
    websocket_api.async_register_command(hass, ws_discover_routers)
    websocket_api.async_register_command(hass, ws_get_dataset)
    websocket_api.async_register_command(hass, ws_list_border_routers)
    websocket_api.async_register_command(hass, ws_list_datasets)
    websocket_api.async_register_command(hass, ws_merge_network)
    websocket_api.async_register_command(hass, ws_rotate_network_key)
    websocket_api.async_register_command(hass, ws_set_channel)
    websocket_api.async_register_command(hass, ws_set_network)
    websocket_api.async_register_command(hass, ws_set_preferred_border_agent)
    websocket_api.async_register_command(hass, ws_set_preferred_dataset)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/add_dataset_tlv",
        probatio.Required("source"): str,
        probatio.Required("tlv"): str,
    }
)
@websocket_api.async_response
async def ws_add_dataset(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Add a thread dataset."""
    source = msg["source"]
    tlv = msg["tlv"]

    try:
        result = await dataset_store.async_add_dataset(hass, source, tlv)
    except HomeAssistantError as exc:
        if not isinstance(error := exc.__cause__, TLVError):
            raise
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(error))
        return

    # The outcome rides in the result payload rather than an error: existing
    # callers treat any error as a failed transfer, while a discarded dataset
    # means the store already holds this network's dataset in a same-or-newer
    # revision.
    connection.send_result(msg["id"], {"result": str(result)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/set_preferred_border_agent",
        probatio.Required("dataset_id"): str,
        probatio.Required("border_agent_id"): probatio.Any(str, None),
        probatio.Required("extended_address"): str,
    }
)
@websocket_api.async_response
async def ws_set_preferred_border_agent(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Set the preferred border agent's border agent ID and extended address."""
    dataset_id = msg["dataset_id"]
    border_agent_id = msg["border_agent_id"]
    extended_address = msg["extended_address"]
    store = await dataset_store.async_get_store(hass)
    store.async_set_preferred_border_agent(
        dataset_id, border_agent_id, extended_address
    )
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/set_preferred_dataset",
        probatio.Required("dataset_id"): str,
    }
)
@websocket_api.async_response
async def ws_set_preferred_dataset(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Add a thread dataset."""
    dataset_id = msg["dataset_id"]

    store = await dataset_store.async_get_store(hass)
    try:
        store.preferred_dataset = dataset_id
    except KeyError:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "unknown dataset")
        return

    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/delete_dataset",
        probatio.Required("dataset_id"): str,
    }
)
@websocket_api.async_response
async def ws_delete_dataset(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Delete a thread dataset."""
    dataset_id = msg["dataset_id"]

    store = await dataset_store.async_get_store(hass)
    try:
        store.async_delete(dataset_id)
    except KeyError as exc:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, str(exc))
        return
    except dataset_store.DatasetPreferredError as exc:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_ALLOWED, str(exc))
        return

    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/get_dataset_tlv",
        probatio.Required("dataset_id"): str,
    }
)
@websocket_api.async_response
async def ws_get_dataset(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Get a thread dataset in TLV format."""
    dataset_id = msg["dataset_id"]

    store = await dataset_store.async_get_store(hass)
    if not (dataset := store.async_get(dataset_id)):
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "unknown dataset")
        return

    connection.send_result(msg["id"], {"tlv": dataset.tlv})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/list_datasets",
    }
)
@websocket_api.async_response
async def ws_list_datasets(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Get a list of thread datasets."""

    store = await dataset_store.async_get_store(hass)
    preferred_dataset = store.preferred_dataset
    result = [
        {
            "channel": dataset.channel,
            "created": dataset.created,
            "dataset_id": dataset.id,
            "extended_pan_id": dataset.extended_pan_id,
            "network_name": dataset.network_name,
            "pan_id": dataset.pan_id,
            "preferred": dataset.id == preferred_dataset,
            "preferred_border_agent_id": dataset.preferred_border_agent_id,
            "preferred_extended_address": dataset.preferred_extended_address,
            "source": dataset.source,
        }
        for dataset in store.datasets.values()
    ]

    connection.send_result(msg["id"], {"datasets": result})


async def _async_border_router_info(
    domain: str, border_router: ThreadBorderRouter
) -> dict[str, Any] | None:
    """Return information about a border router, or None if it can't be read."""
    try:
        border_agent_id = await border_router.async_get_border_agent_id()
        extended_address = await border_router.async_get_extended_address()
        dataset_tlvs = await border_router.async_get_active_dataset_tlvs()
        dataset = tlv_parser.parse_tlv(dataset_tlvs.hex()) if dataset_tlvs else {}
        features = await border_router.async_get_supported_features()
    except (HomeAssistantError, TLVError) as err:
        _LOGGER.warning("Failed to read a %s border router: %s", domain, err)
        return None
    channel = cast(tlv_parser.Channel | None, dataset.get(MeshcopTLVType.CHANNEL))
    extended_pan_id = dataset.get(MeshcopTLVType.EXTPANID)
    return {
        "border_agent_id": border_agent_id.hex(),
        "can_reset": BorderRouterFeature.RESET in features,
        "can_set_active_dataset": BorderRouterFeature.SET_ACTIVE_DATASET in features,
        "can_set_pending_dataset": BorderRouterFeature.SET_PENDING_DATASET in features,
        "channel": channel.channel if channel else None,
        "extended_address": extended_address.hex() if extended_address else None,
        "extended_pan_id": extended_pan_id.data.hex() if extended_pan_id else None,
        "source": domain,
    }


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/list_border_routers",
    }
)
@websocket_api.async_response
async def ws_list_border_routers(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Get a list of the border routers Home Assistant manages."""
    # Read concurrently, an unreachable router only answers after its timeout
    infos = await asyncio.gather(
        *(
            _async_border_router_info(domain, border_router)
            for domain, border_router in async_get_border_routers(hass)
        )
    )
    connection.send_result(
        msg["id"], {"border_routers": [info for info in infos if info is not None]}
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/create_network",
        probatio.Required("border_agent_id"): BORDER_AGENT_ID_SCHEMA,
        probatio.Optional("channel", default=DEFAULT_CHANNEL): CHANNEL_SCHEMA,
        probatio.Optional("reset", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_create_network(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Make a border router form a new Thread network."""
    domain, border_router = await async_get_border_router(hass, msg["border_agent_id"])
    await async_create_network(
        hass, domain, border_router, channel=msg["channel"], reset=msg["reset"]
    )
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/set_network",
        probatio.Required("border_agent_id"): BORDER_AGENT_ID_SCHEMA,
        probatio.Required("dataset_id"): str,
        probatio.Optional("reset", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_set_network(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Make a border router run a stored dataset."""
    _, border_router = await async_get_border_router(hass, msg["border_agent_id"])
    await async_set_network(hass, border_router, msg["dataset_id"], reset=msg["reset"])
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/set_channel",
        probatio.Required("border_agent_id"): BORDER_AGENT_ID_SCHEMA,
        probatio.Required("channel"): CHANNEL_SCHEMA,
    }
)
@websocket_api.async_response
async def ws_set_channel(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Move the Thread network of a border router to another channel."""
    _, border_router = await async_get_border_router(hass, msg["border_agent_id"])
    await async_change_channel(
        hass, border_router, msg["channel"], PENDING_DATASET_DELAY_TIMER
    )
    connection.send_result(msg["id"], {"delay": PENDING_DATASET_DELAY_TIMER / 1000})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/discover_routers",
    }
)
@websocket_api.async_response
async def ws_discover_routers(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Discover Thread routers."""

    @callback
    def router_discovered(key: str, data: discovery.ThreadRouterDiscoveryData) -> None:
        """Forward router discovery or update to websocket."""

        connection.send_message(
            websocket_api.event_message(
                msg["id"],
                {
                    "type": "router_discovered",
                    "key": key,
                    "data": data,
                },
            )
        )

    @callback
    def router_removed(key: str) -> None:
        """Forward router removed to websocket."""

        connection.send_message(
            websocket_api.event_message(
                msg["id"],
                {
                    "type": "router_removed",
                    "key": key,
                },
            )
        )

    @callback
    def stop_discovery() -> None:
        """Stop discovery."""
        hass.async_create_task(thread_discovery.async_stop())

    # Start Thread router discovery
    thread_discovery = discovery.ThreadRouterDiscovery(
        hass, router_discovered, router_removed
    )
    await thread_discovery.async_start()
    connection.subscriptions[msg["id"]] = stop_discovery

    connection.send_message(websocket_api.result_message(msg["id"]))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/merge_network",
        probatio.Required("border_agent_id"): BORDER_AGENT_ID_SCHEMA,
        probatio.Required("dataset_id"): str,
    }
)
@websocket_api.async_response
async def ws_merge_network(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Merge the Thread network of a border router into a stored one."""
    _, border_router = await async_get_border_router(hass, msg["border_agent_id"])
    # A device which misses a new network key has to be commissioned again
    await async_merge_network(
        hass, border_router, msg["dataset_id"], DELAY_TIMER_EXTENDED
    )
    connection.send_result(msg["id"], {"delay": DELAY_TIMER_EXTENDED / 1000})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/rotate_network_key",
        probatio.Required("border_agent_id"): BORDER_AGENT_ID_SCHEMA,
    }
)
@websocket_api.async_response
async def ws_rotate_network_key(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Give the Thread network of a border router a new network key."""
    _, border_router = await async_get_border_router(hass, msg["border_agent_id"])
    await async_rotate_network_key(hass, border_router, DELAY_TIMER_EXTENDED)
    connection.send_result(msg["id"], {"delay": DELAY_TIMER_EXTENDED / 1000})
