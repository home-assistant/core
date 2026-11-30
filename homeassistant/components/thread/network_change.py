"""Change a Thread network through a border router Home Assistant manages.

A border router of the network hands it a pending dataset. Every device of
the network applies it together when the delay runs out, so the whole network
changes and Thread stays up. Integrations that can write a pending dataset to
their border routers register a manager for them.

Merging a network into the preferred one hands it the preferred dataset;
rotating its network key, its own dataset with a new key; moving it to another
channel, its own dataset on that channel.
"""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Callable, Collection, Hashable
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
import logging
import math
import secrets
from typing import TYPE_CHECKING

from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components import zeroconf
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.util.hass_dict import HassKey

from . import discovery
from .const import DOMAIN
from .dataset_store import (
    DatasetAddResult,
    DatasetStore,
    async_add_dataset,
    async_get_store,
)
from .pending_dataset import (
    PropagationWindows,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_run_dataset_change,
)

_LOGGER = logging.getLogger(__name__)

MANAGERS_KEY: HassKey[list[BorderRouterManager]] = HassKey(
    f"{DOMAIN}_border_router_managers"
)

# Before the network switches: long enough for sleepy devices to hear of it.
CHANGE_DELAY = 300_000  # milliseconds

# How long a manager may take to list its border routers.
LIST_TIMEOUT = 30  # seconds

# A border router merges a pending dataset over a base of its own choosing,
# so a field left out would come from that base. A dataset handed to a
# network has to name the whole network.
REQUIRED_TLVS = (
    MeshcopTLVType.CHANNEL,
    MeshcopTLVType.CHANNELMASK,
    MeshcopTLVType.EXTPANID,
    MeshcopTLVType.MESHLOCALPREFIX,
    MeshcopTLVType.NETWORKKEY,
    MeshcopTLVType.NETWORKNAME,
    MeshcopTLVType.PANID,
    MeshcopTLVType.PSKC,
    MeshcopTLVType.SECURITYPOLICY,
)

type Dataset = dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]


@dataclass(frozen=True, slots=True, kw_only=True)
class ManagedBorderRouter:
    """A border router its manager can write a pending dataset to."""

    # Identifies the router to its manager.
    key: Hashable
    # The network the router runs, lowercase hex.
    extended_pan_id: str
    name: str
    integration: str
    border_agent_id: str | None = None


class BorderRouterManager(ABC):
    """The border routers of an integration, as far as changing a network needs them."""

    integration: str
    # The longest a pending dataset write may take to be answered.
    write_timeout: float

    @abstractmethod
    async def async_get_routers(self) -> list[ManagedBorderRouter]:
        """Return the routers that can take a pending dataset for their network."""

    @abstractmethod
    async def async_get_active_dataset(
        self, router: ManagedBorderRouter
    ) -> bytes | None:
        """Read the router's active dataset, None when it has none."""

    @abstractmethod
    async def async_has_pending_dataset(self, router: ManagedBorderRouter) -> bool:
        """Return whether the router holds a pending dataset."""

    @abstractmethod
    async def async_set_pending_dataset(
        self, router: ManagedBorderRouter, dataset: bytes, check: Callable[[], None]
    ) -> None:
        """Write a pending dataset to the router.

        check, called right before the dataset is sent, raises to call it off.
        """

    @abstractmethod
    async def async_write_in_flight(
        self, router: ManagedBorderRouter, err: HomeAssistantError
    ) -> bool:
        """Return whether a failed write may have reached the network."""

    async def async_get_pinned_channels(
        self, extended_pan_id: str, channel: int
    ) -> set[int]:
        """Return the channels other than channel that radios on the network keep.

        A radio shared with another protocol keeps its channel; raise when one
        that keeps another channel and may be on the network cannot be asked.
        """
        return set()

    async def async_network_changed(
        self, dataset: bytes, extended_pan_ids: Collection[str]
    ) -> None:
        """Act on the networks named changing to dataset, for instance refresh issues."""
        return


@callback
def async_register_border_router_manager(
    hass: HomeAssistant, manager: BorderRouterManager
) -> CALLBACK_TYPE:
    """Register the border routers of an integration."""
    managers = hass.data.setdefault(MANAGERS_KEY, [])
    managers.append(manager)

    @callback
    def unregister() -> None:
        if manager in managers:
            managers.remove(manager)

    return unregister


