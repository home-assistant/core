"""Test changing a Thread network through a managed border router."""

import asyncio
from collections.abc import Awaitable, Callable, Collection
import dataclasses
from typing import Any, override
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockUser, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components.thread import (
    BorderRouterManager,
    ManagedBorderRouter,
    async_add_dataset,
    async_get_propagation_windows,
    async_get_store,
    async_register_border_router_manager,
    discovery,
)
from homeassistant.components.thread.network_change import (
    async_change_channel,
    async_list_managed_networks,
    async_merge_network,
    async_move_network,
    async_other_border_routers,
    async_rotate_network_key,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from . import DATASET_1, DATASET_2, DATASET_3, LATE_TAKE_S

XPAN_1 = "1111111122222222"
XPAN_2 = "1111111122222233"
XPAN_3 = "1111111122222244"


def _with_timestamp(dataset: str, seconds: int) -> str:
    tlvs = tlv_parser.parse_tlv(dataset)
    tlvs[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, seconds
    )
    return tlv_parser.encode_tlv(tlvs)


def _with_channel(dataset: str, channel: int) -> str:
    tlvs = tlv_parser.parse_tlv(dataset)
    tlvs[MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(channel)
    return tlv_parser.encode_tlv(tlvs)


class FakeManager(BorderRouterManager):
    """Border routers kept in memory."""

    integration = "fake"
    write_timeout = 60

    def __init__(self, routers: dict[str, str]) -> None:
        """Hold routers by name, each with the active dataset it runs."""
        self.active = {name: bytes.fromhex(tlv) for name, tlv in routers.items()}
        self.pending: dict[str, bytes] = {}
        self.written: list[tuple[str, bytes]] = []
        self.border_agents: dict[str, str] = {}
        self.pins: dict[str, int] = {}
        self.merged: list[bytes] = []
        self.changed_networks: list[set[str]] = []
        self.write_error: HomeAssistantError | None = None
        self.in_flight = False
        self.list_error: Exception | None = None
        # A failed write that the router took all the same
        self.lands_anyway = False
        self.read_hook: Callable[[], Awaitable[None]] | None = None
        # Runs before a write is checked and sent, as a router's reads do
        self.write_hook: Callable[[], Awaitable[None]] | None = None

    def _xpan(self, name: str) -> str:
        return str(
            tlv_parser.parse_tlv(self.active[name].hex())[MeshcopTLVType.EXTPANID]
        ).lower()

    @override
    async def async_get_routers(self) -> list[ManagedBorderRouter]:
        if self.list_error:
            raise self.list_error
        return [
            ManagedBorderRouter(
                key=name,
                extended_pan_id=self._xpan(name),
                name=name,
                integration=self.integration,
                border_agent_id=self.border_agents.get(name),
            )
            for name in self.active
        ]

    @override
    async def async_get_active_dataset(
        self, router: ManagedBorderRouter
    ) -> bytes | None:
        if self.read_hook is not None:
            await self.read_hook()
        return self.active.get(str(router.key))

    @override
    async def async_has_pending_dataset(self, router: ManagedBorderRouter) -> bool:
        return str(router.key) in self.pending

    @override
    async def async_set_pending_dataset(
        self, router: ManagedBorderRouter, dataset: bytes, check: Callable[[], None]
    ) -> None:
        if self.write_hook is not None:
            await self.write_hook()
        check()
        if self.write_error and not self.lands_anyway:
            raise self.write_error
        self.written.append((str(router.key), dataset))
        self.pending[str(router.key)] = dataset
        if self.write_error:
            raise self.write_error

    @override
    async def async_write_in_flight(
        self, router: ManagedBorderRouter, err: HomeAssistantError
    ) -> bool:
        return self.in_flight

    @override
    async def async_get_pinned_channels(
        self, extended_pan_id: str, channel: int
    ) -> set[int]:
        return {
            pin
            for name, pin in self.pins.items()
            if self._xpan(name) == extended_pan_id and pin != channel
        }

    @override
    async def async_network_changed(
        self, dataset: bytes, extended_pan_ids: Collection[str]
    ) -> None:
        self.merged.append(dataset)
        self.changed_networks.append(set(extended_pan_ids))


@pytest.fixture
async def preferred(hass: HomeAssistant) -> str:
    """Store DATASET_1 as the preferred network, DATASET_2 as another one."""
    await async_add_dataset(hass, "test", DATASET_1)
    await async_add_dataset(hass, "test", DATASET_2)
    store = await async_get_store(hass)
    dataset_id = next(
        entry.id
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_1
    )
    store.preferred_dataset = dataset_id
    return dataset_id


def _register(hass: HomeAssistant, routers: dict[str, str]) -> FakeManager:
    manager = FakeManager(routers)
    async_register_border_router_manager(hass, manager)
    return manager


def _parsed(tlvs: bytes) -> dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]:
    return tlv_parser.parse_tlv(tlvs.hex())


async def test_list_managed_networks(hass: HomeAssistant, preferred: str) -> None:
    """One router per network, the preferred one included."""
    _register(
        hass,
        {"a": DATASET_1, "b": DATASET_2, "c": _with_timestamp(DATASET_2, 5)},
    )
    failing = _register(hass, {"d": DATASET_3})
    failing.list_error = HomeAssistantError("unreachable")

    routers = await async_list_managed_networks(hass)

    assert [(router.extended_pan_id, router.name) for router in routers] == [
        (XPAN_1, "a"),
        (XPAN_2, "b"),
    ]


async def test_list_managed_networks_without_preferred(
    hass: HomeAssistant,
) -> None:
    """A network is listed whether or not one is preferred."""
    _register(hass, {"b": DATASET_2})
    (router,) = await async_list_managed_networks(hass)
    assert router.extended_pan_id == XPAN_2


async def test_merge(hass: HomeAssistant, preferred: str) -> None:
    """The router gets the preferred dataset stamped above both networks."""
    other = _register(hass, {"a": _with_timestamp(DATASET_1, 70)})
    manager = _register(hass, {"b": _with_timestamp(DATASET_2, 40)})
    await async_add_dataset(hass, "test", _with_timestamp(DATASET_1, 70))

    assert await async_merge_network(hass, XPAN_2.upper()) == 300

    assert [name for name, _ in manager.written] == ["b"]
    pending = _parsed(manager.written[0][1])
    stamp = pending[MeshcopTLVType.ACTIVETIMESTAMP]
    assert isinstance(stamp, tlv_parser.Timestamp)
    assert stamp.seconds == 71
    delay = pending[MeshcopTLVType.DELAYTIMER]
    assert isinstance(delay, tlv_parser.DelayTimer)
    assert delay.delay == 300_000
    expected = tlv_parser.parse_tlv(DATASET_1)
    for tag in (MeshcopTLVType.EXTPANID, MeshcopTLVType.NETWORKKEY):
        assert pending[tag] == expected[tag]

    store = await async_get_store(hass)
    assert store.preferred_dataset == preferred
    stored = store.async_get(preferred)
    assert stored is not None
    stored_stamp = stored.dataset[MeshcopTLVType.ACTIVETIMESTAMP]
    assert isinstance(stored_stamp, tlv_parser.Timestamp)
    assert stored_stamp.seconds == 71
    assert MeshcopTLVType.DELAYTIMER not in stored.dataset

    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_1) == 300
    assert windows.seconds_left(XPAN_2) == 300
    assert manager.merged == other.merged
    assert len(manager.merged) == 1
    assert _parsed(manager.merged[0]) == stored.dataset
    assert manager.changed_networks == [{XPAN_1, XPAN_2}]


