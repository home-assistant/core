"""Test changing a Thread network through a managed border router."""

import asyncio
from collections.abc import Awaitable, Callable, Collection, Coroutine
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
    BorderRoutersUnread,
    ManagedBorderRouter,
    NetworkDatasetConflict,
    active_timestamp,
    async_add_dataset,
    async_check_no_pending_dataset,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_store,
    async_get_unconfirmed_changes,
    async_newest_elsewhere,
    async_register_border_router_manager,
    discovery,
)
from homeassistant.components.thread.const import DOMAIN
from homeassistant.components.thread.dataset_store import DatasetStore
from homeassistant.components.thread.network_change import (
    async_change_channel,
    async_drop_unless_landed,
    async_list_managed_networks,
    async_list_managed_networks_with_others,
    async_merge_network,
    async_move_network,
    async_notify_network_stored,
    async_rotate_network_key,
)
from homeassistant.components.thread.pending_dataset import (
    READ_BACK_RETRY_S,
    READ_BACK_SLOW_RETRY_S,
    READ_BACK_TRIES,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import (
    DATASET_1,
    DATASET_2,
    DATASET_3,
    KEY_DELAY,
    LATE_TAKE_S,
    PROPAGATION_WINDOWS_STORAGE_KEY,
    PROPAGATION_WINDOWS_STORAGE_VERSION,
    UNCONFIRMED_CHANGES_STORAGE_KEY,
    UNCONFIRMED_CHANGES_STORAGE_VERSION,
    async_open_window,
)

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
        # Routers that keep a pending dataset to themselves
        self.legacy: set[str] = set()
        self.pins: dict[str, int] = {}
        self.merged: list[bytes] = []
        self.changed_networks: list[set[str]] = []
        self.write_error: HomeAssistantError | None = None
        self.in_flight = False
        self.list_error: Exception | None = None
        # Holds a router it cannot read besides the ones listed
        self.unreadable_router = False
        # Routers the cached listing leaves out, as one that has not reported
        # its network yet
        self.unreported: set[str] = set()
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
    async def async_get_routers(
        self, *, unreadable_raises: bool = False
    ) -> list[ManagedBorderRouter]:
        if self.list_error:
            raise self.list_error
        routers = [
            ManagedBorderRouter(
                key=name,
                extended_pan_id=self._xpan(name),
                name=name,
                integration=self.integration,
                border_agent_id=self.border_agents.get(name),
                takes_pending_dataset=name not in self.legacy,
            )
            for name in self.active
            if unreadable_raises or name not in self.unreported
        ]
        if self.unreadable_router and unreadable_raises:
            raise BorderRoutersUnread(routers, "A router cannot be read")
        return routers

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
        self,
        router: ManagedBorderRouter,
        dataset: bytes,
        check: Callable[[], Awaitable[None]],
    ) -> None:
        if self.write_hook is not None:
            await self.write_hook()
        await check()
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

    def apply_pending(self) -> None:
        """Run the pending datasets, as the network does once their delay is over."""
        for name, dataset in self.pending.items():
            applied = _parsed(dataset)
            del applied[MeshcopTLVType.PENDINGTIMESTAMP]
            del applied[MeshcopTLVType.DELAYTIMER]
            self.active[name] = bytes.fromhex(tlv_parser.encode_tlv(applied))
        self.pending.clear()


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


async def _wait(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(seconds)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _record(
    hass_storage: dict[str, Any], extended_pan_id: str, until: tuple[int, int]
) -> None:
    """Have a change of the network await confirmation at startup."""
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        "data": {
            extended_pan_id: {
                "until": list(until),
                "written": dt_util.utcnow().timestamp(),
                "generation": "a",
            }
        },
    }


async def _unreadable() -> None:
    raise HomeAssistantError("unreachable")


def _timestamp_of(tlvs: bytes) -> int:
    stamp = _parsed(tlvs)[MeshcopTLVType.ACTIVETIMESTAMP]
    assert isinstance(stamp, tlv_parser.Timestamp)
    return stamp.seconds


def _stored_stamp(store: DatasetStore, dataset_id: str) -> int:
    entry = store.async_get(dataset_id)
    assert entry is not None
    stamp = entry.dataset[MeshcopTLVType.ACTIVETIMESTAMP]
    assert isinstance(stamp, tlv_parser.Timestamp)
    return stamp.seconds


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


async def test_listing_a_newer_dataset_tells_the_managers(
    hass: HomeAssistant, preferred: str
) -> None:
    """A newer dataset the listing finds and stores is announced to the managers."""
    newer = _with_timestamp(DATASET_2, 9)
    manager = _register(hass, {"b": newer})

    await async_list_managed_networks(hass)

    assert [_parsed(dataset) for dataset in manager.merged] == [
        tlv_parser.parse_tlv(newer)
    ]
    assert manager.changed_networks == [{XPAN_2}]


async def test_list_managed_networks_without_preferred(
    hass: HomeAssistant,
) -> None:
    """A network is listed whether or not one is preferred."""
    _register(hass, {"b": DATASET_2})
    (router,) = await async_list_managed_networks(hass)
    assert router.extended_pan_id == XPAN_2


async def _assert_refused_once_stopping(
    hass: HomeAssistant, manager: FakeManager, change: Coroutine[Any, Any, int]
) -> None:
    """Have a change wait for the dataset lock until Home Assistant stops."""
    lock = async_get_dataset_lock(hass)
    await lock.acquire()
    caller = asyncio.create_task(change)
    for _ in range(5):
        await asyncio.sleep(0)
    stop = asyncio.create_task(hass.async_stop(force=True))
    for _ in range(20):
        if hass.state is not CoreState.running:
            break
        await asyncio.sleep(0)
    assert hass.state is CoreState.stopping
    lock.release()
    with pytest.raises(HomeAssistantError) as exc_info:
        await caller
    await stop

    assert exc_info.value.translation_key == "stopping"
    assert manager.written == []


async def test_merge(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """The router gets the preferred dataset stamped above both networks.

    The store follows once the network runs it, and the managers are told.
    """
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

    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_1) == 300
    assert windows.seconds_left(XPAN_2) == 300
    store = await async_get_store(hass)
    assert _stored_stamp(store, preferred) == 70
    assert manager.merged == []

    manager.apply_pending()
    await _wait(hass, freezer, 300)

    assert store.preferred_dataset == preferred
    assert _stored_stamp(store, preferred) == 71
    stored = store.async_get(preferred)
    assert stored is not None
    assert MeshcopTLVType.DELAYTIMER not in stored.dataset
    assert manager.merged == other.merged
    assert len(manager.merged) == 1
    assert _parsed(manager.merged[0]) == stored.dataset
    assert manager.changed_networks == [{XPAN_1, XPAN_2}]


async def test_merge_with_another_network_key(
    hass: HomeAssistant, preferred: str
) -> None:
    """A merge that changes the network key waits Thread's extended delay."""
    other_key = tlv_parser.parse_tlv(_with_timestamp(DATASET_2, 40))
    other_key[MeshcopTLVType.NETWORKKEY] = tlv_parser.MeshcopTLVItem(
        MeshcopTLVType.NETWORKKEY, bytes.fromhex("ff" * 16)
    )
    manager = _register(hass, {"b": tlv_parser.encode_tlv(other_key)})

    assert await async_merge_network(hass, XPAN_2) == 8 * 60 * 60

    delay = _parsed(manager.written[0][1])[MeshcopTLVType.DELAYTIMER]
    assert isinstance(delay, tlv_parser.DelayTimer)
    assert delay.delay == 8 * 60 * 60 * 1000
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_2) == 8 * 60 * 60


