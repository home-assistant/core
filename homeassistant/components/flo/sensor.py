"""Support for Flo Water Monitor sensors."""

from datetime import datetime
from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import FloConfigEntry
from .entity import FloEntity


def _aware_event_time(value: object) -> datetime | None:
    """Return a timezone-aware event time, or None when it cannot be used."""
    if not isinstance(value, str):
        return None
    try:
        parsed = dt_util.parse_datetime(value)
    except ValueError:
        return None
    if parsed is None or parsed.tzinfo is None:
        return None
    return parsed


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: FloConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Flo sensors from config entry."""
    devices = config_entry.runtime_data.devices
    entities = []
    for device in devices:
        if device.device_type == "puck_oem":
            entities.extend(
                [
                    FloTemperatureSensor(device, False),
                    FloHumiditySensor(device),
                    FloBatterySensor(device),
                ]
            )
        else:
            entities.extend(
                [
                    FloDailyUsageSensor(device),
                    FloLastEventUsageSensor(device),
                    FloLastEventFixtureSensor(device),
                    FloLastEventDurationSensor(device),
                    FloLastEventStartSensor(device),
                    FloLastEventEndSensor(device),
                    FloSystemModeSensor(device),
                    FloCurrentFlowRateSensor(device),
                    FloTemperatureSensor(device, True),
                    FloPressureSensor(device),
                ]
            )
    async_add_entities(entities)


class FloDailyUsageSensor(FloEntity, SensorEntity):
    """Monitors the daily water usage."""

    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class: SensorStateClass = SensorStateClass.TOTAL_INCREASING
    _attr_device_class = SensorDeviceClass.WATER
    _attr_translation_key = "daily_consumption"

    def __init__(self, device) -> None:
        """Initialize the daily water usage sensor."""
        super().__init__("daily_consumption", device)

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current daily usage."""
        if self._device.consumption_today is None:
            return None
        return round(self._device.consumption_today, 1)


class FloLastEventUsageSensor(FloEntity, SensorEntity):
    """Monitors the most recent Flo Detect water-flow event."""

    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class: SensorStateClass = SensorStateClass.MEASUREMENT
    _attr_translation_key = "last_event_usage"

    def __init__(self, device) -> None:
        """Initialize the last event usage sensor."""
        super().__init__("last_event_usage", device)

    @property
    @override
    def native_value(self) -> float | None:
        """Return gallons consumed in the last water-flow event."""
        event = self._device.last_water_event
        if event is None or event.get("totalGal") is None:
            return None
        return float(event["totalGal"])


class FloLastEventFixtureSensor(FloEntity, SensorEntity):
    """Monitors the fixture type of the most recent Flo Detect event."""

    _attr_translation_key = "last_event_fixture"

    def __init__(self, device) -> None:
        """Initialize the last event fixture sensor."""
        super().__init__("last_event_fixture", device)

    @property
    @override
    def native_value(self) -> str | None:
        """Return the fixture type of the last water-flow event."""
        event = self._device.last_water_event
        if event is None:
            return None
        predicted = event.get("predicted") or {}
        return predicted.get("displayText")


class FloLastEventDurationSensor(FloEntity, SensorEntity):
    """Monitors the duration of the most recent Flo Detect event."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class: SensorStateClass = SensorStateClass.MEASUREMENT
    _attr_translation_key = "last_event_duration"

    def __init__(self, device) -> None:
        """Initialize the last event duration sensor."""
        super().__init__("last_event_duration", device)

    @property
    @override
    def native_value(self) -> float | None:
        """Return the duration of the last water-flow event."""
        event = self._device.last_water_event
        if event is None or event.get("duration") is None:
            return None
        return event["duration"]


class FloLastEventStartSensor(FloEntity, SensorEntity):
    """Monitors the start time of the most recent Flo Detect event."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "last_event_start"

    def __init__(self, device) -> None:
        """Initialize the last event start sensor."""
        super().__init__("last_event_start", device)

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return the start time of the last water-flow event."""
        event = self._device.last_water_event
        if event is None:
            return None
        return _aware_event_time(event.get("startAt"))


class FloLastEventEndSensor(FloEntity, SensorEntity):
    """Monitors the end time of the most recent Flo Detect event."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "last_event_end"

    def __init__(self, device) -> None:
        """Initialize the last event end sensor."""
        super().__init__("last_event_end", device)

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return the end time of the last water-flow event."""
        event = self._device.last_water_event
        if event is None:
            return None
        return _aware_event_time(event.get("endAt"))


class FloSystemModeSensor(FloEntity, SensorEntity):
    """Monitors the current Flo system mode."""

    _attr_translation_key = "current_system_mode"

    def __init__(self, device) -> None:
        """Initialize the system mode sensor."""
        super().__init__("current_system_mode", device)

    @property
    @override
    def native_value(self) -> str | None:
        """Return the current system mode."""
        if not self._device.current_system_mode:
            return None
        return self._device.current_system_mode


class FloCurrentFlowRateSensor(FloEntity, SensorEntity):
    """Monitors the current water flow rate."""

    _attr_native_unit_of_measurement = UnitOfVolumeFlowRate.GALLONS_PER_MINUTE
    _attr_state_class: SensorStateClass = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.VOLUME_FLOW_RATE
    _attr_translation_key = "current_flow_rate"

    def __init__(self, device) -> None:
        """Initialize the flow rate sensor."""
        super().__init__("current_flow_rate", device)

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current flow rate."""
        if self._device.current_flow_rate is None:
            return None
        return round(self._device.current_flow_rate, 1)


class FloTemperatureSensor(FloEntity, SensorEntity):
    """Monitors the temperature."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
    _attr_state_class: SensorStateClass = SensorStateClass.MEASUREMENT

    def __init__(self, device, is_water) -> None:
        """Initialize the temperature sensor."""
        super().__init__("temperature", device)
        if is_water:
            self._attr_translation_key = "water_temperature"

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current temperature."""
        if self._device.temperature is None:
            return None
        return round(self._device.temperature, 1)


class FloHumiditySensor(FloEntity, SensorEntity):
    """Monitors the humidity."""

    _attr_device_class = SensorDeviceClass.HUMIDITY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class: SensorStateClass = SensorStateClass.MEASUREMENT

    def __init__(self, device) -> None:
        """Initialize the humidity sensor."""
        super().__init__("humidity", device)

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current humidity."""
        if self._device.humidity is None:
            return None
        return round(self._device.humidity, 1)


class FloPressureSensor(FloEntity, SensorEntity):
    """Monitors the water pressure."""

    _attr_device_class = SensorDeviceClass.PRESSURE
    _attr_native_unit_of_measurement = UnitOfPressure.PSI
    _attr_state_class: SensorStateClass = SensorStateClass.MEASUREMENT
    _attr_translation_key = "water_pressure"

    def __init__(self, device) -> None:
        """Initialize the pressure sensor."""
        super().__init__("water_pressure", device)

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current water pressure."""
        if self._device.current_psi is None:
            return None
        return round(self._device.current_psi, 1)


class FloBatterySensor(FloEntity, SensorEntity):
    """Monitors the battery level for battery-powered leak detectors."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class: SensorStateClass = SensorStateClass.MEASUREMENT

    def __init__(self, device) -> None:
        """Initialize the battery sensor."""
        super().__init__("battery", device)

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current battery level."""
        return self._device.battery_level
