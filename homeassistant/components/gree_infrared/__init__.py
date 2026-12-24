"""Gree IR Remote integration for Home Assistant."""

import asyncio
from dataclasses import dataclass, field, replace
from typing import Self

from infrared_protocols.commands.gree_ac import (
    MAX_TEMP,
    MIN_TEMP,
    GreeAcCommand,
    GreeAcFanSpeed,
    GreeAcMode,
    GreeYap1fCommand,
    GreeYap1fHorizontalSwing,
    GreeYap1fVerticalSwing,
)

from homeassistant.components.climate import HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_MODEL, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    CONF_HVAC_MODES,
    DEFAULT_HVAC_MODES,
    HA_MODE_TO_LIB,
    MODEL_GENERIC,
    MODEL_YAP1F,
)

PLATFORMS = [Platform.CLIMATE, Platform.SWITCH]

type GreeCommand = GreeAcCommand | GreeYap1fCommand


def fahrenheit_to_celsius(temperature: int) -> int:
    """Convert a whole-degree Fahrenheit setpoint to clamped whole Celsius."""
    return max(
        MIN_TEMP,
        min(
            MAX_TEMP,
            round(
                TemperatureConverter.convert(
                    temperature,
                    UnitOfTemperature.FAHRENHEIT,
                    UnitOfTemperature.CELSIUS,
                )
            ),
        ),
    )


@dataclass(frozen=True, kw_only=True)
class GreeAcState:
    """The state a Gree frame carries.

    Every frame carries the whole state, so a frame changing one field has to
    resend every other field as the unit last had it.
    """

    power: bool = False
    mode: GreeAcMode = GreeAcMode.COOL
    temperature: int = MIN_TEMP
    fan: GreeAcFanSpeed = GreeAcFanSpeed.AUTO
    turbo: bool = False
    display: bool = True
    blow: bool = False
    swing_v: bool = False
    swing_h: bool = False
    swing_v_position: GreeYap1fVerticalSwing | None = None
    swing_h_position: GreeYap1fHorizontalSwing | None = None
    received_fahrenheit_temperature: int | None = None

    @classmethod
    def from_command(cls, command: GreeCommand) -> Self:
        """Build the state a received frame describes."""
        temperature = command.temperature
        swing_v_position: GreeYap1fVerticalSwing | None = None
        swing_h_position: GreeYap1fHorizontalSwing | None = None
        received_fahrenheit_temperature: int | None = None
        if isinstance(command, GreeYap1fCommand):
            swing_v_position = command.swing_v_position
            swing_h_position = command.swing_h_position
            if command.is_fahrenheit:
                received_fahrenheit_temperature = temperature
                temperature = fahrenheit_to_celsius(temperature)
        return cls(
            power=command.power,
            mode=command.mode,
            temperature=temperature,
            fan=command.fan,
            turbo=command.turbo,
            display=command.display,
            blow=command.blow,
            swing_v=command.swing_v,
            swing_h=command.swing_h,
            swing_v_position=swing_v_position,
            swing_h_position=swing_h_position,
            received_fahrenheit_temperature=received_fahrenheit_temperature,
        )

    def to_command(self, model: str = MODEL_GENERIC) -> GreeCommand:
        """Build the frame carrying this state."""
        if model == MODEL_YAP1F:
            is_fahrenheit = self.received_fahrenheit_temperature is not None
            temperature = (
                self.received_fahrenheit_temperature
                if self.received_fahrenheit_temperature is not None
                else self.temperature
            )
            return GreeYap1fCommand(
                power=self.power,
                mode=self.mode,
                temperature=temperature,
                is_fahrenheit=is_fahrenheit,
                fan=self.fan,
                swing_v=self.swing_v,
                swing_h=self.swing_h,
                swing_v_position=self.swing_v_position,
                swing_h_position=self.swing_h_position,
                turbo=self.turbo,
                display=self.display,
                blow=self.blow,
            )
        return GreeAcCommand(
            power=self.power,
            mode=self.mode,
            temperature=self.temperature,
            fan=self.fan,
            swing_v=self.swing_v,
            swing_h=self.swing_h,
            turbo=self.turbo,
            display=self.display,
            blow=self.blow,
        )


@dataclass
class GreeIrRuntimeData:
    """Runtime data for a Gree IR config entry.

    Holds the latest known state of the unit — the last frame sent to it, the last
    one a configured receiver saw the remote send, and any changes made while it is
    off that the next frame will carry — shared by every entity of the entry so
    each one can build a full frame from it.
    """

    configured_modes: tuple[GreeAcMode, ...]
    ac_state: GreeAcState
    model: str = MODEL_GENERIC
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @callback
    def decode_timings(self, timings: list[int]) -> GreeCommand | None:
        """Decode raw IR timings according to the configured remote model."""
        if self.model == MODEL_YAP1F:
            return GreeYap1fCommand.from_raw_timings(timings)
        # Reject complete 4-burst YAP1F frames before generic decoding.
        if GreeYap1fCommand.from_raw_timings(timings) is not None:
            return None
        return GreeAcCommand.from_raw_timings(timings)

    @callback
    def apply_received_command(self, command: GreeCommand) -> bool:
        """Record a frame the remote sent, reporting whether it addresses this unit.

        Kept here rather than on the climate entity because a frame the receiver
        picks up describes the whole unit, not only the part the climate entity
        shows.
        """
        state = GreeAcState.from_command(command)
        if command.mode not in self.configured_modes:
            if command.power:
                return False
            # Off frames carry a mode field too; one this entry may not send keeps
            # the mode the next power-off frame goes out with.
            state = replace(state, mode=self.ac_state.mode)

        # The remote's frame is now what the unit last saw, so a later frame has to
        # carry every field of it rather than the ones sent before it.
        self.ac_state = state
        return True


type GreeIrConfigEntry = ConfigEntry[GreeIrRuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: GreeIrConfigEntry) -> None:
    """Set up Gree IR from a config entry."""
    configured_modes = tuple(
        HA_MODE_TO_LIB[HVACMode(mode)]
        for mode in entry.data.get(CONF_HVAC_MODES, DEFAULT_HVAC_MODES)
    )
    entry.runtime_data = GreeIrRuntimeData(
        configured_modes=configured_modes,
        ac_state=GreeAcState(mode=configured_modes[0]),
        model=entry.data.get(CONF_MODEL, MODEL_GENERIC),
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: GreeIrConfigEntry) -> None:
    """Unload a Gree IR config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
