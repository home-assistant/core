"""Test the Thread dataset import from Matter border routers."""

import asyncio
from base64 import b64encode
from typing import Any
from unittest.mock import MagicMock

from chip.clusters import Objects as clusters
from chip.clusters.Types import NullValue
from matter_server.client.models import device_types
from matter_server.common.models import EventType
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator
from python_otbr_api import tlv_parser

from homeassistant.components.thread import async_add_dataset, dataset_store
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .common import (
    set_node_attribute,
    setup_integration_with_node_fixture,
    trigger_subscription_callback,
)

from tests.components.thread import DATASET_1

pytestmark = pytest.mark.usefixtures(
    "short_border_agent_discovery_timeout", "mock_thread_discovery"
)


def _with_timestamp(dataset: str, seconds: int) -> bytes:
    """Return a dataset with its active timestamp replaced."""
    items = tlv_parser.parse_tlv(dataset)
    items[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=seconds
    )
    return bytes.fromhex(tlv_parser.encode_tlv(items))


# The fixture's border router is on DATASET_1's network.
DATASET_TLV = bytes.fromhex(DATASET_1)
DATASET_NEWER = _with_timestamp(DATASET_1, 2)
DATASET_NEWEST = _with_timestamp(DATASET_1, 3)
NETWORK = "1111111122222222"

BORDER_AGENT_ID = "0102030405060708090a0b0c0d0e0f10"
EXT_ADDRESS_HEX = "1122334455667788"


def _response(dataset: bytes) -> dict[str, str]:
    """Return a DatasetResponse as the client delivers it."""
    return {"dataset": b64encode(dataset).decode()}


def _dataset_reads(matter_client: MagicMock) -> int:
    """Return how often the active dataset was requested."""
    return sum(
        isinstance(
            call.kwargs.get("command"),
            clusters.ThreadBorderRouterManagement.Commands.GetActiveDatasetRequest,
        )
        for call in matter_client.send_device_command.call_args_list
    )


def _device_id(hass: HomeAssistant) -> str:
    """Return the device id of the only Matter node."""
    return next(
        device.id
        for device in dr.async_get(hass).devices
        if any(identifier[0] == "matter" for identifier in device.identifiers)
    )


