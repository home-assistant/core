"""Test the Thread dataset import from Matter border routers."""

import asyncio
from base64 import b64encode
import logging
from typing import Any
from unittest.mock import MagicMock, patch

from chip.clusters import Objects as clusters
from chip.clusters.Types import NullValue
from freezegun.api import FrozenDateTimeFactory
from matter_server.client.exceptions import NotConnected
from matter_server.client.models import device_types
from matter_server.common.errors import NodeNotExists, NodeNotReady, UnknownError
from matter_server.common.models import EventType
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator
from python_otbr_api import tlv_parser

from homeassistant.components.matter import thread_border_router
from homeassistant.components.matter.thread_border_router import (
    THREAD_DATASET_READ_ATTEMPTS,
    THREAD_DATASET_RETRY_DELAY,
    THREAD_DATASET_SLOW_RETRY_DELAY,
)
from homeassistant.components.thread import async_add_dataset, dataset_store
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .common import (
    load_and_parse_node_fixture,
    set_node_attribute,
    set_node_attribute_and_notify,
    setup_integration_with_node_fixture,
    trigger_subscription_callback,
)

from tests.components.thread import DATASET_1, DATASET_2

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


def _endpoint_reads(matter_client: MagicMock, endpoint_id: int) -> int:
    """Return how often the active dataset of one endpoint was requested."""
    return sum(
        call.kwargs.get("endpoint_id") == endpoint_id
        and isinstance(
            call.kwargs.get("command"),
            clusters.ThreadBorderRouterManagement.Commands.GetActiveDatasetRequest,
        )
        for call in matter_client.send_device_command.call_args_list
    )


def _with_a_second_router() -> dict[str, Any]:
    """Return attributes that add the fixture's border router again as endpoint 2."""
    fixture = load_and_parse_node_fixture("thread_border_router")
    attributes = {
        f"2/{path[2:]}": value
        for path, value in fixture["attributes"].items()
        if path.startswith("1/")
    }
    attributes["0/29/3"] = [1, 2]
    return attributes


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


@pytest.fixture(name="preferred_network")
async def preferred_network_fixture(hass: HomeAssistant) -> None:
    """Have a preferred network, so the store skips its discovery task."""
    await async_add_dataset(hass, "test", DATASET_2)
    store = await dataset_store.async_get_store(hass)
    store.preferred_dataset = next(
        entry.id
        for entry in store.datasets.values()
        if entry.extended_pan_id == "1111111122222233"
    )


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


