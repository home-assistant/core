"""DataUpdateCoordinators for the SolarEdge Modbus integration."""

from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import Final, override

from modbus_connection import ModbusError, ModbusUnit
from solaredged import InverterStatus, SolarEdge, SolarEdgeConnectionError, UpdateReport

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import (
    DOMAIN,
    LOGGER,
    SUBSYSTEM_ADVANCED_POWER_CONTROL,
    SUBSYSTEM_COMMON,
    SUBSYSTEM_POWER_CONTROL,
    SUBSYSTEM_SITE_CONTROL,
)

# A sleeping inverter refuses connections for about a minute while it resets.
SLEEP_RESET_GRACE: Final = timedelta(seconds=90)

type SolarEdgeModbusConfigEntry = ConfigEntry[SolarEdgeModbusRuntimeData]

SETTINGS_SUBSYSTEMS: Final = frozenset(
    {
        SUBSYSTEM_ADVANCED_POWER_CONTROL,
        SUBSYSTEM_POWER_CONTROL,
        SUBSYSTEM_SITE_CONTROL,
    }
)


def _merge(first: UpdateReport, second: UpdateReport) -> UpdateReport:
    """Fold a retried poll into the one it followed.

    A sub-system that answered either attempt holds fresh values, so only the
    ones that stayed silent throughout count as failed.
    """
    return UpdateReport(
        updated=first.updated | second.updated,
        failed={
            subsystem: error
            for subsystem, error in second.failed.items()
            if subsystem not in first.updated
        },
    )


class SolarEdgeModbusDataUpdateCoordinator(DataUpdateCoordinator[UpdateReport]):
    """Polls one set of the inverter's sub-systems over Modbus.

    A poll can come back partial: the library reads every sub-system on its
    own, so one that falls silent no longer takes the others down with it. The
    report names what refreshed, which is what entities read their availability
    from.
    """

    config_entry: SolarEdgeModbusConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SolarEdgeModbusConfigEntry,
        solaredge: SolarEdge,
        unit: ModbusUnit,
        *,
        poll: Callable[[], Awaitable[UpdateReport]],
        interval: timedelta,
        label: str,
    ) -> None:
        """Initialize the coordinator."""
        self.solaredge = solaredge
        self._unit = unit
        self._poll = poll
        self._silent: set[str] = set()
        # Start of the first failed poll of the current outage.
        self._outage_since: float | None = None
        # Whether the coordinator logged the current outage at info level.
        self._logged_as_reset = False
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            # The serial number identifies this inverter, but it would also end
            # up in every log line a name is written to, so the title stands in.
            name=f"{entry.title} {label}",
            update_interval=interval,
        )

    @override
    async def _async_update_data(self) -> UpdateReport:
        """Poll the inverter, reporting what answered."""
        try:
            try:
                report = await self._async_poll()
            except UpdateFailed:
                if self.data is None or not self.last_update_success:
                    raise
                # A timeout on the first sub-system aborts the poll before
                # anything else is read, so it arrives here rather than in
                # report.failed.
                report = await self._async_poll()
            else:
                # A sub-system that just fell silent gets a second chance:
                # SolarEdge answers a single request late often enough that one
                # blip should not blank its entities. One that has been silent a
                # while does not, so a sub-system that is really gone cannot
                # double every poll from here on.
                if report.failed.keys() - self._silent:
                    report = await self._async_retry(report)
        except UpdateFailed:
            # The inverter can stop answering on an open TCP socket without
            # closing it; dropping the link lets the next poll reconnect.
            with suppress(ModbusError):
                await self._unit.disconnect()
            raise

        # An address can move to another inverter, and its measurements are not
        # this one's however the entities reading them are named. Checked on
        # every poll that brought the identity along, not only at setup.
        if (
            SUBSYSTEM_COMMON in report.updated
            and self.solaredge.common.serial_number != self.config_entry.unique_id
        ):
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="wrong_inverter",
            )

        self._log_silence(report)

        return report

    async def _async_retry(self, report: UpdateReport) -> UpdateReport:
        """Poll again, keeping the first attempt's report if the retry dies.

        A link that drops between the two attempts does not make values from a
        second ago stale, and failing the whole refresh would blank every
        sub-system that did answer. The next poll reports the dead link soon
        enough.
        """
        try:
            retried = await self._poll()
        except SolarEdgeConnectionError as err:
            LOGGER.debug(
                "%s: nothing answered the retry (%s); keeping the first poll",
                self.name,
                err,
            )
            return report

        return _merge(report, retried)

    async def _async_poll(self) -> UpdateReport:
        """Poll the inverter, reporting a sleeping inverter's reset as unreachable."""
        # From the poll's start, so a connect timeout does not use up the grace.
        started = self.hass.loop.time()
        try:
            report = await self._poll()
        except SolarEdgeConnectionError as err:
            if self._outage_since is None:
                self._outage_since = started
            # The coordinator only logs the first failure of an outage.
            begins = self.last_update_success
            # The status is kept from the last read of the inverter that succeeded.
            if (
                self.solaredge.inverter.status is InverterStatus.SLEEPING
                and started - self._outage_since < SLEEP_RESET_GRACE.total_seconds()
            ):
                if begins:
                    self._logged_as_reset = True
                raise UpdateFailedUnreachable(
                    translation_domain=DOMAIN,
                    translation_key="communication_error",
                    translation_placeholders={"error": str(err)},
                ) from err
            if begins:
                self._logged_as_reset = False
            elif self._logged_as_reset:
                self._logged_as_reset = False
                LOGGER.error(
                    "%s: the inverter is still not answering, which is more than"
                    " a sleeping reset: %s",
                    self.name,
                    err,
                )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="communication_error",
                translation_placeholders={"error": str(err)},
            ) from err

        self._outage_since = None
        self._logged_as_reset = False
        return report

    def _log_silence(self, report: UpdateReport) -> None:
        """Log a sub-system falling silent once, and log its return."""
        for subsystem, error in report.failed.items():
            if subsystem not in self._silent:
                self._silent.add(subsystem)
                LOGGER.warning(
                    "%s: %s did not answer this poll and kept its previous values: %s",
                    self.name,
                    subsystem,
                    error,
                )

        for subsystem in report.updated & self._silent:
            self._silent.discard(subsystem)
            LOGGER.info("%s: %s is answering again", self.name, subsystem)


@dataclass(kw_only=True)
class SolarEdgeModbusRuntimeData:
    """Runtime data for a SolarEdge Modbus config entry."""

    readings: SolarEdgeModbusDataUpdateCoordinator
    settings: SolarEdgeModbusDataUpdateCoordinator
    device_info: DeviceInfo
    inverter_device_id: str

    # What was attached when this entry was built, to notice a swap: a meter
    # replaced by another one leaves the count alone.
    attachments: frozenset[str]

    # Blocks that answered nothing while setting up and nothing again on the
    # first check after it. Asking costs a full timeout each, which on a shared
    # link is time every other inverter spends waiting, so they are taken for
    # absent until the entry loads again. Empty until that first check, so a
    # block that was merely busy at setup still gets picked up.
    settled_silent_blocks: frozenset[str] = frozenset()

    @property
    def solaredge(self) -> SolarEdge:
        """Return the polled device, which both coordinators share."""
        return self.readings.solaredge

    def coordinator_for(self, subsystem: str) -> SolarEdgeModbusDataUpdateCoordinator:
        """Return the coordinator that refreshes a given sub-system."""
        if subsystem in SETTINGS_SUBSYSTEMS:
            return self.settings
        return self.readings