@pytest.mark.parametrize("stored_agent", ["cc" * 16, "CC" * 16])
async def test_merge_through_preferred_border_agent(
    hass: HomeAssistant, preferred: str, stored_agent: str
) -> None:
    """The network's preferred border agent is used when it is managed.

    The stored ID matches in any case.
    """
    dataset = _with_timestamp(DATASET_2, 2)
    manager = _register(hass, {"b": dataset, "c": dataset})
    manager.border_agents = {"b": "aa" * 16, "c": "cc" * 16}
    await async_add_dataset(
        hass,
        "test",
        dataset,
        preferred_border_agent_id=stored_agent,
        preferred_extended_address="11" * 8,
    )

    await async_merge_network(hass, XPAN_2)

    assert [name for name, _ in manager.written] == ["c"]


async def test_merge_passes_over_a_router_that_takes_no_pending_dataset(
    hass: HomeAssistant, preferred: str
) -> None:
    """The preferred border agent carries no merge when it takes no pending dataset."""
    dataset = _with_timestamp(DATASET_2, 2)
    manager = _register(hass, {"b": dataset, "c": dataset})
    manager.border_agents = {"b": "aa" * 16, "c": "cc" * 16}
    manager.legacy = {"c"}
    await async_add_dataset(
        hass,
        "test",
        dataset,
        preferred_border_agent_id="cc" * 16,
        preferred_extended_address="11" * 8,
    )

    await async_merge_network(hass, XPAN_2)

    assert [name for name, _ in manager.written] == ["b"]


async def test_merge_refused_without_a_router_that_takes_pending_datasets(
    hass: HomeAssistant, preferred: str
) -> None:
    """Routers that keep a pending dataset to themselves carry no merge."""
    manager = _register(hass, {"b": DATASET_2})
    manager.legacy = {"b"}

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "border_routers_unsupported"
    assert manager.written == []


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
    await async_open_window(hass, propagating, 120)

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
    on_20 = _with_timestamp(_with_channel(DATASET_2, 20), 2)
    manager = _register(hass, {"b": on_20})
    pinned = _register(hass, {"c": on_20})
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


class _MovingManager(FakeManager):
    """Lists c on the network it leaves before it is read."""

    @override
    async def async_get_active_dataset(
        self, router: ManagedBorderRouter
    ) -> bytes | None:
        if router.key == "c":
            return bytes.fromhex(_with_timestamp(DATASET_3, 99))
        return await super().async_get_active_dataset(router)


async def test_merge_ignores_a_router_that_left_the_network(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router read on another network does not run a newer dataset of this one."""
    manager = _MovingManager({"b": DATASET_2, "c": DATASET_2})
    async_register_border_router_manager(hass, manager)

    await async_merge_network(hass, XPAN_2)

    assert [name for name, _ in manager.written] == ["b"]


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


async def test_list_ignores_a_router_that_left_the_network(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router read on another network than listed runs no dataset of it."""
    manager = _register(hass, {"b": DATASET_2, "c": DATASET_2})

    async def move() -> None:
        manager.active["c"] = bytes.fromhex(_with_timestamp(DATASET_3, 99))

    manager.read_hook = move

    await async_list_managed_networks(hass)

    store = await async_get_store(hass)
    assert len(store.datasets) == 2
    (entry,) = (
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    )
    assert entry.tlv == DATASET_2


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


@pytest.mark.parametrize("unlisted", ["list_error", "unreadable_router"])
async def test_merge_refused_while_a_router_cannot_be_read(
    hass: HomeAssistant, preferred: str, unlisted: str
) -> None:
    """A router that cannot be listed or read may hold a pending dataset."""
    manager = _register(hass, {"b": DATASET_2})
    other = _register(hass, {})
    if unlisted == "list_error":
        other.list_error = HomeAssistantError("down")
    else:
        other.unreadable_router = True

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "router_unlisted"
    assert manager.written == []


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


@pytest.mark.parametrize(
    ("unreadable", "translation_key"),
    [
        pytest.param(False, "router_dataset_changed", id="changed"),
        pytest.param(True, "router_unreadable", id="unreadable"),
    ],
)
async def test_merge_refused_when_the_router_changes_meanwhile(
    hass: HomeAssistant, preferred: str, unreadable: bool, translation_key: str
) -> None:
    """The router is read again right before the write: another controller may move it."""
    manager = _register(hass, {"b": DATASET_2})

    async def change_the_router() -> None:
        if unreadable:
            manager.read_hook = _unreadable
        else:
            manager.active["b"] = bytes.fromhex(_with_timestamp(DATASET_2, 7))

    manager.write_hook = change_the_router
    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == translation_key
    assert manager.written == []
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_2) == 0


@pytest.mark.parametrize("outcome", ["confirmed", "dropped"])
async def test_a_merged_network_is_held_while_the_merge_is(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    outcome: str,
) -> None:
    """The mesh may have left the network merged until the merge is confirmed."""
    _register(hass, {"b": DATASET_2})
    await async_merge_network(hass, XPAN_2)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    assert changes.is_unconfirmed(XPAN_2, store)
    assert changes.networks(store) == [XPAN_1]
    saved = hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY]["data"]
    assert saved[XPAN_2]["follows"] == XPAN_1

    change = changes.get(XPAN_1)
    assert change is not None
    if outcome == "confirmed":
        await async_add_dataset(
            hass, "test", _with_timestamp(DATASET_1, change.until[0] + 1)
        )
    else:
        await changes.async_drop(XPAN_1, change.generation, store)

    assert not changes.is_unconfirmed(XPAN_2, store)


async def test_a_merged_network_stays_held_when_read_back_on_its_own(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router still on the merged network, read back alone, releases nothing."""
    _register(hass, {"b": DATASET_2})
    await async_merge_network(hass, XPAN_2)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    follower = changes.get(XPAN_2)
    assert follower is not None

    await async_drop_unless_landed(hass, XPAN_2, follower.generation)

    assert changes.is_unconfirmed(XPAN_2, store)


async def test_a_merged_network_is_held_after_a_restart(
    hass: HomeAssistant, preferred: str, hass_storage: dict[str, Any]
) -> None:
    """A network merged into another follows it on disk, and is read back through it."""
    written = dt_util.utcnow().timestamp()
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        "data": {
            XPAN_1: {"until": [9, 0], "written": written, "generation": "a"},
            XPAN_2: {
                "until": [9, 0],
                "written": written,
                "generation": "a",
                "follows": XPAN_1,
            },
        },
    }
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)

    assert changes.is_unconfirmed(XPAN_2, store)
    assert changes.networks(store) == [XPAN_1]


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
    manager.apply_pending()
    await _wait(
        hass, freezer, int(exc_info.value.translation_placeholders["remaining"])
    )

    store = await async_get_store(hass)
    (entry,) = (
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_1
    )
    assert (
        entry.dataset[MeshcopTLVType.ACTIVETIMESTAMP]
        == _parsed(written)[MeshcopTLVType.ACTIVETIMESTAMP]
    )
    assert len(manager.merged) == 1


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


async def test_merge_refused_when_an_unreported_router_runs_a_newer_preferred_dataset(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router of the preferred network the cached listing leaves out is read too."""
    newer = _with_timestamp(DATASET_1, 90)
    manager = _register(hass, {"a": newer, "b": DATASET_2})
    manager.unreported.add("a")

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "preferred_dataset_changed"
    assert manager.written == []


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
        "remaining": str(300 + FakeManager.write_timeout + LATE_TAKE_S),
    }
    assert store.async_get(preferred) == before
    windows = await async_get_propagation_windows(hass)
    # The window opened before the write: it may reach the leader late.
    assert windows.seconds_left(XPAN_1) == 300 + FakeManager.write_timeout + LATE_TAKE_S
    assert windows.seconds_left(XPAN_2) == 300 + FakeManager.write_timeout + LATE_TAKE_S


