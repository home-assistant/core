"""Thread border router backend of the OpenThread Border Router integration."""

from typing import override

from homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon import (
    is_multiprotocol_url,
)
from homeassistant.components.thread import BorderRouterFeature, ThreadBorderRouter
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN
from .util import (
    OTBRData,
    get_allowed_channel,
    get_dataset_channel,
    parse_dataset,
    update_issues,
)


class OTBRBorderRouter(ThreadBorderRouter):
    """An OpenThread Border Router managed through its REST API."""

    def __init__(self, hass: HomeAssistant, data: OTBRData) -> None:
        """Initialize the border router."""
        self._hass = hass
        self._data = data

    @override
    async def async_get_supported_features(self) -> BorderRouterFeature:
        features = BorderRouterFeature.RESET
        if not await self._data.get_active_dataset_tlvs():
            features |= BorderRouterFeature.SET_ACTIVE_DATASET
        if (
            not is_multiprotocol_url(self._data.url)
            and await self._data.registers_pending_dataset_with_leader()
        ):
            features |= BorderRouterFeature.SET_PENDING_DATASET
        return features

    @override
    async def async_get_border_agent_id(self) -> bytes:
        return await self._data.get_border_agent_id()

    @override
    async def async_get_extended_address(self) -> bytes:
        return await self._data.get_extended_address()

    @override
    async def async_get_active_dataset_tlvs(self) -> bytes | None:
        return await self._data.get_active_dataset_tlvs()

    @override
    async def async_get_pending_dataset_tlvs(self) -> bytes | None:
        return await self._data.get_pending_dataset_tlvs()

    @override
    async def async_set_pending_dataset_tlvs(self, dataset: bytes) -> None:
        if is_multiprotocol_url(self._data.url):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="multiprotocol_enabled"
            )
        await self._data.set_pending_dataset_tlvs(dataset)

    @override
    async def async_validate_active_dataset_tlvs(self, dataset: bytes) -> None:
        allowed_channel = await get_allowed_channel(self._hass, self._data.url)
        channel = get_dataset_channel(parse_dataset(dataset))
        if allowed_channel and channel != allowed_channel:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="channel_conflict",
                translation_placeholders={
                    "channel": str(channel),
                    "zha_channel": str(allowed_channel),
                },
            )

    @override
    async def async_set_active_dataset_tlvs(self, dataset: bytes) -> None:
        await self._data.set_enabled(False)
        await self._data.set_active_dataset_tlvs(dataset)
        await self._data.set_enabled(True)
        await update_issues(self._hass, self._data, dataset)

    @override
    async def async_reset(self) -> None:
        await self._data.set_enabled(False)
        await self._data.factory_reset(self._hass)
