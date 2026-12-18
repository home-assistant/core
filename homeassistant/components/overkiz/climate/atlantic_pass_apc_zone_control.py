"""Support for Atlantic Pass APC Zone Control."""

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

from ..coordinator import OverkizDataUpdateCoordinator
from ..entity import OverkizEntity

OVERKIZ_TO_HVAC_MODE: dict[str, HVACMode] = {
    OverkizCommandParam.HEATING: HVACMode.HEAT,
    OverkizCommandParam.DRYING: HVACMode.DRY,
    OverkizCommandParam.COOLING: HVACMode.COOL,
    OverkizCommandParam.STOP: HVACMode.OFF,
}

HVAC_MODE_TO_OVERKIZ = {v: k for k, v in OVERKIZ_TO_HVAC_MODE.items()}

STATE_TO_COMMAND: dict[OverkizState, OverkizCommand] = {
    OverkizState.CORE_HEATING_COOLING_AUTO_SWITCH: (
        OverkizCommand.SET_HEATING_COOLING_AUTO_SWITCH
    ),
    OverkizState.IO_PASS_APC_OPERATING_MODE: OverkizCommand.SET_PASS_APC_OPERATING_MODE,
}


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

        # Values sent to the device that it has not reported yet
        self._requested_states: dict[OverkizState, str] = {}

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

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Forget the requested values once no execution is running for the device."""
        if not any(
            command.device_url == self.device_url
            for commands in self.coordinator.executions.values()
            for command in commands
        ):
            self._requested_states.clear()

        super()._handle_coordinator_update()

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        # The device rejects an execution with a command that changes nothing.
        # Compare with a value that was just requested, the reported state lags behind.
        requested: dict[OverkizState, str] = {}

        if self.is_auto_hvac_mode_available:
            requested[OverkizState.CORE_HEATING_COOLING_AUTO_SWITCH] = (
                OverkizCommandParam.ON
                if hvac_mode == HVACMode.AUTO
                else OverkizCommandParam.OFF
            )

        if hvac_mode != HVACMode.AUTO:
            requested[OverkizState.IO_PASS_APC_OPERATING_MODE] = HVAC_MODE_TO_OVERKIZ[
                hvac_mode
            ]

        changed = {
            state: value
            for state, value in requested.items()
            if self._requested_states.get(state, self.device.states.get_value(state))
            != value
        }

        await self.executor.async_execute_commands(
            [
                Command(name=STATE_TO_COMMAND[state], parameters=[value])
                for state, value in changed.items()
            ]
        )
        self._requested_states.update(changed)
