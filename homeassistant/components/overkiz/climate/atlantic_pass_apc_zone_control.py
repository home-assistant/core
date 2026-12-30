"""Support for Atlantic Pass APC Zone Control."""

import asyncio
from datetime import datetime, timedelta
from typing import NamedTuple, cast, override

from pyoverkiz.enums import OverkizCommand, OverkizCommandParam, OverkizState
from pyoverkiz.models import Command

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

from ..const import LOGGER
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

# After a mode change the zones report their new target temperature and profile late
# or not at all (seen: 100 s after "drying" the zones reported their cooling targets,
# 30 s after the zone control was back in heating, and kept them). Ask for them once,
# a while after the last mode change.
ZONES_REFRESH_DELAY = timedelta(seconds=60)
ZONES_REFRESH_COMMANDS = (
    OverkizCommand.REFRESH_ZONES_TARGET_TEMPERATURE,
    OverkizCommand.REFRESH_ZONES_PASS_APC_HEATING_PROFILE,
    OverkizCommand.REFRESH_ZONES_PASS_APC_COOLING_PROFILE,
)


class RequestedState(NamedTuple):
    """A value sent to the device and the execution that carries it."""

    value: str
    exec_id: str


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

        # Values sent to the device, oldest first, kept while their execution is running
        self._requested_states: dict[OverkizState, list[RequestedState]] = {}
        self._hvac_mode_lock = asyncio.Lock()
        self._cancel_zones_refresh: CALLBACK_TYPE | None = None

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
        """Forget the requested values whose execution has ended."""
        self._requested_states = {
            state: running
            for state, requested in self._requested_states.items()
            if (
                running := [
                    request
                    for request in requested
                    if request.exec_id in self.coordinator.executions
                ]
            )
        }

        super()._handle_coordinator_update()

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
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

        # A later request has to see the values of the one before it
        async with self._hvac_mode_lock:
            # The device rejects an execution with a command that changes nothing.
            # Compare with a value that was just requested, the reported state lags.
            changed = {
                state: value
                for state, value in requested.items()
                if (
                    self._requested_states[state][-1].value
                    if state in self._requested_states
                    else self.device.states.get_value(state)
                )
                != value
            }

            exec_id = await self.executor.async_execute_commands(
                [
                    Command(name=STATE_TO_COMMAND[state], parameters=[value])
                    for state, value in changed.items()
                ]
            )
            if exec_id is not None:
                for state, value in changed.items():
                    self._requested_states.setdefault(state, []).append(
                        RequestedState(value, exec_id)
                    )
                self._plan_zones_refresh()

    def _plan_zones_refresh(self) -> None:
        """Plan one refresh of the zones' states, a while after the last mode change."""
        if self._cancel_zones_refresh:
            self._cancel_zones_refresh()
        self._cancel_zones_refresh = async_call_later(
            self.hass, ZONES_REFRESH_DELAY, self._async_refresh_zones
        )

    async def _async_refresh_zones(self, _: datetime) -> None:
        """Ask the zone control for the target temperatures and profiles of its zones."""
        self._cancel_zones_refresh = None
        commands = [
            Command(name=command)
            for command in ZONES_REFRESH_COMMANDS
            if self.device.supports_command(command)
        ]
        if not commands:
            return
        try:
            await self.executor.async_execute_commands(commands)
        except HomeAssistantError as err:
            LOGGER.debug("Zones refresh for %s failed: %s", self.entity_id, err)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Cancel a planned refresh of the zones."""
        if self._cancel_zones_refresh:
            self._cancel_zones_refresh()
            self._cancel_zones_refresh = None
        await super().async_will_remove_from_hass()
