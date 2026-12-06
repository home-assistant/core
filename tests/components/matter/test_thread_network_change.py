"""Test changing Thread networks through Matter border routers."""

import asyncio
from base64 import b64encode
from typing import Any
from unittest.mock import MagicMock, patch

from chip.clusters import Objects as clusters
from matter_server.client.exceptions import NotConnected
import pytest
from python_otbr_api import tlv_parser

from homeassistant.components.matter.thread_border_router import (
    PENDING_DATASET_WRITE_TIMEOUT,
    network_change_pending,
)
from homeassistant.components.thread import (
    async_add_dataset,
    async_change_channel,
    async_get_propagation_windows,
    async_list_managed_networks,
    async_merge_network,
    async_rotate_network_key,
    dataset_store,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .common import setup_integration_with_node_fixture

from tests.components.thread import DATASET_1, DATASET_2, DATASET_3, LATE_TAKE_S

pytestmark = pytest.mark.usefixtures(
    "short_border_agent_discovery_timeout", "mock_thread_discovery"
)

# The router runs DATASET_1's network; DATASET_2's is preferred.
ROUTER_XPAN = "1111111122222222"
PREFERRED_XPAN = "1111111122222233"
# Without Thread Network Diagnostics' ExtendedPanId
NO_DIAGNOSTICS = {"1/53/4": None}
Management = clusters.ThreadBorderRouterManagement.Commands


@pytest.fixture(autouse=True)
async def dataset_2_preferred(hass: HomeAssistant) -> None:
    """Have DATASET_2 as the preferred network."""
    await async_add_dataset(hass, "test", DATASET_2)
    store = await dataset_store.async_get_store(hass)
    store.preferred_dataset = next(iter(store.datasets))


@pytest.fixture(autouse=True)
def router(matter_client: MagicMock) -> dict[str, Any]:
    """Have the router answer as a router on DATASET_1's network."""
    state: dict[str, Any] = {"pending": None, "write_error": None}
    attributes = {"active": "1/1106/4", "pending": "1/1106/5"}

    async def read(node_id: int, attribute_path: list[str]) -> dict[str, Any]:
        cache = matter_client.get_node(node_id).node_data.attributes
        return {
            path: state["pending"] if path == attributes["pending"] else cache.get(path)
            for path in attribute_path
        }

    async def command(command: Any, **kwargs: Any) -> Any:
        if isinstance(command, Management.GetActiveDatasetRequest):
            return {"dataset": b64encode(bytes.fromhex(DATASET_1)).decode()}
        if isinstance(command, Management.SetPendingDatasetRequest):
            if state["write_error"]:
                raise state["write_error"]
            state["pending"] = 2
            return None
        raise AssertionError(f"unexpected command {command}")

    matter_client.read_attribute.side_effect = read
    matter_client.send_device_command.side_effect = command
    return state


def _pending_requests(matter_client: MagicMock) -> list[Any]:
    return [
        call.kwargs["command"]
        for call in matter_client.send_device_command.call_args_list
        if isinstance(call.kwargs["command"], Management.SetPendingDatasetRequest)
    ]


async def test_list(hass: HomeAssistant, matter_client: MagicMock) -> None:
    """A router that can change its running network is listed for it."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    (managed,) = await async_list_managed_networks(hass)

    assert managed.extended_pan_id == ROUTER_XPAN
    assert managed.integration == "matter"
    assert managed.name
    assert managed.border_agent_id == bytes(range(1, 17)).hex()


@pytest.mark.parametrize(
    "attributes",
    [
        # No PAN change feature
        {"1/1106/65532": 0},
        # No network
        {"1/1106/4": None},
    ],
)
async def test_not_listed(
    hass: HomeAssistant, matter_client: MagicMock, attributes: dict[str, Any]
) -> None:
    """A router that cannot take a pending dataset for its network is not listed."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client, override_attributes=attributes
    )

    assert await async_list_managed_networks(hass) == []


async def test_listed_without_diagnostics(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A router that reports no network is listed for the one its dataset names."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes=NO_DIAGNOSTICS,
    )

    (managed,) = await async_list_managed_networks(hass)

    assert managed.extended_pan_id == ROUTER_XPAN
    assert await async_merge_network(hass, ROUTER_XPAN) == 300
    assert len(_pending_requests(matter_client)) == 1


async def _hang(*_args: Any, **_kwargs: Any) -> None:
    await asyncio.Event().wait()


@pytest.mark.parametrize(
    "side_effect",
    [pytest.param(NotConnected, id="error"), pytest.param(_hang, id="hangs")],
)
async def test_not_listed_without_diagnostics_or_answer(
    hass: HomeAssistant, matter_client: MagicMock, side_effect: Any
) -> None:
    """A router that reports no network and does not read out one is left out."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes=NO_DIAGNOSTICS,
    )
    matter_client.send_device_command.side_effect = side_effect

    with patch(
        "homeassistant.components.matter.thread_border_router.ROUTER_READ_TIMEOUT",
        0.01,
    ):
        assert await async_list_managed_networks(hass) == []


async def test_merge(hass: HomeAssistant, matter_client: MagicMock) -> None:
    """The router gets the preferred dataset as its pending dataset."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    assert await async_merge_network(hass, ROUTER_XPAN) == 300

    (request,) = _pending_requests(matter_client)
    pending = tlv_parser.parse_tlv(request.pendingDataset.hex())
    assert str(pending[tlv_parser.MeshcopTLVType.EXTPANID]).lower() == PREFERRED_XPAN
    stamp = pending[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP]
    assert isinstance(stamp, tlv_parser.Timestamp)
    assert stamp.seconds == 2
    # Moves of Matter devices wait, and so do other writes to either network.
    assert network_change_pending(hass)
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(ROUTER_XPAN) == 300
    assert windows.seconds_left(PREFERRED_XPAN) == 300


