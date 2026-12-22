"""Test changing a Thread network through a managed border router."""

import asyncio
from collections.abc import Awaitable, Callable, Collection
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
    async_add_dataset,
    async_check_no_pending_dataset,
    async_get_store,
    async_get_unconfirmed_changes,
    async_newest_elsewhere,
    async_register_border_router_manager,
)
from homeassistant.components.thread.const import DOMAIN
from homeassistant.components.thread.dataset_store import DatasetStore
from homeassistant.components.thread.network_change import (
    async_drop_unless_landed,
    async_list_managed_networks,
    async_notify_network_stored,
)
from homeassistant.components.thread.pending_dataset import (
    READ_BACK_RETRY_S,
    READ_BACK_TRIES,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import (
    DATASET_1,
    DATASET_2,
    DATASET_3,
    PROPAGATION_WINDOWS_STORAGE_KEY,
    PROPAGATION_WINDOWS_STORAGE_VERSION,
    UNCONFIRMED_CHANGES_STORAGE_KEY,
    UNCONFIRMED_CHANGES_STORAGE_VERSION,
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

    def __init__(self, routers: dict[str, str]) -> None:
        """Hold routers by name, each with the active dataset it runs."""
        self.active = {name: bytes.fromhex(tlv) for name, tlv in routers.items()}
        self.pending: dict[str, bytes] = {}
        self.border_agents: dict[str, str] = {}
        self.merged: list[bytes] = []
        self.changed_networks: list[set[str]] = []
        self.list_error: Exception | None = None
        # Holds a router it cannot read besides the ones listed
        self.unreadable_router = False
        # Routers the cached listing leaves out, as one that has not reported
        # its network yet
        self.unreported: set[str] = set()
        self.read_hook: Callable[[], Awaitable[None]] | None = None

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


async def test_unregister(hass: HomeAssistant, preferred: str) -> None:
    """An unregistered manager's routers are gone."""
    unregister = async_register_border_router_manager(
        hass, FakeManager({"b": DATASET_2})
    )
    assert len(await async_list_managed_networks(hass)) == 1
    unregister()
    assert await async_list_managed_networks(hass) == []


@pytest.mark.parametrize(
    "command",
    [
        {"type": "thread/list_managed_networks"},
    ],
)
async def test_websocket_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    command: dict[str, Any],
) -> None:
    """The commands are for administrators."""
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
    ("holder", "kept"),
    [
        pytest.param("b", True, id="router of the network"),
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
    generation = await changes.async_record(XPAN_2, (9, 0), store)

    await async_drop_unless_landed(hass, XPAN_2, generation)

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
