"""Platform for sensor integration."""

from collections.abc import Callable
from statistics import fmean
from typing import Final, cast, override

from aiobmsble import BMSSample, TSKind
from aiobmsble.plugin import BMSPackValue

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    ATTR_BATTERY_LEVEL,
    ATTR_TEMPERATURE,
    ATTR_VOLTAGE,
    MATCH_ALL,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import BTBmsConfigEntry
from .const import (
    ATTR_BALANCE_CUR,
    ATTR_BATTERY_HEALTH,
    ATTR_CELL_NUMBER,
    ATTR_CELL_VOLTAGES,
    ATTR_CURRENT,
    ATTR_CYCLE_ENRG,
    ATTR_CYCLES,
    ATTR_DELTA_VOLTAGE,
    ATTR_LQ,
    ATTR_MAX_VOLTAGE,
    ATTR_MIN_VOLTAGE,
    ATTR_POWER,
    ATTR_RSSI,
    ATTR_RUNTIME,
    ATTR_TEMP_SENSORS,
    LOGGER,
)
from .coordinator import BTBmsCoordinator

PARALLEL_UPDATES = 0


class BmsEntityDescription(SensorEntityDescription, frozen_or_thawed=True):
    """Describes BMS sensor entity."""

    attr_fn: Callable[[BMSSample], dict[str, list[int | float]]] | None = None
    optional: bool = False
    value_fn: Callable[[BMSSample], float | int | None]


def _attr_pack(data: BMSSample, key: BMSPackValue) -> dict[str, list[int | float]]:
    """Return a dictionary with the given key or an empty dict if key is not in data."""
    if not (packs := data.get("packs")):
        return {}
    dict_key = f"pack_{key!s}" + ("" if str(key).endswith("s") else "s")
    return {dict_key: [cast("int | float", p.get(key)) for p in packs]}


SENSOR_TYPES: Final[list[BmsEntityDescription]] = [
    BmsEntityDescription(
        attr_fn=lambda data: _attr_pack(data, ATTR_VOLTAGE),
        device_class=SensorDeviceClass.VOLTAGE,
        key=ATTR_VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data.get("voltage"),
    ),
    BmsEntityDescription(
        attr_fn=lambda data: _attr_pack(data, ATTR_BATTERY_LEVEL),
        device_class=SensorDeviceClass.BATTERY,
        key=ATTR_BATTERY_LEVEL,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.get("battery_level"),
    ),
    BmsEntityDescription(
        key=ATTR_BATTERY_HEALTH,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key=ATTR_BATTERY_HEALTH,
        optional=True,
        value_fn=lambda data: data.get("battery_health"),
    ),
    BmsEntityDescription(
        attr_fn=lambda data: (
            {ATTR_TEMP_SENSORS: [t.value for t in data.get("temperature", [])]}
        ),
        device_class=SensorDeviceClass.TEMPERATURE,
        key=ATTR_TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: (
            fmean(
                s.value for s in ([t for t in temps if t.kind == TSKind.CELL] or temps)
            )
            if (temps := data.get("temperature"))
            else None
        ),
    ),
    BmsEntityDescription(
        attr_fn=lambda data: (
            (
                {ATTR_BALANCE_CUR: [data.get("balance_current", 0.0)]}
                if "balance_current" in data
                else {}
            )
            | _attr_pack(data, ATTR_CURRENT)
        ),
        device_class=SensorDeviceClass.CURRENT,
        key=ATTR_CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key=ATTR_CURRENT,
        value_fn=lambda data: data.get("current"),
    ),
    BmsEntityDescription(
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        key=ATTR_CYCLE_ENRG,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data.get("cycle_energy"),
    ),
    BmsEntityDescription(
        attr_fn=lambda data: _attr_pack(data, ATTR_CYCLES),
        key=ATTR_CYCLES,
        state_class=SensorStateClass.TOTAL_INCREASING,
        translation_key=ATTR_CYCLES,
        value_fn=lambda data: data.get("cycles"),
    ),
    BmsEntityDescription(
        device_class=SensorDeviceClass.POWER,
        key=ATTR_POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data.get("power"),
    ),
    BmsEntityDescription(
        device_class=SensorDeviceClass.DURATION,
        key=ATTR_RUNTIME,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key=ATTR_RUNTIME,
        value_fn=lambda data: data.get("runtime"),
    ),
    BmsEntityDescription(
        attr_fn=lambda data: (
            {ATTR_CELL_VOLTAGES: data.get("cell_voltages", [])}
            if ATTR_CELL_VOLTAGES in data
            else {}
        ),
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        key=ATTR_DELTA_VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        translation_key=ATTR_DELTA_VOLTAGE,
        value_fn=lambda data: data.get("delta_cell_voltage"),
    ),
    BmsEntityDescription(
        attr_fn=lambda data: (
            {ATTR_CELL_NUMBER: [cells.index(max(cells)) + 1]}
            if (cells := data.get("cell_voltages", []))
            else {}
        ),
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        key=ATTR_MAX_VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        translation_key=ATTR_MAX_VOLTAGE,
        value_fn=lambda data: (
            max(cells) if (cells := data.get("cell_voltages", [])) else None
        ),
    ),
    BmsEntityDescription(
        attr_fn=lambda data: (
            {ATTR_CELL_NUMBER: [cells.index(min(cells)) + 1]}
            if (cells := data.get("cell_voltages", []))
            else {}
        ),
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        key=ATTR_MIN_VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        translation_key=ATTR_MIN_VOLTAGE,
        value_fn=lambda data: (
            min(cells) if (cells := data.get("cell_voltages", [])) else None
        ),
    ),
    BmsEntityDescription(
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        key=ATTR_RSSI,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key=ATTR_RSSI,
        value_fn=lambda data: None,
    ),
    BmsEntityDescription(
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        key=ATTR_LQ,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key=ATTR_LQ,
        value_fn=lambda data: None,
    ),
]