async def _request_import(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> dict[str, Any]:
    """Ask to import the border router's dataset; return the answer."""
    await client.send_json_auto_id(
        {"type": "matter/import_thread_dataset", "device_id": _device_id(hass)}
    )
    return await client.receive_json()


async def _import(hass: HomeAssistant, client: MockHAClientWebSocket) -> None:
    """Import the border router's dataset."""
    response = await _request_import(hass, client)
    assert response["success"], response


async def _failed_import(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> dict[str, Any]:
    """Ask to import the border router's dataset; return why that failed."""
    response = await _request_import(hass, client)
    assert not response["success"]
    return response["error"]


async def _stored(hass: HomeAssistant) -> dataset_store.DatasetEntry | None:
    """Return the stored dataset of the router's network."""
    store = await dataset_store.async_get_store(hass)
    return next(
        (
            entry
            for entry in store.datasets.values()
            if entry.extended_pan_id == NETWORK
        ),
        None,
    )


@pytest.fixture(name="client")
async def client_fixture(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> MockHAClientWebSocket:
    """Return the websocket client of an administrator."""
    return await hass_ws_client(hass)


@pytest.fixture(name="dataset_response")
def dataset_response_fixture(matter_client: MagicMock) -> dict[str, str]:
    """Make GetActiveDatasetRequest return DATASET_1."""
    response = _response(DATASET_TLV)
    matter_client.send_device_command.return_value = response
    return response


@pytest.fixture(name="newer_response")
def newer_response_fixture(matter_client: MagicMock) -> dict[str, str]:
    """Make GetActiveDatasetRequest return a newer DATASET_1."""
    response = _response(DATASET_NEWER)
    matter_client.send_device_command.return_value = response
    return response


@pytest.fixture(name="known_network")
async def known_network_fixture(hass: HomeAssistant) -> None:
    """Have the store hold the router's network already, from another source."""
    await async_add_dataset(hass, "test", DATASET_1)


@pytest.fixture(name="imported_network")
async def imported_network_fixture(hass: HomeAssistant) -> None:
    """Have the store hold the router's network from an earlier import here."""
    await async_add_dataset(hass, "matter", DATASET_1)


@pytest.mark.usefixtures("dataset_response")
async def test_border_router_is_not_read_without_an_import(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A border router of an unknown network is left alone until the user imports it."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done()

    assert _dataset_reads(matter_client) == 0
    assert await _stored(hass) is None
    assert not hass.config_entries.async_entries("thread")


@pytest.mark.parametrize(
    "device_type",
    [
        device_types.NetworkInfrastructureManager.device_type,
        device_types.ThreadBorderRouter.device_type,
    ],
)
@pytest.mark.usefixtures("dataset_response")
async def test_import_from_both_border_router_device_types(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    device_type: int,
) -> None:
    """Both border router device types can be imported from."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/29/0": [{"0": device_type, "1": 1}]},
    )

    await _import(hass, client)

    assert await _stored(hass) is not None


async def test_no_import_without_a_border_router(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """A device without the TBRM cluster is not imported from."""
    await setup_integration_with_node_fixture(hass, "eve_contact_sensor", matter_client)

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "not_a_border_router"
    assert _dataset_reads(matter_client) == 0


@pytest.mark.parametrize(
    ("fixture", "attributes", "imports"),
    [
        pytest.param("thread_border_router", None, True, id="with network"),
        pytest.param(
            "thread_border_router",
            {"1/1106/4": NullValue},
            False,
            id="without network",
        ),
        pytest.param("eve_contact_sensor", None, False, id="no border router"),
    ],
)
async def test_network_capabilities(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    fixture: str,
    attributes: dict[str, Any] | None,
    imports: bool,
) -> None:
    """The frontend learns whether a device is a border router to import from."""
    await setup_integration_with_node_fixture(
        hass, fixture, matter_client, override_attributes=attributes
    )
    await client.send_json_auto_id(
        {"type": "matter/network_capabilities", "device_id": _device_id(hass)}
    )

    response = await client.receive_json()

    assert response["success"], response
    assert response["result"]["import_thread_dataset"] is imports


async def test_no_import_from_an_unknown_device(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """A device ID of no Matter node is refused."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await client.send_json_auto_id(
        {"type": "matter/import_thread_dataset", "device_id": "unknown"}
    )

    response = await client.receive_json()

    assert response["error"]["code"] == "node_not_found"
    assert _dataset_reads(matter_client) == 0


@pytest.mark.usefixtures("dataset_response")
async def test_import_reads_the_dataset(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """The import reads the dataset by command and adds it to the store."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    await _import(hass, client)

    assert _dataset_reads(matter_client) == 1
    entry = await _stored(hass)
    assert entry is not None
    assert entry.source == "matter"
    assert entry.tlv == DATASET_TLV.hex()
    assert entry.preferred_border_agent_id == BORDER_AGENT_ID
    assert entry.preferred_extended_address == EXT_ADDRESS_HEX


@pytest.mark.usefixtures("dataset_response")
async def test_only_an_administrator_imports_the_dataset(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """The dataset holds the network key, as Thread's admin-only API does."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    user_client = await hass_ws_client(hass, hass_read_only_access_token)

    error = await _failed_import(hass, user_client)
    assert error["code"] == "unauthorized"
    assert _dataset_reads(matter_client) == 0

    await _import(hass, client)
    assert _dataset_reads(matter_client) == 1


@pytest.mark.usefixtures("dataset_response")
async def test_the_first_import_sets_up_the_thread_integration(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """Thread is set up by the first import, once."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    assert "thread" not in hass.config.components

    await _import(hass, client)
    assert len(hass.config_entries.async_entries("thread")) == 1
    assert "thread" in hass.config.components

    await _import(hass, client)
    assert len(hass.config_entries.async_entries("thread")) == 1


@pytest.mark.usefixtures("dataset_response")
async def test_an_existing_thread_entry_is_left_alone(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """An import does not add a Thread entry next to one that exists."""
    MockConfigEntry(domain="thread").add_to_hass(hass)
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    await _import(hass, client)

    assert len(hass.config_entries.async_entries("thread")) == 1
    assert await _stored(hass) is not None


async def test_an_unprovisioned_router_cannot_be_imported(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """A router without a network answers with an empty dataset; the import fails."""
    matter_client.send_device_command.return_value = {"dataset": ""}
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "thread_network_missing"
    assert await _stored(hass) is None
    assert not hass.config_entries.async_entries("thread")


@pytest.mark.usefixtures("dataset_response")
async def test_an_imported_network_follows_its_router(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """After the import, a new active dataset timestamp is read; an unchanged one is not."""
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await _import(hass, client)
    assert _dataset_reads(matter_client) == 1

    set_node_attribute(node, 1, 1106, 3, False)
    await trigger_subscription_callback(
        hass, matter_client, EventType.NODE_UPDATED, node
    )
    assert _dataset_reads(matter_client) == 1

    matter_client.send_device_command.return_value = _response(DATASET_NEWER)
    set_node_attribute(node, 1, 1106, 4, 2)
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.ATTRIBUTE_UPDATED,
        2,
        node_id=node.node_id,
        attribute_path="1/1106/4",
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 2
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("newer_response")
async def test_a_router_of_an_unknown_network_is_not_followed(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """Without an import, a dataset change on the router is not read."""
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    set_node_attribute(node, 1, 1106, 4, 2)
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.ATTRIBUTE_UPDATED,
        2,
        node_id=node.node_id,
        attribute_path="1/1106/4",
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 0
    assert await _stored(hass) is None


@pytest.mark.usefixtures("newer_response")
async def test_a_network_imported_later_is_followed(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A router skipped for an unknown network is read once the network is imported here."""
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == 0

    await async_add_dataset(hass, "matter", DATASET_1)
    await trigger_subscription_callback(
        hass, matter_client, event=EventType.NODE_UPDATED, data=node
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 1
    entry = await _stored(hass)
    assert entry is not None
    assert entry.source == "matter"
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("known_network", "newer_response")
async def test_a_network_known_from_elsewhere_is_not_followed(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A router of a network stored from another source is not read without an import."""
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    set_node_attribute(node, 1, 1106, 4, 2)
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.ATTRIBUTE_UPDATED,
        2,
        node_id=node.node_id,
        attribute_path="1/1106/4",
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 0
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_1
    assert entry.preferred_border_agent_id is None


@pytest.mark.usefixtures("imported_network", "newer_response")
async def test_following_sets_no_preferred_border_agent(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A follow read updates the dataset but makes no router the preferred one."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 1
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()
    assert entry.preferred_border_agent_id is None
    assert entry.preferred_extended_address is None


@pytest.mark.usefixtures("dataset_response")
async def test_dataset_reread_on_extended_address_update(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """A new extended address under the same dataset is read and stored."""
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await _import(hass, client)

    set_node_attribute(node, 1, 53, 63, 0x8877665544332211)
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.ATTRIBUTE_UPDATED,
        0x8877665544332211,
        node_id=node.node_id,
        attribute_path="1/53/63",
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 2
    entry = await _stored(hass)
    assert entry is not None
    assert entry.preferred_extended_address == "8877665544332211"


@pytest.mark.usefixtures("imported_network")
async def test_dataset_changed_during_a_read_is_read_again(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A change during a read is read once that read ends."""
    answer = asyncio.Event()
    answers = [DATASET_NEWER, DATASET_NEWEST]

    async def read(**kwargs: Any) -> dict[str, str]:
        await answer.wait()
        return _response(answers.pop(0))

    matter_client.send_device_command.side_effect = read
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done()
    assert _dataset_reads(matter_client) == 1

    set_node_attribute(node, 1, 1106, 4, 2)
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.ATTRIBUTE_UPDATED,
        2,
        node_id=node.node_id,
        attribute_path="1/1106/4",
    )
    assert _dataset_reads(matter_client) == 1

    answer.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == 2
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWEST.hex()


@pytest.mark.usefixtures("imported_network")
async def test_the_store_is_loaded_before_the_read(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """The store is loaded when the command is sent, so the add does not wait."""
    loaded_at_read: list[bool] = []

    async def read(**kwargs: Any) -> dict[str, str]:
        loaded_at_read.append(
            isinstance(
                hass.data.get(dataset_store.DATA_STORE), dataset_store.DatasetStore
            )
        )
        return _response(DATASET_NEWER)

    matter_client.send_device_command.side_effect = read
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert loaded_at_read == [True]


@pytest.mark.parametrize("ext_address", [NullValue, -1, 1 << 64])
@pytest.mark.usefixtures("dataset_response")
async def test_an_unusable_ext_address_omits_preference_pair(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    ext_address: Any,
) -> None:
    """An ExtAddress that is null (no Thread stack) or out of range pairs no border agent."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/53/63": ext_address},
    )

    await _import(hass, client)

    entry = await _stored(hass)
    assert entry is not None
    assert entry.preferred_border_agent_id is None
    assert entry.preferred_extended_address is None
