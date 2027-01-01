"""Support for the Electra climate."""

from dataclasses import dataclass
import logging
from typing import Any, override

from electrasmart.api import ElectraApiError, WriteOutcome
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

from .const import DOMAIN, PRESET_NONE, PRESET_SHABAT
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
# The Shabat capability the unit has reported, kept so a restart whose telemetry
# omits the flag does not take the preset away.
ATTR_SHABAT = "shabat"


@dataclass
class ElectraRestoreData(ExtraStoredData):
    """What the entity keeps across a restart.

    The mode the unit will resume to, and the Shabat capability it has reported
    - a unit does not lose the flag it reported, so it is restored rather than
    learned again from one poll.
    """

    last_mode: HVACMode | None = None
    shabat: bool = False

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return {
            ATTR_LAST_MODE: self.last_mode,
            ATTR_SHABAT: self.shabat,
        }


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

        # Seeded from the setup telemetry: adding the preset later touches the
        # entity registry, so it is offered from the start when the unit has
        # already reported it and never offered to a unit that cannot report it.
        self._shabat_reported = device.get_shabat_mode() is not None
        self._attr_preset_modes = (
            [PRESET_NONE, PRESET_SHABAT] if self._shabat_reported else [PRESET_NONE]
        )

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
        """Seed the remembered mode and the Shabat flag from the stored state.

        Setup fetches telemetry before the entity is added, so a mode the unit
        has already reported is kept: the stored one is at best as fresh, and a
        turn-on must not use a mode older than the one the unit is reporting.
        The flag is restored too, because the unit does not lose it and a poll
        that omits it would otherwise take the preset away.
        """
        extra = await self.async_get_last_extra_data()
        stored: dict[str, Any] = extra.as_dict() if extra is not None else {}

        if stored.get(ATTR_SHABAT) is True:
            self._shabat_reported = True

        if self._device.current_mode is not None:
            return

        last_mode: Any = stored.get(ATTR_LAST_MODE)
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
        self._device.set_fan_speed(mode)
        await self._async_operate_electra_ac()

    @override
    async def async_turn_on(self) -> None:
        """Turn on, keeping the mode the AC was last running in."""
        if not self._device.turn_on():
            # The unit reports no previous mode to restore, so fall back to
            # cooling rather than leaving the AC off.
            self._device.set_mode(HVAC_MODE_HASS_TO_ELECTRA[HVACMode.COOL])

        await self._async_operate_electra_ac()

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set hvac mode."""

        if hvac_mode == HVACMode.OFF:
            self._device.turn_off()
        else:
            self._device.set_mode(HVAC_MODE_HASS_TO_ELECTRA[hvac_mode])
            self._device.turn_on()

        await self._async_operate_electra_ac()

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature.

        The climate service schema requires one of the temperature attributes
        and this entity only supports a target temperature, so the value is
        always there.
        """
        self._device.set_temperature(int(kwargs[ClimateServiceArgument.TEMPERATURE]))
        await self._async_operate_electra_ac()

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

        if self._device.get_shabat_mode() is not None:
            # Once reported - by the unit or by a restore - the flag stays
            # offered: a poll that omits it is telemetry, not a capability lost.
            self._shabat_reported = True

        self._attr_preset_modes = (
            [PRESET_NONE, PRESET_SHABAT] if self._shabat_reported else [PRESET_NONE]
        )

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
        """Store the mode the unit will resume to and the flag it reported.

        Its published state is not enough to restore from: ``last_mode`` is a
        state attribute, and Home Assistant drops state attributes while the
        entity is unavailable, which is exactly when the unit is off and idle.
        """
        last_mode = self._device.get_last_mode()
        if last_mode is None and not self._shabat_reported:
            return None

        return ElectraRestoreData(
            HVAC_MODE_ELECTRA_TO_HASS[last_mode] if last_mode is not None else None,
            self._shabat_reported,
        )

    @override
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set AC swing mdde."""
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

        await self._async_operate_electra_ac()

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set Preset mode."""
        if preset_mode == PRESET_SHABAT and self._device.get_shabat_mode() is None:
            # The flag was reported at some point, which is why the preset is
            # offered, but the device no longer carries it: there is no Shabat
            # to switch, so the request is refused instead of being written
            # into a state that does not carry the flag.
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="shabat_unsupported",
                translation_placeholders={"name": self._device.name},
            )

        if preset_mode == PRESET_SHABAT:
            self._device.set_shabat_mode(True)
        else:
            self._device.set_shabat_mode(False)

        await self._async_operate_electra_ac()

    async def _async_operate_electra_ac(self) -> None:
        """Send HVAC parameters to API."""

        try:
            result = await self.coordinator.api.set_state(self._device)
        except ElectraApiError as exp:
            raise HomeAssistantError(
                f"Error communicating with Electra API: {exp}"
            ) from exp

        if result.outcome is not WriteOutcome.ACCEPTED:
            self._async_write_ha_state()
            raise HomeAssistantError(
                f"Failed to update {self.entity_id}, error: {result.response}"
            )

        # The API keeps serving the previous state for a few seconds, so the
        # polls of this device are skipped until it catches up.
        self.coordinator.async_command_sent(self._device.mac)
        self._update_device_attrs()
        self._async_write_ha_state()
