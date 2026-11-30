"""The thread websocket API."""

from typing import Any

import probatio

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from . import dataset_store, discovery, network_change


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Set up the sensor websocket API."""
    websocket_api.async_register_command(hass, ws_add_dataset)
    websocket_api.async_register_command(hass, ws_delete_dataset)
    websocket_api.async_register_command(hass, ws_discover_routers)
    websocket_api.async_register_command(hass, ws_get_dataset)
    websocket_api.async_register_command(hass, ws_list_datasets)
    websocket_api.async_register_command(hass, ws_list_managed_networks)
    websocket_api.async_register_command(hass, ws_merge_network)
    websocket_api.async_register_command(hass, ws_rotate_network_key)
    websocket_api.async_register_command(hass, ws_change_channel)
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
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(exc))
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
        probatio.Required("type"): "thread/list_managed_networks",
    }
)
@websocket_api.async_response
async def ws_list_managed_networks(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """List the networks Home Assistant manages a border router on."""
    routers = await network_change.async_list_managed_networks(hass)
    others = await network_change.async_other_border_routers(hass)
    connection.send_result(
        msg["id"],
        {
            "networks": [
                {
                    "extended_pan_id": router.extended_pan_id,
                    "border_router": {
                        "name": router.name,
                        "integration": router.integration,
                    },
                    "other_border_routers": others.get(router.extended_pan_id, []),
                }
                for router in routers
            ]
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/merge_network",
        probatio.Required("extended_pan_id"): str,
    }
)
@websocket_api.async_response
async def ws_merge_network(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Merge a network into the preferred one."""
    delay = await network_change.async_merge_network(hass, msg["extended_pan_id"])
    connection.send_result(msg["id"], {"delay": delay})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/rotate_network_key",
        probatio.Required("extended_pan_id"): str,
    }
)
@websocket_api.async_response
async def ws_rotate_network_key(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Give a network a new network key."""
    delay = await network_change.async_rotate_network_key(hass, msg["extended_pan_id"])
    connection.send_result(msg["id"], {"delay": delay})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "thread/change_channel",
        probatio.Required("extended_pan_id"): str,
        probatio.Required("channel"): probatio.All(int, probatio.Range(min=11, max=26)),
    }
)
@websocket_api.async_response
async def ws_change_channel(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Move a network to another channel."""
    delay = await network_change.async_change_channel(
        hass, msg["extended_pan_id"], msg["channel"]
    )
    connection.send_result(msg["id"], {"delay": delay})