async def test_merge_refused_through_a_router_behind_another_of_its_network(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router behind another managed router of its network is refused."""
    manager = _register(hass, {"b": DATASET_2, "c": _with_timestamp(DATASET_2, 7)})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "router_dataset_outdated"
    assert exc_info.value.translation_placeholders == {"router": "b"}
    assert manager.written == []


async def test_merge_refused_while_another_router_of_its_network_runs_another_dataset(
    hass: HomeAssistant, preferred: str
) -> None:
    """Routers of a network on different datasets at one timestamp may be split."""
    manager = _register(hass, {"b": DATASET_2, "c": _with_channel(DATASET_2, 20)})

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "router_dataset_conflict"
    assert exc_info.value.translation_placeholders == {"router": "b", "other": "c"}
    assert manager.written == []


async def test_merge_while_another_router_of_its_network_runs_an_equivalent_dataset(
    hass: HomeAssistant, preferred: str
) -> None:
    """A dataset that differs only in what a router may change is no conflict."""
    manager = _register(hass, {"b": DATASET_2, "c": _with_wakeup_channel(DATASET_2)})

    await async_merge_network(hass, XPAN_2)

    assert [name for name, _ in manager.written] == ["b"]


async def test_newest_elsewhere_reads_the_other_routers_together(
    hass: HomeAssistant,
) -> None:
    """The other routers are read at once; a newer one outranks a conflict."""
    manager = _register(
        hass,
        {
            "a": DATASET_2,
            "b": _with_channel(DATASET_2, 20),
            "c": _with_timestamp(DATASET_2, 7),
        },
    )
    in_flight = peak = 0

    async def read() -> None:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0)
        in_flight -= 1

    manager.read_hook = read

    assert await async_newest_elsewhere(
        hass, _parsed(bytes.fromhex(DATASET_2)), ("fake", "a")
    ) == (7, 0)
    assert peak == 2


async def test_newest_elsewhere_reads_a_router_that_has_not_reported(
    hass: HomeAssistant,
) -> None:
    """A router the cached listing leaves out counts too."""
    manager = _register(hass, {"a": DATASET_2, "c": _with_timestamp(DATASET_2, 7)})
    manager.unreported.add("c")

    assert await async_newest_elsewhere(
        hass, _parsed(bytes.fromhex(DATASET_2)), ("fake", "a")
    ) == (7, 0)


async def test_newest_elsewhere_ignores_a_router_that_left_the_network(
    hass: HomeAssistant,
) -> None:
    """A router read on another network runs no dataset of this one."""
    manager = _register(hass, {"a": DATASET_2, "c": _with_timestamp(DATASET_2, 7)})

    async def move() -> None:
        manager.active["c"] = bytes.fromhex(_with_timestamp(DATASET_3, 99))

    manager.read_hook = move

    assert await async_newest_elsewhere(
        hass, _parsed(bytes.fromhex(DATASET_2)), ("fake", "a")
    ) == (0, 0)


async def test_newest_elsewhere_refuses_another_dataset_at_the_timestamp(
    hass: HomeAssistant,
) -> None:
    """Another router of the network at the same timestamp runs another dataset."""
    _register(hass, {"a": DATASET_2, "b": _with_channel(DATASET_2, 20)})

    with pytest.raises(NetworkDatasetConflict) as exc_info:
        await async_newest_elsewhere(
            hass, _parsed(bytes.fromhex(DATASET_2)), ("fake", "a")
        )

    assert exc_info.value.router == "b"


async def test_pending_dataset_check_refused_while_a_router_cannot_be_read(
    hass: HomeAssistant,
) -> None:
    """A router that cannot be read may hold a pending dataset."""
    manager = _register(hass, {"a": DATASET_2})
    manager.unreadable_router = True

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_check_no_pending_dataset(hass, XPAN_2, ("fake", "a"))

    assert exc_info.value.translation_key == "router_unlisted"


async def test_a_manager_set_up_again_is_read_back(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """The read-back goes through the manager registered when it runs."""
    manager = FakeManager({"b": DATASET_2})
    unregister = async_register_border_router_manager(hass, manager)
    await async_merge_network(hass, XPAN_2)
    store = await async_get_store(hass)
    before = _stored_stamp(store, preferred)

    # Set up again: the new manager's router runs the change.
    unregister()
    manager.apply_pending()
    again = _register(hass, {"b": manager.active["b"].hex()})
    manager.active["b"] = bytes.fromhex(DATASET_2)
    await _wait(hass, freezer, 300)

    assert _stored_stamp(store, preferred) > before
    assert len(again.merged) == 1


async def test_a_network_switching_late_is_read_again(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """A router still on its old network when the window closes is read again."""
    manager = _register(hass, {"b": DATASET_2})
    await async_merge_network(hass, XPAN_2)
    store = await async_get_store(hass)
    before = _stored_stamp(store, preferred)

    await _wait(hass, freezer, 300)
    assert _stored_stamp(store, preferred) == before
    assert manager.merged == []

    manager.apply_pending()
    await _wait(hass, freezer, READ_BACK_RETRY_S)
    assert _stored_stamp(store, preferred) > before
    assert len(manager.merged) == 1


async def test_a_change_spreading_at_a_restart_is_read_back(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A network whose window is open at startup is read back once it closes."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        "data": {XPAN_2: [dt_util.utcnow().timestamp() + 300, 300]},
    }
    manager = _register(hass, {"b": DATASET_2})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    changed = _with_timestamp(DATASET_2, 9)
    manager.active["b"] = bytes.fromhex(changed)
    await _wait(hass, freezer, 300)

    store = await async_get_store(hass)
    assert [
        entry.tlv
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    ] == [changed]
    assert manager.changed_networks == [{XPAN_2}]


async def test_a_merge_holds_the_network_until_it_is_confirmed(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """A router that cannot be read is read on, more slowly, while the merge is unconfirmed."""
    manager = _register(hass, {"b": DATASET_2})
    await async_merge_network(hass, XPAN_2)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)

    async def unreadable() -> None:
        raise HomeAssistantError("unreachable")

    manager.read_hook = unreadable
    await _wait(hass, freezer, 300)
    for _ in range(READ_BACK_TRIES - 1):
        await _wait(hass, freezer, READ_BACK_RETRY_S)
    assert changes.is_unconfirmed(XPAN_1, store)

    manager.read_hook = None
    manager.apply_pending()
    await _wait(hass, freezer, READ_BACK_SLOW_RETRY_S)

    assert not changes.is_unconfirmed(XPAN_1, store)
    assert len(manager.merged) == 1


async def test_a_merge_that_did_not_land_holds_nothing(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """A router read back on its old network throughout did not take the merge."""
    manager = _register(hass, {"b": DATASET_2})
    await async_merge_network(hass, XPAN_2)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    assert changes.is_unconfirmed(XPAN_1, store)
    # Let go of rather than run.
    manager.pending.clear()

    await _wait(hass, freezer, 300)
    for _ in range(READ_BACK_TRIES - 1):
        await _wait(hass, freezer, READ_BACK_RETRY_S)

    assert not changes.is_unconfirmed(XPAN_1, store)


async def test_an_unconfirmed_change_is_read_back_after_a_restart(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A change through but not yet followed by the store is read back at startup."""
    _record(hass_storage, XPAN_2, (9, 0))
    changed = _with_timestamp(DATASET_2, 9)
    manager = _register(hass, {"b": changed})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)

    store = await async_get_store(hass)
    assert changed in [entry.tlv for entry in store.datasets.values()]
    assert manager.changed_networks == [{XPAN_2}]


