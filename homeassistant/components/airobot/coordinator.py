"""Coordinators for the Airobot integration."""

import asyncio
from datetime import timedelta
import logging
from typing import override

from modbus_connection import ModbusUnit
from pyairobotmodbus import AirobotModbusClient
from pyairobotmodbus.exceptions import AirobotError as VUError
from pyairobotmodbus.models import AirobotData as AirobotVUData, AirobotIdentity
from pyairobotrest import AirobotClient
from pyairobotrest.exceptions import AirobotAuthError, AirobotConnectionError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, INVALID_VU_SERIAL
from .models import AirobotData

_LOGGER = logging.getLogger(__name__)

# Update interval - the devices measure air every 30 seconds
UPDATE_INTERVAL = timedelta(seconds=30)

type AirobotThermostatConfigEntry = ConfigEntry[AirobotDataUpdateCoordinator]
type AirobotConfigEntry = ConfigEntry[
    AirobotDataUpdateCoordinator | AirobotVUCoordinator
]


class AirobotDataUpdateCoordinator(DataUpdateCoordinator[AirobotData]):
    """Class to manage fetching Airobot data."""

    config_entry: AirobotConfigEntry

    def __init__(self, hass: HomeAssistant, entry: AirobotConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
            config_entry=entry,
        )
        session = async_get_clientsession(hass)

        self.client = AirobotClient(
            host=entry.data[CONF_HOST],
            username=entry.data[CONF_USERNAME],
            password=entry.data[CONF_PASSWORD],
            session=session,
        )

    @override
    async def _async_update_data(self) -> AirobotData:
        """Fetch data from API endpoint."""
        try:
            status, settings = await asyncio.gather(
                self.client.get_statuses(),
                self.client.get_settings(),
            )
        except AirobotAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="authentication_failed",
            ) from err
        except AirobotConnectionError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="connection_failed",
            ) from err

        return AirobotData(status=status, settings=settings)


class AirobotVUCoordinator(DataUpdateCoordinator[AirobotVUData]):
    """Class to manage fetching Airobot VU data via Modbus."""

    config_entry: AirobotConfigEntry
    identity: AirobotIdentity

    def __init__(
        self, hass: HomeAssistant, entry: AirobotConfigEntry, unit: ModbusUnit
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
            config_entry=entry,
        )
        self.client = AirobotModbusClient(unit)
        self._verify_identity = True
        entry.async_on_unload(unit.on_connection_lost(self._async_link_lost))

    @callback
    def _async_link_lost(self) -> None:
        """Check the unit's identity again once the link reconnects."""
        self._verify_identity = True

    async def _async_verify_identity(self) -> None:
        """Make sure the configured unit is the one answering at the host."""
        identity = await self.client.async_get_identity()
        if identity.serial_number == INVALID_VU_SERIAL:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="connection_failed",
            )

        issue_id = f"wrong_ventilation_unit_{self.config_entry.entry_id}"
        if identity.serial_number != self.config_entry.unique_id:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                config_entry_id=self.config_entry.entry_id,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="wrong_ventilation_unit",
                translation_placeholders={
                    "name": self.config_entry.title,
                    "host": self.config_entry.data[CONF_HOST],
                },
            )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="wrong_ventilation_unit",
                translation_placeholders={"host": self.config_entry.data[CONF_HOST]},
            )
        ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        self.identity = identity

    @override
    async def _async_update_data(self) -> AirobotVUData:
        """Fetch data from the Modbus device."""
        try:
            # Explicit disconnects don't trigger the connection-lost callback.
            if self._verify_identity or not self.client.connected:
                # Clear first so a link drop during the check is not lost.
                self._verify_identity = False
                await self._async_verify_identity()
            data = await self.client.async_get_data()
        except UpdateFailed:
            self._verify_identity = True
            raise
        except VUError as err:
            self._verify_identity = True
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="connection_failed",
            ) from err

        # A reconnect between register reads can mix data from different units.
        if self._verify_identity:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="connection_failed",
            )
        return data