def _managers(hass: HomeAssistant) -> list[BorderRouterManager]:
    return list(hass.data.get(MANAGERS_KEY, ()))


async def _async_routers(
    hass: HomeAssistant,
) -> list[tuple[BorderRouterManager, ManagedBorderRouter]]:
    """Return the routers of every manager; one that cannot list them is skipped."""
    managers = _managers(hass)
    results = await asyncio.gather(
        *(
            asyncio.wait_for(manager.async_get_routers(), LIST_TIMEOUT)
            for manager in managers
        ),
        return_exceptions=True,
    )
    routers: list[tuple[BorderRouterManager, ManagedBorderRouter]] = []
    for manager, result in zip(managers, results, strict=True):
        if isinstance(result, BaseException):
            if not isinstance(result, (HomeAssistantError, TimeoutError)):
                raise result
            _LOGGER.debug("Skipping %s border routers: %s", manager.integration, result)
            continue
        routers.extend((manager, router) for router in result)
    return routers


async def async_list_managed_networks(
    hass: HomeAssistant,
) -> list[ManagedBorderRouter]:
    """Return a border router for every network Home Assistant manages one on.

    A stored network one of whose routers runs a newer dataset is updated to
    it, for instance after a change whose answer was lost.
    """
    routers = await _async_routers(hass)
    # Every router is asked: the newer dataset may be on any of them.
    await asyncio.gather(
        *(_async_catch_up(hass, manager, router) for manager, router in routers)
    )
    networks: dict[str, ManagedBorderRouter] = {}
    for _, router in routers:
        networks.setdefault(router.extended_pan_id, router)
    return list(networks.values())


def _timestamp(dataset: Dataset) -> tuple[int, int]:
    """Return the active timestamp of a dataset, (0, 0) when it has none."""
    item = dataset.get(MeshcopTLVType.ACTIVETIMESTAMP)
    if not isinstance(item, tlv_parser.Timestamp):
        return (0, 0)
    return (item.seconds, item.ticks)


def _stored_timestamps(
    store: DatasetStore, extended_pan_id: str
) -> list[tuple[int, int]]:
    return [
        _timestamp(entry.dataset)
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == extended_pan_id
    ]


def _stored_datasets(store: DatasetStore, extended_pan_id: str) -> frozenset[str]:
    return frozenset(
        entry.tlv
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == extended_pan_id
    )


async def _async_runs_newer(
    hass: HomeAssistant, manager: BorderRouterManager, router: ManagedBorderRouter
) -> tuple[bytes, Dataset] | None:
    """Return the dataset a router runs if it is newer than the stored one."""
    store = await async_get_store(hass)
    if not (stored := _stored_timestamps(store, router.extended_pan_id)):
        return None
    try:
        async with asyncio.timeout(LIST_TIMEOUT):
            tlvs = await manager.async_get_active_dataset(router)
        active = None if tlvs is None else tlv_parser.parse_tlv(tlvs.hex())
    except (HomeAssistantError, TimeoutError, tlv_parser.TLVError) as err:
        _LOGGER.debug("Could not read the dataset of %s: %s", router.name, err)
        return None
    if (
        tlvs is None
        or active is None
        or str(active.get(MeshcopTLVType.EXTPANID)).lower() != router.extended_pan_id
        or _timestamp(active) <= max(stored)
    ):
        return None
    return tlvs, active


async def _async_catch_up(
    hass: HomeAssistant, manager: BorderRouterManager, router: ManagedBorderRouter
) -> None:
    """Store the dataset a router runs if it is newer than the stored one."""
    if (newer := await _async_runs_newer(hass, manager, router)) is None:
        return
    tlvs, active = newer
    store = await async_get_store(hass)
    async with async_get_dataset_lock(hass):
        # The network may have been deleted, or caught up, during the read.
        if not (
            stored := _stored_timestamps(store, router.extended_pan_id)
        ) or _timestamp(active) <= max(stored):
            return
        await async_add_dataset(hass, manager.integration, tlvs.hex())


