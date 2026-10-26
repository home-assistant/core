"""Support for the Electra climate."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any, override

from electrasmart.device import ElectraAirConditioner, OperationMode
from electrasmart.device.const import MAX_TEMP, MIN_TEMP, Feature

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    SWING_BOTH,
    SWING_HORIZONTAL,
    SWING_OFF,
    SWING_VERTICAL,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .const import PRESET_NONE, PRESET_SHABAT
from .coordinator import ElectraSmartConfigEntry, ElectraSmartCoordinator
from .entity import ElectraEntity

FAN_ELECTRA_TO_HASS = {
    OperationMode.FAN_SPEED_AUTO: FAN_AUTO,
    OperationMode.FAN_SPEED_LOW: FAN_LOW,
    OperationMode.FAN_SPEED_MED: FAN_MEDIUM,
    OperationMode.FAN_SPEED_HIGH: FAN_HIGH,
}

FAN_HASS_TO_ELECTRA = {
    FAN_AUTO: OperationMode.FAN_SPEED_AUTO,
    FAN_LOW: OperationMode.FAN_SPEED_LOW,
    FAN_MEDIUM: OperationMode.FAN_SPEED_MED,
    FAN_HIGH: OperationMode.FAN_SPEED_HIGH,
}

HVAC_MODE_ELECTRA_TO_HASS = {
    OperationMode.MODE_COOL: HVACMode.COOL,
    OperationMode.MODE_HEAT: HVACMode.HEAT,
    OperationMode.MODE_FAN: HVACMode.FAN_ONLY,
    OperationMode.MODE_DRY: HVACMode.DRY,
    OperationMode.MODE_AUTO: HVACMode.AUTO,
}

HVAC_MODE_HASS_TO_ELECTRA = {
    HVACMode.COOL: OperationMode.MODE_COOL,
    HVACMode.HEAT: OperationMode.MODE_HEAT,
    HVACMode.FAN_ONLY: OperationMode.MODE_FAN,
    HVACMode.DRY: OperationMode.MODE_DRY,
    HVACMode.AUTO: OperationMode.MODE_AUTO,
}

ELECTRA_FAN_MODES = [FAN_AUTO, FAN_HIGH, FAN_MEDIUM, FAN_LOW]
ELECTRA_MODES = [
    HVACMode.OFF,
    HVACMode.HEAT,
    HVACMode.COOL,
    HVACMode.DRY,
    HVACMode.FAN_ONLY,
    HVACMode.AUTO,
]

# The mode the unit will resume to, exposed while it is off.
ATTR_LAST_MODE = "last_mode"


@dataclass
class ElectraRestoreData(ExtraStoredData):
    """The mode the AC was last running in, kept across restarts."""

    last_mode: HVACMode

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return {ATTR_LAST_MODE: self.last_mode}


_LOGGER = logging.getLogger(__name__)

# Coordinator is used to centralize the data updates
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ElectraSmartConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add Electra AC devices."""
    coordinator = entry.runtime_data

    _LOGGER.debug("Discovered %i Electra devices", len(coordinator.api.devices))
    async_add_entities(
        ElectraClimateEntity(coordinator, device) for device in coordinator.api.devices
    )


