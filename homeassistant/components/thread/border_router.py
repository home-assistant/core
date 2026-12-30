"""Thread border routers managed by Home Assistant integrations."""

from abc import ABC, abstractmethod
import asyncio
from contextlib import suppress
from datetime import datetime
from enum import IntFlag
import itertools
import secrets

from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.util.hass_dict import HassKey

from .const import DEFAULT_CHANNEL, DOMAIN, MAX_CHANNEL, MIN_CHANNEL
from .dataset_change import dataset_change
from .dataset_store import async_add_dataset, async_get_store

# Border routers don't all switch at the same moment, and can be away for longer
FOLLOW_DELAY = 10  # seconds
FOLLOW_RETRY_DELAYS = [60 * 2**retry for retry in range(10)]  # 17 hours in total

# The leader takes what a pending dataset lacks from the dataset it replaces
NETWORK_TLVS = {
    MeshcopTLVType.CHANNEL,
    MeshcopTLVType.CHANNELMASK,
    MeshcopTLVType.EXTPANID,
    MeshcopTLVType.MESHLOCALPREFIX,
    MeshcopTLVType.NETWORKKEY,
    MeshcopTLVType.NETWORKNAME,
    MeshcopTLVType.PANID,
    MeshcopTLVType.PSKC,
    MeshcopTLVType.SECURITYPOLICY,
}

type Dataset = dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]


class BorderRouterFeature(IntFlag):
    """What a border router can currently be asked to do."""

    SET_ACTIVE_DATASET = 1
    SET_PENDING_DATASET = 2
    RESET = 4


class ThreadBorderRouter(ABC):
    """A Thread border router an integration manages.

    The methods raise HomeAssistantError if the border router can't be read
    or refuses a change.
    """

    @abstractmethod
    async def async_get_supported_features(self) -> BorderRouterFeature:
        """Return what the border router can currently be asked to do."""

    @abstractmethod
    async def async_get_border_agent_id(self) -> bytes:
        """Return the border agent ID."""

    @abstractmethod
    async def async_get_extended_address(self) -> bytes | None:
        """Return the extended address, or None if the border router has none."""

    @abstractmethod
    async def async_get_active_dataset_tlvs(self) -> bytes | None:
        """Return the active operational dataset as TLVs, or None if there is none."""

    @abstractmethod
    async def async_get_pending_dataset_tlvs(self) -> bytes | None:
        """Return the pending operational dataset as TLVs, or None if there is none."""

    @abstractmethod
    async def async_set_pending_dataset_tlvs(self, dataset: bytes) -> None:
        """Register a pending operational dataset, as TLVs, with the Thread network.

        Has to refuse the dataset while another pending dataset is in place.
        """

    @abstractmethod
    async def async_validate_active_dataset_tlvs(self, dataset: bytes) -> None:
        """Raise HomeAssistantError if the border router can't run a dataset."""

    @abstractmethod
    async def async_set_active_dataset_tlvs(self, dataset: bytes) -> None:
        """Make a border router without a network run a dataset, given as TLVs."""

    async def async_reset(self) -> None:
        """Reset the border router, which leaves it without a Thread network."""
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="border_router_reset_unsupported",
        )


DATA_BORDER_ROUTERS: HassKey[list[tuple[str, ThreadBorderRouter]]] = HassKey(
    "thread.border_routers"
)


@callback
def async_register_border_router(
    hass: HomeAssistant, domain: str, border_router: ThreadBorderRouter
) -> CALLBACK_TYPE:
    """Register a border router managed by an integration.

    Returns a callback which removes the border router again.
    """
    border_routers = hass.data.setdefault(DATA_BORDER_ROUTERS, [])
    registration = (domain, border_router)
    border_routers.append(registration)

    @callback
    def async_unregister() -> None:
        border_routers.remove(registration)

    return async_unregister


@callback
def async_get_border_routers(
    hass: HomeAssistant,
) -> list[tuple[str, ThreadBorderRouter]]:
    """Return the registered border routers with the domain which manages them."""
    return list(hass.data.get(DATA_BORDER_ROUTERS, ()))