async def test_merge_through_preferred_border_agent(
    hass: HomeAssistant, preferred: str
) -> None:
    """The network's preferred border agent is used when it is managed."""
    dataset = _with_timestamp(DATASET_2, 2)
    manager = _register(hass, {"b": dataset, "c": dataset})
    manager.border_agents = {"b": "aa" * 16, "c": "cc" * 16}
    await async_add_dataset(
        hass,
        "test",
        dataset,
        preferred_border_agent_id="cc" * 16,
        preferred_extended_address="11" * 8,
    )

    await async_merge_network(hass, XPAN_2)

    assert [name for name, _ in manager.written] == ["c"]


@pytest.mark.parametrize(
    ("network", "error"),
    [
        (XPAN_1, "already_preferred"),
        (XPAN_3, "no_border_router"),
    ],
)
async def test_merge_refused_network(
    hass: HomeAssistant, preferred: str, network: str, error: str
) -> None:
    """The preferred network itself, or one without a router, is refused."""
    manager = _register(hass, {"a": DATASET_1, "b": DATASET_2})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, network)

    assert exc_info.value.translation_key == error
    assert manager.written == []


async def test_merge_without_preferred(hass: HomeAssistant) -> None:
    """Without a preferred network nothing merges."""
    manager = _register(hass, {"b": DATASET_2})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "no_preferred_network"
    assert manager.written == []


async def test_merge_into_incomplete_dataset(hass: HomeAssistant) -> None:
    """A preferred dataset that does not name the whole network is refused."""
    tlvs = tlv_parser.parse_tlv(DATASET_1)
    del tlvs[MeshcopTLVType.PSKC]
    await async_add_dataset(hass, "test", tlv_parser.encode_tlv(tlvs))
    store = await async_get_store(hass)
    store.preferred_dataset = next(iter(store.datasets))
    manager = _register(hass, {"b": DATASET_2})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "preferred_dataset_incomplete"
    assert manager.written == []


