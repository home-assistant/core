"""Thread border routers managed by Home Assistant integrations."""

from abc import ABC, abstractmethod
import asyncio
from enum import IntFlag
import secrets

from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.hass_dict import HassKey

from .const import DEFAULT_CHANNEL, DOMAIN, MAX_CHANNEL, MIN_CHANNEL
from .dataset_change import dataset_change
from .dataset_store import async_add_dataset, async_get_store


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
    if not (dataset_tlvs := await border_router.async_get_active_dataset_tlvs()):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="border_router_has_no_dataset"
        )
    try:
        dataset = tlv_parser.parse_tlv(dataset_tlvs.hex())
        dataset[MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(channel)
        pending_dataset = tlv_parser.pending_dataset(dataset, delay)
    except tlv_parser.TLVError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="border_router_dataset_invalid"
        ) from err
    await border_router.async_set_pending_dataset_tlvs(
        bytes.fromhex(tlv_parser.encode_tlv(pending_dataset))
    )
