"""Test the thread websocket API."""

import asyncio
from typing import Any, cast
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.typing import WebSocketGenerator
from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType
from zeroconf.asyncio import AsyncServiceInfo

from homeassistant.components.thread import (
    BorderRouterFeature,
    ThreadBorderRouter,
    async_get_dataset_changes,
    async_register_border_router,
    dataset_store,
    discovery,
)
from homeassistant.components.thread.const import DOMAIN
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from . import (
    DATASET_1,
    DATASET_1_LARGER_TIMESTAMP,
    DATASET_1_NO_EXTPANID,
    DATASET_2,
    DATASET_3,
    ROUTER_DISCOVERY_GOOGLE_1,
    ROUTER_DISCOVERY_HASS,
    TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    TEST_BORDER_AGENT_ID,
    TEST_BORDER_AGENT_ID_2,
)

NEW_EXTENDED_ADDRESS = bytes.fromhex("AEEB2F594B570BC0")
OTHER_BORDER_AGENT_ID = bytes.fromhex("230C6A1AC57F6F4BE262ACF32E5EF52E")
OTHER_EXTENDED_ADDRESS = bytes.fromhex("AEEB2F594B570BC1")


def _mock_border_router(**overrides: Any) -> AsyncMock:
    """Return a border router which reads fine unless overridden."""
    border_router = AsyncMock(spec=ThreadBorderRouter)
    border_router.async_get_border_agent_id.return_value = TEST_BORDER_AGENT_ID
    border_router.async_get_extended_address.return_value = (
        TEST_BORDER_AGENT_EXTENDED_ADDRESS
    )
    border_router.async_get_active_dataset_tlvs.return_value = bytes.fromhex(DATASET_1)
    border_router.async_get_supported_features.return_value = (
        BorderRouterFeature.SET_ACTIVE_DATASET | BorderRouterFeature.RESET
    )
    border_router.configure_mock(**overrides)
    return border_router


async def test_add_dataset(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we can add a dataset."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json(
        {"id": 1, "type": "thread/add_dataset_tlv", "source": "test", "tlv": DATASET_1}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"result": "stored"}

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    dataset = next(iter(store.datasets.values()))
    assert dataset.source == "test"
    assert dataset.tlv == DATASET_1


