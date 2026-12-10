"""Data coordinator for NuHeat."""

from datetime import timedelta
import logging
from math import ceil
from typing import TYPE_CHECKING, override

from chemelex_nuheat import (
    NuHeatApiError,
    NuHeatAuthError,
    NuHeatClient,
    NuHeatDataError,
    NuHeatRateLimitError,
    Thermostat,
)

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

if TYPE_CHECKING:
    from . import NuHeatConfigEntry

SCAN_INTERVAL = timedelta(minutes=5)
REFRESH_COOLDOWN = 2

_LOGGER = logging.getLogger(__name__)


class NuHeatCoordinator(DataUpdateCoordinator[dict[str, Thermostat]]):
    """Poll the account and retain unavailable thermostats."""

    config_entry: NuHeatConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: NuHeatConfigEntry, api: NuHeatClient
    ) -> None:
        """Initialize account polling."""
        super().__init__(
            hass,
            logger=_LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=SCAN_INTERVAL,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=REFRESH_COOLDOWN, immediate=False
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
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="authorization_expired"
            ) from err
        except NuHeatRateLimitError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="rate_limited",
                translation_placeholders={"seconds": str(ceil(err.remaining))},
                retry_after=max(err.remaining, SCAN_INTERVAL.total_seconds()),
            ) from err
        except (NuHeatApiError, NuHeatDataError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="update_failed"
            ) from err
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

    @callback
    def async_publish_readback(self, serial_number: str, reply: Thermostat) -> None:
        """Publish one thermostat's readback without rescheduling the account poll."""
        self.data = {**self.data, serial_number: reply}
        self.async_update_listeners()

    def is_thermostat_available(self, serial_number: str) -> bool:
        """Retain omitted devices but report them as unavailable."""
        thermostat = (self.data or {}).get(serial_number)
        return (
            self.last_update_success
            and self.is_thermostat_present(serial_number)
            and thermostat is not None
            and thermostat.online
        )

    def is_thermostat_present(self, serial_number: str) -> bool:
        """Return whether the last successful poll included the thermostat."""
        return serial_number in self._present_serials