@pytest.mark.parametrize("propagating", [XPAN_1, XPAN_2])
async def test_merge_while_propagating(
    hass: HomeAssistant, preferred: str, propagating: str
) -> None:
    """A change still propagating on either network refuses the merge."""
    manager = _register(hass, {"b": DATASET_2})
    windows = await async_get_propagation_windows(hass)

    async def write() -> None:
        return None

    async def not_in_flight(err: HomeAssistantError) -> bool:
        return False

    await windows.async_write(
        (propagating,), 120, write, write_timeout=60, in_flight=not_in_flight
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "dataset_propagating"
    assert exc_info.value.translation_placeholders == {"remaining": "120"}
    assert manager.written == []


@pytest.mark.parametrize("active", [None, DATASET_3])
async def test_merge_router_moved(
    hass: HomeAssistant, preferred: str, active: str | None
) -> None:
    """A router no longer on the network refuses the merge."""
    manager = _register(hass, {"b": DATASET_2})
    original = manager.async_get_active_dataset

    async def moved(router: ManagedBorderRouter) -> bytes | None:
        await original(router)
        return None if active is None else bytes.fromhex(active)

    manager.async_get_active_dataset = moved  # type: ignore[method-assign]

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "router_moved"
    assert manager.written == []


async def test_merge_with_pending_dataset(hass: HomeAssistant, preferred: str) -> None:
    """A router holding a pending dataset refuses the merge."""
    manager = _register(hass, {"b": DATASET_2})
    manager.pending["b"] = bytes.fromhex(DATASET_3)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert manager.written == []


async def test_merge_off_pinned_channel(hass: HomeAssistant, preferred: str) -> None:
    """A radio of the network pinned to another channel refuses the merge."""
    manager = _register(hass, {"b": DATASET_2})
    pinned = _register(hass, {"c": _with_channel(DATASET_2, 20)})
    pinned.pins = {"c": 20}
    on_target = _register(hass, {"d": DATASET_1})
    on_target.pins = {"d": 25}

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "channel_conflict"
    assert exc_info.value.translation_placeholders == {
        "channel": "15",
        "pinned": "20",
    }
    assert manager.written == []


async def test_merge_on_pinned_channel(hass: HomeAssistant, preferred: str) -> None:
    """A radio pinned to the preferred network's channel lets the merge go."""
    manager = _register(hass, {"b": DATASET_2})
    manager.pins = {"b": 15}

    await async_merge_network(hass, XPAN_2)

    assert len(manager.written) == 1


async def test_merge_preferred_changed(hass: HomeAssistant, preferred: str) -> None:
    """A preferred dataset changed while the merge was prepared refuses it."""
    manager = _register(hass, {"b": DATASET_2})
    original = manager.async_has_pending_dataset

    async def import_meanwhile(router: ManagedBorderRouter) -> bool:
        await async_add_dataset(hass, "test", _with_timestamp(DATASET_1, 9))
        return await original(router)

    manager.async_has_pending_dataset = import_meanwhile  # type: ignore[method-assign]

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "preferred_dataset_changed"
    assert manager.written == []


async def test_merge_preferred_changed_while_window_saved(
    hass: HomeAssistant, preferred: str
) -> None:
    """A preferred dataset changed while the window is saved refuses the write."""
    manager = _register(hass, {"b": DATASET_2})
    windows = await async_get_propagation_windows(hass)
    original = windows._store.async_save
    saves = 0

    async def import_on_first_save(data: Any) -> None:
        nonlocal saves
        saves += 1
        if saves == 1:
            await async_add_dataset(hass, "test", _with_timestamp(DATASET_1, 9))
        await original(data)

    with (
        patch.object(windows._store, "async_save", import_on_first_save),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "preferred_dataset_changed"
    assert manager.written == []
    # Nothing was sent, so the window is handed back.
    assert windows.seconds_left(XPAN_1) == 0
    assert windows.seconds_left(XPAN_2) == 0


async def test_merge_router_outdated(hass: HomeAssistant, preferred: str) -> None:
    """A router behind the stored dataset of its network is not written to."""
    manager = _register(hass, {"b": DATASET_2})
    await async_add_dataset(hass, "test", _with_timestamp(DATASET_2, 9))

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "router_dataset_outdated"
    assert exc_info.value.translation_placeholders == {"router": "b"}
    assert manager.written == []


async def test_merge_router_apart_from_the_store(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router running another dataset at the stored timestamp is not written to."""
    manager = _register(hass, {"b": DATASET_2})
    store = await async_get_store(hass)
    (entry,) = (
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    )
    renamed = tlv_parser.parse_tlv(DATASET_2)
    renamed[MeshcopTLVType.NETWORKNAME] = tlv_parser.NetworkName(
        MeshcopTLVType.NETWORKNAME, b"Renamed"
    )
    store.datasets[entry.id] = dataclasses.replace(
        entry, tlv=tlv_parser.encode_tlv(renamed)
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "router_dataset_outdated"
    assert manager.written == []


async def test_list_catches_up_with_routers(
    hass: HomeAssistant, preferred: str
) -> None:
    """Listing stores the newer dataset a router of a stored network runs."""
    _register(
        hass,
        {
            "a": DATASET_1,
            "b": _with_timestamp(DATASET_2, 7),
            "c": DATASET_3,
        },
    )

    await async_list_managed_networks(hass)

    store = await async_get_store(hass)
    by_network = {
        entry.extended_pan_id.lower(): entry for entry in store.datasets.values()
    }
    stamp = by_network[XPAN_2].dataset[MeshcopTLVType.ACTIVETIMESTAMP]
    assert isinstance(stamp, tlv_parser.Timestamp)
    assert stamp.seconds == 7
    # A network the store does not know is not added.
    assert XPAN_3 not in by_network
    assert len(store.datasets) == 2


async def test_list_catches_up_with_every_router(
    hass: HomeAssistant, preferred: str
) -> None:
    """A newer dataset on a later router of a network is stored too."""
    _register(hass, {"b": DATASET_2, "c": _with_timestamp(DATASET_2, 7)})

    (listed,) = await async_list_managed_networks(hass)

    assert listed.key == "b"
    store = await async_get_store(hass)
    (entry,) = (
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    )
    stamp = entry.dataset[MeshcopTLVType.ACTIVETIMESTAMP]
    assert isinstance(stamp, tlv_parser.Timestamp)
    assert stamp.seconds == 7


async def test_list_does_not_bring_back_a_deleted_network(
    hass: HomeAssistant, preferred: str
) -> None:
    """A network deleted while its router is read stays deleted."""
    manager = _register(hass, {"b": _with_timestamp(DATASET_2, 7)})
    store = await async_get_store(hass)
    (stored,) = (
        entry.id
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    )

    async def delete() -> None:
        store.async_delete(stored)

    manager.read_hook = delete
    await async_list_managed_networks(hass)

    assert all(
        entry.extended_pan_id.lower() != XPAN_2 for entry in store.datasets.values()
    )


async def test_list_does_not_wait_for_a_dataset_read(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router that does not answer the read is listed without catching up."""
    manager = _register(hass, {"b": _with_timestamp(DATASET_2, 7)})
    never = asyncio.Event()

    async def hang() -> None:
        await never.wait()

    manager.read_hook = hang
    with patch("homeassistant.components.thread.network_change.LIST_TIMEOUT", 0.01):
        async with asyncio.timeout(1):
            (listed,) = await async_list_managed_networks(hass)

    assert listed.key == "b"


async def test_merge_refused_when_the_network_is_stored_meanwhile(
    hass: HomeAssistant, preferred: str
) -> None:
    """A dataset of the network stored after the router was judged calls the merge off."""
    manager = _register(hass, {"b": DATASET_2})

    async def import_newer() -> None:
        await async_add_dataset(hass, "test", _with_timestamp(DATASET_2, 7))

    manager.write_hook = import_newer
    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "network_dataset_changed"
    assert manager.written == []
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_2) == 0


async def test_an_unknown_outcome_is_stored_once_through(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """A change the router took without answering is stored once it took effect."""
    manager = _register(hass, {"b": DATASET_2})
    manager.write_error = HomeAssistantError("timed out")
    manager.in_flight = True
    manager.lands_anyway = True

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)
    assert exc_info.value.translation_key == "change_outcome_unknown"
    assert exc_info.value.translation_placeholders is not None

    ((_, written),) = manager.written
    applied = _parsed(written)
    applied.pop(MeshcopTLVType.PENDINGTIMESTAMP)
    applied.pop(MeshcopTLVType.DELAYTIMER)
    manager.active["b"] = bytes.fromhex(tlv_parser.encode_tlv(applied))
    freezer.tick(int(exc_info.value.translation_placeholders["remaining"]))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await async_get_store(hass)
    (entry,) = (
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_1
    )
    assert (
        entry.dataset[MeshcopTLVType.ACTIVETIMESTAMP]
        == applied[MeshcopTLVType.ACTIVETIMESTAMP]
    )


async def test_merge_refused_while_the_target_changes(
    hass: HomeAssistant, preferred: str
) -> None:
    """A pending dataset on a router of the preferred network refuses the merge."""
    manager = _register(hass, {"a": DATASET_1, "b": DATASET_2})
    # Scheduled elsewhere: no window was opened here.
    manager.pending["a"] = bytes.fromhex(DATASET_1)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert exc_info.value.translation_placeholders == {"router": "a"}
    assert manager.written == []


async def test_merge_refused_while_another_router_of_the_network_changes(
    hass: HomeAssistant, preferred: str
) -> None:
    """A pending dataset on any router of the network merged refuses the merge."""
    manager = _register(hass, {"b": DATASET_2, "c": DATASET_2})
    # Scheduled elsewhere, and not on the router picked for the merge.
    manager.pending["c"] = bytes.fromhex(DATASET_3)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert exc_info.value.translation_placeholders == {"router": "c"}
    assert manager.written == []


async def test_merge_refused_when_the_preferred_network_changed_elsewhere(
    hass: HomeAssistant, preferred: str
) -> None:
    """A newer preferred dataset on one of its routers is stored, the merge refused."""
    newer = _with_timestamp(DATASET_1, 90)
    manager = _register(hass, {"a": newer, "b": DATASET_2})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "preferred_dataset_changed"
    assert manager.written == []
    store = await async_get_store(hass)
    assert newer in [entry.tlv for entry in store.datasets.values()]


async def test_merge_timestamp_exhausted(hass: HomeAssistant, preferred: str) -> None:
    """A timestamp that cannot go up refuses the merge."""
    manager = _register(hass, {"b": _with_timestamp(DATASET_2, 2**48 - 1)})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "timestamp_exhausted"
    assert manager.written == []


async def test_merge_write_failed(hass: HomeAssistant, preferred: str) -> None:
    """A write that sent nothing raises its error and changes nothing."""
    manager = _register(hass, {"b": DATASET_2})
    manager.write_error = HomeAssistantError("refused")
    store = await async_get_store(hass)
    before = store.async_get(preferred)

    with pytest.raises(HomeAssistantError, match="refused"):
        await async_merge_network(hass, XPAN_2)

    assert store.async_get(preferred) == before
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_1) == 0
    assert windows.seconds_left(XPAN_2) == 0
    assert manager.merged == []


async def test_merge_outcome_unknown(hass: HomeAssistant, preferred: str) -> None:
    """A write that may have landed keeps the windows but not the dataset."""
    manager = _register(hass, {"b": DATASET_2})
    manager.write_error = HomeAssistantError("timed out")
    manager.in_flight = True
    store = await async_get_store(hass)
    before = store.async_get(preferred)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "change_outcome_unknown"
    assert exc_info.value.translation_placeholders == {
        "router": "b",
        "remaining": str(300 + LATE_TAKE_S),
    }
    assert store.async_get(preferred) == before
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_1) == 300 + LATE_TAKE_S
    assert windows.seconds_left(XPAN_2) == 300 + LATE_TAKE_S