async def test_add_dataset_discarded(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a dataset the store discards is reported as discarded, not stored.

    The command still succeeds -- existing callers treat any error as a
    failed transfer -- but the payload says the dataset was discarded.
    """
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    await dataset_store.async_add_dataset(hass, "test", DATASET_1_LARGER_TIMESTAMP)

    client = await hass_ws_client(hass)

    await client.send_json(
        {"id": 1, "type": "thread/add_dataset_tlv", "source": "test", "tlv": DATASET_1}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"result": "discarded"}

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert next(iter(store.datasets.values())).tlv == DATASET_1_LARGER_TIMESTAMP


async def test_add_invalid_dataset(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test adding an invalid dataset."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json(
        {"id": 1, "type": "thread/add_dataset_tlv", "source": "test", "tlv": "DEADBEEF"}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "invalid_format",
        "message": "expected 173 bytes for tag 222, got 2",
    }


async def test_add_dataset_without_extended_pan_id(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a dataset the store refuses is reported with its translation."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 1,
            "type": "thread/add_dataset_tlv",
            "source": "test",
            "tlv": DATASET_1_NO_EXTPANID,
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "home_assistant_error",
        "message": "Invalid dataset",
        "translation_domain": "thread",
        "translation_key": "invalid_dataset",
        "translation_placeholders": None,
    }


async def test_delete_dataset(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we can delete a dataset."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "thread/add_dataset_tlv", "source": "test", "tlv": DATASET_1}
    )
    msg = await client.receive_json()
    assert msg["success"]

    await client.send_json_auto_id(
        {"type": "thread/add_dataset_tlv", "source": "test", "tlv": DATASET_2}
    )
    msg = await client.receive_json()
    assert msg["success"]

    await client.send_json_auto_id({"type": "thread/list_datasets"})
    msg = await client.receive_json()
    assert msg["success"]
    datasets = msg["result"]["datasets"]

    # Set the first dataset as preferred
    await client.send_json_auto_id(
        {
            "type": "thread/set_preferred_dataset",
            "dataset_id": datasets[0]["dataset_id"],
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    # Try deleting the preferred dataset
    await client.send_json_auto_id(
        {"type": "thread/delete_dataset", "dataset_id": datasets[0]["dataset_id"]}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "not_allowed",
        "message": "attempt to remove preferred dataset",
    }

    # Try deleting a non preferred dataset
    await client.send_json_auto_id(
        {"type": "thread/delete_dataset", "dataset_id": datasets[1]["dataset_id"]}
    )
    msg = await client.receive_json()
    assert msg["success"]

    # Try deleting the same dataset again
    await client.send_json_auto_id(
        {"type": "thread/delete_dataset", "dataset_id": datasets[1]["dataset_id"]}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "not_found",
        "message": f"'{datasets[1]['dataset_id']}'",
    }


async def test_list_get_dataset(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test list and get datasets."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json({"id": 1, "type": "thread/list_datasets"})
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"datasets": []}

    datasets = [
        {"source": "Google", "tlv": DATASET_1},
        {"source": "Multipan", "tlv": DATASET_2},
        {"source": "🎅", "tlv": DATASET_3},
    ]
    for dataset in datasets:
        await dataset_store.async_add_dataset(hass, dataset["source"], dataset["tlv"])

    store = await dataset_store.async_get_store(hass)
    dataset_id = list(store.datasets.values())[0].id
    store.preferred_dataset = dataset_id

    for dataset in store.datasets.values():
        if dataset.source == "Google":
            dataset_1 = dataset
        if dataset.source == "Multipan":
            dataset_2 = dataset
        if dataset.source == "🎅":
            dataset_3 = dataset

    await client.send_json({"id": 2, "type": "thread/list_datasets"})
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "datasets": [
            {
                "channel": 15,
                "created": dataset_1.created.isoformat(),
                "dataset_id": dataset_1.id,
                "extended_pan_id": "1111111122222222",
                "network_name": "OpenThreadDemo",
                "pan_id": "1234",
                "preferred": True,
                "preferred_border_agent_id": None,
                "preferred_extended_address": None,
                "source": "Google",
            },
            {
                "channel": 15,
                "created": dataset_2.created.isoformat(),
                "dataset_id": dataset_2.id,
                "extended_pan_id": "1111111122222233",
                "network_name": "HomeAssistant!",
                "pan_id": "1234",
                "preferred": False,
                "preferred_border_agent_id": None,
                "preferred_extended_address": None,
                "source": "Multipan",
            },
            {
                "channel": 15,
                "created": dataset_3.created.isoformat(),
                "dataset_id": dataset_3.id,
                "extended_pan_id": "1111111122222244",
                "network_name": "~🐣🐥🐤~",
                "pan_id": "1234",
                "preferred": False,
                "preferred_border_agent_id": None,
                "preferred_extended_address": None,
                "source": "🎅",
            },
        ]
    }

    await client.send_json(
        {"id": 3, "type": "thread/get_dataset_tlv", "dataset_id": dataset_2.id}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"tlv": dataset_2.tlv}

    await client.send_json(
        {"id": 4, "type": "thread/get_dataset_tlv", "dataset_id": "blah"}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {"code": "not_found", "message": "unknown dataset"}


async def test_set_preferred_border_agent(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test setting the preferred border agent ID."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "thread/add_dataset_tlv", "source": "test", "tlv": DATASET_1}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"result": "stored"}

    await client.send_json_auto_id({"type": "thread/list_datasets"})
    msg = await client.receive_json()
    assert msg["success"]
    datasets = msg["result"]["datasets"]
    dataset_id = datasets[0]["dataset_id"]
    assert datasets[0]["preferred_border_agent_id"] is None
    assert datasets[0]["preferred_extended_address"] is None

    await client.send_json_auto_id(
        {
            "type": "thread/set_preferred_border_agent",
            "dataset_id": dataset_id,
            "border_agent_id": "blah",
            "extended_address": "bleh",
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    await client.send_json_auto_id({"type": "thread/list_datasets"})
    msg = await client.receive_json()
    assert msg["success"]
    datasets = msg["result"]["datasets"]
    assert datasets[0]["preferred_border_agent_id"] == "blah"
    assert datasets[0]["preferred_extended_address"] == "bleh"


async def test_set_preferred_dataset(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we set a dataset as default."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    datasets = [
        {"source": "Google", "tlv": DATASET_1},
        {"source": "Multipan", "tlv": DATASET_2},
        {"source": "🎅", "tlv": DATASET_3},
    ]
    for dataset in datasets:
        await dataset_store.async_add_dataset(hass, dataset["source"], dataset["tlv"])

    store = await dataset_store.async_get_store(hass)

    for dataset in store.datasets.values():
        if dataset.source == "🎅":
            dataset_3 = dataset

    client = await hass_ws_client(hass)

    await client.send_json(
        {"id": 1, "type": "thread/set_preferred_dataset", "dataset_id": dataset_3.id}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    store = await dataset_store.async_get_store(hass)
    assert store.preferred_dataset == dataset_3.id


async def test_set_preferred_dataset_wrong_id(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we set a dataset as default."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json(
        {"id": 1, "type": "thread/set_preferred_dataset", "dataset_id": "don_t_exist"}
    )
    msg = await client.receive_json()
    assert msg["error"]["code"] == "not_found"


async def test_discover_routers(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_async_zeroconf: MagicMock,
) -> None:
    """Test discovering thread routers."""
    mock_async_zeroconf.async_add_service_listener = AsyncMock()
    mock_async_zeroconf.async_remove_service_listener = AsyncMock()
    mock_async_zeroconf.async_get_service_info = AsyncMock()

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    # Subscribe
    await client.send_json({"id": 1, "type": "thread/discover_routers"})
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    mock_async_zeroconf.async_add_service_listener.assert_called_once_with(
        "_meshcop._udp.local.", ANY
    )
    listener: discovery.ThreadRouterDiscovery.ThreadServiceListener = (
        mock_async_zeroconf.async_add_service_listener.mock_calls[0][1][1]
    )

    # Discover a service
    mock_async_zeroconf.async_get_service_info.return_value = AsyncServiceInfo(
        **ROUTER_DISCOVERY_HASS
    )
    listener.add_service(
        None, ROUTER_DISCOVERY_HASS["type_"], ROUTER_DISCOVERY_HASS["name"]
    )
    msg = await client.receive_json()
    assert msg == {
        "event": {
            "data": {
                "instance_name": "HomeAssistant OpenThreadBorderRouter #0BBF",
                "addresses": ["192.168.0.115"],
                "border_agent_id": "230c6a1ac57f6f4be262acf32e5ef52c",
                "brand": "homeassistant",
                "extended_address": "aeeb2f594b570bbf",
                "extended_pan_id": "e60fc7c186212ce5",
                "model_name": "OpenThreadBorderRouter",
                "network_name": "OpenThread HC",
                "server": "core-silabs-multiprotocol.local.",
                "thread_version": "1.3.0",
                "unconfigured": None,
                "vendor_name": "HomeAssistant",
            },
            "key": "aeeb2f594b570bbf",
            "type": "router_discovered",
        },
        "id": 1,
        "type": "event",
    }

    # Discover another service - we don't care if zeroconf considers this an update
    mock_async_zeroconf.async_get_service_info.return_value = AsyncServiceInfo(
        **ROUTER_DISCOVERY_GOOGLE_1
    )
    listener.update_service(
        None, ROUTER_DISCOVERY_GOOGLE_1["type_"], ROUTER_DISCOVERY_GOOGLE_1["name"]
    )
    msg = await client.receive_json()
    assert msg == {
        "event": {
            "data": {
                "addresses": ["192.168.0.124"],
                "border_agent_id": "bc3740c3e963aa8735bebecd7cc503c7",
                "brand": "google",
                "extended_address": "f6a99b425a67abed",
                "extended_pan_id": "9e75e256f61409a3",
                "instance_name": "Google-Nest-Hub-#ABED",
                "model_name": "Google Nest Hub",
                "network_name": "NEST-PAN-E1AF",
                "server": "2d99f293-cd8e-2770-8dd2-6675de9fa000.local.",
                "thread_version": "1.3.0",
                "unconfigured": None,
                "vendor_name": "Google Inc.",
            },
            "key": "f6a99b425a67abed",
            "type": "router_discovered",
        },
        "id": 1,
        "type": "event",
    }

    # Remove a service
    listener.remove_service(
        None, ROUTER_DISCOVERY_HASS["type_"], ROUTER_DISCOVERY_HASS["name"]
    )
    msg = await client.receive_json()
    assert msg == {
        "event": {"key": "aeeb2f594b570bbf", "type": "router_removed"},
        "id": 1,
        "type": "event",
    }

    # Unsubscribe
    await client.send_json({"id": 2, "type": "unsubscribe_events", "subscription": 1})
    response = await client.receive_json()
    assert response["success"]

    mock_async_zeroconf.async_remove_service_listener.assert_called_once_with(listener)


BORDER_ROUTER_INFO = {
    "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
    "can_reset": True,
    "can_set_active_dataset": True,
    "can_set_pending_dataset": False,
    "channel": 15,
    "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    "extended_pan_id": "1111111122222222",
    "source": "test",
}


async def _list_border_routers(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> list[dict[str, Any]]:
    """Return the border routers the websocket command lists."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "thread/list_border_routers"})
    msg = await client.receive_json()
    assert msg["success"]
    return msg["result"]["border_routers"]


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        pytest.param({}, BORDER_ROUTER_INFO, id="dataset"),
        pytest.param(
            {"async_get_active_dataset_tlvs.return_value": None},
            BORDER_ROUTER_INFO | {"channel": None, "extended_pan_id": None},
            id="no_dataset",
        ),
        pytest.param(
            {"async_get_extended_address.return_value": None},
            BORDER_ROUTER_INFO | {"extended_address": None},
            id="no_extended_address",
        ),
    ],
)
async def test_list_border_routers(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    overrides: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Test listing the border routers integrations registered."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert await _list_border_routers(hass, hass_ws_client) == []

    unregister = async_register_border_router(
        hass, "test", _mock_border_router(**overrides)
    )
    assert await _list_border_routers(hass, hass_ws_client) == [expected]

    unregister()
    assert await _list_border_routers(hass, hass_ws_client) == []


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param(
            {"async_get_border_agent_id.side_effect": HomeAssistantError("Boom")},
            id="read_fails",
        ),
        pytest.param(
            {"async_get_active_dataset_tlvs.return_value": b"\x00\xff"},
            id="invalid_dataset",
        ),
    ],
)
async def test_list_border_routers_unreadable(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    overrides: dict[str, Any],
) -> None:
    """Test a border router which can't be read is left out."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    async_register_border_router(hass, "broken", _mock_border_router(**overrides))
    async_register_border_router(hass, "test", _mock_border_router())

    assert await _list_border_routers(hass, hass_ws_client) == [BORDER_ROUTER_INFO]
    assert "Failed to read a broken border router" in caplog.text


async def test_create_network(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a border router forms a new network, which is stored."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router(
        **{
            "async_get_active_dataset_tlvs.side_effect": [
                None,
                bytes.fromhex(DATASET_1),
            ]
        }
    )
    async_register_border_router(hass, "test", border_router)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "thread/create_network",
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            "channel": 20,
            "reset": True,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]

    border_router.async_reset.assert_awaited_once()
    border_router.async_set_active_dataset_tlvs.assert_awaited_once()
    dataset = tlv_parser.parse_tlv(
        border_router.async_set_active_dataset_tlvs.await_args.args[0].hex()
    )
    assert cast(tlv_parser.Channel, dataset[MeshcopTLVType.CHANNEL]).channel == 20
    pan_id = str(dataset[MeshcopTLVType.PANID])
    assert str(dataset[MeshcopTLVType.NETWORKNAME]) == f"ha-thread-{pan_id}"

    # The dataset the border router reports afterwards is the one stored
    store = await dataset_store.async_get_store(hass)
    assert [
        (
            entry.source,
            entry.tlv,
            entry.preferred_border_agent_id,
            entry.preferred_extended_address,
        )
        for entry in store.datasets.values()
    ] == [
        (
            "test",
            DATASET_1.lower(),
            TEST_BORDER_AGENT_ID.hex(),
            TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        )
    ]


async def test_create_network_defaults(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a new network is on channel 15 and the router is not reset by default."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router(
        **{
            "async_get_active_dataset_tlvs.side_effect": [
                None,
                bytes.fromhex(DATASET_1),
            ]
        }
    )
    async_register_border_router(hass, "test", border_router)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "thread/create_network", "border_agent_id": TEST_BORDER_AGENT_ID.hex()}
    )
    msg = await client.receive_json()
    assert msg["success"]

    border_router.async_reset.assert_not_awaited()
    dataset = tlv_parser.parse_tlv(
        border_router.async_set_active_dataset_tlvs.await_args.args[0].hex()
    )
    assert cast(tlv_parser.Channel, dataset[MeshcopTLVType.CHANNEL]).channel == 15


async def test_create_network_goes_on_while_stopping(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a border router gets its network even if the command is cancelled.

    A stop which doesn't wait any longer cancels the command, here between the
    reset and the write.
    """
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    resetting = asyncio.Event()
    release = asyncio.Event()

    async def async_reset() -> None:
        resetting.set()
        await release.wait()

    border_router = _mock_border_router(
        **{
            "async_get_active_dataset_tlvs.side_effect": [
                None,
                bytes.fromhex(DATASET_1),
            ],
            "async_reset.side_effect": async_reset,
        }
    )
    async_register_border_router(hass, "test", border_router)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "thread/create_network",
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            "reset": True,
        }
    )
    await resetting.wait()

    async def async_finish_reset(event: Event) -> None:
        border_router.async_set_active_dataset_tlvs.assert_not_awaited()
        release.set()
        async with async_get_dataset_changes(hass).lock:
            pass

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_finish_reset)
    with (
        patch("homeassistant.core.STOPPING_STAGE_SHUTDOWN_TIMEOUT", 0),
        patch(
            "homeassistant.components.thread.dataset_store.BORDER_AGENT_DISCOVERY_TIMEOUT",
            0,
        ),
    ):
        await hass.async_stop(force=True)

    border_router.async_set_active_dataset_tlvs.assert_awaited_once()


