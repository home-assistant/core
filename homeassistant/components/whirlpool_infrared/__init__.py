"""Whirlpool Infrared integration for Home Assistant."""

import asyncio
from dataclasses import dataclass, field
from typing import Self

from infrared_protocols.commands.whirlpool_wlp import (
    WhirlpoolWlpCommand,
    WhirlpoolWlpConvert,
    WhirlpoolWlpFanSpeed,
    WhirlpoolWlpMode,
    WhirlpoolWlpState,
    WhirlpoolWlpSwingV,
)

from homeassistant.components.climate import HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback

from .const import CONF_HVAC_MODES, DEFAULT_HVAC_MODES, HA_MODE_TO_LIB

PLATFORMS = [Platform.CLIMATE, Platform.SELECT, Platform.SWITCH]


@dataclass(frozen=True, kw_only=True)
class WhirlpoolAcState:
    """Shared state for a Whirlpool WLP air conditioner."""

    power: bool = False
    mode: WhirlpoolWlpMode = WhirlpoolWlpMode.COOL
    temperature: int = 24
    fan: WhirlpoolWlpFanSpeed = WhirlpoolWlpFanSpeed.AUTO
    swing_v: WhirlpoolWlpSwingV = WhirlpoolWlpSwingV.OFF
    silent: bool = False
    eco: bool = False
    turbo: bool = False
    sleep: bool = False
    display: bool = True
    convert: WhirlpoolWlpConvert = WhirlpoolWlpConvert.OFF

    @classmethod
    def from_lib_state(
        cls, state: WhirlpoolWlpState, fallback_mode: WhirlpoolWlpMode
    ) -> Self:
        """Build shared state from a decoded protocol state."""
        return cls(
            power=state.power,
            mode=state.mode if state.mode is not None else fallback_mode,
            temperature=state.temperature,
            fan=state.fan,
            swing_v=state.swing_v,
            silent=state.silent,
            eco=state.eco,
            turbo=state.turbo,
            sleep=state.sleep,
            display=state.display,
            convert=state.convert,
        )

    def to_command(self) -> WhirlpoolWlpCommand:
        """Encode the current shared state into a 112-bit WLP command."""
        return WhirlpoolWlpCommand(
            power=self.power,
            mode=self.mode,
            temperature=self.temperature,
            fan=self.fan,
            swing_v=self.swing_v,
            silent=self.silent,
            eco=self.eco,
            turbo=self.turbo,
            sleep=self.sleep,
            display=self.display,
            convert=self.convert,
        )


@dataclass
class WhirlpoolIrRuntimeData:
    """Runtime data shared across all entities of a Whirlpool IR config entry."""

    configured_modes: tuple[WhirlpoolWlpMode, ...]
    ac_state: WhirlpoolAcState
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _listeners: list[CALLBACK_TYPE] = field(default_factory=list, repr=False)

    @callback
    def async_add_listener(self, cb: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Register a listener notified when shared state changes."""
        self._listeners.append(cb)

        def remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return remove

    @callback
    def async_notify_listeners(self) -> None:
        """Notify all entities bound to this runtime state."""
        for cb in list(self._listeners):
            cb()

    @callback
    def apply_received_command(self, command: WhirlpoolWlpCommand) -> bool:
        """Apply a received frame and return whether it matches configured modes."""
        decoded = command.state
        if decoded.mode is not None and decoded.mode not in self.configured_modes:
            return False
        self.ac_state = WhirlpoolAcState.from_lib_state(
            decoded, fallback_mode=self.ac_state.mode
        )
        return True


type WhirlpoolIrConfigEntry = ConfigEntry[WhirlpoolIrRuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: WhirlpoolIrConfigEntry) -> None:
    """Set up Whirlpool Infrared from a config entry."""
    configured_modes = tuple(
        HA_MODE_TO_LIB[HVACMode(mode)]
        for mode in entry.data.get(CONF_HVAC_MODES, DEFAULT_HVAC_MODES)
    )
    entry.runtime_data = WhirlpoolIrRuntimeData(
        configured_modes=configured_modes,
        ac_state=WhirlpoolAcState(mode=configured_modes[0]),
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: WhirlpoolIrConfigEntry
) -> bool:
    """Unload a Whirlpool Infrared config entry."""
    return await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