async def _async_catch_up_network(hass: HomeAssistant, extended_pan_id: str) -> bool:
    """Store a newer dataset a managed router of the network runs.

    Return whether one did. The caller holds the dataset lock.
    """
    caught_up = False
    for manager, router in await _async_routers(hass):
        if router.extended_pan_id == extended_pan_id and (
            newer := await _async_runs_newer(hass, manager, router)
        ):
            await async_add_dataset(hass, manager.integration, newer[0].hex())
            caught_up = True
    return caught_up


@callback
def _async_catch_up_later(
    hass: HomeAssistant,
    manager: BorderRouterManager,
    router: ManagedBorderRouter,
    pending: Dataset,
    delay: float,
) -> None:
    """Catch up with a router once a change it may have taken is through."""
    runs = replace(
        router, extended_pan_id=str(pending[MeshcopTLVType.EXTPANID]).lower()
    )

    @callback
    def catch_up(_now: datetime) -> None:
        hass.async_create_background_task(
            _async_catch_up(hass, manager, runs), f"thread catch up {router.name}"
        )

    async_call_later(hass, delay, catch_up)


async def _async_pick_router(
    hass: HomeAssistant,
    extended_pan_id: str,
    router_id: tuple[str, Hashable] | None = None,
) -> tuple[BorderRouterManager, ManagedBorderRouter]:
    """Return a router on the network, its preferred border agent if managed.

    router_id, the integration and key of a router, picks that one.
    """
    candidates = [
        (manager, router)
        for manager, router in await _async_routers(hass)
        if router.extended_pan_id == extended_pan_id
        and (router_id is None or (router.integration, router.key) == router_id)
    ]
    if not candidates:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="no_border_router"
        )
    store = await async_get_store(hass)
    preferred_agents = {
        entry.preferred_border_agent_id
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == extended_pan_id
        and entry.preferred_border_agent_id
    }
    return next(
        (
            candidate
            for candidate in candidates
            if candidate[1].border_agent_id in preferred_agents
        ),
        candidates[0],
    )


def _check_not_propagating(
    windows: PropagationWindows, extended_pan_ids: Collection[str]
) -> None:
    """Refuse while a pending dataset of one of the networks propagates.

    Or while devices are being moved onto one of them.
    """
    for extended_pan_id in extended_pan_ids:
        if remaining := windows.pending_seconds_left(extended_pan_id):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="dataset_propagating",
                translation_placeholders={"remaining": str(remaining)},
            )
        if windows.seconds_left(extended_pan_id):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="network_devices_moving"
            )


async def _async_router_on(
    hass: HomeAssistant,
    extended_pan_id: str,
    router_id: tuple[str, Hashable] | None = None,
) -> tuple[BorderRouterManager, ManagedBorderRouter, Dataset, Callable[[], None]]:
    """Return a router to change the network through, and its active dataset.

    Refused when the router has left the network or holds a pending dataset.
    """
    manager, router = await _async_pick_router(hass, extended_pan_id, router_id)
    active_tlvs = await manager.async_get_active_dataset(router)
    try:
        active = (
            None if active_tlvs is None else tlv_parser.parse_tlv(active_tlvs.hex())
        )
    except tlv_parser.TLVError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="router_dataset_invalid"
        ) from err
    if (
        active is None
        or (xpan := active.get(MeshcopTLVType.EXTPANID)) is None
        or str(xpan).lower() != extended_pan_id
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="router_moved",
            translation_placeholders={"router": router.name},
        )
    # A router behind the stored dataset, or at its timestamp with another
    # one, missed a change: its partition may not be the network, and its
    # dataset is no base for a new one.
    store = await async_get_store(hass)
    judged = _stored_datasets(store, extended_pan_id)
    if store.async_would_discard(active):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="router_dataset_outdated",
            translation_placeholders={"router": router.name},
        )
    if await manager.async_has_pending_dataset(router):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="pending_dataset_in_place",
            translation_placeholders={"router": router.name},
        )

    def unchanged() -> None:
        # Imports take no lock: the router was judged against these.
        if _stored_datasets(store, extended_pan_id) != judged:
            raise _Refused(
                translation_domain=DOMAIN,
                translation_key="network_dataset_changed",
            )

    return manager, router, active, unchanged