async def test_create_network_no_dataset_afterwards(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test nothing is stored if the border router reports no dataset afterwards."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    async_register_border_router(
        hass,
        "test",
        _mock_border_router(**{"async_get_active_dataset_tlvs.return_value": None}),
    )

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "thread/create_network", "border_agent_id": TEST_BORDER_AGENT_ID.hex()}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["translation_key"] == "border_router_has_no_dataset"

    store = await dataset_store.async_get_store(hass)
    assert not store.datasets


@pytest.mark.parametrize(
    ("options", "resets"),
    [
        pytest.param({}, 0, id="default"),
        pytest.param({"reset": True}, 1, id="reset"),
    ],
)
@pytest.mark.parametrize(
    "active_dataset",
    [pytest.param(None, id="no_dataset"), pytest.param(b"", id="empty_dataset")],
)
async def test_set_network(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    options: dict[str, bool],
    resets: int,
    active_dataset: bytes | None,
) -> None:
    """Test a border router without a network is given a stored dataset."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router(
        **{"async_get_active_dataset_tlvs.return_value": active_dataset}
    )
    async_register_border_router(hass, "test", border_router)
    await dataset_store.async_add_dataset(hass, "test", DATASET_2)
    store = await dataset_store.async_get_store(hass)
    dataset_id = next(iter(store.datasets))

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "thread/set_network",
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            "dataset_id": dataset_id,
        }
        | options
    )
    msg = await client.receive_json()
    assert msg["success"]

    assert border_router.async_reset.await_count == resets
    border_router.async_set_active_dataset_tlvs.assert_awaited_once_with(
        bytes.fromhex(DATASET_2)
    )


DATASET_REFUSED = HomeAssistantError(
    translation_domain=DOMAIN, translation_key="invalid_dataset"
)


@pytest.mark.parametrize(
    ("overrides", "reset", "translation_key"),
    [
        pytest.param({}, False, "border_router_has_dataset", id="has_network"),
        pytest.param(
            {"async_validate_active_dataset_tlvs.side_effect": DATASET_REFUSED},
            True,
            "invalid_dataset",
            id="dataset_refused",
        ),
    ],
)
async def test_create_network_not_set(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    overrides: dict[str, Any],
    reset: bool,
    translation_key: str,
) -> None:
    """Test a router keeps its network if it is not reset or refuses the dataset."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router(**overrides)
    async_register_border_router(hass, "test", border_router)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "thread/create_network",
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            "reset": reset,
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["translation_key"] == translation_key

    border_router.async_reset.assert_not_awaited()
    border_router.async_set_active_dataset_tlvs.assert_not_awaited()


