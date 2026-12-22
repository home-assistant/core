"""SFR Box coordinator."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any, override

from sfrbox_api.bridge import SFRBox
from sfrbox_api.exceptions import SFRBoxAuthenticationError, SFRBoxError
from sfrbox_api.models import (
    DslInfo,
    FtthInfo,
    SystemInfo,
    VoipCallHistoryList,
    VoipInfo,
    WanInfo,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
_SCAN_INTERVAL = timedelta(minutes=1)

type SFRConfigEntry = ConfigEntry[SFRRuntimeData]


@dataclass
class SFRRuntimeData:
    """Runtime data for SFR Box."""

    box: SFRBox
    has_authentication: bool
    dsl: SFRDataUpdateCoordinator[DslInfo]
    ftth: SFRDataUpdateCoordinator[FtthInfo]
    system: SFRDataUpdateCoordinator[SystemInfo]
    voip: SFRDataUpdateCoordinator[VoipInfo] | None
    voip_callhistorylist: SFRDataUpdateCoordinator[VoipCallHistoryList] | None
    wan: SFRDataUpdateCoordinator[WanInfo]


class SFRDataUpdateCoordinator[_DataT](DataUpdateCoordinator[_DataT]):
    """Coordinator to manage data updates."""

    config_entry: SFRConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SFRConfigEntry,
        box: SFRBox,
        name: str,
        method: Callable[[SFRBox], Coroutine[Any, Any, _DataT | None]],
    ) -> None:
        """Initialize coordinator."""
        self.box = box
        self._method = method
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=name,
            update_interval=_SCAN_INTERVAL,
        )

    @override
    async def _async_update_data(self) -> _DataT:
        """Update data."""
        try:
            if data := await self._method(self.box):
                return data
        except SFRBoxAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_credentials",
            ) from err
        except SFRBoxError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="unknown_error",
                translation_placeholders={"error": str(err)},
            ) from err
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="no_data",
        )
