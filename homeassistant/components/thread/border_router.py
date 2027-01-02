"""Thread border routers managed by Home Assistant integrations."""

from abc import ABC, abstractmethod

from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN


class ThreadBorderRouter(ABC):
    """A Thread border router an integration manages.

    The methods raise HomeAssistantError if the border router can't be read
    or refuses a change.
    """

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


async def async_change_channel(
    border_router: ThreadBorderRouter, channel: int, delay: int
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