async def async_setup_entry(
    _hass: HomeAssistant,
    config_entry: BTBmsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add sensors for passed config_entry in Home Assistant."""

    bms: Final = config_entry.runtime_data
    mac: Final = format_mac(config_entry.unique_id)
    entities: list[SensorEntity] = []
    for descr in SENSOR_TYPES:
        if descr.key == ATTR_RSSI:
            entities.append(RSSISensor(bms, descr, mac))
            continue
        if descr.key == ATTR_LQ:
            entities.append(LQSensor(bms, descr, mac))
            continue
        if descr.optional and descr.key not in bms.data:
            continue
        entities.append(BMSSensor(bms, descr, mac))

    async_add_entities(entities)


class BMSSensor(CoordinatorEntity[BTBmsCoordinator], SensorEntity):
    """The generic BMS sensor implementation."""

    _unrecorded_attributes: frozenset[str] = frozenset({MATCH_ALL})
    _attr_has_entity_name = True
    entity_description: BmsEntityDescription

    def __init__(
        self, bms: BTBmsCoordinator, descr: BmsEntityDescription, unique_id: str
    ) -> None:
        """Initialize the BMS sensor."""
        self._attr_unique_id = f"{unique_id}-{descr.key}"
        self._attr_device_info = bms.device_info
        self.entity_description = descr
        super().__init__(bms)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, list[int | float]] | None:
        """Return entity specific state attributes, e.g. cell voltages."""
        if self.coordinator.data and self.entity_description.attr_fn:
            return self.entity_description.attr_fn(self.coordinator.data)

        return None

    @property
    @override
    def native_value(self) -> int | float | None:
        """Return the sensor value."""
        return (
            self.entity_description.value_fn(self.coordinator.data)
            if self.coordinator.data
            else None
        )


class RSSISensor(SensorEntity):
    """The Bluetooth RSSI sensor."""

    LIMIT: Final = 127  # limit to +/- this range
    _attr_has_entity_name = True

    def __init__(
        self, bms: BTBmsCoordinator, descr: SensorEntityDescription, unique_id: str
    ) -> None:
        """Initialize the BMS sensor."""

        self._attr_unique_id = f"{unique_id}-{descr.key}"
        self._attr_device_info = bms.device_info
        self.entity_description = descr
        self._bms: Final = bms

    async def async_update(self) -> None:
        """Update RSSI sensor value."""

        self._attr_native_value = (
            max(min(self._bms.rssi, self.LIMIT), -self.LIMIT)
            if self._bms.rssi is not None
            else -self.LIMIT
        )
        self._attr_available = self._bms.rssi is not None

        LOGGER.debug("%s: RSSI value: %i dBm", self._bms.name, self._attr_native_value)


class LQSensor(SensorEntity):
    """The BMS link quality sensor."""

    _attr_has_entity_name = True
    _attr_available = True  # always available
    _attr_native_value = 0

    def __init__(
        self, bms: BTBmsCoordinator, descr: SensorEntityDescription, unique_id: str
    ) -> None:
        """Initialize the BMS link quality sensor."""

        self._attr_unique_id = f"{unique_id}-{descr.key}"
        self._attr_device_info = bms.device_info
        self.entity_description = descr
        self._bms: Final = bms

    async def async_update(self) -> None:
        """Update BMS link quality sensor value."""

        self._attr_native_value = self._bms.link_quality

        LOGGER.debug("%s: Link quality: %i %%", self._bms.name, self._attr_native_value)
