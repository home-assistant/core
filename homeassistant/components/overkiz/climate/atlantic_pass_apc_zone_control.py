"""Support for Atlantic Pass APC Zone Control."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast, override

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

from ..const import DOMAIN
from ..coordinator import OverkizDataUpdateCoordinator
from ..entity import OverkizEntity

OVERKIZ_TO_HVAC_MODE: dict[str, HVACMode] = {
    OverkizCommandParam.HEATING: HVACMode.HEAT,
    OverkizCommandParam.DRYING: HVACMode.DRY,
    OverkizCommandParam.COOLING: HVACMode.COOL,
    OverkizCommandParam.STOP: HVACMode.OFF,
}

HVAC_MODE_TO_OVERKIZ = {v: k for k, v in OVERKIZ_TO_HVAC_MODE.items()}

# How long the device may take to report the absence dates after the execution
# that changed them has ended
ABSENCE_REPORT_TIMEOUT = timedelta(seconds=90)


@dataclass
class AbsenceChange:
    """A change of the absence that the device has not reported yet."""

    exec_id: str | None
    # The values of the changed states when the change was sent
    values: dict[OverkizState, Any]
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

        # The last change of the absence, until the device has reported it
        self._absence_change: AbsenceChange | None = None
        self._absence_lock = asyncio.Lock()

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

    async def async_set_absence(self, start: datetime | None, end: datetime) -> None:
        """Plan an absence, with the zones kept at the absence temperature."""
        # The device stores hours and minutes only
        start = (dt_util.as_local(start) if start else dt_util.now()).replace(
            second=0, microsecond=0
        )
        end = dt_util.as_local(end).replace(second=0, microsecond=0)
        if end <= start:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="absence_end_before_start",
            )

        # A later request has to see the execution of the one before it
        async with self._absence_lock:
            self._raise_if_absence_change_pending()

            # The device rejects an execution with a command that changes nothing
            changes = {
                state: Command(name=command, parameters=[date_time])
                for command, state, value in (
                    (
                        OverkizCommand.SET_ABSENCE_START_DATE_TIME,
                        OverkizState.CORE_ABSENCE_START_DATE_TIME,
                        start,
                    ),
                    (
                        OverkizCommand.SET_ABSENCE_END_DATE_TIME,
                        OverkizState.CORE_ABSENCE_END_DATE_TIME,
                        end,
                    ),
                )
                if (
                    date_time := {
                        "year": value.year,
                        "month": value.month,
                        "day": value.day,
                        "hour": value.hour,
                        "minute": value.minute,
                    }
                )
                != self.device.states.get_value(state)
            }
            await self._async_change_absence(changes)

    async def async_cancel_absence(self) -> None:
        """End the running absence or cancel the planned one."""
        async with self._absence_lock:
            self._raise_if_absence_change_pending()
            await self._async_change_absence(
                {
                    OverkizState.CORE_ABSENCE_START_DATE_TIME: Command(
                        name=OverkizCommand.CANCEL_ABSENCE, parameters=[]
                    )
                }
            )

    async def _async_change_absence(self, changes: dict[OverkizState, Command]) -> None:
        """Send the commands and remember the states that they change."""
        if not changes:
            return

        values = {state: self.device.states.get_value(state) for state in changes}
        exec_id = await self.executor.async_execute_commands([*changes.values()])
        self._absence_change = AbsenceChange(exec_id, values)

    def _is_absence_change_pending(self) -> bool:
        """Return if the last change of the absence is not reported yet."""
        if (change := self._absence_change) is None:
            return False

        if change.exec_id in self.coordinator.executions:
            return True

        if change.ended_at is None:
            change.ended_at = dt_util.utcnow()

        # A failed execution is not waited for, as it may report nothing. Every
        # command that is sent changes its state, so the change is reported once
        # all of them have another value.
        if (
            change.exec_id in self.coordinator.failed_executions
            or all(
                self.device.states.get_value(state) != value
                for state, value in change.values.items()
            )
            or dt_util.utcnow() - change.ended_at >= ABSENCE_REPORT_TIMEOUT
        ):
            self._absence_change = None
            return False

        return True

    def _raise_if_absence_change_pending(self) -> None:
        """Refuse a change of the absence that would use outdated dates."""
        # Only the dates that differ from the reported ones are sent, and these do
        # not have the previous change before the device has reported it.
        if self._is_absence_change_pending():
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="absence_update_in_progress",
            )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Note when the execution of an absence change has ended."""
        self._is_absence_change_pending()
        super()._handle_coordinator_update()
