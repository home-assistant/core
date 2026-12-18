"""Support for Atlantic Pass APC Zone Control."""

from datetime import datetime
from typing import cast, override

from pyoverkiz.enums import OverkizCommand, OverkizCommandParam, OverkizState
from pyoverkiz.models import Command

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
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
        """Plan an absence, during which the zones are kept frost free."""
        start = dt_util.as_local(start) if start else dt_util.now()
        end = dt_util.as_local(end)
        if end <= start:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="absence_end_before_start",
            )

        # The device rejects an execution with a command that changes nothing
        await self.executor.async_execute_commands(
            [
                Command(name=command, parameters=[date_time])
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
            ]
        )

    async def async_cancel_absence(self) -> None:
        """End the running absence or cancel the planned one."""
        await self.executor.async_execute_command(OverkizCommand.CANCEL_ABSENCE)