async def _async_check_no_pending_on(
    hass: HomeAssistant,
    *extended_pan_ids: str,
    checked: ManagedBorderRouter | None = None,
) -> None:
    """Refuse while a managed router of the networks holds a pending dataset.

    A change scheduled elsewhere opens no window here. A router already
    checked is not asked again.
    """
    for manager, router in await _async_routers(hass):
        if (
            router != checked
            and router.extended_pan_id in extended_pan_ids
            and await manager.async_has_pending_dataset(router)
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pending_dataset_in_place",
                translation_placeholders={"router": router.name},
            )


async def _async_pinned_off(
    hass: HomeAssistant, extended_pan_id: str, channel: int
) -> set[int]:
    """Return the other channels radios of the network shared with another protocol keep."""
    pins: set[int] = set()
    for each in _managers(hass):
        pins |= await each.async_get_pinned_channels(extended_pan_id, channel)
    return pins - {channel}


async def _async_stamp(
    hass: HomeAssistant, dataset: Dataset, active: Dataset, extended_pan_ids: set[str]
) -> Dataset:
    """Return dataset as the pending dataset for the network running active.

    Stamped above the network and everything the store knows of the networks
    named, with the delay the leader will use.
    """
    store = await async_get_store(hass)
    known = [
        entry.dataset.get(MeshcopTLVType.ACTIVETIMESTAMP)
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() in extended_pan_ids
    ]
    try:
        return tlv_parser.pending_dataset(
            dataset,
            tlv_parser.leader_delay(dataset, active, CHANGE_DELAY),
            [active.get(MeshcopTLVType.ACTIVETIMESTAMP), *known],
        )
    except tlv_parser.TLVError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="timestamp_exhausted"
        ) from err


class _Refused(HomeAssistantError):
    """A write refused before it was sent."""


def _no_check() -> None:
    return


async def _async_write(
    hass: HomeAssistant,
    windows: PropagationWindows,
    manager: BorderRouterManager,
    router: ManagedBorderRouter,
    extended_pan_ids: set[str],
    pending: Dataset,
    check: Callable[[], None] | None = None,
) -> tuple[bytes, DatasetAddResult, int]:
    """Write a pending dataset and store the dataset the network changes to.

    check runs right before the dataset is sent, once the window is saved,
    and raises _Refused to call it off. A change whose outcome is unknown is
    caught up with once it is through. Return the dataset the network changes to, what
    the store did with it, and the delay in seconds.
    """
    data = bytes.fromhex(tlv_parser.encode_tlv(pending))

    async def write() -> None:
        await manager.async_set_pending_dataset(router, data, check or _no_check)

    async def in_flight(err: HomeAssistantError) -> bool:
        return not isinstance(err, _Refused) and await manager.async_write_in_flight(
            router, err
        )

    timer = pending[MeshcopTLVType.DELAYTIMER]
    if TYPE_CHECKING:
        assert isinstance(timer, tlv_parser.DelayTimer)
    delay = timer.delay / 1000
    try:
        await windows.async_write(
            extended_pan_ids,
            delay,
            write,
            write_timeout=manager.write_timeout,
            in_flight=in_flight,
        )
    except HomeAssistantError as err:
        if remaining := max(windows.seconds_left(xpan) for xpan in extended_pan_ids):
            # Stored only once known taken: stamped above the mesh, the
            # store would make every router of the network look behind.
            _async_catch_up_later(hass, manager, router, pending, remaining)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="change_outcome_unknown",
                translation_placeholders={
                    "router": router.name,
                    "remaining": str(remaining),
                },
            ) from err
        raise
    changed = tlv_parser.encode_tlv(tlv_parser.applied_dataset(pending))
    result = await async_add_dataset(hass, DOMAIN, changed)
    await (await async_get_store(hass)).async_save()
    return bytes.fromhex(changed), result, math.ceil(delay)


async def _async_changed(
    hass: HomeAssistant,
    dataset: bytes,
    result: DatasetAddResult,
    extended_pan_ids: Collection[str],
) -> None:
    """Tell the managers of the change; raise when the store did not keep it."""
    for manager in _managers(hass):
        try:
            await manager.async_network_changed(dataset, extended_pan_ids)
        except HomeAssistantError as err:
            _LOGGER.debug(
                "%s could not act on the change: %s", manager.integration, err
            )
    if result is DatasetAddResult.DISCARDED:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="dataset_discarded"
        )


