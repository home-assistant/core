"""Data coordinator for NuHeat."""

import logging
from typing import TYPE_CHECKING, override

from chemelex_nuheat import (
    NuHeatApiError,
    NuHeatAuthError,
    NuHeatClient,
    NuHeatDataError,
    NuHeatRateLimitError,
    Thermostat,
)

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, SCAN_INTERVAL, SETPOINT_RECONCILE_DELAY

if TYPE_CHECKING:
    from . import NuHeatConfigEntry

_LOGGER = logging.getLogger(__name__)


class NuHeatCoordinator(DataUpdateCoordinator[dict[str, Thermostat]]):
    """Poll the account and retain unavailable thermostats without optimism."""

    def __init__(
        self, hass: HomeAssistant, entry: NuHeatConfigEntry, api: NuHeatClient
    ) -> None:
        """Initialize account polling and delayed refresh cancellation."""
        super().__init__(
            hass,
            logger=_LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=SCAN_INTERVAL,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=SETPOINT_RECONCILE_DELAY, immediate=False
            ),
        )
        self.api = api
        self._present_serials: set[str] = set()

    @override
    async def _async_update_data(self) -> dict[str, Thermostat]:
        previous = self.data or {}
        try:
            thermostats = await self.api.list_thermostats()
        except NuHeatAuthError as err:
            raise ConfigEntryAuthFailed("NuHeat authorization expired") from err
        except NuHeatRateLimitError as err:
            raise UpdateFailed(
                "NuHeat is rate-limited", retry_after=err.remaining
            ) from err
        except (NuHeatApiError, NuHeatDataError) as err:
            raise UpdateFailed("Unable to update NuHeat thermostats") from err
        fresh = {item.serial_number: item for item in thermostats}
        # Keep command readbacks published while this list request was in flight.
        current = self.data or {}
        if current is not previous:
            fresh.update(
                (serial, sample)
                for serial, sample in current.items()
                if sample is not previous.get(serial)
            )
        self._present_serials = set(fresh)
        # Missing devices retain their identities but are unavailable.
        return {**(self.data or {}), **fresh}

    def is_thermostat_available(self, serial_number: str) -> bool:
        """Retain omitted devices but report them as unavailable."""
        thermostat = (self.data or {}).get(serial_number)
        return (
            self.last_update_success
            and serial_number in self._present_serials
            and thermostat is not None
            and thermostat.online
        )
