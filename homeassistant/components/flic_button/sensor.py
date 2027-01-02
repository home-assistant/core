"""Sensors for Flic buttons."""

from itertools import pairwise
import logging
from math import isfinite
from typing import override

from pyflic_ble import DeviceType, FlicState

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_last_service_info,
    async_register_advertisement_callback,
    async_track_unavailable,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfElectricPotential,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import FlicButtonConfigEntry, FlicButtonData
from .entity import FlicButtonEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

# A button that wakes up advertises several times a second
SIGNAL_STRENGTH_COOLDOWN = 10

BATTERY_VOLTAGE = SensorEntityDescription(
    key="battery_voltage",
    translation_key="battery_voltage",
    device_class=SensorDeviceClass.VOLTAGE,
    native_unit_of_measurement=UnitOfElectricPotential.VOLT,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
    suggested_display_precision=2,
)
BATTERY_LEVEL = SensorEntityDescription(
    key="battery_level",
    device_class=SensorDeviceClass.BATTERY,
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
    suggested_display_precision=0,
)
SIGNAL_STRENGTH = SensorEntityDescription(
    key="signal_strength",
    device_class=SensorDeviceClass.SIGNAL_STRENGTH,
    native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
)

# Estimated Flic 2 capacity from Shortcut Labs' Android SDK BatteryLevel.java.
# https://github.com/50ButtonsEach/flic2lib-android/blob/master/
# flic2lib-android/src/main/java/io/flic/flic2libandroid/BatteryLevel.java
_BATTERY_CURVE = ((2100, 0), (2440, 6), (2740, 18), (2900, 42), (3000, 100))


def _estimate_battery_percentage(voltage: float | None) -> int | None:
    """Apply the manufacturer's Flic 2 voltage-to-capacity estimate."""
    if voltage is None or not isfinite(voltage):
        return None
    millivolts = int(voltage * 1000)
    if millivolts <= _BATTERY_CURVE[0][0]:
        return 0
    for (low_mv, low_pct), (high_mv, high_pct) in pairwise(_BATTERY_CURVE):
        if millivolts < high_mv:
            return low_pct + (millivolts - low_mv) * (high_pct - low_pct) // (
                high_mv - low_mv
            )
    return 100


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FlicButtonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Flic sensors."""
    data = entry.runtime_data
    entities: list[FlicSensor] = [
        FlicBatterySensor(data, BATTERY_VOLTAGE),
        FlicSignalStrengthSensor(data, SIGNAL_STRENGTH),
    ]
    if data.client.device_type is DeviceType.FLIC2:
        entities.append(FlicBatteryLevelSensor(data, BATTERY_LEVEL))
    async_add_entities(entities)


class FlicSensor(FlicButtonEntity, SensorEntity):
    """Base class for Flic sensors."""

    def __init__(
        self, data: FlicButtonData, description: SensorEntityDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(data)
        self.entity_description = description
        self._attr_unique_id = f"{self._client.address}-{description.key}"


class FlicBatterySensor(FlicSensor):
    """Battery voltage last read by the existing connection lifecycle."""

    @property
    @override
    def native_value(self) -> float | None:
        """Return the last known voltage without querying the device."""
        voltage = self._client.state.battery_voltage
        return voltage if voltage is not None and isfinite(voltage) else None


class FlicBatteryLevelSensor(FlicBatterySensor):
    """Estimated Flic 2 battery capacity."""

    @property
    @override
    def native_value(self) -> int | None:
        """Return the estimated remaining capacity."""
        return _estimate_battery_percentage(self._client.state.battery_voltage)


class FlicSignalStrengthSensor(FlicSensor):
    """Signal strength of the last advertisement received from the button.

    A button normally stops advertising once it is connected, so while connected
    this is the signal strength it last advertised with.
    """

    _advertising = False
    _debouncer: Debouncer[None]

    @property
    @override
    def available(self) -> bool:
        """Return if the button is connected or advertising."""
        return super().available or self._advertising

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the advertisements of the button."""
        await super().async_added_to_hass()
        address = self._client.address
        self._debouncer = Debouncer(
            self.hass,
            _LOGGER,
            cooldown=SIGNAL_STRENGTH_COOLDOWN,
            immediate=True,
            function=self.async_write_ha_state,
        )
        self.async_on_remove(self._debouncer.async_shutdown)
        if service_info := async_last_service_info(
            self.hass, address, connectable=True
        ):
            self._advertising = True
            self._attr_native_value = service_info.rssi
        self.async_on_remove(
            async_register_advertisement_callback(
                self.hass, self._handle_advertisement, address
            )
        )
        self.async_on_remove(
            async_track_unavailable(
                self.hass, self._handle_unavailable, address, connectable=True
            )
        )

    @callback
    @override
    def _handle_state_update(self, state: FlicState) -> None:
        """Only write the state when the connection changes the availability.

        The signal strength itself is written by the debouncer.
        """
        if not self._advertising:
            self.async_write_ha_state()

    @callback
    def _handle_advertisement(self, service_info: BluetoothServiceInfoBleak) -> None:
        """Update from the connectable source Home Assistant prefers.

        Every source that receives the button reports its advertisements, so
        taking all of them would make the value jump between sources.
        """
        if not service_info.connectable:
            return
        preferred = async_last_service_info(
            self.hass, self._client.address, connectable=True
        )
        if preferred is not None and service_info.source != preferred.source:
            return
        if self._advertising and service_info.rssi == self._attr_native_value:
            return
        self._advertising = True
        self._attr_native_value = service_info.rssi
        self._debouncer.async_schedule_call()

    @callback
    def _handle_unavailable(self, service_info: BluetoothServiceInfoBleak) -> None:
        """Handle the button no longer advertising."""
        self._advertising = False
        self._debouncer.async_cancel()
        self.async_write_ha_state()