async def test_merge_store_discards(hass: HomeAssistant, preferred: str) -> None:
    """A newer dataset stored during the write is reported after the merge."""
    manager = _register(hass, {"b": DATASET_2})
    original = manager.async_set_pending_dataset

    async def import_during_write(
        router: ManagedBorderRouter, dataset: bytes, check: Callable[[], None]
    ) -> None:
        await original(router, dataset, check)
        await async_add_dataset(hass, "test", _with_timestamp(DATASET_1, 99))

    manager.async_set_pending_dataset = import_during_write  # type: ignore[method-assign]

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "dataset_discarded"
    assert len(manager.written) == 1


async def test_merge_ends_without_its_caller(
    hass: HomeAssistant, preferred: str
) -> None:
    """A merge the router took is stored and announced, its caller cancelled."""
    manager = _register(hass, {"b": DATASET_2})
    original = manager.async_set_pending_dataset
    accepted = asyncio.Event()
    release = asyncio.Event()

    async def accept_then_wait(
        router: ManagedBorderRouter, dataset: bytes, check: Callable[[], None]
    ) -> None:
        await original(router, dataset, check)
        accepted.set()
        await release.wait()

    manager.async_set_pending_dataset = accept_then_wait  # type: ignore[method-assign]
    caller = asyncio.create_task(async_merge_network(hass, XPAN_2))
    await accepted.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    release.set()
    await hass.async_block_till_done()

    ((_, written),) = manager.written
    assert len(manager.merged) == 1
    stamp = _parsed(written)[MeshcopTLVType.ACTIVETIMESTAMP]
    store = await async_get_store(hass)
    entry = store.async_get(preferred)
    assert entry is not None
    assert entry.dataset[MeshcopTLVType.ACTIVETIMESTAMP] == stamp


