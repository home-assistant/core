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
from collections.abc import Awaitable, Callable, Collection, Hashable, Iterable
from dataclasses import dataclass, replace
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
from homeassistant.util.hass_dict import HassKey

from . import discovery
from .const import DOMAIN
from .dataset_store import (
    DatasetStore,
    active_timestamp,
    async_add_dataset,
    async_get_store,
    datasets_equivalent,
)
from .pending_dataset import (
    DatasetChangeRefused,
    PropagationWindows,
    UnconfirmedChanges,
    async_check_not_stopping,
    async_dataset_change_lock,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_unconfirmed_changes,
    async_read_back_later,
    async_run_dataset_change,
)

_LOGGER = logging.getLogger(__name__)

MANAGERS_KEY: HassKey[list[BorderRouterManager]] = HassKey(
    f"{DOMAIN}_border_router_managers"
)

# Before the network switches, so sleepy devices hear of it, in milliseconds:
# Thread's defaults, the longer one for a new network key, which a device that
# misses it has to be commissioned again to get.
CHANGE_DELAY = tlv_parser.DELAY_TIMER_DEFAULT
KEY_CHANGE_DELAY = tlv_parser.DELAY_TIMER_EXTENDED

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
    """A border router of a network, as its manager lists it."""

    # Identifies the router to its manager.
    key: Hashable
    # The network the router runs, lowercase hex.
    extended_pan_id: str
    name: str
    integration: str
    border_agent_id: str | None = None
    # Whether a pending dataset written to it reaches its network. One that
    # keeps it to itself still counts for the checks and read-backs.
    takes_pending_dataset: bool = True


class BorderRoutersUnread(HomeAssistantError):
    """A manager could not read some of its routers; routers holds the others."""

    def __init__(self, routers: list[ManagedBorderRouter], reason: str) -> None:
        """Hold the routers read and why the others were not."""
        super().__init__(reason)
        self.routers = routers