async def test_a_merge_awaits_confirmation_before_it_is_sent(
    hass: HomeAssistant, preferred: str
) -> None:
    """The merge is recorded before the router has it, to the timestamp it sends."""
    manager = _register(hass, {"b": DATASET_2})
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    recorded: list[bool] = []

    async def record() -> None:
        recorded.append(changes.is_unconfirmed(XPAN_1, store))

    manager.write_hook = record
    await async_merge_network(hass, XPAN_2)

    assert recorded == [True]
    change = changes.get(XPAN_1)
    assert change is not None
    assert change.until == active_timestamp(_parsed(manager.written[0][1]))


async def test_a_merge_refused_unsent_holds_nothing(
    hass: HomeAssistant, preferred: str
) -> None:
    """A merge the router refused takes its record back."""
    manager = _register(hass, {"b": DATASET_2})
    manager.write_error = HomeAssistantError("refused")
    with pytest.raises(HomeAssistantError):
        await async_merge_network(hass, XPAN_2)

    changes = await async_get_unconfirmed_changes(hass)
    assert not changes.is_unconfirmed(XPAN_1, await async_get_store(hass))


async def test_a_dataset_older_than_the_merge_does_not_confirm_it(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """A newer dataset a router of the preferred network runs is stored, the merge still awaited."""
    manager = _register(hass, {"a": DATASET_1, "b": DATASET_2})
    await async_merge_network(hass, XPAN_2)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)

    tlvs = tlv_parser.parse_tlv(DATASET_1)
    tlvs[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, 1, ticks=5
    )
    meanwhile = tlv_parser.encode_tlv(tlvs)
    manager.active["a"] = bytes.fromhex(meanwhile)
    await _wait(hass, freezer, 300)
    assert meanwhile in [entry.tlv for entry in store.datasets.values()]
    assert changes.is_unconfirmed(XPAN_1, store)
    # Let go of rather than run.
    manager.pending.clear()

    for _ in range(READ_BACK_TRIES - 1):
        await _wait(hass, freezer, READ_BACK_RETRY_S)
    assert not changes.is_unconfirmed(XPAN_1, store)


async def test_no_merge_onto_a_preferred_network_awaiting_confirmation(
    hass: HomeAssistant, preferred: str
) -> None:
    """The stored preferred dataset may be one its network has left."""
    manager = _register(hass, {"b": DATASET_2})
    changes = await async_get_unconfirmed_changes(hass)
    await changes.async_record(XPAN_1, (1000, 0), await async_get_store(hass))

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "preferred_change_unconfirmed"
    assert manager.written == []


async def test_a_restart_read_back_reads_every_router(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router that cannot be read does not keep the others from being read."""
    _record(hass_storage, XPAN_2, (9, 0))
    _register(hass, {"b": DATASET_2}).read_hook = _unreadable
    changed = _with_timestamp(DATASET_2, 9)
    _register(hass, {"c": changed})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)

    store = await async_get_store(hass)
    assert changed in [entry.tlv for entry in store.datasets.values()]


async def test_a_restart_read_back_waits_for_a_router_that_cannot_be_read(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The others on the dataset from before do not prove the change failed."""
    _record(hass_storage, XPAN_2, (9, 0))
    _register(hass, {"b": DATASET_2}).read_hook = _unreadable
    _register(hass, {"c": DATASET_2})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)
    for _ in range(READ_BACK_TRIES - 1):
        await _wait(hass, freezer, READ_BACK_RETRY_S)

    changes = await async_get_unconfirmed_changes(hass)
    assert changes.is_unconfirmed(XPAN_2, await async_get_store(hass))


