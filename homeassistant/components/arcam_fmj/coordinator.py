"""Coordinator for Arcam FMJ integration."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
import logging
from typing import override

from arcam.fmj.client import Client
from arcam.fmj.commands import CommandCodes
from arcam.fmj.errors import ConnectionFailed, NotConnectedException
from arcam.fmj.state import State

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailedUnreachable,
)

from .const import CONF_AMXDUET, DOMAIN

_LOGGER = logging.getLogger(__name__)


@dataclass
class ArcamFmjRuntimeData:
    """Runtime data for Arcam FMJ integration."""

    client: Client
    coordinators: dict[int, ArcamFmjCoordinator]


type ArcamFmjConfigEntry = ConfigEntry[ArcamFmjRuntimeData]


class ArcamFmjCoordinator(DataUpdateCoordinator[None]):
    """Coordinator for a single Arcam FMJ zone."""

    config_entry: ArcamFmjConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ArcamFmjConfigEntry,
        client: Client,
        zone: int,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"Arcam FMJ zone {zone}",
        )
        self.client = client
        self.state = State(client, zone)
        self.update_in_progress = False

        device_name = config_entry.title
        unique_id = config_entry.unique_id or config_entry.entry_id
        unique_id_device = unique_id
        if zone != 1:
            unique_id_device += f"-{zone}"
            device_name += f" Zone {zone}"

        self.device_name = device_name
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id_device)},
            manufacturer="Arcam",
            model="Arcam FMJ AVR",
            name=device_name,
        )
        self.zone_unique_id = f"{unique_id}-{zone}"

    @override
    async def _async_update_data(self) -> None:
        """Fetch data for manual refresh."""
        try:
            self.update_in_progress = True
            await self.state.update()
            self._async_store_amxduet()
        except (ConnectionFailed, NotConnectedException) as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="connection_failed",
            ) from err
        finally:
            self.update_in_progress = False

    @callback
    def _async_store_amxduet(self) -> None:
        """Store the device's AMX data so the next setup can use it as a fallback."""
        if (amxduet := self.client.amxduet) is None:
            return
        values = dict(amxduet.values)
        if values == self.config_entry.data.get(CONF_AMXDUET):
            return
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={**self.config_entry.data, CONF_AMXDUET: values},
        )

    @callback
    def _async_notify_state(self, cc: CommandCodes) -> None:
        """State callback to detect changes to state."""
        if self.update_in_progress:
            return

        self.async_update_listeners()

    @asynccontextmanager
    async def async_monitor_client(self) -> AsyncGenerator[None]:
        """Monitor a client and state for changes while connected."""
        async with self.state:
            self.hass.async_create_task(self.async_refresh())
            try:
                with self.state.listen(self._async_notify_state):
                    yield
            finally:
                self.hass.async_create_task(self.async_refresh())