async def async_get_border_router(
    hass: HomeAssistant, border_agent_id: bytes
) -> tuple[str, ThreadBorderRouter]:
    """Return the registered border router with a border agent ID and its domain."""

    async def async_get_border_agent_id(
        border_router: ThreadBorderRouter,
    ) -> bytes | None:
        try:
            return await border_router.async_get_border_agent_id()
        except HomeAssistantError:
            return None

    border_routers = async_get_border_routers(hass)
    border_agent_ids = await asyncio.gather(
        *(
            async_get_border_agent_id(border_router)
            for _, border_router in border_routers
        )
    )
    for registration, registered_id in zip(
        border_routers, border_agent_ids, strict=True
    ):
        if registered_id == border_agent_id:
            return registration
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="border_router_not_found"
    )


def new_network_dataset_tlvs(channel: int) -> bytes:
    """Return the TLVs of an active dataset for a new Thread network."""
    # 0xffff is the broadcast PAN ID
    pan_id = secrets.randbelow(0xFFFF)
    dataset = tlv_parser.new_network_dataset(f"ha-thread-{pan_id:04x}", channel, pan_id)
    return bytes.fromhex(tlv_parser.encode_tlv(dataset))


async def _async_set_active_dataset(
    border_router: ThreadBorderRouter, dataset: bytes, reset: bool
) -> None:
    """Give a border router an active dataset, which needs one without a network."""
    # Validate first, a reset can't be undone
    await border_router.async_validate_active_dataset_tlvs(dataset)
    if reset:
        await border_router.async_reset()
    if await border_router.async_get_active_dataset_tlvs():
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="border_router_has_dataset"
        )
    await border_router.async_set_active_dataset_tlvs(dataset)


async def _async_get_preferred_border_agent(
    border_router: ThreadBorderRouter,
) -> tuple[str | None, str | None]:
    """Return a border router's border agent ID and extended address for the store."""
    # The store keeps no border agent ID without an extended address
    if (extended_address := await border_router.async_get_extended_address()) is None:
        return None, None
    border_agent_id = await border_router.async_get_border_agent_id()
    return border_agent_id.hex(), extended_address.hex()


@dataset_change
async def async_create_network(
    hass: HomeAssistant,
    domain: str,
    border_router: ThreadBorderRouter,
    *,
    channel: int = DEFAULT_CHANNEL,
    reset: bool = False,
) -> None:
    """Make a border router form a new Thread network and store its dataset.

    A border router which is part of a network has to be reset.
    """
    await _async_set_active_dataset(
        border_router, new_network_dataset_tlvs(channel), reset
    )
    if not (dataset_tlvs := await border_router.async_get_active_dataset_tlvs()):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="border_router_has_no_dataset"
        )
    border_agent_id, extended_address = await _async_get_preferred_border_agent(
        border_router
    )
    await async_add_dataset(
        hass,
        domain,
        dataset_tlvs.hex(),
        preferred_border_agent_id=border_agent_id,
        preferred_extended_address=extended_address,
    )


@dataset_change
async def async_set_network(
    hass: HomeAssistant,
    border_router: ThreadBorderRouter,
    dataset_id: str,
    *,
    reset: bool = False,
) -> None:
    """Make a border router run a stored dataset.

    A border router which is part of a network has to be reset.
    """
    store = await async_get_store(hass)
    if (entry := store.async_get(dataset_id)) is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="unknown_dataset"
        )
    # A router can't run a network with less, and a reset can't be undone
    if not (
        entry.dataset.keys() >= {MeshcopTLVType.NETWORKKEY, MeshcopTLVType.PANID}
        and entry.channel in range(MIN_CHANNEL, MAX_CHANNEL + 1)
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="invalid_dataset"
        )
    old_border_agent_id = (await border_router.async_get_border_agent_id()).hex()
    await _async_set_active_dataset(border_router, bytes.fromhex(entry.tlv), reset)

    # A reset gives the router a new identity, which the store can't match to the old
    border_agent_id, extended_address = await _async_get_preferred_border_agent(
        border_router
    )
    # The dataset can be deleted while the router is set up
    if extended_address is None or (entry := store.async_get(dataset_id)) is None:
        return
    if (
        entry.preferred_extended_address is None
        or entry.preferred_border_agent_id == old_border_agent_id
    ):
        store.async_set_preferred_border_agent(
            dataset_id, border_agent_id, extended_address
        )


@dataset_change
async def async_change_channel(
    hass: HomeAssistant, border_router: ThreadBorderRouter, channel: int, delay: int
) -> None:
    """Move the Thread network of a border router to another channel.

    The network switches once the delay, in milliseconds, has run out.
    """
    active = await _async_get_active_dataset(border_router)
    dataset = active | {
        MeshcopTLVType.CHANNEL: tlv_parser.Channel.from_channel(channel)
    }
    await _async_change_network(hass, border_router, active, dataset, delay)