async def test_a_restart_read_back_reads_on_until_the_change_is_confirmed(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A dataset stored meanwhile, older than the change, keeps the routers read."""
    _record(hass_storage, XPAN_2, (9, 0))
    manager = _register(hass, {"b": _with_timestamp(DATASET_2, 5)})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    assert changes.is_unconfirmed(XPAN_2, store)

    changed = _with_timestamp(DATASET_2, 9)
    manager.active["b"] = bytes.fromhex(changed)
    await _wait(hass, freezer, READ_BACK_RETRY_S)

    assert changed in [entry.tlv for entry in store.datasets.values()]
    assert not changes.is_unconfirmed(XPAN_2, store)


async def test_no_merge_of_a_network_awaiting_confirmation(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router may have missed the change, which a merge built on it would clash with."""
    manager = _register(hass, {"b": DATASET_2})
    changes = await async_get_unconfirmed_changes(hass)
    await changes.async_record(XPAN_2, (1000, 0), await async_get_store(hass))

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "network_change_unconfirmed"
    assert manager.written == []


async def test_a_restart_read_back_ends_once_the_change_is_confirmed(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router read on a dataset older than the change is stored; the change did not land."""
    _record(hass_storage, XPAN_2, (9, 0))
    ahead = _with_timestamp(DATASET_2, 5)
    _register(hass, {"b": ahead})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    assert ahead in [entry.tlv for entry in store.datasets.values()]
    assert changes.is_unconfirmed(XPAN_2, store)

    for _ in range(READ_BACK_TRIES - 1):
        await _wait(hass, freezer, READ_BACK_RETRY_S)
    assert not changes.is_unconfirmed(XPAN_2, store)


async def test_a_newer_dataset_stored_meanwhile_is_kept(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """A dataset stored during the change, newer than the network runs, stays; the managers are told of it."""
    manager = _register(hass, {"b": DATASET_2})
    await async_merge_network(hass, XPAN_2)
    newer = _with_timestamp(DATASET_1, 99)
    await async_add_dataset(hass, "test", newer)
    reads = 0

    async def count_reads() -> None:
        nonlocal reads
        reads += 1

    manager.read_hook = count_reads
    manager.apply_pending()
    await _wait(hass, freezer, 300)

    store = await async_get_store(hass)
    assert _stored_stamp(store, preferred) == 99
    assert manager.merged == [bytes.fromhex(newer)]
    assert manager.changed_networks == [{XPAN_1, XPAN_2}]
    # Nothing left to read back.
    assert reads == 0


async def test_merge_ends_without_its_caller(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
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
    manager.apply_pending()
    await _wait(hass, freezer, 300)

    ((_, written),) = manager.written
    assert len(manager.merged) == 1
    stamp = _parsed(written)[MeshcopTLVType.ACTIVETIMESTAMP]
    store = await async_get_store(hass)
    entry = store.async_get(preferred)
    assert entry is not None
    assert entry.dataset[MeshcopTLVType.ACTIVETIMESTAMP] == stamp


async def test_merge_refused_when_stopping_begins_before_the_write(
    hass: HomeAssistant, preferred: str
) -> None:
    """A merge whose checks end once stopping began writes nothing."""
    manager = _register(hass, {"b": DATASET_2})
    stopping = asyncio.Event()

    async def finish(_event: Event) -> None:
        stopping.set()
        # The integrations' stop stage waits for the merge to let go.
        async with async_get_dataset_lock(hass):
            pass

    async def stop_meanwhile() -> None:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, finish)
        stops.append(asyncio.create_task(hass.async_stop(force=True)))
        await stopping.wait()

    stops: list[asyncio.Task[None]] = []
    manager.write_hook = stop_meanwhile
    with (
        patch("homeassistant.core.STOPPING_STAGE_SHUTDOWN_TIMEOUT", 0),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_2)
    await stops[0]

    assert exc_info.value.translation_key == "stopping"
    assert manager.written == []


async def test_merge_refused_once_stopping(hass: HomeAssistant, preferred: str) -> None:
    """A merge that gets the dataset lock only while stopping writes nothing."""
    manager = _register(hass, {"b": DATASET_2})
    await _assert_refused_once_stopping(
        hass, manager, async_merge_network(hass, XPAN_2)
    )


def _network_key(
    dataset: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem],
) -> bytes:
    return dataset[MeshcopTLVType.NETWORKKEY].data


async def test_rotate_network_key(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """The router gets its own dataset with a new key, stamped above the store's.

    The store follows once the network runs it.
    """
    other = _register(hass, {"a": DATASET_1})
    manager = _register(hass, {"b": _with_timestamp(DATASET_2, 70)})
    await async_add_dataset(hass, "test", _with_timestamp(DATASET_2, 70))

    assert await async_rotate_network_key(hass, XPAN_2.upper()) == KEY_DELAY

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
    assert delay.delay == KEY_DELAY * 1000
    changed = {
        MeshcopTLVType.NETWORKKEY,
        MeshcopTLVType.ACTIVETIMESTAMP,
        MeshcopTLVType.PENDINGTIMESTAMP,
        MeshcopTLVType.DELAYTIMER,
    }
    assert {tag: item for tag, item in pending.items() if tag not in changed} == {
        tag: item for tag, item in active.items() if tag not in changed
    }

    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_2) == KEY_DELAY
    assert windows.seconds_left(XPAN_1) == 0

    manager.apply_pending()
    await _wait(hass, freezer, KEY_DELAY)

    store = await async_get_store(hass)
    assert store.preferred_dataset == preferred
    stored = next(
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    )
    assert _network_key(stored.dataset) == _network_key(pending)
    assert MeshcopTLVType.DELAYTIMER not in stored.dataset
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
    """Border routers Home Assistant doesn't manage are named with their network."""
    manager = _register(hass, {"b": DATASET_2})
    manager.border_agents["b"] = "aa" * 16
    records = [_discovered(XPAN_2, agent, vendor) for agent, vendor in discovered]
    records.append(_discovered("ABCDEF0123456789", None, "Other network"))

    with patch(
        "homeassistant.components.thread.network_change.discovery.async_read_zeroconf_cache",
        return_value=records,
    ):
        listed = await async_list_managed_networks_with_others(hass)

    assert [(router.key, names) for router, names in listed] == [
        ("b", others.get(XPAN_2, []))
    ]


async def test_websocket_lists_the_routers_once(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, preferred: str
) -> None:
    """One listing serves the managed networks and the others on them."""
    assert await async_setup_component(hass, "thread", {})
    manager = _register(hass, {"b": DATASET_2})
    listings = 0
    original = manager.async_get_routers

    async def count(*, unreadable_raises: bool = False) -> list[ManagedBorderRouter]:
        nonlocal listings
        listings += 1
        return await original(unreadable_raises=unreadable_raises)

    manager.async_get_routers = count  # type: ignore[method-assign]
    client = await hass_ws_client(hass)
    with patch(
        "homeassistant.components.thread.network_change.discovery.async_read_zeroconf_cache",
        return_value=[],
    ):
        await client.send_json_auto_id({"type": "thread/list_managed_networks"})
        msg: dict[str, Any] = await client.receive_json()

    assert msg["success"]
    assert listings == 1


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
        assert msg["result"] == {"delay": KEY_DELAY}
        assert len(manager.written) == 1


async def test_rotate_refused_while_another_router_of_the_network_changes(
    hass: HomeAssistant, preferred: str
) -> None:
    """A pending dataset on any router of the network refuses a new key."""
    manager = _register(hass, {"b": DATASET_2, "c": DATASET_2})
    # Scheduled elsewhere, and not on the router picked for the rotation.
    manager.pending["c"] = bytes.fromhex(DATASET_3)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_rotate_network_key(hass, XPAN_2)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert exc_info.value.translation_placeholders == {"router": "c"}
    assert manager.written == []


async def test_rotate_a_network_the_store_does_not_know(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """The new key of a network not stored yet is stored once the network runs it."""
    manager = _register(hass, {"d": DATASET_3})

    await async_rotate_network_key(hass, XPAN_3)
    manager.apply_pending()
    await _wait(hass, freezer, KEY_DELAY)

    store = await async_get_store(hass)
    (entry,) = (
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_3
    )
    assert _network_key(entry.dataset) == _network_key(_parsed(manager.written[0][1]))
    assert manager.changed_networks == [{XPAN_3}]


@pytest.mark.parametrize(
    ("extended_pan_id", "dataset"),
    [
        pytest.param(XPAN_2, DATASET_2, id="known network"),
        pytest.param(XPAN_3, DATASET_3, id="unknown network"),
    ],
)
async def test_a_rotation_is_read_back_through_every_router_of_the_network(
    hass: HomeAssistant,
    preferred: str,
    freezer: FrozenDateTimeFactory,
    extended_pan_id: str,
    dataset: str,
) -> None:
    """The router written through still on the old key proves nothing; another runs the new one."""
    written = _register(hass, {"b": dataset})
    other = _register(hass, {"c": dataset})

    await async_rotate_network_key(hass, extended_pan_id)
    applied = _parsed(written.written[0][1])
    del applied[MeshcopTLVType.PENDINGTIMESTAMP]
    del applied[MeshcopTLVType.DELAYTIMER]
    other.active["c"] = bytes.fromhex(tlv_parser.encode_tlv(applied))
    await _wait(hass, freezer, KEY_DELAY)

    store = await async_get_store(hass)
    (entry,) = (
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == extended_pan_id
    )
    assert _network_key(entry.dataset) == _network_key(applied)
    changes = await async_get_unconfirmed_changes(hass)
    assert not changes.is_unconfirmed(extended_pan_id, store)


async def test_rotate_the_preferred_networks_key(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """The preferred network's key rotates too, and it stays preferred."""
    manager = _register(hass, {"a": DATASET_1})

    await async_rotate_network_key(hass, XPAN_1)
    manager.apply_pending()
    await _wait(hass, freezer, KEY_DELAY)

    store = await async_get_store(hass)
    assert store.preferred_dataset == preferred
    stored = store.async_get(preferred)
    assert stored is not None
    assert _network_key(stored.dataset) == _network_key(_parsed(manager.written[0][1]))


async def test_a_new_key_takes_the_extended_delay(
    hass: HomeAssistant, preferred: str
) -> None:
    """A new key waits Thread's extended delay, a change keeping it the default."""
    _register(hass, {"b": DATASET_2})
    _register(hass, {"c": DATASET_3})

    # DATASET_1 and DATASET_2 share their network key.
    assert await async_merge_network(hass, XPAN_2) == 300
    assert await async_rotate_network_key(hass, XPAN_3) == KEY_DELAY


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
    assert (
        windows.seconds_left(XPAN_2)
        == KEY_DELAY + FakeManager.write_timeout + LATE_TAKE_S
    )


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
    assert msg["result"] == {"delay": KEY_DELAY}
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


async def test_websocket_list_managed_networks(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, preferred: str
) -> None:
    """The panel lists the managed networks."""
    assert await async_setup_component(hass, "thread", {})
    _register(hass, {"b": DATASET_2})
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "thread/list_managed_networks"})
    msg = await client.receive_json()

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


async def test_a_change_another_router_runs_is_stored(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router of the network that took the change confirms it."""
    changed = _with_timestamp(DATASET_2, 9)
    _register(hass, {"b": DATASET_2})
    _register(hass, {"c": changed})
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    generation = await changes.async_record(XPAN_2, (9, 0), store)

    await async_drop_unless_landed(hass, XPAN_2, generation)

    assert changed in [entry.tlv for entry in store.datasets.values()]
    assert not changes.is_unconfirmed(XPAN_2, store)


async def test_a_change_is_kept_while_a_router_cannot_be_read(
    hass: HomeAssistant, preferred: str
) -> None:
    """A router that cannot be read may run the change."""
    _register(hass, {"b": DATASET_2})
    _register(hass, {"c": DATASET_2}).read_hook = _unreadable
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    generation = await changes.async_record(XPAN_2, (9, 0), store)

    await async_drop_unless_landed(hass, XPAN_2, generation)

    assert changes.is_unconfirmed(XPAN_2, store)


async def test_a_change_is_kept_while_a_manager_cannot_list_its_routers(
    hass: HomeAssistant, preferred: str
) -> None:
    """Routers a manager cannot list may run the change; the panel lists the rest."""
    _register(hass, {"b": DATASET_2})
    _register(hass, {"c": DATASET_2}).list_error = HomeAssistantError("down")
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    generation = await changes.async_record(XPAN_2, (9, 0), store)

    await async_drop_unless_landed(hass, XPAN_2, generation)

    assert changes.is_unconfirmed(XPAN_2, store)
    assert [router.key for router in await async_list_managed_networks(hass)] == ["b"]


@pytest.mark.parametrize(
    "routers",
    [
        pytest.param({"b": DATASET_2}, id="old dataset"),
        pytest.param({}, id="none listed"),
    ],
)
async def test_a_change_is_kept_while_a_manager_cannot_read_a_router(
    hass: HomeAssistant, preferred: str, routers: dict[str, str]
) -> None:
    """A router its manager cannot read may run the change; the panel lists the rest."""
    _register(hass, routers).unreadable_router = True
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    generation = await changes.async_record(XPAN_2, (9, 0), store)

    await async_drop_unless_landed(hass, XPAN_2, generation)

    assert changes.is_unconfirmed(XPAN_2, store)
    assert [router.key for router in await async_list_managed_networks(hass)] == list(
        routers
    )


@pytest.mark.parametrize(
    ("extended_pan_id", "dataset"),
    [
        pytest.param(XPAN_2, DATASET_2, id="known network"),
        pytest.param(XPAN_3, DATASET_3, id="unknown network"),
    ],
)
async def test_a_change_is_confirmed_through_the_routers_read_beside_one_that_cannot_be(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    extended_pan_id: str,
    dataset: str,
) -> None:
    """A router its manager cannot read holds up none of the ones it read."""
    _record(hass_storage, extended_pan_id, (9, 0))
    changed = _with_timestamp(dataset, 9)
    _register(hass, {"b": changed}).unreadable_router = True
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)

    store = await async_get_store(hass)
    assert changed in [entry.tlv for entry in store.datasets.values()]
    changes = await async_get_unconfirmed_changes(hass)
    assert not changes.is_unconfirmed(extended_pan_id, store)


@pytest.mark.parametrize(
    "routers",
    [
        pytest.param({"b": DATASET_2, "c": DATASET_2}, id="old dataset"),
        pytest.param({"d": DATASET_3}, id="none listed"),
    ],
)
async def test_a_change_no_router_runs_is_dropped(
    hass: HomeAssistant, preferred: str, routers: dict[str, str]
) -> None:
    """Every router of the network read on its old dataset, or none listed."""
    _register(hass, routers)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    generation = await changes.async_record(XPAN_2, (9, 0), store)

    await async_drop_unless_landed(hass, XPAN_2, generation)

    assert not changes.is_unconfirmed(XPAN_2, store)


async def test_a_change_is_kept_while_a_router_cannot_be_read_and_another_ran_older(
    hass: HomeAssistant, preferred: str
) -> None:
    """A dataset older than the change, stored meanwhile, does not settle it."""
    older = _with_timestamp(DATASET_2, 5)
    _register(hass, {"b": older})
    _register(hass, {"c": DATASET_2}).read_hook = _unreadable
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    generation = await changes.async_record(XPAN_2, (9, 0), store)

    await async_drop_unless_landed(hass, XPAN_2, generation)

    assert older in [entry.tlv for entry in store.datasets.values()]
    assert changes.is_unconfirmed(XPAN_2, store)


async def test_a_merge_is_read_on_while_a_router_cannot_be_read(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """A dataset of the preferred network older than the merge does not settle it."""
    manager = _register(hass, {"a": DATASET_1, "b": DATASET_2})
    other = _register(hass, {"d": DATASET_1})
    await async_merge_network(hass, XPAN_2)
    other.read_hook = _unreadable
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)

    await _wait(hass, freezer, 300)
    for _ in range(READ_BACK_TRIES - 2):
        await _wait(hass, freezer, READ_BACK_RETRY_S)
    # Stored on the last try.
    tlvs = tlv_parser.parse_tlv(DATASET_1)
    tlvs[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, 1, ticks=5
    )
    manager.active["a"] = bytes.fromhex(tlv_parser.encode_tlv(tlvs))
    await _wait(hass, freezer, READ_BACK_RETRY_S)

    assert changes.is_unconfirmed(XPAN_1, store)


async def test_a_restart_read_back_is_read_on_while_a_router_cannot_be_read(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A dataset older than the change, stored after the restart, does not settle it."""
    _record(hass_storage, XPAN_2, (9, 0))
    manager = _register(hass, {"b": DATASET_2})
    _register(hass, {"c": DATASET_2}).read_hook = _unreadable
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)
    for _ in range(READ_BACK_TRIES - 2):
        await _wait(hass, freezer, READ_BACK_RETRY_S)
    # Stored on the last try.
    older = _with_timestamp(DATASET_2, 5)
    manager.active["b"] = bytes.fromhex(older)
    await _wait(hass, freezer, READ_BACK_RETRY_S)

    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    assert older in [entry.tlv for entry in store.datasets.values()]
    assert changes.is_unconfirmed(XPAN_2, store)


async def test_a_change_of_a_network_the_store_does_not_know_is_kept_while_a_router_cannot_be_read(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router its manager cannot read may run the change, which is kept."""
    _record(hass_storage, XPAN_3, (9, 0))
    _register(hass, {"d": DATASET_3})
    _register(hass, {}).unreadable_router = True
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)
    for _ in range(READ_BACK_TRIES):
        await _wait(hass, freezer, READ_BACK_RETRY_S)

    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    assert changes.is_unconfirmed(XPAN_3, store)


async def test_a_change_of_a_network_the_store_does_not_know_is_read_back_after_a_restart(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Stored once a router of it runs the change, its manager set up late included."""
    _record(hass_storage, XPAN_3, (9, 0))
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)

    changed = _with_timestamp(DATASET_3, 9)
    _register(hass, {"d": changed})
    await _wait(hass, freezer, READ_BACK_RETRY_S)

    store = await async_get_store(hass)
    assert changed in [entry.tlv for entry in store.datasets.values()]
    changes = await async_get_unconfirmed_changes(hass)
    assert not changes.is_unconfirmed(XPAN_3, store)


class OtherManager(FakeManager):
    """Border routers of another integration."""

    integration = "other"


@pytest.mark.parametrize(
    "runs_it", [pytest.param(True, id="runs it"), pytest.param(False, id="does not")]
)
async def test_a_change_is_read_back_through_the_others_while_its_manager_is_gone(
    hass: HomeAssistant,
    preferred: str,
    freezer: FrozenDateTimeFactory,
    runs_it: bool,
) -> None:
    """Another integration's router confirms the change; otherwise it is kept."""
    manager = FakeManager({"b": DATASET_2})
    unregister = async_register_border_router_manager(hass, manager)
    other = OtherManager({"a": DATASET_1})
    async_register_border_router_manager(hass, other)
    await async_merge_network(hass, XPAN_2)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    before = _stored_stamp(store, preferred)

    unregister()
    if runs_it:
        manager.apply_pending()
        other.active["a"] = manager.active["b"]
    await _wait(hass, freezer, 300)
    for _ in range(READ_BACK_TRIES - 1):
        await _wait(hass, freezer, READ_BACK_RETRY_S)

    assert changes.is_unconfirmed(XPAN_1, store) is not runs_it
    assert (_stored_stamp(store, preferred) > before) is runs_it


@pytest.mark.parametrize(
    ("holder", "kept"),
    [
        pytest.param("b", True, id="router of the network"),
        pytest.param("d", True, id="router of a network merged"),
        pytest.param(None, False, id="none"),
    ],
)
async def test_a_change_is_kept_while_a_router_holds_a_pending_dataset(
    hass: HomeAssistant, preferred: str, holder: str | None, kept: bool
) -> None:
    """The change may not be through yet, as on a clock set forward."""
    manager = _register(hass, {"b": DATASET_2, "d": DATASET_3})
    if holder is not None:
        manager.pending[holder] = bytes.fromhex(DATASET_1)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    generation = await changes.async_record(XPAN_2, (9, 0), store, merged=[XPAN_3])

    await async_drop_unless_landed(hass, XPAN_2, generation)

    assert changes.is_unconfirmed(XPAN_2, store) is kept
    assert changes.is_unconfirmed(XPAN_3, store) is kept


@pytest.mark.parametrize("restart", [pytest.param(False, id="live"), True])
async def test_a_change_still_pending_is_kept_through_its_read_backs(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    restart: bool,
) -> None:
    """A router read on its old dataset, its change still pending, did not prove it failed."""
    if restart:
        _record(hass_storage, XPAN_1, (9, 0))
        manager = _register(hass, {"a": DATASET_1})
        manager.pending["a"] = bytes.fromhex(DATASET_2)
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done(wait_background_tasks=True)
        await _wait(hass, freezer, 1)
    else:
        manager = _register(hass, {"b": DATASET_2})
        await async_merge_network(hass, XPAN_2)
        await _wait(hass, freezer, 300)
    for _ in range(READ_BACK_TRIES - 1):
        await _wait(hass, freezer, READ_BACK_RETRY_S)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    assert changes.is_unconfirmed(XPAN_1, store)

    if restart:
        manager.active["a"] = bytes.fromhex(_with_timestamp(DATASET_1, 9))
        manager.pending.clear()
    else:
        manager.apply_pending()
    await _wait(hass, freezer, READ_BACK_SLOW_RETRY_S)

    assert not changes.is_unconfirmed(XPAN_1, store)
    assert _stored_stamp(store, preferred) >= 2


@pytest.mark.parametrize(
    ("routers", "pending", "kept"),
    [
        pytest.param({"b": DATASET_2}, False, False, id="merged router on its network"),
        pytest.param({"b": DATASET_2}, True, True, id="merged router still pending"),
        pytest.param({}, False, True, id="none listed"),
    ],
)
async def test_a_merge_into_a_network_without_routers_is_released_after_a_restart(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    routers: dict[str, str],
    pending: bool,
    kept: bool,
) -> None:
    """The routers of the network merged, read on it and holding no pending dataset, did not take it."""
    written = dt_util.utcnow().timestamp()
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        "data": {
            XPAN_1: {"until": [9, 0], "written": written, "generation": "a"},
            XPAN_2: {
                "until": [9, 0],
                "written": written,
                "generation": "a",
                "follows": XPAN_1,
            },
        },
    }
    manager = _register(hass, routers)
    if pending:
        manager.pending["b"] = bytes.fromhex(DATASET_1)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)
    for _ in range(READ_BACK_TRIES - 1):
        await _wait(hass, freezer, READ_BACK_RETRY_S)

    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    assert changes.is_unconfirmed(XPAN_1, store) is kept
    assert changes.is_unconfirmed(XPAN_2, store) is kept


