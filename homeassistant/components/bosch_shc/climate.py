"""Platform for climate integration."""

from typing import TYPE_CHECKING, Any, override

from boschshcpy import (
    HeatingCircuitService,
    RoomClimateControlService,
    SHCClimateControl,
    SHCHeatingCircuit,
)

from homeassistant.components.climate import (
    PRESET_BOOST,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import BoschConfigEntry
from .const import DOMAIN
from .entity import SHCEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BoschConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the SHC climate platform."""
    session = config_entry.runtime_data

    shc_info = session.information
    if TYPE_CHECKING:
        assert shc_info is not None and shc_info.unique_id is not None

    entities: list[ClimateControl | HeatingCircuit] = [
        ClimateControl(
            hass=hass,
            device=device,
            parent_id=shc_info.unique_id,
            entry_id=config_entry.entry_id,
            room_name=session.room(device.room_id).name,
        )
        for device in session.device_helper.climate_controls
    ]
    entities.extend(
        HeatingCircuit(
            hass=hass,
            device=device,
            parent_id=shc_info.unique_id,
            entry_id=config_entry.entry_id,
        )
        for device in session.device_helper.heating_circuits
    )
    async_add_entities(entities)


class ClimateControl(SHCEntity, ClimateEntity):
    """Representation of a SHC room climate control."""

    _attr_name = None
    _attr_max_temp = 30.0
    _attr_min_temp = 5.0
    _attr_target_temperature_step = 0.5
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _device: SHCClimateControl

    def __init__(
        self,
        hass: HomeAssistant,
        device: SHCClimateControl,
        parent_id: str,
        entry_id: str,
        room_name: str,
    ) -> None:
        """Initialize the room climate control."""
        super().__init__(
            hass=hass, device=device, parent_id=parent_id, entry_id=entry_id
        )
        if TYPE_CHECKING:
            assert self._attr_device_info is not None
        self._attr_device_info.name = room_name
        # Capabilities are fixed by the installation, so evaluate them once.
        hvac_modes = [HVACMode.AUTO, HVACMode.HEAT]
        if device.supports_cooling:
            hvac_modes.append(HVACMode.COOL)
        hvac_modes.append(HVACMode.OFF)
        self._attr_hvac_modes = hvac_modes
        features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.TURN_ON
        )
        presets = []
        if device.supports_boost_mode:
            presets.append(PRESET_BOOST)
        if device.supports_eco:
            presets.append(PRESET_ECO)
        if presets:
            self._attr_preset_modes = [PRESET_NONE, *presets]
            features |= ClimateEntityFeature.PRESET_MODE
        self._attr_supported_features = features

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._device.temperature

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        return self._device.setpoint_temperature

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return the current HVAC mode."""
        if self._device.summer_mode:
            return HVACMode.OFF
        if self._device.supports_cooling and self._device.cooling_mode:
            return HVACMode.COOL
        if (
            self._device.operation_mode
            is RoomClimateControlService.OperationMode.AUTOMATIC
        ):
            return HVACMode.AUTO
        return HVACMode.HEAT

    @property
    @override
    def hvac_action(self) -> HVACAction:
        """Return the current HVAC action."""
        hvac_mode = self.hvac_mode
        if hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if not self._device.has_demand:
            return HVACAction.IDLE
        return HVACAction.COOLING if hvac_mode == HVACMode.COOL else HVACAction.HEATING

    @property
    @override
    def preset_mode(self) -> str | None:
        """Return the active override preset."""
        if self._device.supports_boost_mode and self._device.boost_mode:
            return PRESET_BOOST
        if self._device.supports_eco and self._device.low:
            return PRESET_ECO
        return PRESET_NONE

    @override
    def set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature."""
        if (hvac_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)) is not None:
            if hvac_mode not in self.hvac_modes:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unsupported_hvac_mode",
                    translation_placeholders={"hvac_mode": hvac_mode},
                )
            self.set_hvac_mode(hvac_mode)
            if hvac_mode == HVACMode.OFF:
                return
        elif self.hvac_mode == HVACMode.OFF:
            return

        # The SHC rejects setpoint writes while the room is in eco.
        if self._device.low:
            self._device.low = False
        self._device.setpoint_temperature = kwargs[ClimateServiceArgument.TEMPERATURE]

    @override
    def set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        if self._device.low:
            self._device.low = False

        # Heating, cooling and off are one atomic write, as in the Bosch app.
        if hvac_mode == HVACMode.OFF:
            self._device.set_hvac_control_mode("OFF")
            return
        if hvac_mode == HVACMode.COOL:
            self._device.set_hvac_control_mode("COOLING")
            return

        self._device.set_hvac_control_mode("HEATING")
        self._device.operation_mode = (
            RoomClimateControlService.OperationMode.AUTOMATIC
            if hvac_mode == HVACMode.AUTO
            else RoomClimateControlService.OperationMode.MANUAL
        )

    @override
    def set_preset_mode(self, preset_mode: str) -> None:
        """Set the override preset."""
        if self._device.supports_boost_mode and self._device.boost_mode:
            self._device.boost_mode = False
        if self._device.supports_eco and self._device.low:
            self._device.low = False

        if preset_mode == PRESET_BOOST:
            self._device.boost_mode = True
        elif preset_mode == PRESET_ECO:
            self._device.low = True

    @override
    def turn_on(self) -> None:
        """Turn the climate device on, resuming its previous operation mode."""
        if self.hvac_mode != HVACMode.OFF:
            return
        if self._device.low:
            self._device.low = False
        # Off only changes the control mode, so writing it back keeps the
        # operation mode (automatic or manual) the room had before.
        self._device.set_hvac_control_mode(
            "COOLING"
            if self._device.supports_cooling and self._device.cooling_mode
            else "HEATING"
        )

    @override
    def turn_off(self) -> None:
        """Turn the climate device off."""
        self.set_hvac_mode(HVACMode.OFF)


class HeatingCircuit(SHCEntity, ClimateEntity):
    """Representation of a SHC heating circuit."""

    _attr_name = None
    _attr_target_temperature_step = 0.5
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.AUTO, HVACMode.HEAT]
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _device: SHCHeatingCircuit

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum settable temperature."""
        if (temperature_range := self._device.setpoint_temperature_range) is None:
            return 5.0
        return temperature_range[0]

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum settable temperature."""
        if (temperature_range := self._device.setpoint_temperature_range) is None:
            return 30.0
        return temperature_range[1]

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        return self._device.setpoint_temperature

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return the current HVAC mode."""
        if self._device.operation_mode is HeatingCircuitService.OperationMode.AUTOMATIC:
            return HVACMode.AUTO
        return HVACMode.HEAT

    @property
    @override
    def hvac_action(self) -> HVACAction:
        """Return the current HVAC action."""
        return HVACAction.HEATING if self._device.on else HVACAction.IDLE

    @override
    def set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature."""
        if (hvac_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)) is not None:
            if hvac_mode not in self.hvac_modes:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unsupported_hvac_mode",
                    translation_placeholders={"hvac_mode": hvac_mode},
                )
            self.set_hvac_mode(hvac_mode)
        self._device.setpoint_temperature = kwargs[ClimateServiceArgument.TEMPERATURE]

    @override
    def set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        self._device.operation_mode = (
            HeatingCircuitService.OperationMode.AUTOMATIC
            if hvac_mode == HVACMode.AUTO
            else HeatingCircuitService.OperationMode.MANUAL
        )