@pytest.mark.parametrize(
    ("dataset", "overrides", "reset", "translation_key"),
    [
        pytest.param(
            DATASET_2, {}, False, "border_router_has_dataset", id="has_network"
        ),
        pytest.param(
            DATASET_2,
            {"async_validate_active_dataset_tlvs.side_effect": DATASET_REFUSED},
            True,
            "invalid_dataset",
            id="dataset_refused",
        ),
        pytest.param(
            # Only an active timestamp and an extended PAN ID
            "0E08000000000001000002081111111122222222",
            {"async_get_active_dataset_tlvs.return_value": None},
            True,
            "invalid_dataset",
            id="incomplete_dataset",
        ),
        pytest.param(
            DATASET_2.replace("000300000F", "000300001B"),
            {"async_get_active_dataset_tlvs.return_value": None},
            True,
            "invalid_dataset",
            id="unsupported_channel",
        ),
    ],
)
async def test_set_network_not_set(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    dataset: str,
    overrides: dict[str, Any],
    reset: bool,
    translation_key: str,
) -> None:
    """Test a router keeps its network if it is not reset or can't run the dataset."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router(**overrides)
    async_register_border_router(hass, "test", border_router)
    await dataset_store.async_add_dataset(hass, "test", dataset)
    store = await dataset_store.async_get_store(hass)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "thread/set_network",
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            "dataset_id": next(iter(store.datasets)),
            "reset": reset,
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["translation_key"] == translation_key

    border_router.async_reset.assert_not_awaited()
    border_router.async_set_active_dataset_tlvs.assert_not_awaited()


@pytest.mark.parametrize(
    ("stored_border_agent", "preferred_border_agent"),
    [
        pytest.param(
            (None, None),
            (TEST_BORDER_AGENT_ID_2.hex(), NEW_EXTENDED_ADDRESS.hex()),
            id="not_set",
        ),
        pytest.param(
            (TEST_BORDER_AGENT_ID.hex(), TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex()),
            (TEST_BORDER_AGENT_ID_2.hex(), NEW_EXTENDED_ADDRESS.hex()),
            id="this_router",
        ),
        pytest.param(
            (OTHER_BORDER_AGENT_ID.hex(), OTHER_EXTENDED_ADDRESS.hex()),
            (OTHER_BORDER_AGENT_ID.hex(), OTHER_EXTENDED_ADDRESS.hex()),
            id="other_router",
        ),
    ],
)
async def test_set_network_preferred_border_agent(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    stored_border_agent: tuple[str | None, str | None],
    preferred_border_agent: tuple[str, str],
) -> None:
    """Test the store follows the identity a router has after a reset."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router(
        **{
            "async_get_active_dataset_tlvs.return_value": None,
            # Read to find the router, before the reset and after it
            "async_get_border_agent_id.side_effect": [
                TEST_BORDER_AGENT_ID,
                TEST_BORDER_AGENT_ID,
                TEST_BORDER_AGENT_ID_2,
            ],
            "async_get_extended_address.return_value": NEW_EXTENDED_ADDRESS,
        }
    )
    async_register_border_router(hass, "test", border_router)
    await dataset_store.async_add_dataset(
        hass,
        "test",
        DATASET_2,
        preferred_border_agent_id=stored_border_agent[0],
        preferred_extended_address=stored_border_agent[1],
    )
    store = await dataset_store.async_get_store(hass)
    dataset_id = next(iter(store.datasets))

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "thread/set_network",
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            "dataset_id": dataset_id,
            "reset": True,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]

    entry = store.datasets[dataset_id]
    assert (
        entry.preferred_border_agent_id,
        entry.preferred_extended_address,
    ) == preferred_border_agent


