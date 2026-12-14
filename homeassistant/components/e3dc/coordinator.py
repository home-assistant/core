"""Data update coordinator for E3/DC devices."""

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, override

from e3dc_ess_modbus import E3dcPowerStation, NotAnE3dcError, PowerMeterType
from modbus_connection import ModbusError
from propcache.api import cached_property

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DEFAULT_NAME, DOMAIN, SCAN_INTERVAL, PartKind

_LOGGER = logging.getLogger(__name__)

# The components the entities read. The poll skips those the firmware doesn't serve.
POLLED_COMPONENTS = (
    "power",
    "battery_limits",
    "wide_power_meters",
    "power_meters",
    "inverter_mode_control",
    "grid_control",
    "inverters",
    "wallboxes",
)
# Rescan the empty inverter slots this often, because a rescan reads each of them
INVERTER_SCAN_INTERVAL = timedelta(minutes=10)


@dataclass(frozen=True, kw_only=True, order=True)
class E3dcPart:
    """A power meter, inverter or wallbox of the power station, with its own device."""

    kind: PartKind
    slot: int  # E3/DC counts the slots from 0

    @property
    def number(self) -> int:
        """The part's number, counted from 1."""
        return self.slot + 1

    @property
    def built_in(self) -> bool:
        """Whether this is the power station's own inverter."""
        return self.kind is PartKind.INVERTER and self.slot == 0

    def identifier(self, serial: str) -> str:
        """Return the part's device identifier, which also prefixes its unique IDs."""
        return f"{serial}_{self.kind}_{self.number}"


def _installed_meters(device: E3dcPowerStation) -> list[int]:
    """The power meter slots with a meter configured, other than the grid connection point.

    The power station's own sensors cover the meter at the grid connection point.
    """
    return [
        number
        for number, meter in device.power_meter_readings.items()
        if meter.is_installed and meter.meter_type is not PowerMeterType.ROOT
    ]


def _connected_inverters(device: E3dcPowerStation) -> list[int]:
    """The power station's own inverter, and each additional one on the grid."""
    return [
        number
        for number, inverter in (device.inverters or {}).items()
        if number == 0 or inverter.is_connected
    ]


def _configured_wallboxes(device: E3dcPowerStation) -> list[int]:
    """The wallbox slots with a wallbox the power station reaches."""
    return list(device.wallboxes.configured)


PART_SLOTS: dict[PartKind, Callable[[E3dcPowerStation], Iterable[int]]] = {
    PartKind.POWER_METER: _installed_meters,
    PartKind.INVERTER: _connected_inverters,
    PartKind.WALLBOX: _configured_wallboxes,
}

type E3dcConfigEntry = ConfigEntry[E3dcDataUpdateCoordinator]


class E3dcDataUpdateCoordinator(DataUpdateCoordinator[None]):
    """Poll the power station."""

    config_entry: E3dcConfigEntry
    station_device_id: str

    def __init__(
        self,
        hass: HomeAssistant,
        entry: E3dcConfigEntry,
        device: E3dcPowerStation,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=timedelta(seconds=SCAN_INTERVAL),
        )
        self.device = device
        # The parts the power station reported in the last successful poll
        self.parts: set[E3dcPart] = set()
        # The parts each platform added entities for
        self.added_parts: list[set[E3dcPart]] = []
        self._next_inverter_scan = dt_util.utcnow() + INVERTER_SCAN_INTERVAL

    @cached_property
    def device_info(self) -> dr.DeviceInfo:
        """Return device information."""
        identity = self.device.identity
        serial = self.config_entry.unique_id
        if TYPE_CHECKING:
            assert serial is not None
        return dr.DeviceInfo(
            identifiers={(DOMAIN, serial)},
            manufacturer=identity.manufacturer or DEFAULT_NAME,
            model=identity.model or None,
            serial_number=identity.serial_number or None,
            sw_version=identity.firmware_release or None,
        )

    @override
    async def _async_setup(self) -> None:
        with self._translate_errors():
            await self.device.async_ensure_setup()
        self._async_delete_issue("not_e3dc")
        if self.device.serial_number != self.config_entry.unique_id:
            placeholders = {
                "expected": str(self.config_entry.unique_id),
                "found": str(self.device.serial_number),
            }
            self._async_create_issue("serial_mismatch", placeholders, fixable=True)
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="serial_mismatch",
                translation_placeholders=placeholders,
            )
        self._async_delete_issue("serial_mismatch")
        # Register the power station before its parts, which link to it
        station = dr.async_get(self.hass).async_get_or_create_from_info(
            config_entry_id=self.config_entry.entry_id, device_info=self.device_info
        )
        self.station_device_id = station.id

    @override
    async def _async_update_data(self) -> None:
        if dt_util.utcnow() >= self._next_inverter_scan:
            await self._async_find_inverters()
        await self._async_poll(POLLED_COMPONENTS)
        self.parts = {
            E3dcPart(kind=kind, slot=slot)
            for kind, slots_fn in PART_SLOTS.items()
            for slot in slots_fn(self.device)
        }

    async def _async_find_inverters(self) -> None:
        """Look for inverters connected since setup, or raise."""
        try:
            await self.device.async_find_inverters()
        except ModbusError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="modbus_error",
            ) from err
        self._next_inverter_scan = dt_util.utcnow() + INVERTER_SCAN_INTERVAL

    def _async_create_issue(
        self,
        key: str,
        placeholders: dict[str, str] | None = None,
        *,
        fixable: bool = False,
    ) -> None:
        """Ask the user to fix a setup error."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._issue_id(key),
            config_entry_id=self.config_entry.entry_id,
            is_fixable=fixable,
            severity=ir.IssueSeverity.ERROR,
            translation_key=key,
            translation_placeholders={"title": self.config_entry.title}
            | (placeholders or {}),
        )

    def _async_delete_issue(self, key: str) -> None:
        """Remove the repair issue of a setup error that is fixed."""
        ir.async_delete_issue(self.hass, DOMAIN, self._issue_id(key))

    def _issue_id(self, key: str) -> str:
        """Return the ID of the entry's repair issue for a setup error."""
        return f"{key}_{self.config_entry.entry_id}"

    @contextmanager
    def _translate_errors(self) -> Iterator[None]:
        """Raise the library's errors as config entry or update errors."""
        try:
            yield
        except NotAnE3dcError as err:
            self._async_create_issue("not_e3dc")
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="not_e3dc",
            ) from err
        except ModbusError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="modbus_error",
            ) from err

    async def _async_poll(self, components: tuple[str, ...]) -> None:
        """Read the components from the power station, or raise."""
        with self._translate_errors():
            report = await self.device.async_poll(components)
        if report.failed:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="modbus_error",
            ) from ExceptionGroup(
                "components failed to refresh", list(report.failed.values())
            )