async def test_merge_checked_right_before_the_write(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A preference changed during the router's last read calls the merge off."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await async_add_dataset(hass, "test", DATASET_3)
    store = await dataset_store.async_get_store(hass)
    (other,) = (
        entry.id
        for entry in store.datasets.values()
        if entry.id != store.preferred_dataset
    )
    read = matter_client.read_attribute.side_effect
    reads = 0

    async def read_and_change(node_id: int, attribute_path: list[str]) -> Any:
        nonlocal reads
        reads += 1
        # The second read is the router's own, right before the write.
        if reads == 2:
            store.preferred_dataset = other
        return await read(node_id, attribute_path)

    matter_client.read_attribute.side_effect = read_and_change

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, ROUTER_XPAN)

    assert exc_info.value.translation_key == "preferred_dataset_changed"
    assert reads == 2
    assert _pending_requests(matter_client) == []


async def test_change_channel(hass: HomeAssistant, matter_client: MagicMock) -> None:
    """The router gets its own dataset on the new channel."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    assert await async_change_channel(hass, ROUTER_XPAN, 20) == 300

    (request,) = _pending_requests(matter_client)
    pending = tlv_parser.parse_tlv(request.pendingDataset.hex())
    channel = pending[tlv_parser.MeshcopTLVType.CHANNEL]
    assert isinstance(channel, tlv_parser.Channel)
    assert channel.channel == 20
    assert str(pending[tlv_parser.MeshcopTLVType.EXTPANID]).lower() == ROUTER_XPAN
    assert network_change_pending(hass)


async def test_rotate_network_key(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """The router gets its own dataset with a new network key."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    assert await async_rotate_network_key(hass, ROUTER_XPAN) == 300

    (request,) = _pending_requests(matter_client)
    pending = tlv_parser.parse_tlv(request.pendingDataset.hex())
    active = tlv_parser.parse_tlv(DATASET_1)
    assert str(pending[tlv_parser.MeshcopTLVType.EXTPANID]).lower() == ROUTER_XPAN
    assert (
        pending[tlv_parser.MeshcopTLVType.NETWORKKEY].data
        != active[tlv_parser.MeshcopTLVType.NETWORKKEY].data
    )
    assert network_change_pending(hass)


async def test_merge_with_pending_dataset(
    hass: HomeAssistant, matter_client: MagicMock, router: dict[str, Any]
) -> None:
    """A router that says it holds a pending dataset is not written to."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    router["pending"] = 2

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, ROUTER_XPAN)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert _pending_requests(matter_client) == []


async def test_merge_lost_answer(
    hass: HomeAssistant, matter_client: MagicMock, router: dict[str, Any]
) -> None:
    """A write that failed on the way may have been taken."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    router["write_error"] = NotConnected()

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, ROUTER_XPAN)

    assert exc_info.value.translation_key == "change_outcome_unknown"
    assert network_change_pending(hass)
    windows = await async_get_propagation_windows(hass)
    # The window opened before the write: it may reach the leader late.
    assert (
        windows.seconds_left(ROUTER_XPAN)
        == 300 + PENDING_DATASET_WRITE_TIMEOUT + LATE_TAKE_S
    )


async def test_merge_refused_when_a_change_reaches_the_router_meanwhile(
    hass: HomeAssistant, matter_client: MagicMock, router: dict[str, Any]
) -> None:
    """A pending dataset the router reports right before the write calls it off."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    read = matter_client.read_attribute.side_effect
    pending_reads = 0

    async def change_arrives(node_id: int, attribute_path: list[str]) -> Any:
        nonlocal pending_reads
        if "1/1106/5" in attribute_path:
            pending_reads += 1
            # Scheduled elsewhere after the merge's first look.
            if pending_reads == 2:
                router["pending"] = 2
        return await read(node_id, attribute_path)

    matter_client.read_attribute.side_effect = change_arrives

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, ROUTER_XPAN)

    assert exc_info.value.translation_key == "thread_dataset_pending"
    assert _pending_requests(matter_client) == []


async def test_merge_refused_when_the_router_is_gone_meanwhile(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A router gone since the merge listed it is reported, not written to."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    nodes = matter_client.get_nodes.return_value
    listings = 0

    def gone_after_the_listing() -> Any:
        nonlocal listings
        listings += 1
        return nodes if listings == 1 else []

    matter_client.get_nodes.side_effect = gone_after_the_listing

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, ROUTER_XPAN)

    assert exc_info.value.translation_key == "thread_router_unavailable"
    assert _pending_requests(matter_client) == []


async def test_unload_unregisters(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """Unloading the entry takes its routers off the list."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    (entry,) = hass.config_entries.async_entries("matter")

    assert await hass.config_entries.async_unload(entry.entry_id)

    assert await async_list_managed_networks(hass) == []
