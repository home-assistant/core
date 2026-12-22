"""The border routers Home Assistant manages on Thread networks.

Integrations that can write a pending dataset to their border routers register
a manager for them. A change of a network is read back through every managed
router of it, and a router is no base for a change while another one of its
network is ahead of it or holds a pending dataset.
"""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Callable, Collection, Hashable
from dataclasses import dataclass
from functools import partial
import logging

from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.hass_dict import HassKey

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
    UnconfirmedChanges,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_unconfirmed_changes,
    async_read_back_later,
)

_LOGGER = logging.getLogger(__name__)

MANAGERS_KEY: HassKey[list[BorderRouterManager]] = HassKey(
    f"{DOMAIN}_border_router_managers"
)

# How long a manager may take to list its border routers.
LIST_TIMEOUT = 30  # seconds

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


class BorderRoutersUnread(HomeAssistantError):
    """A manager could not read some of its routers; routers holds the others."""

    def __init__(self, routers: list[ManagedBorderRouter], reason: str) -> None:
        """Hold the routers read and why the others were not."""
        super().__init__(reason)
        self.routers = routers


class BorderRouterManager(ABC):
    """The border routers of an integration, as far as changing a network needs them."""

    integration: str

    @abstractmethod
    async def async_get_routers(
        self, *, unreadable_raises: bool = False
    ) -> list[ManagedBorderRouter]:
        """Return the routers that can take a pending dataset for their network.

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
    routers = await _async_routers(hass)
    # Every router is asked: the newer dataset may be on any of them.
    await asyncio.gather(
        *(_async_catch_up(hass, manager, router) for manager, router in routers)
    )
    networks: dict[str, ManagedBorderRouter] = {}
    for _, router in routers:
        networks.setdefault(router.extended_pan_id, router)
    return list(networks.values())


async def _async_runs_newer(
    hass: HomeAssistant,
    manager: BorderRouterManager,
    router: ManagedBorderRouter,
    *,
    unreadable_raises: bool = False,
) -> tuple[bytes, Dataset] | None:
    """Return the dataset a router runs if it is newer than the stored one.

    A router that cannot be read counts for none, or raises with
    unreadable_raises.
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
    none_listed_raises: bool = True,
    any_unreadable_raises: bool = False,
) -> bool:
    """Store a newer dataset any managed router of the network runs.

    Return whether one was stored. Raise if a router could not be read, since
    it may run the newest: when none was stored, or with any_unreadable_raises
    at all, which also raises, once the routers listed are read, for one a
    manager cannot list or read. With none_listed_raises, also raise if no
    router of the network is listed.
    """
    listed, unlisted = await _async_list_routers(
        hass, unreadable_raises=any_unreadable_raises
    )
    routers = [
        (manager, router)
        for manager, router in listed
        if router.extended_pan_id == extended_pan_id
    ]
    unreadable = unlisted if any_unreadable_raises else None
    if not routers:
        if unreadable is not None:
            raise unreadable
        if not none_listed_raises:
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
        )

    async def read_back() -> bool:
        if (
            change is not None
            and (stored := store.async_newest_timestamp(extended_pan_id)) is not None
            and stored >= change.until
        ):
            # Stored elsewhere, by an import say: the managers are told still.
            await _async_tell_stored(hass, extended_pan_id, {extended_pan_id})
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
) -> bool:
    """Store a newer dataset a router of the network runs; tell the managers.

    Return whether there is nothing left to catch up with: one was stored, the
    store moved past since, or it no longer knows the network. With a change
    awaiting confirmation, only once unconfirmed says it no longer does: a
    router may run what the network ran before the change.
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
            hass, extended_pan_id, {extended_pan_id}, any_unreadable_raises=True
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


async def async_drop_unless_landed(
    hass: HomeAssistant, extended_pan_id: str, generation: str
) -> None:
    """Drop a change no managed router of the network turns out to run.

    A router read on its old dataset does not prove the change failed: one
    that registers pending datasets with the leader misses it while detached,
    as the rest of the mesh takes it. Every managed router of the network is
    read, a newer dataset one runs is stored, and one that cannot be read
    keeps the change, which it may run; none listed runs it. One of the
    network holding a pending dataset keeps it too: the change may not be
    through yet, as does the router it was written through while it is not
    listed. generation names the change.
    """
    extended_pan_id = extended_pan_id.lower()
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    change = changes.get(extended_pan_id)
    try:
        if change is not None and store.async_newest_timestamp(extended_pan_id) is None:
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
        await _async_check_no_pending_on(hass, extended_pan_id)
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
