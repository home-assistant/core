"""Coordinator for Arcam FMJ integration."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
import logging
from typing import override

from arcam.fmj.client import Client
from arcam.fmj.commands import CommandCodes
from arcam.fmj.errors import ConnectionFailed, NotConnectedException
from arcam.fmj.packets import AmxDuetResponse
from arcam.fmj.state import State

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailedUnreachable,
)

from .const import CONF_AMXDUET, DOMAIN

_LOGGER = logging.getLogger(__name__)

DEFAULT_MODEL = "Arcam FMJ AVR"


@dataclass
class ArcamFmjRuntimeData:
    """Runtime data for Arcam FMJ integration."""

    client: Client
    coordinators: dict[int, ArcamFmjCoordinator]


type ArcamFmjConfigEntry = ConfigEntry[ArcamFmjRuntimeData]


def _model_from_amxduet(
    amxduet: AmxDuetResponse | None,
) -> tuple[str, str | None]:
    """Return the device model and software version from AMX data."""
    if amxduet is None:
        return DEFAULT_MODEL, None
    return amxduet.device_model or DEFAULT_MODEL, amxduet.device_revision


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
        self.device_identifier = (DOMAIN, unique_id_device)
        model, sw_version = _model_from_amxduet(client.amxduet)
        self.device_info = DeviceInfo(
            identifiers={self.device_identifier},
            manufacturer="Arcam",
            model=model,
            name=device_name,
            sw_version=sw_version,
        )
        self.zone_unique_id = f"{unique_id}-{zone}"

    @override
    async def _async_update_data(self) -> None:
        """Fetch data for manual refresh."""
        try:
            self.update_in_progress = True
            await self.state.update()
        except (ConnectionFailed, NotConnectedException) as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="connection_failed",
            ) from err
        finally:
            self.update_in_progress = False

    async def _async_connected(self) -> None:
        """Refresh after connecting, and store the AMX data the device gave."""
        await self.async_refresh()
        if self.last_update_success:
            self._async_store_amxduet()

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

        model, sw_version = _model_from_amxduet(amxduet)
        device_registry = dr.async_get(self.hass)
        for coordinator in self.config_entry.runtime_data.coordinators.values():
            # Entities still to be added register their device from device_info.
            coordinator.device_info.model = model
            coordinator.device_info.sw_version = sw_version
            if device := device_registry.async_get_device_by_identifier(
                coordinator.device_identifier, self.config_entry.entry_id
            ):
                device_registry.async_update_device(
                    device.id, model=model, sw_version=sw_version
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
            self.hass.async_create_task(self._async_connected())
            try:
                with self.state.listen(self._async_notify_state):
                    yield
            finally:
                self.hass.async_create_task(self.async_refresh())
