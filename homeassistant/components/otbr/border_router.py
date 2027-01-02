"""Thread border router backend of the OpenThread Border Router integration."""

from typing import override

from homeassistant.components.thread import ThreadBorderRouter

from .util import OTBRData


class OTBRBorderRouter(ThreadBorderRouter):
    """An OpenThread Border Router managed through its REST API."""

    def __init__(self, data: OTBRData) -> None:
        """Initialize the border router."""
        self._data = data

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
    async def async_set_pending_dataset_tlvs(self, dataset: bytes) -> None:
        await self._data.set_pending_dataset_tlvs(dataset)