async def test_a_restart_read_back_tells_the_managers_of_a_change_stored_elsewhere(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A change an import stored between two reads still refreshes the managers."""
    _record(hass_storage, XPAN_2, (9, 0))
    manager = _register(hass, {"b": DATASET_2})
    manager.read_hook = _unreadable
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)

    changed = _with_timestamp(DATASET_2, 9)
    await async_add_dataset(hass, "test", changed)
    await _wait(hass, freezer, READ_BACK_RETRY_S)

    assert manager.merged == [bytes.fromhex(changed)]
    assert manager.changed_networks == [{XPAN_2}]


@pytest.mark.parametrize(
    "extended_pan_id",
    [pytest.param(XPAN_2, id="stored"), pytest.param(XPAN_3, id="not")],
)
async def test_notify_network_stored(
    hass: HomeAssistant, preferred: str, extended_pan_id: str
) -> None:
    """The managers are told of the newest dataset stored for the network, if any."""
    manager = _register(hass, {})
    newer = _with_timestamp(DATASET_2, 9)
    await async_add_dataset(hass, "test", newer)

    await async_notify_network_stored(hass, extended_pan_id.upper())

    if extended_pan_id == XPAN_2:
        assert manager.merged == [bytes.fromhex(newer)]
        assert manager.changed_networks == [{XPAN_2}]
    else:
        assert manager.merged == []


async def test_merge_refused_while_a_router_of_the_preferred_network_cannot_be_read(
    hass: HomeAssistant, preferred: str
) -> None:
    """It may run a dataset the preferred network moved to."""
    manager = _register(hass, {"b": DATASET_2})
    _register(hass, {"a": DATASET_1}).read_hook = _unreadable

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, XPAN_2)

    assert exc_info.value.translation_key == "network_router_unreadable"
    assert exc_info.value.translation_placeholders == {"router": "a"}
    assert manager.written == []


async def test_a_merge_confirmed_after_a_restart_is_told_for_both_networks(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The managers hear of the network merged as well as the one merged into."""
    written = dt_util.utcnow().timestamp()
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        "data": {
            XPAN_1: {"until": [9, 0], "written": written, "generation": "a"},
            XPAN_2: {
                "until": [9, 0],
                "written": written,
                "generation": "a",
                "follows": XPAN_1,
            },
        },
    }
    manager = _register(hass, {"b": _with_timestamp(DATASET_1, 9)})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)

    assert manager.changed_networks == [{XPAN_1, XPAN_2}]
    changes = await async_get_unconfirmed_changes(hass)
    assert not changes.is_unconfirmed(XPAN_1, await async_get_store(hass))