class ElectraClimateEntity(ElectraEntity, ClimateEntity, RestoreEntity):
    """Define an Electra climate."""

    _attr_fan_modes = ELECTRA_FAN_MODES
    _attr_target_temperature_step = 1
    _attr_max_temp = MAX_TEMP
    _attr_min_temp = MIN_TEMP
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = ELECTRA_MODES
    _attr_name = None

    def __init__(
        self, coordinator: ElectraSmartCoordinator, device: ElectraAirConditioner
    ) -> None:
        """Initialize Electra climate entity."""
        super().__init__(coordinator, device)
        self._attr_unique_id = device.mac
        self._attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.PRESET_MODE
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.TURN_ON
        )

        swing_modes: list = []
        if Feature.V_SWING in device.features:
            swing_modes.append(SWING_VERTICAL)
        if Feature.H_SWING in device.features:
            swing_modes.append(SWING_HORIZONTAL)

        if all(elem in [SWING_HORIZONTAL, SWING_VERTICAL] for elem in swing_modes):
            swing_modes.append(SWING_BOTH)
        if swing_modes:
            swing_modes.append(SWING_OFF)
            self._attr_swing_modes = swing_modes
            self._attr_supported_features |= ClimateEntityFeature.SWING_MODE

        self._update_preset_modes()

        self._was_available = True

        _LOGGER.debug("Added %s Electra AC device", device.name)

    @override
    async def async_added_to_hass(self) -> None:
        """Set the state from the telemetry fetched during setup.

        A legacy unit reports the mode it was last running in only while it is
        running, so the mode this entity last saw is restored and kept until the
        unit runs again.
        """
        await super().async_added_to_hass()
        await self._async_restore_last_mode()
        self._update_device_attrs()

    async def _async_restore_last_mode(self) -> None:
        """Seed the remembered mode from the stored state.

        Setup fetches telemetry before the entity is added, so a mode the unit
        has already reported is kept: the stored one is at best as fresh, and a
        turn-on must not use a mode older than the one the unit is reporting.
        """
        if self._device.current_mode is not None:
            return

        if (extra := await self.async_get_last_extra_data()) is None:
            return

        last_mode: Any = extra.as_dict().get(ATTR_LAST_MODE)
        if last_mode in HVAC_MODE_HASS_TO_ELECTRA:
            self._device.current_mode = HVAC_MODE_HASS_TO_ELECTRA[last_mode]

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle a telemetry update from the coordinator."""
        if not self.available:
            # show the warning once upon state change
            if self._was_available:
                _LOGGER.warning(
                    "Electra AC %s (%s) is not available, check"
                    " its status in the Electra Smart mobile app",
                    self.entity_id,
                    self._device.mac,
                )
                self._was_available = False
        else:
            if not self._was_available:
                _LOGGER.debug(
                    "%s (%s) is now available",
                    self.entity_id,
                    self._device.mac,
                )
                self._was_available = True

            _LOGGER.debug(
                "%s (%s) state updated: %s",
                self.entity_id,
                self._device.mac,
                self._device.__dict__,
            )

        if self.coordinator.last_refresh_confirmed(self._device.mac):
            # The library keeps the state a command set on the device before
            # the cloud confirms it, so only a refresh that fetched this AC
            # may be published: a paused or failed poll leaves the device
            # carrying the state of a command that was never confirmed.
            self._update_device_attrs()

        super()._handle_coordinator_update()

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set AC fan mode."""
        mode = FAN_HASS_TO_ELECTRA[fan_mode]

        def _set_fan_mode() -> Callable[[], None]:
            """Change the fan speed and return the way back."""
            previous = self._device.get_fan_speed()
            self._device.set_fan_speed(mode)
            return lambda: self._device.set_fan_speed(previous)

        await self._async_operate_electra_ac(_set_fan_mode)

    @override
    async def async_turn_on(self) -> None:
        """Turn on, keeping the mode the AC was last running in."""

        def _turn_on() -> Callable[[], None]:
            """Turn the unit on and return the way back."""
            was_on = self._device.is_on()
            previous_mode = self._device.get_mode()
            if not self._device.turn_on():
                # The unit reports no previous mode to restore, so fall back to
                # cooling rather than leaving the AC off.
                self._device.set_mode(HVAC_MODE_HASS_TO_ELECTRA[HVACMode.COOL])

            def _restore() -> None:
                self._device.set_mode(previous_mode)
                if not was_on:
                    self._device.turn_off()

            return _restore

        await self._async_operate_electra_ac(_turn_on)

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set hvac mode."""

        def _set_hvac_mode() -> Callable[[], None]:
            """Change the mode and return the way back."""
            was_on = self._device.is_on()
            previous_mode = self._device.get_mode()
            if hvac_mode == HVACMode.OFF:
                self._device.turn_off()
            else:
                self._device.set_mode(HVAC_MODE_HASS_TO_ELECTRA[hvac_mode])
                self._device.turn_on()

            def _restore() -> None:
                self._device.set_mode(previous_mode)
                if was_on:
                    self._device.turn_on()
                else:
                    self._device.turn_off()

            return _restore

        await self._async_operate_electra_ac(_set_hvac_mode)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature.

        The climate service schema requires one of the temperature attributes
        and this entity only supports a target temperature, so the value is
        always there.
        """
        temperature = int(kwargs[ClimateServiceArgument.TEMPERATURE])

        def _set_temperature() -> Callable[[], None]:
            """Change the target and return the way back."""
            previous = self._device.get_temperature()
            self._device.set_temperature(temperature)
            return lambda: self._device.set_temperature(previous)

        await self._async_operate_electra_ac(_set_temperature)

    def _update_preset_modes(self) -> None:
        """Offer Shabat only for a unit that reports the flag.

        A unit reports the flag on every poll once it reports it at all, so the
        offered list is rebuilt from the telemetry instead of being fixed at
        setup: a unit that starts reporting the flag later offers the preset
        without a reload, and one that stops reporting it loses the preset with
        the state it belongs to.
        """
        self._attr_preset_modes = [PRESET_NONE]
        if self._device.get_shabat_mode() is not None:
            self._attr_preset_modes.append(PRESET_SHABAT)

    def _update_device_attrs(self) -> None:
        self._attr_fan_mode = FAN_ELECTRA_TO_HASS[self._device.get_fan_speed()]
        self._attr_native_current_temperature = self._device.get_sensor_temperature()
        self._attr_native_target_temperature = self._device.get_temperature()

        self._attr_hvac_mode = (
            HVACMode.OFF
            if not self._device.is_on()
            else HVAC_MODE_ELECTRA_TO_HASS[self._device.get_mode()]
        )

        if self._device.is_horizontal_swing() and self._device.is_vertical_swing():
            self._attr_swing_mode = SWING_BOTH
        elif self._device.is_horizontal_swing():
            self._attr_swing_mode = SWING_HORIZONTAL
        elif self._device.is_vertical_swing():
            self._attr_swing_mode = SWING_VERTICAL
        else:
            self._attr_swing_mode = SWING_OFF

        self._attr_preset_mode = (
            PRESET_SHABAT if self._device.get_shabat_mode() else PRESET_NONE
        )
        self._update_preset_modes()

        # ``hvac_mode`` is ``off`` while the unit is off, which hides the mode
        # it will turn back on to. That mode is not in the cloud payload once
        # the unit is off and idle, so report the one the entity last saw, and
        # nothing until one has been seen.
        last_mode = self._device.get_last_mode()
        self._attr_extra_state_attributes = (
            {ATTR_LAST_MODE: HVAC_MODE_ELECTRA_TO_HASS[last_mode]}
            if last_mode is not None
            else {}
        )

    @property
    @override
    def extra_restore_state_data(self) -> ElectraRestoreData | None:
        """Store the mode the unit will resume to.

        Its published state is not enough to restore from: ``last_mode`` is a
        state attribute, and Home Assistant drops state attributes while the
        entity is unavailable, which is exactly when the unit is off and idle.
        """
        if (last_mode := self._device.get_last_mode()) is None:
            return None

        return ElectraRestoreData(HVAC_MODE_ELECTRA_TO_HASS[last_mode])

    @override
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set AC swing mdde."""

        def _set_swing() -> Callable[[], None]:
            """Change the swings and return the way back."""
            was_horizontal = self._device.is_horizontal_swing()
            was_vertical = self._device.is_vertical_swing()
            if swing_mode == SWING_BOTH:
                self._device.set_horizontal_swing(True)
                self._device.set_vertical_swing(True)

            elif swing_mode == SWING_VERTICAL:
                self._device.set_horizontal_swing(False)
                self._device.set_vertical_swing(True)

            elif swing_mode == SWING_HORIZONTAL:
                self._device.set_horizontal_swing(True)
                self._device.set_vertical_swing(False)
            else:
                self._device.set_horizontal_swing(False)
                self._device.set_vertical_swing(False)

            def _restore() -> None:
                self._device.set_horizontal_swing(was_horizontal)
                self._device.set_vertical_swing(was_vertical)

            return _restore

        await self._async_operate_electra_ac(_set_swing)

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set Preset mode.

        The support the unit reports is re-checked in turn, under the lock: a
        call that waited for another command may outlive the telemetry that
        offered it, and ``PRESET_NONE`` is on offer for every unit, so writing
        the flag on one that does not report it would make it look like the
        unit does.
        """
        async with self.coordinator.command_lock(self._device.mac):
            reported = self._device.get_shabat_mode()
            if reported is None:
                if preset_mode == PRESET_SHABAT:
                    raise ServiceValidationError(
                        f"{self.entity_id} does not report the Shabat flag"
                    )
                # ``PRESET_NONE`` is on offer for every unit, and clearing a
                # preset the unit does not report has nothing to write.
                return

            self._device.set_shabat_mode(preset_mode == PRESET_SHABAT)
            try:
                await self.async_send_operation_state()
            except HomeAssistantError, asyncio.CancelledError:
                self._device.set_shabat_mode(reported)
                self._update_device_attrs()
                self._async_write_ha_state()
                raise

        self._update_device_attrs()
        self._async_write_ha_state()

    async def _async_operate_electra_ac(
        self, mutate: Callable[[], Callable[[], None]]
    ) -> None:
        """Apply a change to the AC and send it, as one operation.

        ``mutate`` changes the device and returns the way back. Both run inside
        the command lock of the AC, so the value it captures is the one the
        device carried when this command's turn came, and not a value another
        command had left on it. A write the cloud refuses or that is cancelled
        puts the device back and republishes what the device then carries,
        because the device is shared with the other platforms, which send the
        whole operation state again and would otherwise apply a change that
        never landed.
        """
        async with self.coordinator.command_lock(self._device.mac):
            restore = mutate()
            try:
                await self.async_send_operation_state()
            except HomeAssistantError, asyncio.CancelledError:
                restore()
                self._update_device_attrs()
                self._async_write_ha_state()
                raise

        self._update_device_attrs()
        self._async_write_ha_state()