async def test_a_change_during_an_import_is_read_afterwards(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A dataset change while an import reads is read once the import is done."""
    answer = asyncio.Event()
    answers = [DATASET_TLV, DATASET_NEWER]

    async def read(**kwargs: Any) -> dict[str, str]:
        await answer.wait()
        return _response(answers.pop(0))

    matter_client.send_device_command.side_effect = read
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    entry = hass.config_entries.async_entries("matter")[0]
    importing = hass.async_create_background_task(
        entry.runtime_data.thread_datasets.async_import(node.endpoints[1]), "import"
    )
    while _dataset_reads(matter_client) < 1:
        await asyncio.sleep(0)

    set_node_attribute(node, 1, 1106, 4, 2)
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.ATTRIBUTE_UPDATED,
        2,
        node_id=node.node_id,
        attribute_path="1/1106/4",
    )
    answer.set()
    await importing
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 2
    entry_stored = await _stored(hass)
    assert entry_stored is not None
    assert entry_stored.tlv == DATASET_NEWER.hex()
    # Same router on the same network: still paired.
    assert entry_stored.preferred_border_agent_id == BORDER_AGENT_ID


async def test_a_router_that_moves_during_an_import_is_not_paired(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A router whose address changes during an import is not made the preferred one.

    Its answer may belong to the address it had, or to the one it has.
    """
    answer = asyncio.Event()

    async def read(**kwargs: Any) -> dict[str, str]:
        await answer.wait()
        return _response(DATASET_TLV)

    matter_client.send_device_command.side_effect = read
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    entry = hass.config_entries.async_entries("matter")[0]
    importing = hass.async_create_background_task(
        entry.runtime_data.thread_datasets.async_import(node.endpoints[1]), "import"
    )
    while _dataset_reads(matter_client) < 1:
        await asyncio.sleep(0)

    set_node_attribute(node, 1, 53, 63, 0x8877665544332211)
    answer.set()
    await importing
    await hass.async_block_till_done(wait_background_tasks=True)

    stored = await _stored(hass)
    assert stored is not None
    assert stored.tlv == DATASET_TLV.hex()
    assert stored.preferred_border_agent_id is None
    assert stored.preferred_extended_address is None


@pytest.mark.usefixtures("dataset_response")
async def test_the_dataset_is_stored_before_thread_is_set_up(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """Setting Thread up runs after the store write, not between the checks and it."""
    stored_at_setup: list[bool] = []
    original = thread_border_router.async_ensure_thread_setup

    async def ensure(hass_: HomeAssistant) -> None:
        stored_at_setup.append(await _stored(hass_) is not None)
        await original(hass_)

    with patch.object(thread_border_router, "async_ensure_thread_setup", ensure):
        await setup_integration_with_node_fixture(
            hass, "thread_border_router", matter_client
        )
        await _import(hass, client)

    assert stored_at_setup == [True]
    assert hass.config_entries.async_entries("thread")


@pytest.mark.usefixtures("newer_response")
async def test_coexists_with_the_otbr_integration(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """A network the otbr integration owns is updated by an import but not followed.

    It keeps its source and its preferred border agent.
    """
    await async_add_dataset(
        hass,
        "otbr",
        DATASET_TLV.hex(),
        preferred_border_agent_id="aabbccddeeff00112233445566778899",
        preferred_extended_address="8877665544332211",
    )

    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == 0
    await _import(hass, client)
    assert _dataset_reads(matter_client) == 1

    set_node_attribute(node, 1, 1106, 4, 3)
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.ATTRIBUTE_UPDATED,
        3,
        node_id=node.node_id,
        attribute_path="1/1106/4",
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == 1

    store = await dataset_store.async_get_store(hass)
    (entry,) = store.datasets.values()
    assert entry.tlv == DATASET_NEWER.hex()
    assert entry.source == "otbr"
    assert entry.preferred_border_agent_id == "aabbccddeeff00112233445566778899"
    assert entry.preferred_extended_address == "8877665544332211"


@pytest.mark.parametrize(
    "error", [NodeNotReady("node not ready"), UnknownError(), NotConnected()]
)
async def test_a_failed_read_fails_the_import(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """A read the server fails is reported to the user without its text, logged with it."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.matter")
    matter_client.send_device_command.side_effect = error
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    failure = await _failed_import(hass, client)

    assert failure["translation_key"] == "thread_dataset_read_failed"
    assert failure["translation_placeholders"] is None
    assert f"Could not read the Thread dataset of (130, 1): {error!r}" in caplog.text
    assert await _stored(hass) is None


@pytest.mark.parametrize(
    "response",
    [
        None,
        {"dataset": None},
        {"dataset": "%%%not-base64%%%"},
        # Non-alphabet characters ahead of a valid value: a lenient decoder
        # would drop them and import the corrupted remainder.
        {"dataset": "!" + b64encode(DATASET_TLV).decode()},
    ],
)
async def test_an_unusable_response_fails_the_import(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    response: dict[str, str | None] | None,
) -> None:
    """A response without a readable dataset is reported, nothing imported."""
    matter_client.send_device_command.return_value = response
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "thread_dataset_unusable"
    assert await _stored(hass) is None


async def test_a_dataset_the_store_rejects_fails_the_import(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A dataset the store refuses is reported as unusable, its reason logged."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.matter")
    without_xpan = DATASET_1.replace("02081111111122222222", "")
    matter_client.send_device_command.return_value = _response(
        bytes.fromhex(without_xpan)
    )
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "thread_dataset_unusable"
    assert await _stored(hass) is None
    assert "Thread dataset from node 130 endpoint 1 not stored" in caplog.text
    assert "HomeAssistantError: invalid_dataset" in caplog.text


@pytest.mark.parametrize(
    "stored",
    [
        DATASET_NEWER.hex(),
        # Same timestamp, another PAN ID
        DATASET_1.replace("01021234", "01024321"),
    ],
)
@pytest.mark.usefixtures("dataset_response")
async def test_a_dataset_not_newer_fails_the_import(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    stored: str,
) -> None:
    """An import reports a stored dataset of the network that differs and is not older."""
    await async_add_dataset(hass, "test", stored)
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "thread_dataset_not_newer"
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == stored
    assert not hass.config_entries.async_entries("thread")


@pytest.mark.parametrize(
    ("reported", "preferred"),
    [
        pytest.param(0x1111111122222222, BORDER_AGENT_ID, id="same_network"),
        pytest.param(0x1111111122222233, None, id="other_network"),
        pytest.param(None, BORDER_AGENT_ID, id="no_network"),
    ],
)
@pytest.mark.usefixtures("dataset_response", "known_network")
async def test_an_import_pairs_a_router_with_the_network_it_reports(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    reported: int | None,
    preferred: str | None,
) -> None:
    """A router whose report lags its dataset is not the network's border agent."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/53/4": reported},
    )

    await _import(hass, client)

    entry = await _stored(hass)
    assert entry is not None
    assert entry.preferred_border_agent_id == preferred
    assert entry.preferred_extended_address == (preferred and EXT_ADDRESS_HEX)


@pytest.mark.usefixtures("imported_network")
async def test_a_follow_read_of_another_network_keeps_its_border_agent(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """The address of a router whose report lags its dataset is not refreshed."""
    await async_add_dataset(
        hass,
        "matter",
        DATASET_2,
        preferred_border_agent_id=BORDER_AGENT_ID,
        preferred_extended_address="8877665544332211",
    )
    newer = _with_timestamp(DATASET_2, 2)
    matter_client.send_device_command.return_value = _response(newer)

    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await dataset_store.async_get_store(hass)
    (entry,) = (e for e in store.datasets.values() if e.tlv == newer.hex())
    assert entry.preferred_extended_address == "8877665544332211"


@pytest.mark.usefixtures("dataset_response")
async def test_a_router_is_not_followed_after_a_failed_import(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """A router that reports no network is followed only for a dataset it stored."""
    await async_add_dataset(hass, "matter", DATASET_NEWER.hex())
    node = await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/53/4": None},
    )
    await _failed_import(hass, client)
    assert _dataset_reads(matter_client) == 1

    await set_node_attribute_and_notify(
        hass,
        matter_client,
        node,
        endpoint=1,
        cluster_id=1106,
        attribute_id=4,
        value=2,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 1


@pytest.mark.usefixtures("imported_network")
@pytest.mark.parametrize(
    "response",
    [None, {"dataset": None}, {"dataset": "%%%not-base64%%%"}],
)
async def test_an_unusable_response_is_logged_when_following(
    hass: HomeAssistant,
    matter_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    response: dict[str, str | None] | None,
) -> None:
    """Following a router, an unusable response is logged and read again on the next change."""
    matter_client.send_device_command.return_value = response
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 1
    assert "Could not import the Thread dataset of node 130 endpoint 1" in caplog.text
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_1

    # Not counted as done: an unchanged node update reads again.
    matter_client.send_device_command.return_value = _response(DATASET_NEWER)
    await trigger_subscription_callback(
        hass, matter_client, EventType.NODE_UPDATED, node
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == 2
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("imported_network")
async def test_a_dataset_the_store_rejects_is_logged_when_following(
    hass: HomeAssistant, matter_client: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Following a router, a dataset the store refuses is logged."""
    without_xpan = DATASET_1.replace("02081111111122222222", "")
    matter_client.send_device_command.return_value = _response(
        bytes.fromhex(without_xpan)
    )

    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Could not import the Thread dataset of node 130 endpoint 1:" in caplog.text


@pytest.mark.usefixtures("imported_network", "newer_response")
async def test_a_late_extended_pan_id_report_is_read(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A router whose network is reported after its timestamp is read on that report."""
    node = await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/53/4": None},
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == 0

    await set_node_attribute_and_notify(
        hass,
        matter_client,
        node,
        endpoint=1,
        cluster_id=53,
        attribute_id=4,
        value=0x1111111122222222,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 1
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("imported_network")
async def test_a_router_that_left_for_an_unknown_network_adds_nothing(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """An answer from a network the store does not hold is not added while following."""
    answer = asyncio.Event()

    async def read(**kwargs: Any) -> dict[str, str]:
        await answer.wait()
        return _response(bytes.fromhex(DATASET_2))

    matter_client.send_device_command.side_effect = read
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done()
    assert _dataset_reads(matter_client) == 1

    set_node_attribute(node, 1, 53, 4, 0x1111111122222233)
    answer.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await dataset_store.async_get_store(hass)
    assert [entry.extended_pan_id for entry in store.datasets.values()] == [NETWORK]


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_a_dataset_deleted_during_a_read_is_not_restored(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A network deleted while its router was being read stays deleted."""
    answer = asyncio.Event()

    async def read(**kwargs: Any) -> dict[str, str]:
        await answer.wait()
        return _response(DATASET_NEWER)

    matter_client.send_device_command.side_effect = read
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done()
    assert _dataset_reads(matter_client) == 1

    store = await dataset_store.async_get_store(hass)
    entry = await _stored(hass)
    assert entry is not None
    store.async_delete(entry.id)
    answer.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert await _stored(hass) is None


@pytest.mark.usefixtures("imported_network", "preferred_network", "newer_response")
async def test_a_network_stored_again_from_another_source_is_not_followed(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A network deleted and stored again from elsewhere is no longer followed."""
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == 1

    store = await dataset_store.async_get_store(hass)
    entry = await _stored(hass)
    assert entry is not None
    store.async_delete(entry.id)
    await async_add_dataset(hass, "test", DATASET_1)

    set_node_attribute(node, 1, 1106, 4, 3)
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.ATTRIBUTE_UPDATED,
        3,
        node_id=node.node_id,
        attribute_path="1/1106/4",
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 1
    entry = await _stored(hass)
    assert entry is not None
    assert entry.source == "test"
    assert entry.tlv == DATASET_1


@pytest.mark.usefixtures("imported_network", "preferred_network")
@pytest.mark.parametrize("error", [NodeNotReady("node not ready"), NotConnected()])
async def test_dataset_read_retried_after_node_not_ready(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """A read failing on the server or the connection is retried after a delay."""
    matter_client.send_device_command.side_effect = error

    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_1

    matter_client.send_device_command.side_effect = None
    matter_client.send_device_command.return_value = _response(DATASET_NEWER)

    freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_dataset_retry_cancelled_on_unload(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Unloading the entry cancels a pending retry."""
    matter_client.send_device_command.side_effect = NodeNotReady("node not ready")

    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    reads_before_unload = _dataset_reads(matter_client)

    entry = hass.config_entries.async_entries("matter")[0]
    assert await hass.config_entries.async_unload(entry.entry_id)

    matter_client.send_device_command.side_effect = None
    freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert _dataset_reads(matter_client) == reads_before_unload


@pytest.mark.usefixtures("imported_network", "newer_response")
async def test_endpoint_removal_forgets_import_state(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """ENDPOINT_REMOVED drops the router's state, so it is read afresh when it returns."""
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    reads = _dataset_reads(matter_client)
    assert reads == 1

    await trigger_subscription_callback(
        hass,
        matter_client,
        event=EventType.ENDPOINT_REMOVED,
        data={"node_id": node.node_id, "endpoint_id": 1},
    )
    await trigger_subscription_callback(
        hass, matter_client, event=EventType.NODE_UPDATED, data=node
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == reads + 1


@pytest.mark.usefixtures("imported_network")
async def test_a_read_outlived_by_its_endpoint_stores_nothing(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """An answer arriving after the endpoint was removed is not stored."""
    answer = asyncio.Event()

    async def read(**kwargs: Any) -> dict[str, str]:
        await answer.wait()
        return _response(DATASET_NEWER)

    matter_client.send_device_command.side_effect = read
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done()

    await trigger_subscription_callback(
        hass,
        matter_client,
        event=EventType.ENDPOINT_REMOVED,
        data={"node_id": node.node_id, "endpoint_id": 1},
    )
    answer.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_1


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_an_endpoint_replaced_during_an_import_starts_afresh(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """An endpoint removed and added again during an import keeps its answer, not its import."""
    answer = asyncio.Event()

    async def read(**kwargs: Any) -> dict[str, str]:
        await answer.wait()
        return _response(DATASET_NEWER)

    matter_client.send_device_command.side_effect = read
    node = await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/53/4": None},
    )
    entry = hass.config_entries.async_entries("matter")[0]
    importing = hass.async_create_background_task(
        entry.runtime_data.thread_datasets.async_import(node.endpoints[1]), "import"
    )
    while _dataset_reads(matter_client) < 1:
        await asyncio.sleep(0)

    await trigger_subscription_callback(
        hass,
        matter_client,
        event=EventType.ENDPOINT_REMOVED,
        data={"node_id": node.node_id, "endpoint_id": 1},
    )
    await trigger_subscription_callback(
        hass, matter_client, event=EventType.NODE_UPDATED, data=node
    )
    answer.set()
    await importing
    await hass.async_block_till_done(wait_background_tasks=True)
    stored = await _stored(hass)
    assert stored is not None
    assert stored.tlv == DATASET_NEWER.hex()

    # Without an ExtendedPanId, only an import of its own makes it followed.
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
    assert _dataset_reads(matter_client) == 1


@pytest.mark.usefixtures("imported_network", "newer_response")
async def test_node_removal_forgets_import_state(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """NODE_REMOVED drops the state of every endpoint of the node."""
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    reads = _dataset_reads(matter_client)

    await trigger_subscription_callback(
        hass, matter_client, event=EventType.NODE_REMOVED, data=node.node_id
    )
    await trigger_subscription_callback(
        hass, matter_client, event=EventType.NODE_ADDED, data=node
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == reads + 1


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_retry_skipped_when_node_removed_meanwhile(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A pending retry whose node is gone by firing time does nothing."""
    matter_client.send_device_command.side_effect = NodeNotReady("node not ready")
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    reads = _dataset_reads(matter_client)

    original_get_node = matter_client.get_node.side_effect
    matter_client.get_node.side_effect = NodeNotExists(node.node_id)
    freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    matter_client.get_node.side_effect = original_get_node

    assert _dataset_reads(matter_client) == reads


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_retry_rearmed_not_duplicated(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A second failure while a retry is pending replaces the timer."""
    matter_client.send_device_command.side_effect = NodeNotReady("node not ready")
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    # A change while the retry is pending is read, and fails, at once.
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
    reads_while_failing = _dataset_reads(matter_client)
    assert reads_while_failing == 2

    matter_client.send_device_command.side_effect = None
    matter_client.send_device_command.return_value = _response(DATASET_NEWER)
    freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == reads_while_failing + 1
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_unchanged_updates_keep_the_retries_of_a_failed_read(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Node updates without a change neither read again nor restart the attempts."""
    matter_client.send_device_command.side_effect = UnknownError("timed out")
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    for reads in range(1, THREAD_DATASET_READ_ATTEMPTS + 1):
        await trigger_subscription_callback(
            hass, matter_client, event=EventType.NODE_UPDATED, data=node
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        assert _dataset_reads(matter_client) == reads
        # After the last attempt this reaches no retry: the next is the slow one.
        freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert "trying again every 15 minutes" in caplog.text

    # Past the quick attempts, an unchanged update waits for the slow retry.
    freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
    async_fire_time_changed(hass)
    await trigger_subscription_callback(
        hass, matter_client, event=EventType.NODE_UPDATED, data=node
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == THREAD_DATASET_READ_ATTEMPTS

    freezer.tick(THREAD_DATASET_SLOW_RETRY_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == THREAD_DATASET_READ_ATTEMPTS + 1


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_server_errors_are_retried_quickly_then_slowly(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A read the server fails is tried a few more times, then logged and tried slowly."""
    matter_client.send_device_command.side_effect = UnknownError("timed out")
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    for _ in range(THREAD_DATASET_READ_ATTEMPTS):
        freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == THREAD_DATASET_READ_ATTEMPTS
    assert (
        "Could not read the Thread dataset of node 130 endpoint 1,"
        " trying again every 15 minutes: timed out" in caplog.text
    )

    matter_client.send_device_command.side_effect = None
    matter_client.send_device_command.return_value = _response(DATASET_NEWER)
    freezer.tick(THREAD_DATASET_SLOW_RETRY_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == THREAD_DATASET_READ_ATTEMPTS + 1
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_each_border_router_endpoint_retries_on_its_own(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A retry reads only its endpoint; a node's other failing router keeps its count."""
    matter_client.send_device_command.side_effect = UnknownError("timed out")
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client, _with_a_second_router()
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == 2

    for _ in range(THREAD_DATASET_READ_ATTEMPTS):
        freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 2 * THREAD_DATASET_READ_ATTEMPTS
    for endpoint_id in (1, 2):
        assert (
            f"Could not read the Thread dataset of node 130 endpoint {endpoint_id}"
            in caplog.text
        )


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_an_unchanged_update_during_the_first_reads_discards_nothing(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A node update while its routers are first read does not re-read them."""
    answer = asyncio.Event()

    async def read(**kwargs: Any) -> dict[str, str]:
        await answer.wait()
        return _response(DATASET_NEWER)

    matter_client.send_device_command.side_effect = read
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client, _with_a_second_router()
    )
    await hass.async_block_till_done()
    assert _dataset_reads(matter_client) == 2

    await trigger_subscription_callback(
        hass, matter_client, event=EventType.NODE_UPDATED, data=node
    )
    answer.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 2
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_a_dataset_change_gets_its_own_retries(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A dataset change starts a fresh set of attempts."""
    matter_client.send_device_command.side_effect = UnknownError("timed out")
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    for _ in range(THREAD_DATASET_READ_ATTEMPTS - 2):
        freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # One attempt left for the old dataset; the new one starts afresh.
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
    assert "Could not read the Thread dataset" not in caplog.text

    matter_client.send_device_command.side_effect = None
    matter_client.send_device_command.return_value = _response(DATASET_NEWER)
    freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("imported_network")
async def test_a_failed_read_overtaken_by_a_change_reads_again_at_once(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A read that fails after a change overtook it is read again straight away."""
    answer = asyncio.Event()
    answers: list[Exception | dict[str, str]] = [
        UnknownError("timed out"),
        _response(DATASET_NEWER),
    ]

    async def read(**kwargs: Any) -> dict[str, str]:
        await answer.wait()
        result = answers.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    matter_client.send_device_command.side_effect = read
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done()

    set_node_attribute(node, 1, 1106, 4, 2)
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.ATTRIBUTE_UPDATED,
        2,
        node_id=node.node_id,
        attribute_path="1/1106/4",
    )
    answer.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 2
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_offline_border_router_not_polled(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An unavailable node is not read, and a pending retry stops on it."""
    matter_client.send_device_command.side_effect = NodeNotReady("node not ready")
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    reads = _dataset_reads(matter_client)

    node.node_data.available = False
    freezer.tick(THREAD_DATASET_RETRY_DELAY + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _dataset_reads(matter_client) == reads

    matter_client.send_device_command.side_effect = None
    matter_client.send_device_command.return_value = _response(DATASET_NEWER)
    node.node_data.available = True
    await trigger_subscription_callback(
        hass, matter_client, event=EventType.NODE_UPDATED, data=node
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_an_unexpected_error_does_not_stop_following(
    hass: HomeAssistant, matter_client: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """A read that fails in an unexpected way is logged and left to the next change."""
    matter_client.send_device_command.side_effect = RuntimeError("unexpected")
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _dataset_reads(matter_client) == 1
    assert (
        "Unexpected error reading the Thread dataset of node 130 endpoint 1"
        in caplog.text
    )

    matter_client.send_device_command.side_effect = None
    matter_client.send_device_command.return_value = _response(DATASET_NEWER)
    await trigger_subscription_callback(
        hass, matter_client, event=EventType.NODE_UPDATED, data=node
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _dataset_reads(matter_client) == 2
    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()


@pytest.mark.usefixtures("imported_network", "newer_response")
@pytest.mark.parametrize("extended_pan_id", [-1, 1 << 64])
async def test_an_out_of_range_extended_pan_id_is_not_followed(
    hass: HomeAssistant, matter_client: MagicMock, extended_pan_id: int
) -> None:
    """An ExtendedPanId that does not fit 8 bytes neither breaks setup nor is read."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/53/4": extended_pan_id},
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        hass.config_entries.async_entries("matter")[0].state is ConfigEntryState.LOADED
    )
    assert _dataset_reads(matter_client) == 0


@pytest.mark.usefixtures("dataset_response")
async def test_a_router_without_an_extended_pan_id_is_followed_once_imported(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """A router that reports no ExtendedPanId is followed after it is imported.

    Network Infrastructure Manager revision 1 does not require Thread Network
    Diagnostics.
    """
    node = await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/53/4": None},
    )
    await _import(hass, client)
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


@pytest.mark.usefixtures("known_network", "dataset_response")
async def test_a_router_without_an_extended_pan_id_imported_into_a_network_from_elsewhere(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """An import that updates a network stored from another source is not followed."""
    node = await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/53/4": None},
    )
    await _import(hass, client)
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

    assert _dataset_reads(matter_client) == 1
    entry = await _stored(hass)
    assert entry is not None
    assert entry.source == "test"
    assert entry.tlv == DATASET_1


@pytest.mark.usefixtures("imported_network")
async def test_a_router_that_moves_during_a_follow_read_is_not_paired(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A follow read whose router moves meanwhile refreshes no preferred address.

    The answer may belong to the network the router left.
    """
    store = await dataset_store.async_get_store(hass)
    entry = await _stored(hass)
    assert entry is not None
    store.async_set_preferred_border_agent(entry.id, BORDER_AGENT_ID, EXT_ADDRESS_HEX)
    answer = asyncio.Event()

    async def read(**kwargs: Any) -> dict[str, str]:
        await answer.wait()
        return _response(DATASET_NEWER)

    matter_client.send_device_command.side_effect = read
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done()
    assert _dataset_reads(matter_client) == 1

    set_node_attribute(node, 1, 53, 63, 0x8877665544332211)
    set_node_attribute(node, 1, 53, 4, 0x1111111122222233)
    answer.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    entry = await _stored(hass)
    assert entry is not None
    assert entry.tlv == DATASET_NEWER.hex()
    assert entry.preferred_extended_address == EXT_ADDRESS_HEX


@pytest.mark.usefixtures("imported_network", "preferred_network")
async def test_a_change_on_one_endpoint_leaves_a_sibling_retry_alone(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A change on one border router endpoint does not restart another's retry."""
    answer = asyncio.Event()

    async def read(**kwargs: Any) -> dict[str, str]:
        if kwargs["endpoint_id"] == 2:
            raise UnknownError("timed out")
        await answer.wait()
        return _response(DATASET_NEWER)

    matter_client.send_device_command.side_effect = read
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client, _with_a_second_router()
    )
    await hass.async_block_till_done()
    assert _endpoint_reads(matter_client, 2) == 1

    # Endpoint 1 changes while it is read, and is read again once it answers.
    set_node_attribute(node, 1, 1106, 4, 2)
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.ATTRIBUTE_UPDATED,
        2,
        node_id=node.node_id,
        attribute_path="1/1106/4",
    )
    answer.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _endpoint_reads(matter_client, 1) == 2
    assert _endpoint_reads(matter_client, 2) == 1