@dataset_change
async def async_merge_network(
    hass: HomeAssistant, border_router: ThreadBorderRouter, dataset_id: str, delay: int
) -> None:
    """Merge the Thread network of a border router into a stored one.

    Its devices move along once the delay, in milliseconds, has run out.
    """
    store = await async_get_store(hass)
    if (entry := store.async_get(dataset_id)) is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="unknown_dataset"
        )
    active = await _async_get_active_dataset(border_router)
    if _get_extended_pan_id(active) == entry.extended_pan_id:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="same_network"
        )
    await async_check_network_not_changing(hass, entry.extended_pan_id)
    # The network may have been changed by something else than Home Assistant
    await _async_update_store(hass, entry.extended_pan_id)
    dataset = (store.async_get(dataset_id) or entry).dataset
    if not dataset.keys() >= NETWORK_TLVS:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="incomplete_dataset"
        )
    await _async_change_network(hass, border_router, active, dataset, delay)


@dataset_change
async def async_rotate_network_key(
    hass: HomeAssistant, border_router: ThreadBorderRouter, delay: int
) -> None:
    """Give the Thread network of a border router a new network key.

    The network switches once the delay, in milliseconds, has run out.
    """
    active = await _async_get_active_dataset(border_router)
    dataset = active | {
        MeshcopTLVType.NETWORKKEY: tlv_parser.MeshcopTLVItem(
            MeshcopTLVType.NETWORKKEY, secrets.token_bytes(16)
        )
    }
    await _async_change_network(hass, border_router, active, dataset, delay)


async def _async_get_active_dataset(border_router: ThreadBorderRouter) -> Dataset:
    """Return the parsed active dataset of a border router with a network."""
    if not (dataset_tlvs := await border_router.async_get_active_dataset_tlvs()):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="border_router_has_no_dataset"
        )
    try:
        return tlv_parser.parse_tlv(dataset_tlvs.hex())
    except tlv_parser.TLVError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="border_router_dataset_invalid"
        ) from err


def _get_extended_pan_id(dataset: Dataset) -> str | None:
    """Return the extended PAN ID of a dataset, None if it has none."""
    if (extended_pan_id := dataset.get(MeshcopTLVType.EXTPANID)) is None:
        return None
    return str(extended_pan_id)


def _get_active_timestamp(dataset: Dataset) -> tuple[int, int]:
    """Return the active timestamp of a dataset, which orders those of a network."""
    timestamp = dataset.get(MeshcopTLVType.ACTIVETIMESTAMP)
    if not isinstance(timestamp, tlv_parser.Timestamp):
        return 0, 0
    return timestamp.seconds, timestamp.ticks


async def _async_get_network_border_routers(
    hass: HomeAssistant, extended_pan_id: str | None, *, unreadable: bool
) -> list[ThreadBorderRouter]:
    """Return the registered border routers which run a network.

    With unreadable, those which can't be read as well: they may run it.
    """

    async def async_may_run_network(border_router: ThreadBorderRouter) -> bool:
        try:
            dataset_tlvs = await border_router.async_get_active_dataset_tlvs()
            dataset = tlv_parser.parse_tlv(dataset_tlvs.hex()) if dataset_tlvs else {}
        except HomeAssistantError, tlv_parser.TLVError:
            return unreadable
        return (
            extended_pan_id is not None
            and _get_extended_pan_id(dataset) == extended_pan_id
        )

    border_routers = [router for _, router in async_get_border_routers(hass)]
    may_run = await asyncio.gather(*map(async_may_run_network, border_routers))
    return list(itertools.compress(border_routers, may_run))


async def async_check_network_not_changing(
    hass: HomeAssistant, extended_pan_id: str
) -> None:
    """Raise HomeAssistantError if a border router of a network has a pending dataset."""
    for border_router in await _async_get_network_border_routers(
        hass, extended_pan_id, unreadable=False
    ):
        if await border_router.async_get_pending_dataset_tlvs():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="network_changing"
            )


