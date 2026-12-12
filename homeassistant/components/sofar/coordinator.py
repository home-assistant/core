"""Data update coordinator for Sofar devices."""

from collections.abc import Awaitable, Callable
import contextlib
from dataclasses import dataclass, field
from datetime import timedelta
import logging
from typing import override

from modbus_connection import (
    ModbusConnectionError,
    ModbusError,
    ModbusTimeoutError,
    ModbusUnit,
)
from sofar_modbus import (
    BATTERY_PACKS,
    READING_COMPONENTS,
    BatteryTowerSilentError,
    InverterSilentError,
    SofarInverter,
    UpdateReport,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import ATTR_MANUFACTURER, DOMAIN, SILENT_POLLS_BEFORE_RECONNECT

_LOGGER = logging.getLogger(__name__)


class SofarDataUpdateCoordinator(DataUpdateCoordinator[UpdateReport]):
    """Class to manage fetching Sofar data."""

    config_entry: SofarConfigEntry
    device: SofarInverter

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SofarConfigEntry,
        name: str,
        device: SofarInverter,
        poll: Callable[[], Awaitable[UpdateReport]],
        interval: timedelta,
        *,
        link: ModbusUnit | None,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=name,
            update_interval=interval,
        )
        self.device = device
        self._poll = poll
        self._link = link
        self._silent_polls = 0
        if link is not None:
            entry.async_on_unload(link.on_connection_lost(self._forget_silent_polls))
        self._failing: set[str] = set()

    @callback
    def _forget_silent_polls(self) -> None:
        """Count a new link's silent polls afresh."""
        self._silent_polls = 0

    @property
    def device_info(self) -> dr.DeviceInfo:
        """Return device information."""
        info = dr.DeviceInfo(
            identifiers={(DOMAIN, self.device.serial_number)},
            manufacturer=ATTR_MANUFACTURER,
            model=self.device.model or None,
            serial_number=self.device.serial_number,
        )
        if self.device.identity.hardware_version:
            info.hw_version = self.device.identity.hardware_version
        if self.device.identity.software_version:
            info.sw_version = self.device.identity.software_version
        return info

    @override
    async def _async_update_data(self) -> UpdateReport:
        try:
            report = await self._poll()
        except BatteryTowerSilentError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="battery_tower_unreachable",
            ) from err
        except InverterSilentError as err:
            self._silent_polls += 1
            if (
                self._link is not None
                and self._silent_polls >= SILENT_POLLS_BEFORE_RECONNECT
            ):
                _LOGGER.debug("%s: reconnecting a silent link", self.name)
                self._silent_polls = 0
                # The link is dropped even when tearing it down fails.
                with contextlib.suppress(ModbusConnectionError):
                    await self._link.disconnect()
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="inverter_unreachable",
            ) from err
        except (ModbusConnectionError, ModbusTimeoutError) as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="inverter_unreachable",
            ) from err
        except ModbusError as err:
            # An exception response is still an answer.
            self._silent_polls = 0
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="modbus_error",
            ) from err
        # Any answer proves the link alive.
        self._silent_polls = 0
        if self.device.unrecognized:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="unrecognized_inverter_model",
            )
        if not report.updated:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="no_component_answered",
            ) from ExceptionGroup(
                "all components failed to refresh", list(report.failed.values())
            )
        self._log_component_changes(report)
        return report

    def _log_component_changes(self, report: UpdateReport) -> None:
        """Log a component's first failure and its recovery, once each."""
        for name, cause in report.failed.items():
            if name not in self._failing:
                self._failing.add(name)
                _LOGGER.warning(
                    "%s: %s failed to refresh, its entities are unavailable: %s",
                    self.name,
                    name,
                    cause,
                )
        for name in report.updated & self._failing:
            self._failing.discard(name)
            _LOGGER.info("%s: %s is available again", self.name, name)


@dataclass
class SofarRuntimeData:
    """Class to hold runtime data."""

    readings: SofarDataUpdateCoordinator
    settings: SofarDataUpdateCoordinator
    packs: SofarDataUpdateCoordinator
    inverter_device_id: str
    served_components: frozenset[str]
    added_battery_strings: set[int] = field(default_factory=set)
    added_battery_packs: set[tuple[int, int]] = field(default_factory=set)

    def coordinator_for(self, component: str) -> SofarDataUpdateCoordinator:
        """Which coordinator owns a given component's data."""
        if component == BATTERY_PACKS:
            return self.packs
        if component in READING_COMPONENTS:
            return self.readings
        return self.settings


type SofarConfigEntry = ConfigEntry[SofarRuntimeData]
