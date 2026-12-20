"""Support for climate."""

from typing import Any, override

from aioamazondevices.structures import AmazonDeviceSensor

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityDescription,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import AMAZON_TO_UNIT
from .coordinator import AmazonConfigEntry, AmazonDevicesCoordinator, alexa_api_call
from .entity import AmazonEntity

PARALLEL_UPDATES = 1

THERMOSTAT_DESCRIPTION = ClimateEntityDescription(
    key="thermostat",
    name=None,
    translation_key="thermostat",
)

AMAZON_TO_HVAC_MODE = {
    "AUTO": HVACMode.HEAT_COOL,
    "COOL": HVACMode.COOL,
    # ECO keeps a heat/cool range, so it is shown as heat/cool
    "ECO": HVACMode.HEAT_COOL,
    "HEAT": HVACMode.HEAT,
    "OFF": HVACMode.OFF,
}
HVAC_MODE_TO_AMAZON = {
    HVACMode.COOL: "COOL",
    HVACMode.HEAT: "HEAT",
    HVACMode.HEAT_COOL: "AUTO",
    HVACMode.OFF: "OFF",
}

UNIT_TO_AMAZON: dict[str, str] = {value: key for key, value in AMAZON_TO_UNIT.items()}

# the thermostat reports half degrees in Celsius
TARGET_TEMP_STEP: dict[str, float] = {
    UnitOfTemperature.CELSIUS: 0.5,
    UnitOfTemperature.FAHRENHEIT: 1.0,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AmazonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Alexa Devices climate based on a config entry."""

    coordinator = entry.runtime_data

    known_devices: set[str] = set()

    def _check_device() -> None:
        current_devices = set(coordinator.data)
        known_devices.intersection_update(current_devices)
        new_devices = current_devices - known_devices
        if new_devices:
            known_devices.update(new_devices)
            async_add_entities(
                AmazonClimateEntity(coordinator, serial_num, THERMOSTAT_DESCRIPTION)
                for serial_num in new_devices
                if "thermostatMode" in coordinator.supported_sensor_keys(serial_num)
            )

    _check_device()
    entry.async_on_unload(coordinator.async_add_listener(_check_device))


class AmazonClimateEntity(AmazonEntity, ClimateEntity):
    """Thermostat device."""

    def __init__(
        self,
        coordinator: AmazonDevicesCoordinator,
        serial_num: str,
        description: ClimateEntityDescription,
    ) -> None:
        """Initialize the thermostat."""
        super().__init__(coordinator, serial_num, description)
        thermostat = self.device.features.get("thermostat", {}).get("")
        supported_modes = thermostat.supported_modes if thermostat else {}
        self._attr_hvac_modes = list(
            dict.fromkeys(
                AMAZON_TO_HVAC_MODE[mode]
                for mode in supported_modes
                if mode in AMAZON_TO_HVAC_MODE
            )
        )
        self._base_features = ClimateEntityFeature(0)
        if HVACMode.OFF in self._attr_hvac_modes and len(self._attr_hvac_modes) > 1:
            self._base_features = (
                ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TURN_ON
            )

        # the fan mode is a generic mode feature, keyed as thermostat_fan_mode
        # by the library
        self._fan_instance: str | None = None
        self._fan_modes: dict[str, str] = {}
        for instance, feature in self.device.features.get("mode", {}).items():
            if feature.sensor_keys.get("mode") == "thermostat_fan_mode":
                self._fan_instance = instance
                self._fan_modes = {
                    slugify(name): value
                    for value, name in feature.supported_modes.items()
                }
        if self._fan_modes:
            self._base_features |= ClimateEntityFeature.FAN_MODE
            self._attr_fan_modes = list(self._fan_modes)

    @property
    @override
    def supported_features(self) -> ClimateEntityFeature:
        """Return the supported features for the current mode."""
        # a single target in heat/cool mode would not be applied by the thermostat
        if self.hvac_mode == HVACMode.HEAT_COOL:
            return self._base_features | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        return self._base_features | ClimateEntityFeature.TARGET_TEMPERATURE

    def _feature_sensor(
        self, feature_name: str, property_name: str, instance: str = ""
    ) -> AmazonDeviceSensor | None:
        """Return the sensor of a feature property, even if in error."""
        if (
            feature := self.device.features.get(feature_name, {}).get(instance)
        ) is None or (sensor_key := feature.sensor_keys.get(property_name)) is None:
            return None
        return self.coordinator.device_sensor(self._serial_num, sensor_key)

    def _sensor(
        self, feature_name: str, property_name: str, instance: str = ""
    ) -> AmazonDeviceSensor | None:
        """Return the sensor of a feature property, None if unknown."""
        if (
            sensor := self._feature_sensor(feature_name, property_name, instance)
        ) is None or sensor.error:
            return None
        return sensor

    def _sensor_value(
        self, feature_name: str, property_name: str, instance: str = ""
    ) -> Any:
        """Return the current value of a feature property, None if unknown."""
        if (sensor := self._sensor(feature_name, property_name, instance)) is None:
            return None
        return sensor.value

    def _setpoint(self, property_name: str) -> float | None:
        """Return a thermostat setpoint, None if unknown."""
        if (value := self._sensor_value("thermostat", property_name)) is None:
            return None
        return float(value)

    def _allowed_range(self, operation: str) -> tuple[float, float] | None:
        """Return the allowed heating or cooling range, None if unknown."""
        if (
            allowed := self._sensor_value(
                "thermostatConfiguration", "allowedTemperatureRange"
            )
        ) is None or (allowed_range := allowed.get(operation)) is None:
            return None
        return (
            self._to_native(allowed_range["minimum"]),
            self._to_native(allowed_range["maximum"]),
        )

    def _to_native(self, temperature: dict[str, Any]) -> float:
        """Convert an Amazon temperature to the thermostat unit."""
        return TemperatureConverter.convert(
            float(temperature["value"]),
            AMAZON_TO_UNIT[temperature["scale"]],
            self.native_temperature_unit,
        )

    @property
    @override
    def native_temperature_unit(self) -> str:
        """Return the unit of measurement used by the thermostat."""
        for feature_name, property_name in (
            ("thermostat", "targetSetpoint"),
            ("thermostat", "lowerSetpoint"),
            ("thermostat", "upperSetpoint"),
            ("temperatureSensor", "temperature"),
        ):
            if (sensor := self._sensor(feature_name, property_name)) is not None:
                return AMAZON_TO_UNIT.get(
                    sensor.scale or "", UnitOfTemperature.FAHRENHEIT
                )
        return UnitOfTemperature.FAHRENHEIT

    @property
    @override
    def target_temperature_step(self) -> float:
        """Return the supported step of target temperature."""
        # climate publishes the step as is, in the unit shown to the user
        return TARGET_TEMP_STEP[self.hass.config.units.temperature_unit]

    def _round_to_step(self, temperature: float) -> float:
        """Round a temperature to a setpoint the thermostat accepts."""
        step = TARGET_TEMP_STEP[self.native_temperature_unit]
        return round(temperature / step) * step

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return the current HVAC mode."""
        if (mode := self._sensor_value("thermostat", "thermostatMode")) is None:
            return None
        return AMAZON_TO_HVAC_MODE.get(mode)

    @property
    @override
    def hvac_action(self) -> HVACAction | None:
        """Return the current running HVAC action."""
        cooler = self._sensor_value("hvac", "coolerStage")
        heater = self._sensor_value("hvac", "primaryHeaterStage")
        fan = self._sensor_value("hvac", "fanStage")
        if cooler is None and heater is None and fan is None:
            return None
        fan_running = fan not in (None, "OFF")
        # the fan can run on its own while the thermostat is off
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.FAN if fan_running else HVACAction.OFF
        if cooler not in (None, "OFF"):
            return HVACAction.COOLING
        if heater not in (None, "OFF"):
            return HVACAction.HEATING
        if fan_running:
            return HVACAction.FAN
        return HVACAction.IDLE

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        if (value := self._sensor_value("temperatureSensor", "temperature")) is None:
            return None
        return float(value)

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        if self.hvac_mode not in (HVACMode.HEAT, HVACMode.COOL):
            return None
        return self._setpoint("targetSetpoint")

    @property
    @override
    def native_target_temperature_low(self) -> float | None:
        """Return the lower bound of the target temperature range."""
        return self._setpoint("lowerSetpoint")

    @property
    @override
    def native_target_temperature_high(self) -> float | None:
        """Return the upper bound of the target temperature range."""
        return self._setpoint("upperSetpoint")

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum settable temperature."""
        operation = "cooling" if self.hvac_mode == HVACMode.COOL else "heating"
        if (allowed_range := self._allowed_range(operation)) is None:
            return super().min_temp
        return allowed_range[0]

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum settable temperature."""
        operation = "heating" if self.hvac_mode == HVACMode.HEAT else "cooling"
        if (allowed_range := self._allowed_range(operation)) is None:
            return super().max_temp
        return allowed_range[1]

    async def _async_call_feature_operation(
        self,
        operation_name: str,
        command_payload: dict[str, Any],
        new_values: dict[str, Any],
        feature_name: str = "thermostat",
        instance: str | None = None,
        scale: str | None = None,
    ) -> None:
        """Invoke a feature operation and store the new values."""
        async with alexa_api_call(self.coordinator):
            await self.coordinator.api.call_feature_operation(
                self.device,
                feature_name,
                operation_name,
                command_payload=command_payload,
                instance=instance,
            )
        # Optimistic until Amazon pushes or a poll returns the new state, also
        # replacing a NOT_FOUND error, e.g. the target setpoint while in AUTO
        for property_name, value in new_values.items():
            if (
                sensor := self._feature_sensor(
                    feature_name, property_name, instance or ""
                )
            ) is not None:
                sensor.value = value
                # an errored setpoint has no scale, which would change the unit
                if scale is not None:
                    sensor.scale = scale
                sensor.error = False
                sensor.error_type = None
                sensor.error_msg = None
        self.async_write_ha_state()

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        mode = HVAC_MODE_TO_AMAZON[hvac_mode]
        await self._async_call_feature_operation(
            "setThermostatMode", {"thermostatMode": mode}, {"thermostatMode": mode}
        )

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the current fan mode."""
        if (
            self._fan_instance is None
            or (value := self._sensor_value("mode", "mode", self._fan_instance)) is None
        ):
            return None
        return next(
            (name for name, option in self._fan_modes.items() if option == value),
            None,
        )

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set the fan mode."""
        value = self._fan_modes[fan_mode]
        await self._async_call_feature_operation(
            "setMode",
            {"mode": value},
            {"mode": value},
            feature_name="mode",
            instance=self._fan_instance,
        )

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature or temperature range."""
        # the available setpoints depend on the mode, so it is applied first
        if (
            hvac_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)
        ) is not None and hvac_mode != self.hvac_mode:
            await self.async_set_hvac_mode(hvac_mode)
        scale = UNIT_TO_AMAZON[self.native_temperature_unit]
        if ClimateServiceArgument.TEMPERATURE in kwargs:
            target = self._round_to_step(kwargs[ClimateServiceArgument.TEMPERATURE])
            await self._async_call_feature_operation(
                "setTargetSetpoint",
                {"targetSetpoint": {"value": target, "scale": scale}},
                {"targetSetpoint": target},
                scale=scale,
            )
        if (
            ClimateServiceArgument.TARGET_TEMP_LOW in kwargs
            and ClimateServiceArgument.TARGET_TEMP_HIGH in kwargs
        ):
            low = self._round_to_step(kwargs[ClimateServiceArgument.TARGET_TEMP_LOW])
            high = self._round_to_step(kwargs[ClimateServiceArgument.TARGET_TEMP_HIGH])
            await self._async_call_feature_operation(
                "setTargetSetpoint",
                {
                    "lowerSetpoint": {"value": low, "scale": scale},
                    "upperSetpoint": {"value": high, "scale": scale},
                },
                {"lowerSetpoint": low, "upperSetpoint": high},
                scale=scale,
            )