@pytest.mark.parametrize(
    ("routers", "stored"),
    [
        pytest.param({"d": _with_timestamp(DATASET_3, 9)}, True, id="runs it"),
        pytest.param({"d": DATASET_3}, False, id="old dataset"),
        pytest.param({}, False, id="none listed"),
    ],
)
async def test_a_change_of_a_network_the_store_does_not_know_is_stored_before_it_is_dropped(
    hass: HomeAssistant, preferred: str, routers: dict[str, str], stored: bool
) -> None:
    """A router that took the change since the last read-back is stored, not dropped."""
    _register(hass, routers)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    generation = await changes.async_record(XPAN_3, (9, 0), store)

    await async_drop_unless_landed(hass, XPAN_3, generation)

    assert (store.async_newest_timestamp(XPAN_3) == (9, 0)) is stored
    assert not changes.is_unconfirmed(XPAN_3, store)


@pytest.mark.parametrize(
    "writer_back",
    [pytest.param(False, id="not set up"), pytest.param(True, id="set up")],
)
async def test_a_change_is_kept_while_the_router_written_through_is_not_listed(
    hass: HomeAssistant,
    preferred: str,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    writer_back: bool,
) -> None:
    """After a restart its integration may not be set up yet; the router may run the change."""
    written = dt_util.utcnow().timestamp()
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        "data": {
            XPAN_2: {
                "until": [9, 0],
                "written": written,
                "generation": "a",
                "writer": ["other", "w"],
            }
        },
    }
    # Another integration's router of the network, on the dataset from before.
    _register(hass, {"b": DATASET_2})
    if writer_back:
        async_register_border_router_manager(hass, OtherManager({"w": DATASET_2}))
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    await _wait(hass, freezer, 1)
    for _ in range(READ_BACK_TRIES - 1):
        await _wait(hass, freezer, READ_BACK_RETRY_S)

    changes = await async_get_unconfirmed_changes(hass)
    assert (
        changes.is_unconfirmed(XPAN_2, await async_get_store(hass)) is not writer_back
    )