class BorderRouterManager(ABC):
    """The border routers of an integration, as far as changing a network needs them."""

    integration: str
    # The longest a pending dataset write may take to be answered.
    write_timeout: float

    @abstractmethod
    async def async_get_routers(
        self, *, unreadable_raises: bool = False
    ) -> list[ManagedBorderRouter]:
        """Return the routers, each with the network it runs.

        A router that cannot be read is left out, or with unreadable_raises
        raises BorderRoutersUnread with the routers read: it may run anything.
        A manager that cannot list its routers raises HomeAssistantError.
        """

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
        self,
        router: ManagedBorderRouter,
        dataset: bytes,
        check: Callable[[], Awaitable[None]],
    ) -> None:
        """Write a pending dataset to the router.

        check, awaited right before the dataset is sent, raises to call it off.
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
    """Return the routers of every manager that it can read."""
    return (await _async_list_routers(hass, unreadable_raises=False))[0]


async def _async_list_routers(
    hass: HomeAssistant, *, unreadable_raises: bool
) -> tuple[
    list[tuple[BorderRouterManager, ManagedBorderRouter]], HomeAssistantError | None
]:
    """Return the routers of every manager, and why any were not listed.

    A manager that cannot list its routers, or with unreadable_raises read
    one of them, lists the others it read: a router not listed may run
    anything.
    """
    managers = _managers(hass)
    results = await asyncio.gather(
        *(
            asyncio.wait_for(
                manager.async_get_routers(unreadable_raises=unreadable_raises),
                LIST_TIMEOUT,
            )
            for manager in managers
        ),
        return_exceptions=True,
    )
    routers: list[tuple[BorderRouterManager, ManagedBorderRouter]] = []
    unlisted: HomeAssistantError | None = None
    for manager, result in zip(managers, results, strict=True):
        if isinstance(result, BaseException):
            if not isinstance(result, (HomeAssistantError, TimeoutError)):
                raise result
            if isinstance(result, BorderRoutersUnread):
                routers.extend((manager, router) for router in result.routers)
            _LOGGER.debug(
                "Not all %s border routers listed: %s", manager.integration, result
            )
            unlisted = HomeAssistantError(
                f"{manager.integration} border routers not listed: {result}"
            )
            unlisted.__cause__ = result
            continue
        routers.extend((manager, router) for router in result)
    return routers, unlisted


async def async_list_managed_networks(
    hass: HomeAssistant,
) -> list[ManagedBorderRouter]:
    """Return a border router for every network Home Assistant manages one on.

    A stored network one of whose routers runs a newer dataset is updated to
    it, for instance after a change whose answer was lost.
    """
    return _one_per_network(await _async_list_and_catch_up(hass))


async def async_list_managed_networks_with_others(
    hass: HomeAssistant,
) -> list[tuple[ManagedBorderRouter, list[str]]]:
    """Return a border router for every managed network, with the others on it.

    As async_list_managed_networks, with the border routers on each network
    that Home Assistant doesn't manage, from the one listing.
    """
    routers = await _async_list_and_catch_up(hass)
    others = await _async_other_border_routers(hass, routers)
    return [
        (router, others.get(router.extended_pan_id, []))
        for router in _one_per_network(routers)
    ]


async def _async_list_and_catch_up(hass: HomeAssistant) -> list[ManagedBorderRouter]:
    routers = await _async_routers(hass)
    # Every router is asked: the newer dataset may be on any of them.
    await asyncio.gather(
        *(_async_catch_up(hass, manager, router) for manager, router in routers)
    )
    return [router for _, router in routers]


def _one_per_network(
    routers: Iterable[ManagedBorderRouter],
) -> list[ManagedBorderRouter]:
    networks: dict[str, ManagedBorderRouter] = {}
    for router in routers:
        networks.setdefault(router.extended_pan_id, router)
    return list(networks.values())


class _DatasetConflict(HomeAssistantError):
    """A router runs another dataset of its network at the stored timestamp."""


async def _async_runs_newer(
    hass: HomeAssistant,
    manager: BorderRouterManager,
    router: ManagedBorderRouter,
    *,
    unreadable_raises: bool = False,
    conflict_raises: bool = False,
) -> tuple[bytes, Dataset] | None:
    """Return the dataset a router runs if it is newer than the stored one.

    A router that cannot be read counts for none, or raises with
    unreadable_raises. With conflict_raises, one that runs a dataset at the
    stored timestamp that is not the stored one raises _DatasetConflict.
    """
    store = await async_get_store(hass)
    if (newest := store.async_newest_timestamp(router.extended_pan_id)) is None:
        return None
    try:
        async with asyncio.timeout(LIST_TIMEOUT):
            tlvs = await manager.async_get_active_dataset(router)
        active = None if tlvs is None else tlv_parser.parse_tlv(tlvs.hex())
    except (HomeAssistantError, TimeoutError, tlv_parser.TLVError) as err:
        _LOGGER.debug("Could not read the dataset of %s: %s", router.name, err)
        if unreadable_raises:
            raise HomeAssistantError(f"{router.name} cannot be read") from err
        return None
    if (
        tlvs is None
        or active is None
        or str(active.get(MeshcopTLVType.EXTPANID)).lower() != router.extended_pan_id
    ):
        return None
    if (
        conflict_raises
        and active_timestamp(active) == newest
        and not any(
            datasets_equivalent(entry.dataset, active)
            for entry in store.datasets.values()
            if entry.extended_pan_id.lower() == router.extended_pan_id
            and active_timestamp(entry.dataset) == newest
        )
    ):
        raise _DatasetConflict(
            f"{router.name} runs another dataset at the stored timestamp"
        )
    if active_timestamp(active) <= newest:
        return None
    return tlvs, active


async def _async_catch_up(
    hass: HomeAssistant,
    manager: BorderRouterManager,
    router: ManagedBorderRouter,
    changed_networks: Collection[str] | None = None,
    *,
    unreadable_raises: bool = False,
) -> bytes | None:
    """Store the dataset a router runs if it is newer than the stored one.

    The managers are told of changed_networks changing, by default the
    router's network. Return the dataset stored, if any.
    """
    if (
        newer := await _async_runs_newer(
            hass, manager, router, unreadable_raises=unreadable_raises
        )
    ) is None:
        return None
    tlvs, active = newer
    store = await async_get_store(hass)
    async with async_get_dataset_lock(hass):
        # The network may have been deleted, or caught up, during the read.
        if (
            newest := store.async_newest_timestamp(router.extended_pan_id)
        ) is None or active_timestamp(active) <= newest:
            return None
        await async_add_dataset(hass, manager.integration, tlvs.hex())
        await store.async_save()
    await _async_tell_managers(hass, tlvs, changed_networks or {router.extended_pan_id})
    return tlvs


async def _async_catch_up_routers(
    hass: HomeAssistant,
    extended_pan_id: str,
    changed_networks: Collection[str] | None = None,
    *,
    first: tuple[BorderRouterManager, ManagedBorderRouter] | None = None,
    none_listed_raises: bool = True,
    any_unreadable_raises: bool = False,
    merged: Collection[str] = (),
) -> bool:
    """Store a newer dataset any managed router of the network runs.

    first is read before the others. Return whether one was stored. Raise if
    a router could not be read, since it may run the newest: when none was
    stored, or with any_unreadable_raises at all, which also raises, once
    the routers listed are read, for one a manager cannot list or read. With
    none_listed_raises, also raise if no router of the network is listed,
    unless one of a network merged into it is: the merge did not move it.
    """
    listed, unlisted = await _async_list_routers(
        hass, unreadable_raises=any_unreadable_raises
    )
    routers = [
        (manager, router)
        for manager, router in listed
        if router.extended_pan_id == extended_pan_id
        and (
            first is None
            or (router.integration, router.key) != (first[1].integration, first[1].key)
        )
    ]
    if first is not None:
        routers.insert(0, first)
    unreadable = unlisted if any_unreadable_raises else None
    if not routers:
        if unreadable is not None:
            raise unreadable
        if not none_listed_raises or any(
            router.extended_pan_id in merged for _, router in listed
        ):
            return False
        raise HomeAssistantError(f"No border router of {extended_pan_id} listed")
    stored = False
    for manager, router in routers:
        try:
            if await _async_catch_up(
                hass, manager, router, changed_networks, unreadable_raises=True
            ):
                stored = True
        except HomeAssistantError as err:
            unreadable = err
    if unreadable is not None and (any_unreadable_raises or not stored):
        raise unreadable
    return stored


async def _async_catch_up_network(hass: HomeAssistant, extended_pan_id: str) -> bool:
    """Store a newer dataset a managed router of the network runs.

    Return whether one did. The routers are listed by the network each runs,
    read live. Refused while one cannot be read: it may run one;
    one that cannot be listed is left to the check for pending datasets. One
    that runs another dataset at the stored timestamp refuses it too: the
    network may run either. The caller holds the dataset lock.
    """
    caught_up = False
    listed, _ = await _async_list_routers(hass, unreadable_raises=True)
    for manager, router in listed:
        if router.extended_pan_id != extended_pan_id:
            continue
        try:
            newer = await _async_runs_newer(
                hass, manager, router, unreadable_raises=True, conflict_raises=True
            )
        except _DatasetConflict as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="network_dataset_conflict",
                translation_placeholders={"router": router.name},
            ) from err
        except HomeAssistantError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="network_router_unreadable",
                translation_placeholders={"router": router.name},
            ) from err
        if newer:
            await async_add_dataset(hass, manager.integration, newer[0].hex())
            await _async_tell_managers(hass, newer[0], {extended_pan_id})
            caught_up = True
    return caught_up


async def _async_store_change(
    hass: HomeAssistant,
    manager: BorderRouterManager,
    router: ManagedBorderRouter,
    changed: tuple[int, int],
    extended_pan_ids: Collection[str],
) -> bool:
    """Store the dataset of a network the store did not know, once the router runs the change.

    Return whether it did.
    """
    try:
        async with asyncio.timeout(LIST_TIMEOUT):
            tlvs = await manager.async_get_active_dataset(router)
        active = None if tlvs is None else tlv_parser.parse_tlv(tlvs.hex())
    except (HomeAssistantError, TimeoutError, tlv_parser.TLVError) as err:
        raise HomeAssistantError(f"{router.name} cannot be read") from err
    if (
        tlvs is None
        or active is None
        or str(active.get(MeshcopTLVType.EXTPANID)).lower() != router.extended_pan_id
        or active_timestamp(active) < changed
    ):
        return False
    async with async_get_dataset_lock(hass):
        await async_add_dataset(hass, manager.integration, tlvs.hex())
        await (await async_get_store(hass)).async_save()
    await _async_tell_managers(hass, tlvs, extended_pan_ids)
    return True


@callback
def _async_catch_up_later(
    hass: HomeAssistant,
    manager: BorderRouterManager,
    router: ManagedBorderRouter,
    pending: Dataset,
    delay: float,
    extended_pan_ids: Collection[str],
    known: bool,
    changes: UnconfirmedChanges,
    generation: str,
    store: DatasetStore,
) -> None:
    """Store the dataset the network runs once a change it may have taken is through.

    known is whether the store held the network changed to when the change
    was written; one it did not is stored once the router runs the change.
    One it did is read through every managed router of it, the router written
    through first, by its manager as registered then, one set up again
    meanwhile included; while none of its integration is, the other routers
    may confirm the change, which is kept otherwise. The managers are told of
    the networks changing once it is stored, by an import too. Done once the
    store holds the change; generation's record of it is dropped if the
    change did not land (see async_drop_unless_landed).
    """
    runs = replace(
        router, extended_pan_id=str(pending[MeshcopTLVType.EXTPANID]).lower()
    )
    changed = active_timestamp(pending)

    def confirmed() -> bool:
        newest = store.async_newest_timestamp(runs.extended_pan_id)
        return newest is None or newest >= changed

    async def catch_up() -> bool:
        newest = store.async_newest_timestamp(runs.extended_pan_id)
        # Nothing left once the network is deleted.
        if known and newest is None:
            return True
        if newest is not None and newest >= changed:
            # Stored elsewhere, by an import say: the managers are told still.
            await _async_tell_stored(hass, runs.extended_pan_id, extended_pan_ids)
            return True
        registered = _managers(hass)
        current = (
            manager
            if manager in registered
            else next(
                (
                    each
                    for each in registered
                    if each.integration == manager.integration
                ),
                None,
            )
        )
        if newest is None:
            # Another router of the network may have taken the change.
            done = await _async_store_unknown_change(
                hass,
                runs.extended_pan_id,
                changed,
                partial(changes.is_unconfirmed, runs.extended_pan_id, store),
            )
        else:
            # A router may run what the network ran before the change, and one
            # that cannot be read the change itself.
            try:
                await _async_catch_up_routers(
                    hass,
                    runs.extended_pan_id,
                    extended_pan_ids,
                    first=None if current is None else (current, runs),
                    any_unreadable_raises=True,
                )
            except HomeAssistantError:
                if not confirmed():
                    raise
            done = confirmed()
        if not done and current is None:
            # The router written through, unread, may run it.
            raise HomeAssistantError(f"No {manager.integration} border routers")
        return done

    async_read_back_later(
        hass,
        catch_up,
        delay,
        router.name,
        unconfirmed=partial(changes.is_unconfirmed, runs.extended_pan_id, store),
        not_landed=partial(
            async_drop_unless_landed, hass, runs.extended_pan_id, generation
        ),
    )


async def _async_pick_router(
    hass: HomeAssistant,
    extended_pan_id: str,
    router_id: tuple[str, Hashable] | None = None,
) -> tuple[BorderRouterManager, ManagedBorderRouter]:
    """Return a router on the network that takes a pending dataset.

    Its preferred border agent if that is one; router_id, the integration
    and key of a router, picks that one.
    """
    routers = [
        (manager, router)
        for manager, router in await _async_routers(hass)
        if router.extended_pan_id == extended_pan_id
        and (router_id is None or (router.integration, router.key) == router_id)
    ]
    if not routers:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="no_border_router"
        )
    if not (candidates := [each for each in routers if each[1].takes_pending_dataset]):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="border_routers_unsupported"
        )
    store = await async_get_store(hass)
    # Border agent IDs are hex, kept in the case they were given in.
    preferred_agents = {
        entry.preferred_border_agent_id.lower()
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == extended_pan_id
        and entry.preferred_border_agent_id
    }
    return next(
        (
            candidate
            for candidate in candidates
            if candidate[1].border_agent_id
            and candidate[1].border_agent_id.lower() in preferred_agents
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


class NetworkDatasetConflict(HomeAssistantError):
    """Another router of the network runs another dataset at the same timestamp."""

    def __init__(self, router: str) -> None:
        """Hold the name of the other router."""
        super().__init__(f"{router} runs another dataset at the same timestamp")
        self.router = router


async def async_newest_elsewhere(
    hass: HomeAssistant, active: Dataset, checked: tuple[str, Hashable]
) -> tuple[int, int]:
    """Return the newest active timestamp another managed router of the network runs.

    active is the dataset the router the caller asked runs, checked its
    integration and key. The routers are listed by the network each runs, read
    live; one that cannot be read counts for none, as does one that left the
    network since it was listed. Unless one runs a newer dataset, one that runs
    another at active's timestamp raises NetworkDatasetConflict.
    """
    extended_pan_id = str(active.get(MeshcopTLVType.EXTPANID)).lower()

    async def read(
        manager: BorderRouterManager, router: ManagedBorderRouter
    ) -> Dataset | None:
        try:
            async with asyncio.timeout(LIST_TIMEOUT):
                tlvs = await manager.async_get_active_dataset(router)
            dataset = None if tlvs is None else tlv_parser.parse_tlv(tlvs.hex())
        except (HomeAssistantError, TimeoutError, tlv_parser.TLVError) as err:
            _LOGGER.debug("Could not read the dataset of %s: %s", router.name, err)
            return None
        if (
            dataset is None
            or str(dataset.get(MeshcopTLVType.EXTPANID)).lower() != extended_pan_id
        ):
            return None
        return dataset

    listed, _ = await _async_list_routers(hass, unreadable_raises=True)
    others = [
        (manager, router)
        for manager, router in listed
        if router.extended_pan_id == extended_pan_id
        and (router.integration, router.key) != checked
    ]
    # Read together: the callers hold the dataset lock.
    datasets = await asyncio.gather(*(read(*other) for other in others))
    running = [
        (router, dataset)
        for (_, router), dataset in zip(others, datasets, strict=True)
        if dataset is not None
    ]
    newest = max((active_timestamp(dataset) for _, dataset in running), default=(0, 0))
    if newest <= (timestamp := active_timestamp(active)):
        for router, dataset in running:
            if active_timestamp(dataset) == timestamp and not datasets_equivalent(
                dataset, active
            ):
                raise NetworkDatasetConflict(router.name)
    return newest


async def _async_router_on(
    hass: HomeAssistant,
    extended_pan_id: str,
    router_id: tuple[str, Hashable] | None = None,
) -> tuple[
    BorderRouterManager,
    ManagedBorderRouter,
    Dataset,
    Callable[[], Awaitable[None]],
]:
    """Return a router to change the network through, and its active dataset.

    Refused while a change of the network awaits confirmation, and when the
    router has left the network, holds a pending dataset, or runs an older
    dataset than the store or another managed router of the network, or
    another one than such a router at the same timestamp.
    """
    # A router may have missed a change the store has not followed yet, and
    # one built on its dataset would clash with it.
    if (await async_get_unconfirmed_changes(hass)).is_unconfirmed(
        extended_pan_id, await async_get_store(hass)
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="network_change_unconfirmed"
        )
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
    judged = store.async_network_tlvs(extended_pan_id)
    try:
        outdated = store.async_would_discard(active) or (
            await async_newest_elsewhere(hass, active, (router.integration, router.key))
            > active_timestamp(active)
        )
    except NetworkDatasetConflict as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="router_dataset_conflict",
            translation_placeholders={"router": router.name, "other": err.router},
        ) from err
    if outdated:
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

    async def unchanged() -> None:
        # Another controller may have changed or moved the router meanwhile.
        try:
            live = await manager.async_get_active_dataset(router)
        except HomeAssistantError as err:
            raise _Refused(
                translation_domain=DOMAIN,
                translation_key="router_unreadable",
                translation_placeholders={"router": router.name},
            ) from err
        if live != active_tlvs:
            raise _Refused(
                translation_domain=DOMAIN,
                translation_key="router_dataset_changed",
                translation_placeholders={"router": router.name},
            )
        # Imports take no lock: the router was judged against these.
        if store.async_network_tlvs(extended_pan_id) != judged:
            raise _Refused(
                translation_domain=DOMAIN,
                translation_key="network_dataset_changed",
            )

    return manager, router, active, unchanged


async def async_check_no_pending_dataset(
    hass: HomeAssistant, extended_pan_id: str, checked: tuple[str, Hashable]
) -> None:
    """Refuse while another managed router of the network holds a pending dataset.

    A change scheduled elsewhere opens no window here, and may not have
    reached every router of the network yet. checked is the integration and
    key of the router the caller asked itself.
    """
    await _async_check_no_pending_on(hass, extended_pan_id.lower(), checked=checked)


async def async_read_back_open_windows(hass: HomeAssistant) -> None:
    """Read back the networks whose change was spreading or unconfirmed at a restart.

    The read-back a change schedules does not survive a restart. Each network
    whose window is still open is read back through every manager's routers
    once it closes, one whose change awaits confirmation at once, unless the
    store moved on meanwhile. A changed network the store does not know is
    stored once a router of it runs the change, read on while none is listed.
    """
    windows = await async_get_propagation_windows(hass)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    unconfirmed = changes.networks(store)
    delays = dict.fromkeys(unconfirmed, 0) | windows.open_windows()
    for extended_pan_id, delay in delays.items():
        _async_read_back_network_later(
            hass, extended_pan_id, delay, unconfirmed, changes, store
        )


async def async_read_back_network(hass: HomeAssistant, extended_pan_id: str) -> None:
    """Read back a network through every manager's routers, as after a restart.

    For a change whose router went away before reading it back: once the
    network's window closes, at once while the change awaits confirmation.
    """
    extended_pan_id = extended_pan_id.lower()
    windows = await async_get_propagation_windows(hass)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    unconfirmed = changes.networks(store)
    delays = dict.fromkeys(unconfirmed, 0) | windows.open_windows()
    if (delay := delays.get(extended_pan_id)) is not None:
        _async_read_back_network_later(
            hass, extended_pan_id, delay, unconfirmed, changes, store
        )


@callback
def _async_read_back_network_later(
    hass: HomeAssistant,
    extended_pan_id: str,
    delay: float,
    unconfirmed: Collection[str],
    changes: UnconfirmedChanges,
    store: DatasetStore,
) -> None:
    change = changes.get(extended_pan_id) if extended_pan_id in unconfirmed else None
    merged = (
        [] if change is None else changes.merged(extended_pan_id, change.generation)
    )
    if (newest := store.async_newest_timestamp(extended_pan_id)) is None:
        if change is None:
            return
        catch_up = partial(
            _async_store_unknown_change,
            hass,
            extended_pan_id,
            change.until,
            partial(changes.is_unconfirmed, extended_pan_id, store),
        )
    else:
        catch_up = partial(
            _async_catch_up_since,
            hass,
            extended_pan_id,
            newest,
            None
            if change is None
            else partial(changes.is_unconfirmed, extended_pan_id, store),
            merged,
        )

    async def read_back() -> bool:
        if (
            change is not None
            and (stored := store.async_newest_timestamp(extended_pan_id)) is not None
            and stored >= change.until
        ):
            # Stored elsewhere, by an import say: the managers are told still.
            await _async_tell_stored(hass, extended_pan_id, {extended_pan_id, *merged})
            return True
        return await catch_up()

    async_read_back_later(
        hass,
        read_back,
        delay,
        f"Thread network {extended_pan_id}",
        unconfirmed=partial(changes.is_unconfirmed, extended_pan_id, store),
        not_landed=None
        if change is None
        else partial(
            async_drop_unless_landed, hass, extended_pan_id, change.generation
        ),
    )


async def _async_store_unknown_change(
    hass: HomeAssistant,
    extended_pan_id: str,
    until: tuple[int, int],
    unconfirmed: Callable[[], bool],
    *,
    none_listed_raises: bool = True,
) -> bool:
    """Store a network the store did not know, once a managed router runs its change.

    Return whether there is nothing left to read back: the change no longer
    awaits confirmation. Raise while no router of the network is listed, as
    before its manager is set up, unless not none_listed_raises, or, once the
    routers listed are read, a router could not be listed or read.
    """
    if not unconfirmed():
        return True
    listed, unreadable = await _async_list_routers(hass, unreadable_raises=True)
    routers = [
        (manager, router)
        for manager, router in listed
        if router.extended_pan_id == extended_pan_id
    ]
    if not routers:
        if unreadable is None and not none_listed_raises:
            return False
        raise unreadable or HomeAssistantError(
            f"No border router of {extended_pan_id} listed"
        )
    for manager, router in routers:
        try:
            await _async_store_change(hass, manager, router, until, {extended_pan_id})
        except HomeAssistantError as err:
            unreadable = err
        if not unconfirmed():
            return True
    if unreadable is not None:
        raise unreadable
    return False


async def _async_catch_up_since(
    hass: HomeAssistant,
    extended_pan_id: str,
    since: tuple[int, int],
    unconfirmed: Callable[[], bool] | None,
    merged: Collection[str] = (),
) -> bool:
    """Store a newer dataset a router of the network runs; tell the managers.

    Return whether there is nothing left to catch up with: one was stored, the
    store moved past since, or it no longer knows the network. With a change
    awaiting confirmation, only once unconfirmed says it no longer does: a
    router may run what the network ran before the change. A merge of which
    no router of the network is listed, but one of a network merged, reads
    as not taken.
    """
    newest = (await async_get_store(hass)).async_newest_timestamp(extended_pan_id)
    if newest is None:
        return True
    if unconfirmed is None:
        return newest > since or await _async_catch_up_routers(hass, extended_pan_id)
    if not unconfirmed():
        return True
    # Read each time: a dataset stored meanwhile may be older than the change,
    # and a router that cannot be read may run it.
    try:
        await _async_catch_up_routers(
            hass,
            extended_pan_id,
            {extended_pan_id, *merged},
            any_unreadable_raises=True,
            merged=merged,
        )
    except HomeAssistantError:
        if unconfirmed():
            raise
    return not unconfirmed()


async def _async_check_no_pending_on(
    hass: HomeAssistant,
    *extended_pan_ids: str,
    checked: tuple[str, Hashable] | None = None,
) -> None:
    """Refuse while a managed router of the networks holds a pending dataset.

    A change scheduled elsewhere opens no window here. The router checked
    already, by integration and key, is not asked again. A router that cannot
    be listed or read refuses it too: it may hold one.
    """
    listed, unlisted = await _async_list_routers(hass, unreadable_raises=True)
    for manager, router in listed:
        if (
            (router.integration, router.key) != checked
            and router.extended_pan_id in extended_pan_ids
            and await manager.async_has_pending_dataset(router)
        ):
            raise DatasetChangeRefused(
                translation_domain=DOMAIN,
                translation_key="pending_dataset_in_place",
                translation_placeholders={"router": router.name},
            )
    if unlisted is not None:
        raise DatasetChangeRefused(
            translation_domain=DOMAIN, translation_key="router_unlisted"
        ) from unlisted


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
    named, with KEY_CHANGE_DELAY when the network key changes, CHANGE_DELAY
    otherwise.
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
            (
                KEY_CHANGE_DELAY
                if dataset.get(MeshcopTLVType.NETWORKKEY)
                != active.get(MeshcopTLVType.NETWORKKEY)
                else CHANGE_DELAY
            ),
            [active.get(MeshcopTLVType.ACTIVETIMESTAMP), *known],
        )
    except tlv_parser.TLVError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="timestamp_exhausted"
        ) from err


class _Refused(DatasetChangeRefused):
    """A write refused before it was sent."""


async def _no_check() -> None:
    return


async def _async_write(
    hass: HomeAssistant,
    windows: PropagationWindows,
    manager: BorderRouterManager,
    router: ManagedBorderRouter,
    extended_pan_ids: set[str],
    pending: Dataset,
    check: Callable[[], Awaitable[None]] | None = None,
) -> int:
    """Write a pending dataset; return the delay in seconds.

    check runs right before the dataset is sent, once the window is saved,
    and raises _Refused to call it off; so does stopping Home Assistant once
    begun. The store follows once the change is
    through, also after a change whose outcome is unknown: the router is read
    back.
    """
    data = bytes.fromhex(tlv_parser.encode_tlv(pending))

    async def checked() -> None:
        await (check or _no_check)()
        async_check_not_stopping(hass)

    async def write() -> None:
        await manager.async_set_pending_dataset(router, data, checked)

    async def in_flight(err: HomeAssistantError) -> bool:
        return not isinstance(
            err, DatasetChangeRefused
        ) and await manager.async_write_in_flight(router, err)

    timer = pending[MeshcopTLVType.DELAYTIMER]
    if TYPE_CHECKING:
        assert isinstance(timer, tlv_parser.DelayTimer)
    delay = timer.delay / 1000
    changed_to = str(pending[MeshcopTLVType.EXTPANID]).lower()
    store = await async_get_store(hass)
    changes = await async_get_unconfirmed_changes(hass)
    known = store.async_newest_timestamp(changed_to) is not None
    # Recorded before the change is sent; confirmed once the store holds it.
    previous = changes.get(changed_to)
    generation = await changes.async_record(
        changed_to,
        active_timestamp(pending),
        store,
        merged=extended_pan_ids - {changed_to},
        writer=(router.integration, router.key),
    )
    try:
        await windows.async_write(
            extended_pan_ids,
            delay,
            write,
            write_timeout=manager.write_timeout,
            in_flight=in_flight,
        )
    except HomeAssistantError as err:
        if remaining := _seconds_left(windows, extended_pan_ids):
            _async_catch_up_later(
                hass,
                manager,
                router,
                pending,
                remaining,
                extended_pan_ids,
                known,
                changes,
                generation,
                store,
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="change_outcome_unknown",
                translation_placeholders={
                    "router": router.name,
                    "remaining": str(remaining),
                },
            ) from err
        # Refused unsent.
        await changes.async_restore(changed_to, previous, store)
        raise
    _async_catch_up_later(
        hass,
        manager,
        router,
        pending,
        _seconds_left(windows, extended_pan_ids),
        extended_pan_ids,
        known,
        changes,
        generation,
        store,
    )
    return math.ceil(delay)


def _seconds_left(windows: PropagationWindows, extended_pan_ids: set[str]) -> int:
    return max(windows.pending_seconds_left(xpan) for xpan in extended_pan_ids)


async def async_drop_unless_landed(
    hass: HomeAssistant, extended_pan_id: str, generation: str
) -> None:
    """Drop a change no managed router of the network turns out to run.

    A router read on its old dataset does not prove the change failed: one
    that registers pending datasets with the leader misses it while detached,
    as the rest of the mesh takes it. Every managed router of the network is
    read, a newer dataset one runs is stored, and one that cannot be read
    keeps the change, which it may run; none listed runs it. One of the
    network, or of a network merged into it, holding a pending dataset keeps
    it too: the change may not be through yet, as does the router it was
    written through while it is not listed. generation names the change.
    """
    extended_pan_id = extended_pan_id.lower()
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    change = changes.get(extended_pan_id)
    try:
        if (
            change is not None
            and change.follows is None
            and store.async_newest_timestamp(extended_pan_id) is None
        ):
            # A network the store does not know is stored once one runs it.
            await _async_store_unknown_change(
                hass,
                extended_pan_id,
                change.until,
                partial(changes.is_unconfirmed, extended_pan_id, store),
                none_listed_raises=False,
            )
        else:
            await _async_catch_up_routers(
                hass,
                extended_pan_id,
                none_listed_raises=False,
                any_unreadable_raises=True,
            )
        await _async_check_no_pending_on(
            hass, extended_pan_id, *changes.merged(extended_pan_id, generation)
        )
        if (
            change is not None
            and change.generation == generation
            and change.writer is not None
        ):
            await _async_check_listed(hass, change.writer)
    except HomeAssistantError as err:
        _LOGGER.debug("Keeping the change of %s: %s", extended_pan_id, err)
        return
    if changes.is_unconfirmed(extended_pan_id, store):
        await changes.async_drop(extended_pan_id, generation, store)


async def _async_check_listed(
    hass: HomeAssistant, router: tuple[str, Hashable]
) -> None:
    """Refuse while the router is not listed, by integration and key.

    One whose integration is not set up, as after a restart, may run what was
    written through it.
    """
    listed, _ = await _async_list_routers(hass, unreadable_raises=True)
    if all((each.integration, each.key) != router for _, each in listed):
        raise HomeAssistantError(f"{router[0]} border router {router[1]} not listed")


async def async_notify_network_changed(
    hass: HomeAssistant, dataset: bytes, extended_pan_ids: Collection[str]
) -> None:
    """Tell the managers of a dataset stored for the networks, as a read-back does."""
    await _async_tell_managers(hass, dataset, extended_pan_ids)


async def async_notify_network_stored(
    hass: HomeAssistant, extended_pan_id: str
) -> None:
    """Tell the managers of the network's newest stored dataset, for a change stored elsewhere."""
    await _async_tell_stored(hass, extended_pan_id, {extended_pan_id.lower()})