def _network_key(
    dataset: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem],
) -> bytes:
    return dataset[MeshcopTLVType.NETWORKKEY].data


async def test_rotate_network_key(hass: HomeAssistant, preferred: str) -> None:
    """The router gets its own dataset with a new key, stamped above the store's."""
    other = _register(hass, {"a": DATASET_1})
    manager = _register(hass, {"b": _with_timestamp(DATASET_2, 70)})
    await async_add_dataset(hass, "test", _with_timestamp(DATASET_2, 70))

    assert await async_rotate_network_key(hass, XPAN_2.upper()) == 300

    assert [name for name, _ in manager.written] == ["b"]
    assert other.written == []
    active = tlv_parser.parse_tlv(DATASET_2)
    pending = _parsed(manager.written[0][1])
    assert len(_network_key(pending)) == 16
    assert _network_key(pending) != _network_key(active)
    stamp = pending[MeshcopTLVType.ACTIVETIMESTAMP]
    assert isinstance(stamp, tlv_parser.Timestamp)
    assert stamp.seconds == 71
    delay = pending[MeshcopTLVType.DELAYTIMER]
    assert isinstance(delay, tlv_parser.DelayTimer)
    assert delay.delay == 300_000
    changed = {
        MeshcopTLVType.NETWORKKEY,
        MeshcopTLVType.ACTIVETIMESTAMP,
        MeshcopTLVType.PENDINGTIMESTAMP,
        MeshcopTLVType.DELAYTIMER,
    }
    assert {tag: item for tag, item in pending.items() if tag not in changed} == {
        tag: item for tag, item in active.items() if tag not in changed
    }

    store = await async_get_store(hass)
    assert store.preferred_dataset == preferred
    stored = next(
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    )
    assert _network_key(stored.dataset) == _network_key(pending)
    assert MeshcopTLVType.DELAYTIMER not in stored.dataset
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_2) == 300
    assert windows.seconds_left(XPAN_1) == 0
    assert [_parsed(dataset) for dataset in manager.merged] == [stored.dataset]


def _discovered(
    extended_pan_id: str, border_agent_id: str | None, vendor_name: str
) -> discovery.ThreadRouterDiscoveryData:
    return discovery.ThreadRouterDiscoveryData(
        instance_name=f"{vendor_name} border router",
        addresses=[],
        border_agent_id=border_agent_id,
        brand=None,
        extended_address="22" * 8,
        extended_pan_id=extended_pan_id,
        model_name=None,
        network_name=None,
        server=None,
        thread_version=None,
        unconfigured=None,
        vendor_name=vendor_name,
    )


@pytest.mark.parametrize(
    ("discovered", "others"),
    [
        pytest.param([("aa" * 16, "Home Assistant")], {}, id="managed"),
        pytest.param([(None, "Apple")], {XPAN_2: ["Apple"]}, id="no_border_agent_id"),
        pytest.param(
            [("bb" * 16, "Google")], {XPAN_2: ["Google"]}, id="another_border_agent_id"
        ),
        pytest.param(
            [("AA" * 16, "Home Assistant"), (None, "Apple"), ("bb" * 16, "Google")],
            {XPAN_2: ["Apple", "Google"]},
            id="mixed",
        ),
    ],
)
async def test_other_border_routers(
    hass: HomeAssistant,
    discovered: list[tuple[str | None, str]],
    others: dict[str, list[str]],
) -> None:
    """Border routers Home Assistant doesn't manage are named, by network."""
    manager = _register(hass, {"b": DATASET_2})
    manager.border_agents["b"] = "aa" * 16
    records = [_discovered(XPAN_2, agent, vendor) for agent, vendor in discovered]
    records.append(_discovered("ABCDEF0123456789", None, "Other network"))

    with patch(
        "homeassistant.components.thread.network_change.discovery.async_read_zeroconf_cache",
        return_value=records,
    ):
        assert await async_other_border_routers(hass) == {
            **others,
            "abcdef0123456789": ["Other network"],
        }


