"""The OpenThread Border Routers of the config entries, for changing their Thread network."""

import asyncio
from collections.abc import Callable, Collection
import logging
from typing import TYPE_CHECKING, override

from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components.thread import BorderRouterManager, ManagedBorderRouter
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN, WRITE_WINDOW_S
from .util import (
    GetBorderAgentIdNotSupported,
    OTBRData,
    async_write_in_flight,
    get_allowed_channel,
    parse_dataset,
    update_issues,
)

if TYPE_CHECKING:
    from .types import OTBRConfigEntry

_LOGGER = logging.getLogger(__name__)


async def _async_extended_pan_id(data: OTBRData) -> str | None:
    if (tlvs := await data.get_active_dataset_tlvs()) is None:
        return None
    xpan = parse_dataset(tlvs).get(MeshcopTLVType.EXTPANID)
    return None if xpan is None else str(xpan).lower()


class OTBRBorderRouterManager(BorderRouterManager):
    """The routers of the loaded config entries.

    Registered for the integration rather than per entry: a configured router
    that is not loaded still counts for the channel its radio shares.
    """

    integration = DOMAIN
    write_timeout = WRITE_WINDOW_S

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize for the integration."""
        self._hass = hass

    def _loaded(self) -> list[OTBRConfigEntry]:
        return [
            entry
            for entry in self._hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ]

    def _data(self, router: ManagedBorderRouter) -> OTBRData:
        entry: OTBRConfigEntry | None = self._hass.config_entries.async_get_entry(
            str(router.key)
        )
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="router_not_loaded",
                translation_placeholders={"router": router.name},
            )
        return entry.runtime_data

    @override
    async def async_get_routers(self) -> list[ManagedBorderRouter]:
        """Return the router of each loaded entry that runs a network.

        Read side by side, so that slow routers do not add up.
        """
        routers = await asyncio.gather(
            *(self._async_router(entry) for entry in self._loaded())
        )
        return [router for router in routers if router is not None]

    async def _async_router(self, entry: OTBRConfigEntry) -> ManagedBorderRouter | None:
        data = entry.runtime_data
        try:
            if (extended_pan_id := await _async_extended_pan_id(data)) is None:
                return None
        except HomeAssistantError as err:
            _LOGGER.debug("Skipping %s: %s", entry.title, err)
            return None
        # Optional: the router still counts for its network without one.
        border_agent_id: str | None = None
        try:
            border_agent_id = (await data.get_border_agent_id()).hex()
        except GetBorderAgentIdNotSupported:
            pass
        except HomeAssistantError as err:
            _LOGGER.debug("No border agent ID for %s: %s", entry.title, err)
        return ManagedBorderRouter(
            key=entry.entry_id,
            extended_pan_id=extended_pan_id,
            name=entry.title,
            integration=DOMAIN,
            border_agent_id=border_agent_id,
        )

    @override
    async def async_get_active_dataset(
        self, router: ManagedBorderRouter
    ) -> bytes | None:
        """Read the active dataset."""
        return await self._data(router).get_active_dataset_tlvs()

    @override
    async def async_has_pending_dataset(self, router: ManagedBorderRouter) -> bool:
        """Return whether the router holds a pending dataset."""
        return await self._data(router).get_pending_dataset_tlvs() is not None

    @override
    async def async_set_pending_dataset(
        self, router: ManagedBorderRouter, dataset: bytes, check: Callable[[], None]
    ) -> None:
        """Write the pending dataset."""
        data = self._data(router)
        check()
        await data.set_pending_dataset_tlvs(dataset)

    @override
    async def async_write_in_flight(
        self, router: ManagedBorderRouter, err: HomeAssistantError
    ) -> bool:
        """Return whether a failed write may still propagate.

        A router unloaded before the write sent nothing; one unloaded after
        another failure may have.
        """
        if (
            err.translation_domain == DOMAIN
            and err.translation_key == "router_not_loaded"
        ):
            return False
        try:
            data = self._data(router)
        except HomeAssistantError:
            return True
        return await async_write_in_flight(data, err)

    @override
    async def async_get_pinned_channels(
        self, extended_pan_id: str, channel: int
    ) -> set[int]:
        """Return the other channels radios of configured routers on the network keep.

        A pinned router that cannot be asked, or is not loaded, is a failure:
        its radio may still be on the network, and would follow it off the
        channel it shares.
        """
        pins: set[int] = set()
        for entry in self._hass.config_entries.async_entries(
            DOMAIN, include_ignore=False
        ):
            pinned = await get_allowed_channel(self._hass, entry.data["url"])
            if pinned is None or pinned == channel:
                continue
            if entry.state is not ConfigEntryState.LOADED:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="pinned_router_not_loaded",
                    translation_placeholders={"router": entry.title},
                )
            try:
                on_network = (
                    await _async_extended_pan_id(entry.runtime_data) == extended_pan_id
                )
            except HomeAssistantError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="pinned_router_unreachable",
                    translation_placeholders={"router": entry.title},
                ) from err
            if on_network:
                pins.add(pinned)
        return pins

    @override
    async def async_network_changed(
        self, dataset: bytes, extended_pan_ids: Collection[str]
    ) -> None:
        """Refresh the repair issues of the routers on the networks changed.

        Each router's are judged against the dataset it runs itself.
        """
        for entry in self._loaded():
            try:
                if (tlvs := await entry.runtime_data.get_active_dataset_tlvs()) is None:
                    continue
                xpan = parse_dataset(tlvs).get(MeshcopTLVType.EXTPANID)
                if xpan is not None and str(xpan).lower() in extended_pan_ids:
                    await update_issues(self._hass, entry.runtime_data, tlvs)
            except HomeAssistantError as err:
                _LOGGER.debug(
                    "Could not refresh the issues of %s: %s", entry.title, err
                )