async def _async_tell_stored(
    hass: HomeAssistant, extended_pan_id: str, extended_pan_ids: Collection[str]
) -> None:
    """Tell the managers of the networks changing to the network's newest stored dataset."""
    store = await async_get_store(hass)
    key = extended_pan_id.lower()
    if entry := max(
        (
            entry
            for entry in store.datasets.values()
            if entry.extended_pan_id.lower() == key
        ),
        key=lambda entry: active_timestamp(entry.dataset),
        default=None,
    ):
        await _async_tell_managers(hass, bytes.fromhex(entry.tlv), extended_pan_ids)


async def _async_tell_managers(
    hass: HomeAssistant, dataset: bytes, extended_pan_ids: Collection[str]
) -> None:
    """Tell the managers of the networks changing to dataset."""
    for manager in _managers(hass):
        try:
            await manager.async_network_changed(dataset, extended_pan_ids)
        except HomeAssistantError as err:
            _LOGGER.debug(
                "%s could not act on the change: %s", manager.integration, err
            )


async def async_merge_network(hass: HomeAssistant, extended_pan_id: str) -> int:
    """Move a network onto the preferred one; return the seconds until it switches.

    Refused while a pending dataset of either network propagates or a change
    of either awaits confirmation, through a router that holds one, and off a
    channel a radio of the network keeps.
    The preferred dataset is stamped above both networks and everything the
    store knows of them; the store follows once the network runs it, and it
    stays preferred. The merge runs to its end, whatever becomes of its caller.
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
    async with async_dataset_change_lock(hass):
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
        # The stored target dataset may be one its network has left.
        if (await async_get_unconfirmed_changes(hass)).is_unconfirmed(
            target_xpan, store
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="preferred_change_unconfirmed"
                if preferred
                else "dataset_change_unconfirmed",
            )
        manager, router, active, unchanged = await _async_router_on(
            hass, extended_pan_id, router_id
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
        # After the pins, which name a router that cannot be asked.
        await _async_check_no_pending_on(
            hass, extended_pan_id, target_xpan, checked=(router.integration, router.key)
        )

        pending = await _async_stamp(hass, target, active, networks)

        async def check_target() -> None:
            await unchanged()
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

        delay = await _async_write(
            hass, windows, manager, router, networks, pending, check_target
        )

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
    propagates or any managed router of it holds one. The network's dataset
    with the new key is stamped above the network and everything the store
    knows of it; the store follows once the network runs it. The rotation
    runs to its end, whatever becomes of its caller.
    """
    return await async_run_dataset_change(
        hass, partial(_async_rotate, hass, extended_pan_id.lower())
    )