async def test_the_router_written_through_is_recorded(
    hass: HomeAssistant, preferred: str, hass_storage: dict[str, Any]
) -> None:
    """With the change it was written for, not with a network merged in."""
    _register(hass, {"b": DATASET_2})
    await async_merge_network(hass, XPAN_2)

    saved = hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY]["data"]
    assert saved[XPAN_1]["writer"] == ["fake", "b"]
    assert "writer" not in saved[XPAN_2]


async def test_a_router_key_saved_as_a_list_comes_back_as_a_tuple(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Matter's router keys are tuples, which JSON keeps as lists."""
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        "data": {
            XPAN_2: {
                "until": [9, 0],
                "written": dt_util.utcnow().timestamp(),
                "generation": "a",
                "writer": ["matter", [90, 1]],
            }
        },
    }

    change = (await async_get_unconfirmed_changes(hass)).get(XPAN_2)

    assert change is not None
    assert change.writer == ("matter", (90, 1))


def _with_wakeup_channel(dataset: str) -> str:
    tlvs = tlv_parser.parse_tlv(dataset)
    tlvs[MeshcopTLVType.WAKEUP_CHANNEL] = tlv_parser.MeshcopTLVItem(
        MeshcopTLVType.WAKEUP_CHANNEL, bytes.fromhex("00000f")
    )
    return tlv_parser.encode_tlv(tlvs)


@pytest.mark.parametrize(
    ("runs", "refused"),
    [
        pytest.param(_with_channel(DATASET_1, 16), True, id="another channel"),
        pytest.param(_with_wakeup_channel(DATASET_1), False, id="equivalent"),
    ],
)
async def test_merge_refused_while_a_router_runs_another_preferred_dataset_at_its_timestamp(
    hass: HomeAssistant, preferred: str, runs: str, refused: bool
) -> None:
    """Neither dataset is newer, so the network may run the one not stored."""
    manager = _register(hass, {"b": DATASET_2})
    _register(hass, {"a": runs})

    if refused:
        with pytest.raises(HomeAssistantError) as exc_info:
            await async_merge_network(hass, XPAN_2)
        assert exc_info.value.translation_key == "network_dataset_conflict"
        assert exc_info.value.translation_placeholders == {"router": "a"}
        assert manager.written == []
    else:
        await async_merge_network(hass, XPAN_2)
        assert [name for name, _ in manager.written] == ["b"]


async def _stored_id(hass: HomeAssistant, extended_pan_id: str) -> str:
    store = await async_get_store(hass)
    return next(
        entry.id
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == extended_pan_id
    )


async def test_move_through_the_router_named(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """A move goes through the router it names."""
    manager = _register(hass, {"b": DATASET_2, "c": DATASET_2})

    await async_move_network(hass, XPAN_2, preferred, ("fake", "c"))

    assert [name for name, _ in manager.written] == ["c"]
    manager.apply_pending()
    await _wait(hass, freezer, 300)
    assert manager.changed_networks == [{XPAN_1, XPAN_2}]


async def test_move_onto_the_networks_own_dataset(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """A network can be moved onto a dataset of its own, unlike a merge."""
    manager = _register(hass, {"b": DATASET_2})
    own = await _stored_id(hass, XPAN_2)

    assert await async_move_network(hass, XPAN_2, own, ("fake", "b")) == 300

    pending = _parsed(manager.written[0][1])
    assert str(pending[MeshcopTLVType.EXTPANID]).lower() == XPAN_2
    manager.apply_pending()
    await _wait(hass, freezer, 300)
    assert manager.changed_networks == [{XPAN_2}]
    store = await async_get_store(hass)
    assert _stored_stamp(store, own) == _timestamp_of(manager.written[0][1])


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


async def test_no_move_onto_a_dataset_whose_network_awaits_confirmation(
    hass: HomeAssistant, preferred: str
) -> None:
    """The stored dataset may be one its network has left."""
    manager = _register(hass, {"b": DATASET_2})
    await async_add_dataset(hass, "test", DATASET_3)
    target = await _stored_id(hass, XPAN_3)
    changes = await async_get_unconfirmed_changes(hass)
    await changes.async_record(XPAN_3, (1000, 0), await async_get_store(hass))

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_move_network(hass, XPAN_2, target, ("fake", "b"))

    assert exc_info.value.translation_key == "dataset_change_unconfirmed"
    assert manager.written == []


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
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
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
    manager.apply_pending()
    await _wait(hass, freezer, KEY_DELAY)

    ((_, written),) = manager.written
    store = await async_get_store(hass)
    (entry,) = (
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    )
    assert _network_key(entry.dataset) == _network_key(_parsed(written))


async def test_rotate_refused_once_stopping(
    hass: HomeAssistant, preferred: str
) -> None:
    """A rotation that gets the dataset lock only while stopping writes nothing."""
    manager = _register(hass, {"b": DATASET_2})
    await _assert_refused_once_stopping(
        hass, manager, async_rotate_network_key(hass, XPAN_2)
    )


def _channel(dataset: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]) -> int:
    channel = dataset[MeshcopTLVType.CHANNEL]
    assert isinstance(channel, tlv_parser.Channel)
    return channel.channel


async def test_change_channel(
    hass: HomeAssistant, preferred: str, freezer: FrozenDateTimeFactory
) -> None:
    """The router gets its own dataset on the new channel, stamped above the store's.

    The store follows once the network runs it.
    """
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

    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_2) == 300
    assert windows.seconds_left(XPAN_1) == 0

    manager.apply_pending()
    await _wait(hass, freezer, 300)

    store = await async_get_store(hass)
    assert store.preferred_dataset == preferred
    stored = next(
        entry
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_2
    )
    assert _channel(stored.dataset) == 20
    assert MeshcopTLVType.DELAYTIMER not in stored.dataset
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


async def test_change_channel_refused_once_stopping(
    hass: HomeAssistant, preferred: str
) -> None:
    """A channel change that gets the dataset lock only while stopping writes nothing."""
    manager = _register(hass, {"b": DATASET_2})
    await _assert_refused_once_stopping(
        hass, manager, async_change_channel(hass, XPAN_2, 20)
    )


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