async def test_websocket_rotate_a_network_others_are_on(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, preferred: str
) -> None:
    """The panel learns of other border routers; the network still rotates."""
    assert await async_setup_component(hass, "thread", {})
    manager = _register(hass, {"b": DATASET_2})
    client = await hass_ws_client(hass)

    with patch(
        "homeassistant.components.thread.network_change.discovery.async_read_zeroconf_cache",
        return_value=[_discovered(XPAN_2, None, "Apple")],
    ):
        await client.send_json_auto_id({"type": "thread/list_managed_networks"})
        msg: dict[str, Any] = await client.receive_json()
        assert msg["result"]["networks"][0]["other_border_routers"] == ["Apple"]

        await client.send_json_auto_id(
            {"type": "thread/rotate_network_key", "extended_pan_id": XPAN_2}
        )
        msg = await client.receive_json()
        assert msg["success"]
        assert msg["result"] == {"delay": 300}
        assert len(manager.written) == 1


async def test_rotate_the_preferred_networks_key(
    hass: HomeAssistant, preferred: str
) -> None:
    """The preferred network's key rotates too, and it stays preferred."""
    manager = _register(hass, {"a": DATASET_1})

    await async_rotate_network_key(hass, XPAN_1)

    store = await async_get_store(hass)
    assert store.preferred_dataset == preferred
    stored = store.async_get(preferred)
    assert stored is not None
    assert _network_key(stored.dataset) == _network_key(_parsed(manager.written[0][1]))


async def test_a_new_key_takes_the_leaders_delay(
    hass: HomeAssistant, preferred: str
) -> None:
    """The leader delays a new key longer than a change that keeps it."""
    _register(hass, {"b": DATASET_2})
    _register(hass, {"c": DATASET_3})

    with patch("homeassistant.components.thread.network_change.CHANGE_DELAY", 60_000):
        # DATASET_1 and DATASET_2 share their network key.
        assert await async_merge_network(hass, XPAN_2) == 60
        assert await async_rotate_network_key(hass, XPAN_3) == 300


async def test_rotate_while_propagating(hass: HomeAssistant, preferred: str) -> None:
    """A change of the network still propagating refuses a new key."""
    manager = _register(hass, {"b": DATASET_2})
    await async_merge_network(hass, XPAN_2)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_rotate_network_key(hass, XPAN_1)

    assert exc_info.value.translation_key == "dataset_propagating"
    assert len(manager.written) == 1


async def test_rotate_without_a_router(hass: HomeAssistant) -> None:
    """A network without a managed router is refused."""
    _register(hass, {"b": DATASET_2})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_rotate_network_key(hass, XPAN_3)

    assert exc_info.value.translation_key == "no_border_router"


async def test_rotate_with_pending_dataset(hass: HomeAssistant) -> None:
    """A router holding a pending dataset gets no new key."""
    manager = _register(hass, {"b": DATASET_2})
    manager.pending["b"] = bytes.fromhex(DATASET_3)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_rotate_network_key(hass, XPAN_2)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert manager.written == []


async def test_rotate_incomplete_dataset(hass: HomeAssistant) -> None:
    """A router whose dataset does not name the whole network gets no new key."""
    tlvs = tlv_parser.parse_tlv(DATASET_2)
    del tlvs[MeshcopTLVType.PSKC]
    manager = _register(hass, {"b": tlv_parser.encode_tlv(tlvs)})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_rotate_network_key(hass, XPAN_2)

    assert exc_info.value.translation_key == "router_dataset_incomplete"
    assert manager.written == []


async def test_rotate_outcome_unknown(hass: HomeAssistant) -> None:
    """A write that may have landed keeps the window, and the store its key."""
    await async_add_dataset(hass, "test", DATASET_2)
    manager = _register(hass, {"b": DATASET_2})
    manager.write_error = HomeAssistantError("timed out")
    manager.in_flight = True
    store = await async_get_store(hass)
    before = next(iter(store.datasets.values()))

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_rotate_network_key(hass, XPAN_2)

    assert exc_info.value.translation_key == "change_outcome_unknown"
    assert next(iter(store.datasets.values())) == before
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_2) == 300 + LATE_TAKE_S


async def test_unregister(hass: HomeAssistant, preferred: str) -> None:
    """An unregistered manager's routers are gone."""
    unregister = async_register_border_router_manager(
        hass, FakeManager({"b": DATASET_2})
    )
    assert len(await async_list_managed_networks(hass)) == 1
    unregister()
    assert await async_list_managed_networks(hass) == []


async def test_websocket(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, preferred: str
) -> None:
    """The panel lists the managed networks and merges one."""
    assert await async_setup_component(hass, "thread", {})
    manager = _register(hass, {"b": DATASET_2})
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "thread/list_managed_networks"})
    msg: dict[str, Any] = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "networks": [
            {
                "extended_pan_id": XPAN_2,
                "border_router": {"name": "b", "integration": "fake"},
                "other_border_routers": [],
            }
        ]
    }

    await client.send_json_auto_id(
        {"type": "thread/merge_network", "extended_pan_id": XPAN_2}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"delay": 300}
    assert len(manager.written) == 1

    await client.send_json_auto_id(
        {"type": "thread/merge_network", "extended_pan_id": XPAN_2}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "home_assistant_error"
    assert "still spreading" in msg["error"]["message"]

    await client.send_json_auto_id(
        {"type": "thread/rotate_network_key", "extended_pan_id": XPAN_1}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert "still spreading" in msg["error"]["message"]


async def test_websocket_rotate_network_key(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """The panel rotates a network's key."""
    assert await async_setup_component(hass, "thread", {})
    manager = _register(hass, {"b": DATASET_2})
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "thread/rotate_network_key", "extended_pan_id": XPAN_2}
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"delay": 300}
    assert len(manager.written) == 1


@pytest.mark.parametrize(
    "command",
    [
        {"type": "thread/list_managed_networks"},
        {"type": "thread/merge_network", "extended_pan_id": XPAN_2},
        {"type": "thread/rotate_network_key", "extended_pan_id": XPAN_2},
        {"type": "thread/change_channel", "extended_pan_id": XPAN_2, "channel": 20},
    ],
)
async def test_websocket_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    command: dict[str, Any],
) -> None:
    """Both commands are for administrators."""
    assert await async_setup_component(hass, "thread", {})
    hass_admin_user.groups = []
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(command)
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"