async def _async_other_border_routers(
    hass: HomeAssistant, managed: Iterable[ManagedBorderRouter]
) -> dict[str, list[str]]:
    """Return the border routers Home Assistant doesn't manage, by network.

    Named by vendor, as discovery found them; they follow a change of the
    network, while their vendors' apps may keep their own copy of its
    credentials. A router is known by its border agent ID; one that
    advertises none, or whose manager cannot list its routers, counts as not
    managed.
    """
    agents = {
        router.border_agent_id.lower() for router in managed if router.border_agent_id
    }
    aiozc = await zeroconf.async_get_async_instance(hass)
    others: dict[str, set[str]] = {}
    for router in discovery.async_read_zeroconf_cache(aiozc):
        if (router.border_agent_id or "").lower() not in agents:
            others.setdefault(router.extended_pan_id.lower(), set()).add(
                router.vendor_name or router.model_name or router.instance_name
            )
    return {network: sorted(names) for network, names in others.items()}


async def _async_rotate(hass: HomeAssistant, extended_pan_id: str) -> int:
    async with async_dataset_change_lock(hass):
        windows = await async_get_propagation_windows(hass)
        _check_not_propagating(windows, (extended_pan_id,))
        manager, router, active, unchanged = await _async_router_on(
            hass, extended_pan_id
        )
        await _async_check_no_pending_on(
            hass, extended_pan_id, checked=(router.integration, router.key)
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
        delay = await _async_write(
            hass, windows, manager, router, {extended_pan_id}, pending, unchanged
        )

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
    stamped above the network and everything the store knows of it; the
    store follows once the network runs it. The change runs to its end,
    whatever becomes of its caller.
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
    async with async_dataset_change_lock(hass):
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
        # After the pins, which name a router that cannot be asked.
        await _async_check_no_pending_on(
            hass, extended_pan_id, checked=(router.integration, router.key)
        )
        moved = dict(active)
        moved[MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(channel)
        pending = await _async_stamp(hass, moved, active, {extended_pan_id})
        delay = await _async_write(
            hass, windows, manager, router, {extended_pan_id}, pending, unchanged
        )

    _LOGGER.info(
        "Moving Thread network %s to channel %s through %s in %s s",
        extended_pan_id,
        channel,
        router.name,
        delay,
    )
    return delay
