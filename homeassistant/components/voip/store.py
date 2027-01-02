"""VOIP contact storage."""

import asyncio
from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import STORAGE_VER

if TYPE_CHECKING:
    from . import VoipConfigEntry

_LOGGER = logging.getLogger(__name__)


@dataclass
class DeviceContact:
    """Device contact data."""

    contact: str | None
    call_peer_host: str | None = None
    incoming_only: bool = False


class DeviceContacts(dict[str, DeviceContact]):
    """Map of device contact data."""


class VoipStore(Store):
    """Store for VOIP device contact information."""

    def __init__(self, hass: HomeAssistant, entry: VoipConfigEntry) -> None:
        """Initialize the VOIP Storage."""
        super().__init__(hass, STORAGE_VER, f"voip-{entry.entry_id}", owner=entry)
        self._update_lock = asyncio.Lock()

    async def async_load_devices(self) -> DeviceContacts:
        """Load data from store as DeviceContacts."""
        raw_data = await self.async_load() or {}
        return DeviceContacts(
            (key, DeviceContact(**value)) for key, value in raw_data.items()
        )

    async def async_update_device(
        self,
        voip_id: str,
        contact_header: str | None,
        call_peer_host: str | None = None,
        incoming_only: bool = False,
    ) -> None:
        """Update the device store with the contact information."""
        _LOGGER.debug("Saving new VOIP device %s contact %s", voip_id, contact_header)
        async with self._update_lock:
            devices_data = await self.async_load_devices()
            devices_data[voip_id] = DeviceContact(
                contact_header, call_peer_host, incoming_only
            )
            await self.async_save(devices_data)
        _LOGGER.debug("Saved new VOIP device contact")
