"""DataUpdateCoordinator for the BLUETTI Modbus integration."""

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any, override

from bluetti_modbus_lib import Balco260, pack_is_reporting
from modbus_connection import ModbusConnectionError, ModbusError, ModbusProtocolError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# A garbled reply counts: the library retries it, then drops the stuck link.
_UNREACHABLE_ERRORS = (ModbusConnectionError, ModbusProtocolError, TimeoutError)

type BluettiModbusConfigEntry = ConfigEntry[BluettiModbusRuntimeData]


@dataclass(frozen=True, kw_only=True)
class BluettiModbusPack:
    """An expansion pack's slot and values, as last read."""

    unit_id: int
    values: dict[str, Any]

    @property
    def firmware(self) -> str | None:
        """Return the firmware version, which a silent pack does not report."""
        return self.values["b_ver_1"] if self.values["b_ver_count"] else None


class BluettiModbusDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls a BLUETTI power station for its decoded field values."""

    config_entry: BluettiModbusConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: BluettiModbusConfigEntry,
        device: Balco260,
        *,
        name: str,
        update_interval: timedelta,
        pack_summary: Balco260 | None = None,
        packs: dict[int, Balco260] | None = None,
    ) -> None:
        """Initialize the coordinator."""
        self.device = device
        self._pack_summary = pack_summary
        self._pack_summary_unavailable = False
        self._pack_devices = packs or {}
        # The expansion packs that answered the last poll, by serial number.
        self.packs: dict[str, BluettiModbusPack] = {}
        self._unavailable_packs: set[int] = set()
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{entry.title} {name}",
            update_interval=update_interval,
        )

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Poll the device."""
        # Besides BluettiModbusConnectionError, the library lets a device still
        # busy after its retry, or a failed teardown of the link, through unwrapped.
        try:
            await self.device.async_update_with_retry()
        except ModbusError as err:
            # The library wraps the backend error as the cause.
            if isinstance(err, _UNREACHABLE_ERRORS) or isinstance(
                err.__cause__, _UNREACHABLE_ERRORS
            ):
                raise UpdateFailedUnreachable(
                    translation_domain=DOMAIN,
                    translation_key="device_unreachable",
                ) from err
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from err

        values = self.device.values
        # An address can be reassigned to a different physical unit after setup.
        serial = str(values["d_serial"])
        if serial != self.config_entry.unique_id:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="wrong_device",
            )
        summary = await self._async_pack_summary_values()
        # Without the summary, how many packs to read is unknown.
        await self._async_update_packs(summary.get("d_num_battery_packs", 0))
        return values | summary

    async def _async_pack_summary_values(self) -> dict[str, Any]:
        """Read the pack summary.

        A summary that can't be read only leaves its own sensors and the
        expansion packs unavailable.
        """
        if self._pack_summary is None:
            return {}
        try:
            await self._pack_summary.async_update_with_single_retry()
        except ModbusError as err:
            if not self._pack_summary_unavailable:
                _LOGGER.info("The battery pack summary is unavailable: %s", err)
                self._pack_summary_unavailable = True
            return {}
        if self._pack_summary_unavailable:
            _LOGGER.info("The battery pack summary is back online")
            self._pack_summary_unavailable = False
        return self._pack_summary.values

    async def _async_update_packs(self, count: int) -> None:
        """Read the expansion packs the pack summary counts.

        The count includes the built-in pack. A pack that fails to answer
        only leaves its own entities unavailable.
        """
        packs: dict[str, BluettiModbusPack] = {}
        # Unit IDs in order, so the first count - 1 are the packs counted.
        for unit_id, pack in list(self._pack_devices.items())[: max(count - 1, 0)]:
            try:
                await pack.async_update_with_single_retry()
            except ModbusError as err:
                if unit_id not in self._unavailable_packs:
                    _LOGGER.info(
                        "Battery pack at unit %s is unavailable: %s", unit_id, err
                    )
                    self._unavailable_packs.add(unit_id)
                continue
            if unit_id in self._unavailable_packs:
                _LOGGER.info("Battery pack at unit %s is back online", unit_id)
                self._unavailable_packs.discard(unit_id)
            values = pack.values
            if values["b_serial"]:
                packs[str(values["b_serial"])] = BluettiModbusPack(
                    unit_id=unit_id, values=values
                )
        self.packs = packs
        # An empty slot can still answer with a serial number, so a pack is only
        # known to be gone once every counted one reports.
        if len(packs) == count - 1 and all(
            pack_is_reporting(pack.values) for pack in packs.values()
        ):
            self._async_remove_stale_packs()

    @callback
    def _async_remove_stale_packs(self) -> None:
        """Remove the devices of the packs that are no longer attached."""
        device_registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(
            device_registry, self.config_entry.entry_id
        ):
            if self.is_detached_pack(device):
                device_registry.async_remove_device(device.id)

    def is_detached_pack(self, device: dr.AnyDeviceEntry) -> bool:
        """Return whether the device is a pack that missed the last poll."""
        # Only the packs are connected through the power station.
        return (
            isinstance(device, dr.DeviceEntry)
            and device.via_device_id is not None
            and not any(
                (DOMAIN, pack_serial) in device.identifiers
                for pack_serial in self.packs
            )
        )


@dataclass(kw_only=True)
class BluettiModbusRuntimeData:
    """Runtime data for a BLUETTI Modbus config entry."""

    coordinator: BluettiModbusDataUpdateCoordinator
    settings: BluettiModbusDataUpdateCoordinator
    device_info: DeviceInfo
    device_id: str
    serial: str
