"""Coordinator for Daikin integration."""

from datetime import timedelta
import logging
from typing import override

from pydaikin.daikin_base import Appliance
from pydaikin.daikin_brp069 import DaikinBRP069
from pydaikin.exceptions import DaikinException

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_TARGET_TEMPERATURE_STEP_STATUS, DOMAIN, TIMEOUT_SEC

_LOGGER = logging.getLogger(__name__)

type DaikinConfigEntry = ConfigEntry[DaikinCoordinator]


class DaikinCoordinator(DataUpdateCoordinator[None]):
    """Class to manage fetching Daikin data."""

    config_entry: DaikinConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: DaikinConfigEntry, device: Appliance
    ) -> None:
        """Initialize global Daikin data updater."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=device.values.get("name", DOMAIN),
            update_interval=timedelta(seconds=TIMEOUT_SEC),
        )
        self.device = device
        self._step_status: str | None = None

    @override
    async def _async_setup(self) -> None:
        """Restore the target temperature step pydaikin learned before."""
        if not isinstance(self.device, DaikinBRP069):
            return
        if stored := self.config_entry.data.get(CONF_TARGET_TEMPERATURE_STEP_STATUS):
            try:
                self.device.target_temperature_step_status = stored
            except ValueError:
                _LOGGER.warning("Ignoring stored target temperature step: %r", stored)
        self._step_status = self.device.target_temperature_step_status

    @override
    async def _async_update_data(self) -> None:
        if (
            isinstance(self.device, DaikinBRP069)
            and self.device.target_temperature_step_status != self._step_status
        ):
            self._step_status = self.device.target_temperature_step_status
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={
                    **self.config_entry.data,
                    CONF_TARGET_TEMPERATURE_STEP_STATUS: self._step_status,
                },
            )
        try:
            await self.device.update_status()
        except DaikinException as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="error_communicating",
                translation_placeholders={"error": str(err)},
            ) from err