async def _stored_id(hass: HomeAssistant, extended_pan_id: str) -> str:
    store = await async_get_store(hass)
    return next(
        entry.id
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == extended_pan_id
    )


async def test_move_through_the_router_named(
    hass: HomeAssistant, preferred: str
) -> None:
    """A move goes through the router it names."""
    manager = _register(hass, {"b": DATASET_2, "c": DATASET_2})

    await async_move_network(hass, XPAN_2, preferred, ("fake", "c"))

    assert [name for name, _ in manager.written] == ["c"]
    assert manager.changed_networks == [{XPAN_1, XPAN_2}]


async def test_move_onto_the_networks_own_dataset(
    hass: HomeAssistant, preferred: str
) -> None:
    """A network can be moved onto a dataset of its own, unlike a merge."""
    manager = _register(hass, {"b": DATASET_2})
    own = await _stored_id(hass, XPAN_2)

    assert await async_move_network(hass, XPAN_2, own, ("fake", "b")) == 300

    pending = _parsed(manager.written[0][1])
    assert str(pending[MeshcopTLVType.EXTPANID]).lower() == XPAN_2
    assert manager.changed_networks == [{XPAN_2}]


async def test_move_refused_when_the_other_network_changed_elsewhere(
    hass: HomeAssistant, preferred: str
) -> None:
    """A newer dataset on a router of the network moved onto refuses the move.

    Within its own network, a router ahead of the store is no reason to.
    """
    await async_add_dataset(hass, "test", DATASET_3)
    target = await _stored_id(hass, XPAN_3)
    newer = _with_timestamp(DATASET_3, 90)
    manager = _register(hass, {"b": _with_timestamp(DATASET_2, 90), "d": newer})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_move_network(hass, XPAN_2, target, ("fake", "b"))

    assert exc_info.value.translation_key == "dataset_changed"
    assert manager.written == []

    own = await _stored_id(hass, XPAN_2)
    assert await async_move_network(hass, XPAN_2, own, ("fake", "b")) == 300


async def test_move_refused(hass: HomeAssistant, preferred: str) -> None:
    """A move needs a stored, complete dataset and the router it names."""
    manager = _register(hass, {"b": DATASET_2})
    tlvs = tlv_parser.parse_tlv(DATASET_3)
    del tlvs[MeshcopTLVType.PSKC]
    await async_add_dataset(hass, "test", tlv_parser.encode_tlv(tlvs))
    incomplete = await _stored_id(hass, XPAN_3)

    for args, key in (
        (("unknown", ("fake", "b")), "dataset_gone"),
        ((incomplete, ("fake", "b")), "dataset_incomplete"),
        ((preferred, ("fake", "other")), "no_border_router"),
    ):
        with pytest.raises(HomeAssistantError) as exc_info:
            await async_move_network(hass, XPAN_2, *args)
        assert exc_info.value.translation_key == key
    assert manager.written == []


async def test_merge_while_devices_move(hass: HomeAssistant, preferred: str) -> None:
    """No network is changed while devices are moved onto it."""
    manager = _register(hass, {"b": DATASET_2})
    windows = await async_get_propagation_windows(hass)

    async with windows.async_hold((XPAN_1,), 900):
        with pytest.raises(HomeAssistantError) as exc_info:
            await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "network_devices_moving"
    assert manager.written == []


