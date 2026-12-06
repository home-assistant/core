"""Test changing Thread networks through Matter border routers."""

import asyncio
from base64 import b64encode
from typing import Any
from unittest.mock import MagicMock, patch

from chip.clusters import Objects as clusters
from freezegun.api import FrozenDateTimeFactory
from matter_server.client.exceptions import NotConnected
import pytest
from python_otbr_api import tlv_parser

from homeassistant.components.matter.thread_border_router import (
    PENDING_DATASET_WRITE_TIMEOUT,
    MatterBorderRouterManager,
    network_change_pending,
)
from homeassistant.components.thread import (
    BorderRouterManager,
    BorderRoutersUnread,
    ManagedBorderRouter,
    async_add_dataset,
    async_change_channel,
    async_drop_unless_landed,
    async_get_propagation_windows,
    async_get_unconfirmed_changes,
    async_list_managed_networks,
    async_merge_network,
    async_register_border_router_manager,
    async_rotate_network_key,
    dataset_store,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .common import create_node_from_fixture, setup_integration_with_node_fixture

from tests.components.thread import (
    DATASET_1,
    DATASET_1_LARGER_TIMESTAMP,
    DATASET_2,
    DATASET_3,
    KEY_DELAY,
    LATE_TAKE_S,
)

pytestmark = pytest.mark.usefixtures(
    "short_border_agent_discovery_timeout", "mock_thread_discovery"
)

# The router runs DATASET_1's network; DATASET_2's is preferred.
ROUTER_XPAN = "1111111122222222"
PREFERRED_XPAN = "1111111122222233"
# Without Thread Network Diagnostics' ExtendedPanId
NO_DIAGNOSTICS = {"1/53/4": None}
# Without the PAN change feature of Thread Border Router Management
NO_PAN_CHANGE = {"1/1106/65532": 0}
# Reporting no network, as before it is provisioned
NO_TIMESTAMP = {"1/1106/4": None}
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


async def test_not_listed(hass: HomeAssistant, matter_client: MagicMock) -> None:
    """A router that reports no network is not listed."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes=NO_TIMESTAMP,
    )

    assert await async_list_managed_networks(hass) == []


async def test_listed_without_pan_change(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A router without the PAN change feature is listed, as one that takes none."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client, override_attributes=NO_PAN_CHANGE
    )

    (listed,) = await async_list_managed_networks(hass)

    assert listed.extended_pan_id == ROUTER_XPAN
    assert not listed.takes_pending_dataset


async def test_merge_refused_without_pan_change(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A router without the PAN change feature carries no merge."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client, override_attributes=NO_PAN_CHANGE
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, ROUTER_XPAN)

    assert exc_info.value.translation_key == "border_routers_unsupported"
    assert _pending_requests(matter_client) == []


class _OtherWriter(BorderRouterManager):
    """A border router of another integration on the router's network."""

    integration = "other"
    write_timeout = 60

    def __init__(self) -> None:
        """Hold the datasets written."""
        self.written: list[bytes] = []

    async def async_get_routers(
        self, *, unreadable_raises: bool = False
    ) -> list[ManagedBorderRouter]:
        """Return the one router, on the Matter router's network."""
        return [
            ManagedBorderRouter(
                key="other",
                extended_pan_id=ROUTER_XPAN,
                name="other",
                integration=self.integration,
            )
        ]

    async def async_get_active_dataset(
        self, router: ManagedBorderRouter
    ) -> bytes | None:
        """Return the network's dataset."""
        return bytes.fromhex(DATASET_1)

    async def async_has_pending_dataset(self, router: ManagedBorderRouter) -> bool:
        """Hold none."""
        return False

    async def async_set_pending_dataset(
        self, router: ManagedBorderRouter, dataset: bytes, check: Any
    ) -> None:
        """Record the dataset."""
        await check()
        self.written.append(dataset)

    async def async_write_in_flight(
        self, router: ManagedBorderRouter, err: HomeAssistantError
    ) -> bool:
        """A failed write sent nothing."""
        return False


async def test_a_router_without_pan_change_holds_another_writer_back(
    hass: HomeAssistant, matter_client: MagicMock, router: dict[str, Any]
) -> None:
    """The pending dataset it reports keeps a change through another router off."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client, override_attributes=NO_PAN_CHANGE
    )
    router["pending"] = 2
    writer = _OtherWriter()
    async_register_border_router_manager(hass, writer)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, ROUTER_XPAN)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert writer.written == []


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
    """A router that reports no network and does not read out one is left out.

    It may run a change all the same, which is kept.
    """
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes=NO_DIAGNOSTICS,
    )
    matter_client.send_device_command.side_effect = side_effect
    changes = await async_get_unconfirmed_changes(hass)
    store = await dataset_store.async_get_store(hass)
    generation = await changes.async_record(PREFERRED_XPAN, (9, 0), store)

    with patch(
        "homeassistant.components.matter.thread_border_router.ROUTER_READ_TIMEOUT",
        0.01,
    ):
        assert await async_list_managed_networks(hass) == []
        await async_drop_unless_landed(hass, PREFERRED_XPAN, generation)

    assert changes.is_unconfirmed(PREFERRED_XPAN, store)


async def test_an_unavailable_router_keeps_a_change(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A router of an unavailable node is left out of the panel, but may run a change."""
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    node.node_data.available = False
    changes = await async_get_unconfirmed_changes(hass)
    store = await dataset_store.async_get_store(hass)
    generation = await changes.async_record(PREFERRED_XPAN, (9, 0), store)

    assert await async_list_managed_networks(hass) == []
    await async_drop_unless_landed(hass, PREFERRED_XPAN, generation)

    assert changes.is_unconfirmed(PREFERRED_XPAN, store)


async def test_a_strict_listing_keeps_the_routers_read(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """An unavailable router fails a strict listing, which holds the routers read."""
    node = await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    unavailable = create_node_from_fixture("thread_border_router")
    unavailable.node_data.node_id = node.node_id + 1
    unavailable.node_data.available = False
    matter_client.get_nodes.return_value = [node, unavailable]
    (entry,) = hass.config_entries.async_entries("matter")
    manager = MatterBorderRouterManager(hass, entry.entry_id, matter_client)

    with pytest.raises(BorderRoutersUnread) as err:
        await manager.async_get_routers(unreadable_raises=True)

    assert [router.key for router in err.value.routers] == [(node.node_id, 1)]


@pytest.mark.parametrize(
    ("answer", "strict"),
    [
        pytest.param(DATASET_2, PREFERRED_XPAN, id="moved"),
        pytest.param(NotConnected(), None, id="unreadable"),
    ],
)
async def test_a_strict_listing_reads_the_network_each_router_runs(
    hass: HomeAssistant,
    matter_client: MagicMock,
    answer: str | Exception,
    strict: str | None,
) -> None:
    """What a router reported may lag a move: a strict listing reads its dataset."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    async def command(command: Any, **kwargs: Any) -> Any:
        assert isinstance(command, Management.GetActiveDatasetRequest)
        if isinstance(answer, Exception):
            raise answer
        return {"dataset": b64encode(bytes.fromhex(answer)).decode()}

    matter_client.send_device_command.side_effect = command
    (entry,) = hass.config_entries.async_entries("matter")
    manager = MatterBorderRouterManager(hass, entry.entry_id, matter_client)

    (cached,) = await manager.async_get_routers()
    assert cached.extended_pan_id == ROUTER_XPAN
    if strict is None:
        with pytest.raises(BorderRoutersUnread):
            await manager.async_get_routers(unreadable_raises=True)
    else:
        (read,) = await manager.async_get_routers(unreadable_raises=True)
        assert read.extended_pan_id == strict


@pytest.mark.parametrize(
    ("answer", "listed"),
    [
        pytest.param(DATASET_1, [ROUTER_XPAN], id="provisioned"),
        pytest.param("", [], id="unprovisioned"),
    ],
)
async def test_a_strict_listing_reads_a_router_that_reported_no_network(
    hass: HomeAssistant, matter_client: MagicMock, answer: str, listed: list[str]
) -> None:
    """Another controller may have provisioned it since: a strict listing reads it."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes=NO_TIMESTAMP,
    )

    async def command(command: Any, **kwargs: Any) -> Any:
        assert isinstance(command, Management.GetActiveDatasetRequest)
        return {"dataset": b64encode(bytes.fromhex(answer)).decode()}

    matter_client.send_device_command.side_effect = command
    (entry,) = hass.config_entries.async_entries("matter")
    manager = MatterBorderRouterManager(hass, entry.entry_id, matter_client)

    assert await manager.async_get_routers() == []
    routers = await manager.async_get_routers(unreadable_raises=True)
    assert [router.extended_pan_id for router in routers] == listed
    for router in routers:
        assert not await manager.async_has_pending_dataset(router)


async def test_a_router_provisioned_elsewhere_holds_another_writer_back(
    hass: HomeAssistant, matter_client: MagicMock, router: dict[str, Any]
) -> None:
    """Before it reports its network, its pending dataset keeps a change off."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client, override_attributes=NO_TIMESTAMP
    )
    router["pending"] = 2
    writer = _OtherWriter()
    async_register_border_router_manager(hass, writer)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, ROUTER_XPAN)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert writer.written == []


async def test_a_failed_read_is_reported(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """A router that cannot be read reports a failed dataset read."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    (entry,) = hass.config_entries.async_entries("matter")
    manager = MatterBorderRouterManager(hass, entry.entry_id, matter_client)
    (router,) = await manager.async_get_routers()
    matter_client.send_device_command.side_effect = NotConnected()
    matter_client.read_attribute.side_effect = NotConnected()

    with pytest.raises(HomeAssistantError) as exc_info:
        await manager.async_get_active_dataset(router)
    assert exc_info.value.translation_key == "thread_dataset_read_failed"

    with pytest.raises(HomeAssistantError) as exc_info:
        await manager.async_has_pending_dataset(router)
    assert exc_info.value.translation_key == "thread_dataset_read_failed"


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
    # A timed request, as the cluster requires for it
    (sent,) = [
        call
        for call in matter_client.send_device_command.call_args_list
        if call.kwargs["command"] is request
    ]
    assert sent.kwargs["timed_request_timeout_ms"]
    # Moves of Matter devices wait, and so do other writes to either network.
    assert network_change_pending(hass)
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(ROUTER_XPAN) == 300
    assert windows.seconds_left(PREFERRED_XPAN) == 300


async def test_merge_holds_moves_for_the_delay_written(
    hass: HomeAssistant, matter_client: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Moves of Matter devices wait out the delay the pending dataset carries."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    with (
        patch("homeassistant.components.thread.network_change.CHANGE_DELAY", 600_000),
        patch(
            "homeassistant.components.thread.network_change.KEY_CHANGE_DELAY", 600_000
        ),
    ):
        assert await async_merge_network(hass, ROUTER_XPAN) == 600

    freezer.tick(599)
    assert network_change_pending(hass)
    freezer.tick(2)
    assert not network_change_pending(hass)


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


async def test_merge_refused_when_the_router_changes_meanwhile(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """The router's dataset is read again right before the write."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    answer = matter_client.send_device_command.side_effect
    asked = 0

    async def changed_after_the_first_ask(**kwargs: Any) -> Any:
        nonlocal asked
        if isinstance(kwargs["command"], Management.GetActiveDatasetRequest):
            asked += 1
            # Another controller changed the router after it was judged.
            if asked > 1:
                changed = bytes.fromhex(DATASET_1_LARGER_TIMESTAMP)
                return {"dataset": b64encode(changed).decode()}
        return await answer(**kwargs)

    matter_client.send_device_command.side_effect = changed_after_the_first_ask

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, ROUTER_XPAN)

    assert exc_info.value.translation_key == "router_dataset_changed"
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

    assert await async_rotate_network_key(hass, ROUTER_XPAN) == KEY_DELAY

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


async def test_merge_whose_read_before_the_write_fails_was_not_sent(
    hass: HomeAssistant, matter_client: MagicMock, router: dict[str, Any]
) -> None:
    """A read that fails right before the write leaves no change on its way."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    read = matter_client.read_attribute.side_effect
    pending_reads = 0

    async def fails_before_the_write(node_id: int, attribute_path: list[str]) -> Any:
        nonlocal pending_reads
        if "1/1106/5" in attribute_path:
            pending_reads += 1
            if pending_reads == 2:
                raise NotConnected
        return await read(node_id, attribute_path)

    matter_client.read_attribute.side_effect = fails_before_the_write

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, ROUTER_XPAN)

    assert exc_info.value.translation_key == "thread_dataset_push_failed"
    assert _pending_requests(matter_client) == []
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(ROUTER_XPAN) == 0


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