async def async_merge_network(hass: HomeAssistant, extended_pan_id: str) -> int:
    """Move a network onto the preferred one; return the seconds until it switches.

    Refused while a pending dataset of either network propagates, through a
    router that holds one, and off a channel a radio of the network keeps.
    The preferred dataset is stamped above both networks and everything the
    store knows of them, stored once the router took it, and stays preferred.
    The merge runs to its end, whatever becomes of its caller.
    """
    return await async_run_dataset_change(
        hass, partial(_async_move, hass, extended_pan_id.lower(), None, None)
    )


async def async_move_network(
    hass: HomeAssistant,
    extended_pan_id: str,
    dataset_id: str,
    router_id: tuple[str, Hashable],
) -> int:
    """Move a network onto a stored dataset through one of its routers.

    router_id is the router's integration and key. Refused like a merge; the
    dataset may be one of the network itself, to give it other settings.
    Return the seconds until the network switches.
    """
    return await async_run_dataset_change(
        hass,
        partial(_async_move, hass, extended_pan_id.lower(), dataset_id, router_id),
    )


async def _async_move(
    hass: HomeAssistant,
    extended_pan_id: str,
    dataset_id: str | None,
    router_id: tuple[str, Hashable] | None,
) -> int:
    """Move a network onto a stored dataset, by default the preferred one."""
    preferred = dataset_id is None
    store = await async_get_store(hass)
    async with async_get_dataset_lock(hass):
        target_id = store.preferred_dataset if preferred else dataset_id
        if target_id is None or (target_entry := store.async_get(target_id)) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_preferred_network" if preferred else "dataset_gone",
            )
        target = target_entry.dataset
        target_xpan = target_entry.extended_pan_id.lower()
        if preferred and target_xpan == extended_pan_id:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="already_preferred"
            )
        channel = target.get(MeshcopTLVType.CHANNEL)
        if any(tag not in target for tag in REQUIRED_TLVS) or not isinstance(
            channel, tlv_parser.Channel
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="preferred_dataset_incomplete"
                if preferred
                else "dataset_incomplete",
            )
        networks = {extended_pan_id, target_xpan}
        windows = await async_get_propagation_windows(hass)
        _check_not_propagating(windows, networks)
        manager, router, active, unchanged = await _async_router_on(
            hass, extended_pan_id, router_id
        )
        await _async_check_no_pending_on(
            hass, extended_pan_id, target_xpan, checked=router
        )
        # The other network changed elsewhere since the store learned it. A
        # move within the network is stamped above the router's dataset.
        if target_xpan != extended_pan_id and await _async_catch_up_network(
            hass, target_xpan
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="preferred_dataset_changed"
                if preferred
                else "dataset_changed",
            )

        if missed := await _async_pinned_off(hass, extended_pan_id, channel.channel):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="channel_conflict",
                translation_placeholders={
                    "channel": str(channel.channel),
                    "pinned": ", ".join(str(pin) for pin in sorted(missed)),
                },
            )

        pending = await _async_stamp(hass, target, active, networks)

        def check_target() -> None:
            unchanged()
            # Preference changes and imports take no lock, and the reads
            # and the window's save took a while.
            if (
                (preferred and store.preferred_dataset != target_id)
                or (current := store.async_get(target_id)) is None
                or current.tlv != target_entry.tlv
            ):
                raise _Refused(
                    translation_domain=DOMAIN,
                    translation_key="preferred_dataset_changed"
                    if preferred
                    else "dataset_changed",
                )

        moved, result, delay = await _async_write(
            hass, windows, manager, router, networks, pending, check_target
        )

    await _async_changed(hass, moved, result, networks)
    _LOGGER.info(
        "Moving Thread network %s onto %s through %s in %s s",
        extended_pan_id,
        target_xpan,
        router.name,
        delay,
    )
    return delay


async def async_rotate_network_key(hass: HomeAssistant, extended_pan_id: str) -> int:
    """Give a network a new network key; return the seconds until it switches.

    The key is generated here. Refused while a pending dataset of the network
    propagates and through a router that holds one. The network's dataset
    with the new key is stamped above the network and everything the store
    knows of it, and stored once the router took it. The rotation runs to its
    end, whatever becomes of its caller.
    """
    return await async_run_dataset_change(
        hass, partial(_async_rotate, hass, extended_pan_id.lower())
    )


