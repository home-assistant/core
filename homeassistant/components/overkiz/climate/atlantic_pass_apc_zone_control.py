"""Support for Atlantic Pass APC Zone Control."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import cast, override

from pyoverkiz.enums import OverkizCommand, OverkizCommandParam, OverkizState
from pyoverkiz.models import Command

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from ..const import (
    DOMAIN,
    TIME_PROGRAM_DAYS,
    TIME_PROGRAM_PERIODS_PER_DAY,
    TIME_PROGRAM_STATES,
    OverkizServiceArgument,
)
from ..coordinator import OverkizDataUpdateCoordinator
from ..entity import OverkizEntity

OVERKIZ_TO_HVAC_MODE: dict[str, HVACMode] = {
    OverkizCommandParam.HEATING: HVACMode.HEAT,
    OverkizCommandParam.DRYING: HVACMode.DRY,
    OverkizCommandParam.COOLING: HVACMode.COOL,
    OverkizCommandParam.STOP: HVACMode.OFF,
}

HVAC_MODE_TO_OVERKIZ = {v: k for k, v in OVERKIZ_TO_HVAC_MODE.items()}

# The device always stores three periods per day, unused ones are 00:00-00:00
TIME_PROGRAM_UNUSED_PERIOD = {
    OverkizServiceArgument.START.value: "00:00",
    OverkizServiceArgument.END.value: "00:00",
}

# How long the device may take to report a time program after the execution that
# wrote it has ended
TIME_PROGRAM_REPORT_TIMEOUT = timedelta(seconds=90)

type TimeProgram = dict[str, list[dict[str, str]]]


@dataclass
class TimeProgramChange:
    """A change of a time program that the device has not reported yet."""

    exec_id: str | None
    periods: TimeProgram
    ended_at: datetime | None = None


class AtlanticPassAPCZoneControl(OverkizEntity, ClimateEntity):
    """Representation of Atlantic Pass APC Zone Control."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = (
        ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TURN_ON
    )

    def __init__(
        self, device_url: str, coordinator: OverkizDataUpdateCoordinator
    ) -> None:
        """Init method."""
        super().__init__(device_url, coordinator)

        # The last change of a time program that is not reported yet, by program
        self._time_program_changes: dict[int, TimeProgramChange] = {}
        self._time_program_lock = asyncio.Lock()

        self._attr_hvac_modes = [*HVAC_MODE_TO_OVERKIZ]

        # Cooling is supported by a separate command
        if self.is_auto_hvac_mode_available:
            self._attr_hvac_modes.append(HVACMode.AUTO)

    @property
    def is_auto_hvac_mode_available(self) -> bool:
        """Check if auto mode is available on the ZoneControl."""

        return self.device.supports_command(
            OverkizCommand.SET_HEATING_COOLING_AUTO_SWITCH
        ) and self.device.states.has_value(
            OverkizState.CORE_HEATING_COOLING_AUTO_SWITCH
        )

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return hvac operation ie. heat, cool mode."""

        if (
            self.is_auto_hvac_mode_available
            and cast(
                str,
                self.device.states.get_value(
                    OverkizState.CORE_HEATING_COOLING_AUTO_SWITCH
                ),
            )
            == OverkizCommandParam.ON
        ):
            return HVACMode.AUTO

        return OVERKIZ_TO_HVAC_MODE[
            cast(
                str,
                self.device.states.get_value(OverkizState.IO_PASS_APC_OPERATING_MODE),
            )
        ]

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""

        if self.is_auto_hvac_mode_available:
            await self.executor.async_execute_command(
                OverkizCommand.SET_HEATING_COOLING_AUTO_SWITCH,
                OverkizCommandParam.ON
                if hvac_mode == HVACMode.AUTO
                else OverkizCommandParam.OFF,
            )

        if hvac_mode == HVACMode.AUTO:
            return

        await self.executor.async_execute_command(
            OverkizCommand.SET_PASS_APC_OPERATING_MODE, HVAC_MODE_TO_OVERKIZ[hvac_mode]
        )

    def _get_time_program(self, program: int) -> TimeProgram:
        """Return the comfort periods of a time program per day."""
        days = cast(
            list[TimeProgram] | None,
            self.device.states.get_value(TIME_PROGRAM_STATES[program]),
        )
        return {
            day: [
                period
                for period in periods
                if period[OverkizServiceArgument.START]
                != period[OverkizServiceArgument.END]
            ]
            for entry in days or []
            for day, periods in entry.items()
        }

    def get_time_programs(self) -> dict[str, TimeProgram]:
        """Return the comfort periods of all time programs."""
        return {
            str(program): self._get_time_program(program)
            for program in TIME_PROGRAM_STATES
        }

    async def async_set_time_program(
        self, program: int, schedule: dict[str, list[dict[str, time]]]
    ) -> None:
        """Set the comfort periods of a time program, days not given are kept."""
        # A later request has to see the execution of the one before it
        async with self._time_program_lock:
            # The days that are kept come from the reported state, which does not
            # have the previous change before the device has reported it.
            change = self._get_time_program_change(program)
            if change is not None and (
                change.ended_at is None
                or dt_util.utcnow() - change.ended_at < TIME_PROGRAM_REPORT_TIMEOUT
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="time_program_update_in_progress",
                    translation_placeholders={"program": str(program)},
                )

            # A change that is still not reported leaves the program unknown
            current = {} if change is not None else self._get_time_program(program)
            sent: TimeProgram = {}
            for day in TIME_PROGRAM_DAYS:
                if day in schedule:
                    sent[day] = self._validate_periods(day, schedule[day])
                elif day in current:
                    sent[day] = current[day]
                else:
                    # Sending the day without periods would clear it on the device
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key="time_program_not_reported",
                        translation_placeholders={"program": str(program)},
                    )
            days: list[TimeProgram] = [
                {
                    day: periods
                    + [TIME_PROGRAM_UNUSED_PERIOD]
                    * (TIME_PROGRAM_PERIODS_PER_DAY - len(periods))
                }
                for day, periods in sent.items()
            ]

            # Refresh in the same execution, the device does not report the change
            exec_id = await self.executor.async_execute_commands(
                [
                    Command(
                        name=OverkizCommand.SET_TIME_PROGRAM_BY_ID,
                        parameters=[str(program), days],
                    ),
                    Command(
                        name=OverkizCommand.REFRESH_TIME_PROGRAM_BY_ID,
                        parameters=[str(program)],
                    ),
                ]
            )
            self._time_program_changes[program] = TimeProgramChange(exec_id, sent)

    def _get_time_program_change(self, program: int) -> TimeProgramChange | None:
        """Return the last change of a time program when it is not reported yet."""
        if (change := self._time_program_changes.get(program)) is None:
            return None

        if change.exec_id in self.coordinator.executions:
            return change

        # A failed execution has changed nothing, the reported program still holds
        if (
            change.exec_id in self.coordinator.failed_executions
            or self._get_time_program(program) == change.periods
        ):
            del self._time_program_changes[program]
            return None

        if change.ended_at is None:
            change.ended_at = dt_util.utcnow()
        return change

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Note when the execution of a time program change has ended."""
        for program in list(self._time_program_changes):
            self._get_time_program_change(program)
        super()._handle_coordinator_update()

    @staticmethod
    def _validate_periods(
        day: str, periods: list[dict[str, time]]
    ) -> list[dict[str, str]]:
        """Return the periods of a day in device format, sorted by start time."""
        # The device stores hours and minutes only
        periods = sorted(
            (
                {
                    key: value.replace(second=0, microsecond=0)
                    for key, value in period.items()
                }
                for period in periods
            ),
            key=lambda period: period[OverkizServiceArgument.START],
        )
        previous_end: time | None = None
        for period in periods:
            start = period[OverkizServiceArgument.START]
            end = period[OverkizServiceArgument.END]
            if end <= start:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="time_program_period_end_before_start",
                    translation_placeholders={"day": day},
                )
            if previous_end is not None and start < previous_end:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="time_program_periods_overlap",
                    translation_placeholders={"day": day},
                )
            previous_end = end

        return [
            {key: value.strftime("%H:%M") for key, value in period.items()}
            for period in periods
        ]