async def test_rotate_through_an_outdated_router(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router behind the stored dataset is no base for a new key."""
    manager = _register(hass, {"b": DATASET_2})
    await async_add_dataset(hass, "test", _with_timestamp(DATASET_2, 9))

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_rotate_network_key(hass, XPAN_2)

    assert exc_info.value.translation_key == "router_dataset_outdated"
    assert manager.written == []


async def test_rotate_refused_when_the_network_is_stored_meanwhile(
    hass: HomeAssistant, preferred: str
) -> None:
    """A dataset of the network stored after the router was judged calls it off."""
    manager = _register(hass, {"b": DATASET_2})

    async def import_newer() -> None:
        await async_add_dataset(hass, "test", _with_timestamp(DATASET_2, 7))

    manager.write_hook = import_newer
    with pytest.raises(HomeAssistantError) as exc_info:
        await async_rotate_network_key(hass, XPAN_2)

    assert exc_info.value.translation_key == "network_dataset_changed"
    assert manager.written == []


async def test_rotate_ends_without_its_caller(
    hass: HomeAssistant, preferred: str
) -> None:
    """A rotation the router took is stored, its caller cancelled."""
    manager = _register(hass, {"b": DATASET_2})
    original = manager.async_set_pending_dataset
    accepted = asyncio.Event()
    release = asyncio.Event()

    async def accept_then_wait(
        router: ManagedBorderRouter, dataset: bytes, check: Callable[[], None]
    ) -> None:
        await original(router, dataset, check)
        accepted.set()
        await release.wait()

    manager.async_set_pending_dataset = accept_then_wait  # type: ignore[method-assign]
    caller = asyncio.create_task(async_rotate_network_key(hass, XPAN_2))
    await accepted.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    release.set()
    await hass.async_block_till_done()

    ((_, written),) = manager.written
    store = await async_get_store(hass)
    (entry,) = (
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    )
    assert _network_key(entry.dataset) == _network_key(_parsed(written))


def _channel(dataset: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]) -> int:
    channel = dataset[MeshcopTLVType.CHANNEL]
    assert isinstance(channel, tlv_parser.Channel)
    return channel.channel


async def test_change_channel(hass: HomeAssistant, preferred: str) -> None:
    """The router gets its own dataset on the new channel, stamped above the store's."""
    other = _register(hass, {"a": DATASET_1})
    manager = _register(hass, {"b": _with_timestamp(DATASET_2, 70)})
    await async_add_dataset(hass, "test", _with_timestamp(DATASET_2, 70))

    assert await async_change_channel(hass, XPAN_2.upper(), 20) == 300

    assert [name for name, _ in manager.written] == ["b"]
    assert other.written == []
    active = tlv_parser.parse_tlv(DATASET_2)
    pending = _parsed(manager.written[0][1])
    assert _channel(pending) == 20
    stamp = pending[MeshcopTLVType.ACTIVETIMESTAMP]
    assert isinstance(stamp, tlv_parser.Timestamp)
    assert stamp.seconds == 71
    delay = pending[MeshcopTLVType.DELAYTIMER]
    assert isinstance(delay, tlv_parser.DelayTimer)
    assert delay.delay == 300_000
    changed = {
        MeshcopTLVType.CHANNEL,
        MeshcopTLVType.ACTIVETIMESTAMP,
        MeshcopTLVType.PENDINGTIMESTAMP,
        MeshcopTLVType.DELAYTIMER,
    }
    assert {tag: item for tag, item in pending.items() if tag not in changed} == {
        tag: item for tag, item in active.items() if tag not in changed
    }

    store = await async_get_store(hass)
    assert store.preferred_dataset == preferred
    stored = next(
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    )
    assert _channel(stored.dataset) == 20
    assert MeshcopTLVType.DELAYTIMER not in stored.dataset
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_2) == 300
    assert windows.seconds_left(XPAN_1) == 0
    assert [_parsed(dataset) for dataset in manager.merged] == [stored.dataset]


@pytest.mark.parametrize(
    ("channel", "translation_key"),
    [(10, "invalid_channel"), (27, "invalid_channel"), (15, "channel_unchanged")],
)
async def test_change_channel_to_an_unusable_channel(
    hass: HomeAssistant, channel: int, translation_key: str
) -> None:
    """A channel outside 11 to 26, or the one the network is on, is refused."""
    manager = _register(hass, {"b": DATASET_2})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_change_channel(hass, XPAN_2, channel)

    assert exc_info.value.translation_key == translation_key
    assert manager.written == []


async def test_change_channel_off_a_pinned_channel(hass: HomeAssistant) -> None:
    """A radio of the network shared with another protocol keeps its channel."""
    manager = _register(hass, {"b": DATASET_2})
    manager.pins["b"] = 15

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_change_channel(hass, XPAN_2, 20)

    assert exc_info.value.translation_key == "channel_pinned"
    assert exc_info.value.translation_placeholders == {"pinned": "15"}
    assert manager.written == []


async def test_change_channel_while_another_router_changes(
    hass: HomeAssistant,
) -> None:
    """A pending dataset on any router of the network refuses the change."""
    manager = _register(hass, {"b": DATASET_2, "c": DATASET_2})
    manager.pending["c"] = bytes.fromhex(DATASET_3)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_change_channel(hass, XPAN_2, 20)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert exc_info.value.translation_placeholders == {"router": "c"}
    assert manager.written == []


async def test_change_channel_incomplete_dataset(hass: HomeAssistant) -> None:
    """A router whose dataset does not name the whole network is refused."""
    tlvs = tlv_parser.parse_tlv(DATASET_2)
    del tlvs[MeshcopTLVType.PSKC]
    manager = _register(hass, {"b": tlv_parser.encode_tlv(tlvs)})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_change_channel(hass, XPAN_2, 20)

    assert exc_info.value.translation_key == "router_dataset_incomplete"
    assert manager.written == []


async def test_change_channel_while_propagating(
    hass: HomeAssistant, preferred: str
) -> None:
    """A change of the network still propagating refuses another channel."""
    manager = _register(hass, {"b": DATASET_2})
    await async_merge_network(hass, XPAN_2)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_change_channel(hass, XPAN_1, 20)

    assert exc_info.value.translation_key == "dataset_propagating"
    assert len(manager.written) == 1


async def test_websocket_change_channel(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """The panel moves a network to another channel, within 11 to 26."""
    assert await async_setup_component(hass, "thread", {})
    manager = _register(hass, {"b": DATASET_2})
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "thread/change_channel", "extended_pan_id": XPAN_2, "channel": 27}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"

    await client.send_json_auto_id(
        {"type": "thread/change_channel", "extended_pan_id": XPAN_2, "channel": 20}
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"delay": 300}
    assert _channel(_parsed(manager.written[0][1])) == 20
