"""DataUpdateCoordinator for the WiZ Platform integration."""

from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import override

from pywizlight import wizlight

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.network import is_ip_address

from .const import DOMAIN, WIZ_EXCEPTIONS
from .utils import async_resolve_host

_LOGGER = logging.getLogger(__name__)

REQUEST_REFRESH_DELAY = 0.35


type WizConfigEntry = ConfigEntry[WizData]


@dataclass
class WizData:
    """Data for the wiz integration."""

    coordinator: WizCoordinator
    bulb: wizlight
    scenes: list


class WizCoordinator(DataUpdateCoordinator[float | None]):
    """Class to manage fetching WiZ data."""

    config_entry: WizConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: WizConfigEntry,
        bulb: wizlight,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=timedelta(seconds=15),
            # We don't want an immediate refresh since the device
            # takes a moment to reflect the state change
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=REQUEST_REFRESH_DELAY, immediate=False
            ),
        )
        self._bulb = bulb

    @override
    async def _async_update_data(self) -> float | None:
        """Update the WiZ device."""
        ip_address = self._bulb.ip
        try:
            await self._bulb.updateState()
            if self._bulb.power_monitoring is not False:
                power: float | None = await self._bulb.get_power()
                return power
        except WIZ_EXCEPTIONS as ex:
            entry = self.config_entry
            host = entry.data[CONF_HOST]
            if entry.state is ConfigEntryState.LOADED and not is_ip_address(host):
                with suppress(OSError):
                    if await async_resolve_host(self.hass, host) != ip_address:
                        # Recheck the MAC before using the new address.
                        self.hass.config_entries.async_schedule_reload(entry.entry_id)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"ip_address": ip_address},
            ) from ex
        return None