async def test_set_network_dataset_deleted(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a dataset which is deleted while the router is set up."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    await dataset_store.async_add_dataset(hass, "test", DATASET_2)
    store = await dataset_store.async_get_store(hass)
    dataset_id = next(iter(store.datasets))
    border_router = _mock_border_router(
        **{
            "async_get_active_dataset_tlvs.return_value": None,
            "async_set_active_dataset_tlvs.side_effect": (
                lambda dataset: store.async_delete(dataset_id)
            ),
        }
    )
    async_register_border_router(hass, "test", border_router)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "thread/set_network",
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            "dataset_id": dataset_id,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]

    assert not store.datasets


async def test_set_network_unknown_dataset(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a dataset which is not stored is refused."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router()
    async_register_border_router(hass, "test", border_router)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "thread/set_network",
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            "dataset_id": "unknown",
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["translation_key"] == "unknown_dataset"
    border_router.async_set_active_dataset_tlvs.assert_not_awaited()


async def test_set_channel(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a channel change goes to the border router as a pending dataset."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router()
    async_register_border_router(hass, "test", border_router)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "thread/set_channel",
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            "channel": 20,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"delay": 300}

    pending = tlv_parser.parse_tlv(
        border_router.async_set_pending_dataset_tlvs.await_args.args[0].hex()
    )
    assert cast(tlv_parser.Channel, pending[MeshcopTLVType.CHANNEL]).channel == 20
    assert MeshcopTLVType.PENDINGTIMESTAMP in pending


async def test_merge_network(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a network is merged into the one of a stored dataset."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router()
    async_register_border_router(hass, "test", border_router)
    await dataset_store.async_add_dataset(hass, "test", DATASET_2)
    store = await dataset_store.async_get_store(hass)
    client = await hass_ws_client(hass)
    command = {
        "type": "thread/merge_network",
        "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
    }

    await client.send_json_auto_id(command | {"dataset_id": "unknown"})
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["translation_key"] == "unknown_dataset"
    border_router.async_set_pending_dataset_tlvs.assert_not_awaited()

    await client.send_json_auto_id(command | {"dataset_id": next(iter(store.datasets))})
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"delay": 28800}

    pending = tlv_parser.parse_tlv(
        border_router.async_set_pending_dataset_tlvs.await_args.args[0].hex()
    )
    dataset = tlv_parser.parse_tlv(DATASET_2)
    assert pending[MeshcopTLVType.EXTPANID] == dataset[MeshcopTLVType.EXTPANID]


async def test_rotate_network_key(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a network is given a new network key."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router()
    async_register_border_router(hass, "test", border_router)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "thread/rotate_network_key",
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"delay": 28800}

    pending = tlv_parser.parse_tlv(
        border_router.async_set_pending_dataset_tlvs.await_args.args[0].hex()
    )
    dataset = tlv_parser.parse_tlv(DATASET_1)
    assert pending[MeshcopTLVType.EXTPANID] == dataset[MeshcopTLVType.EXTPANID]
    assert pending[MeshcopTLVType.NETWORKKEY] != dataset[MeshcopTLVType.NETWORKKEY]


@pytest.mark.parametrize(
    "command",
    [
        pytest.param({"type": "thread/create_network"}, id="create_network"),
        pytest.param(
            {"type": "thread/set_network", "dataset_id": "unknown"}, id="set_network"
        ),
        pytest.param({"type": "thread/set_channel", "channel": 20}, id="set_channel"),
        pytest.param(
            {"type": "thread/merge_network", "dataset_id": "unknown"},
            id="merge_network",
        ),
        pytest.param({"type": "thread/rotate_network_key"}, id="rotate_network_key"),
    ],
)
@pytest.mark.parametrize(
    ("border_agent_id", "error"),
    [
        pytest.param(
            TEST_BORDER_AGENT_ID_2.hex(),
            {
                "code": "home_assistant_error",
                "translation_key": "border_router_not_found",
            },
            id="not_registered",
        ),
        pytest.param("not hex", {"code": "invalid_format"}, id="invalid_id"),
    ],
)
async def test_write_commands_unknown_border_router(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    command: dict[str, Any],
    border_agent_id: str,
    error: dict[str, str],
) -> None:
    """Test the commands refuse a border router which is not registered."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    border_router = _mock_border_router()
    # A router which can't be read is passed over
    async_register_border_router(
        hass,
        "broken",
        _mock_border_router(
            **{"async_get_border_agent_id.side_effect": HomeAssistantError("Boom")}
        ),
    )
    async_register_border_router(hass, "test", border_router)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(command | {"border_agent_id": border_agent_id})
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == msg["error"] | error
    border_router.async_set_active_dataset_tlvs.assert_not_awaited()
    border_router.async_set_pending_dataset_tlvs.assert_not_awaited()