async def async_other_border_routers(hass: HomeAssistant) -> dict[str, list[str]]:
    """Return the border routers Home Assistant doesn't manage, by network.

    Named by vendor, as discovery found them; they follow a change of the
    network, while their vendors' apps may keep their own copy of its
    credentials. A router is known by its border agent ID; one that
    advertises none, or whose manager cannot list its routers, counts as not
    managed.
    """
    managed = {
        router.border_agent_id.lower()
        for _, router in await _async_routers(hass)
        if router.border_agent_id
    }
    aiozc = await zeroconf.async_get_async_instance(hass)
    others: dict[str, set[str]] = {}
    for router in discovery.async_read_zeroconf_cache(aiozc):
        if (router.border_agent_id or "").lower() not in managed:
            others.setdefault(router.extended_pan_id.lower(), set()).add(
                router.vendor_name or router.model_name or router.instance_name
            )
    return {network: sorted(names) for network, names in others.items()}


async def _async_rotate(hass: HomeAssistant, extended_pan_id: str) -> int:
    async with async_get_dataset_lock(hass):
        windows = await async_get_propagation_windows(hass)
        _check_not_propagating(windows, (extended_pan_id,))
        manager, router, active, unchanged = await _async_router_on(
            hass, extended_pan_id
        )
        if any(tag not in active for tag in REQUIRED_TLVS):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="router_dataset_incomplete",
            )
        rotated = dict(active)
        rotated[MeshcopTLVType.NETWORKKEY] = tlv_parser.MeshcopTLVItem(
            MeshcopTLVType.NETWORKKEY, secrets.token_bytes(16)
        )
        pending = await _async_stamp(hass, rotated, active, {extended_pan_id})
        changed, result, delay = await _async_write(
            hass, windows, manager, router, {extended_pan_id}, pending, unchanged
        )

    await _async_changed(hass, changed, result, {extended_pan_id})
    _LOGGER.info(
        "Rotating the network key of Thread network %s through %s in %s s",
        extended_pan_id,
        router.name,
        delay,
    )
    return delay


async def async_change_channel(
    hass: HomeAssistant, extended_pan_id: str, channel: int
) -> int:
    """Move a network to another channel; return the seconds until it switches.

    Refused like a key rotation, while any router of the network holds a
    pending dataset, and off a channel a radio of the network shared with
    another protocol keeps. The network's dataset on the new channel is
    stamped above the network and everything the store knows of it, and
    stored once the router took it. The change runs to its end, whatever
    becomes of its caller.
    """
    return await async_run_dataset_change(
        hass, partial(_async_change_channel, hass, extended_pan_id.lower(), channel)
    )


async def _async_change_channel(
    hass: HomeAssistant, extended_pan_id: str, channel: int
) -> int:
    if not 11 <= channel <= 26:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="invalid_channel",
            translation_placeholders={"channel": str(channel)},
        )
    async with async_get_dataset_lock(hass):
        windows = await async_get_propagation_windows(hass)
        _check_not_propagating(windows, (extended_pan_id,))
        manager, router, active, unchanged = await _async_router_on(
            hass, extended_pan_id
        )
        await _async_check_no_pending_on(hass, extended_pan_id, checked=router)
        if any(tag not in active for tag in REQUIRED_TLVS):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="router_dataset_incomplete",
            )
        current = active[MeshcopTLVType.CHANNEL]
        if isinstance(current, tlv_parser.Channel) and current.channel == channel:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="channel_unchanged",
                translation_placeholders={"channel": str(channel)},
            )
        if pinned := await _async_pinned_off(hass, extended_pan_id, channel):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="channel_pinned",
                translation_placeholders={
                    "pinned": ", ".join(str(pin) for pin in sorted(pinned))
                },
            )
        moved = dict(active)
        moved[MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(channel)
        pending = await _async_stamp(hass, moved, active, {extended_pan_id})
        changed, result, delay = await _async_write(
            hass, windows, manager, router, {extended_pan_id}, pending, unchanged
        )

    await _async_changed(hass, changed, result, {extended_pan_id})
    _LOGGER.info(
        "Moving Thread network %s to channel %s through %s in %s s",
        extended_pan_id,
        channel,
        router.name,
        delay,
    )
    return delay