async def _async_get_pending_networks(
    border_router: ThreadBorderRouter,
) -> set[str | None]:
    """Return the networks which a pending dataset of a border router concerns.

    The one it is going to run, and the one it runs until then.
    """
    networks: set[str | None] = set()
    with suppress(HomeAssistantError, tlv_parser.TLVError):
        if pending_tlvs := await border_router.async_get_pending_dataset_tlvs():
            pending = tlv_parser.parse_tlv(pending_tlvs.hex())
            networks.add(_get_extended_pan_id(pending))
            active = await _async_get_active_dataset(border_router)
            networks.add(_get_extended_pan_id(active))
    return networks


async def _async_change_network(
    hass: HomeAssistant,
    border_router: ThreadBorderRouter,
    active: Dataset,
    dataset: Dataset,
    delay: int,
) -> None:
    """Have the network of a border router switch to a dataset once a delay is over."""
    try:
        pending = tlv_parser.pending_dataset(
            dataset, delay, [active.get(MeshcopTLVType.ACTIVETIMESTAMP)]
        )
    except tlv_parser.TLVError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="border_router_dataset_invalid"
        ) from err
    pending_tlvs = bytes.fromhex(tlv_parser.encode_tlv(pending))
    extended_pan_id = _get_extended_pan_id(active)
    # The other border routers of the network switch as well
    for network_router in await _async_get_network_border_routers(
        hass, extended_pan_id, unreadable=True
    ):
        if network_router is not border_router:
            await network_router.async_validate_active_dataset_tlvs(pending_tlvs)
    # A network which is merged into this one is going to run its current dataset,
    # and the border router may not have heard of a change through another one yet
    pending_networks = await asyncio.gather(
        *(
            _async_get_pending_networks(other_router)
            for _, other_router in async_get_border_routers(hass)
            if other_router is not border_router
        )
    )
    if extended_pan_id is not None and any(
        extended_pan_id in networks for networks in pending_networks
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="network_changing"
        )
    try:
        await border_router.async_set_pending_dataset_tlvs(pending_tlvs)
    finally:
        # The network may have the dataset even if the write failed
        async_follow_pending_dataset(hass, pending_tlvs)


@callback
def async_follow_pending_dataset(hass: HomeAssistant, dataset_tlvs: bytes) -> None:
    """Update the stored dataset of a network when a pending dataset takes effect."""
    try:
        dataset = tlv_parser.parse_tlv(dataset_tlvs.hex())
    except tlv_parser.TLVError:
        return
    extended_pan_id = _get_extended_pan_id(dataset)
    delay_timer = dataset.get(MeshcopTLVType.DELAYTIMER)
    if extended_pan_id is None or not isinstance(delay_timer, tlv_parser.DelayTimer):
        return
    retry_delays = iter(FOLLOW_RETRY_DELAYS)

    async def async_follow(_now: datetime) -> None:
        if not await _async_update_store(
            hass, extended_pan_id, _get_active_timestamp(dataset)
        ) and (delay := next(retry_delays, None)):
            schedule(delay)

    @callback
    def schedule(delay: float) -> None:
        async_call_later(hass, delay, HassJob(async_follow, cancel_on_shutdown=True))

    schedule(delay_timer.delay / 1000 + FOLLOW_DELAY)


async def _async_update_store(
    hass: HomeAssistant,
    extended_pan_id: str,
    timestamp: tuple[int, int] | None = None,
) -> bool:
    """Update the stored dataset of a network from its border routers.

    With a timestamp, reads them until the stored dataset is not older than it,
    and returns whether it is so.
    """
    store = await async_get_store(hass)

    def is_current() -> bool:
        stored = [
            _get_active_timestamp(entry.dataset)
            for entry in store.datasets.values()
            if entry.extended_pan_id == extended_pan_id
        ]
        # A network which isn't stored is not added
        return not stored or (timestamp is not None and min(stored) >= timestamp)

    for domain, border_router in async_get_border_routers(hass):
        if is_current():
            break
        # Passes over a border router which can't be read, or has a dataset without
        # a timestamp
        with suppress(HomeAssistantError, tlv_parser.TLVError):
            dataset_tlvs = await border_router.async_get_active_dataset_tlvs()
            dataset = tlv_parser.parse_tlv(dataset_tlvs.hex()) if dataset_tlvs else {}
            if (
                dataset_tlvs
                and _get_extended_pan_id(dataset) == extended_pan_id
                # The network can be deleted while the border router is read
                and not is_current()
            ):
                store.async_add(domain, dataset_tlvs.hex(), None, None)
    return is_current()
