"""Sensor platform for the HP Printer integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import override

from aiohpprinter import HpConsumable, HpDeviceStatus, HpPrinterData
from aiohpprinter.const import CDM_INK_TANK_SUFFIX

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
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import HpPrinterConfigEntry, HpPrinterDataUpdateCoordinator
from .entity import HpPrinterEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class HpPrinterSensorEntityDescription(SensorEntityDescription):
    """Describes an HP Printer sensor entity."""

    value_fn: Callable[[HpPrinterData], StateType | date]
    always_create: bool = False


@dataclass(frozen=True, kw_only=True)
class HpPrinterConsumableSensorEntityDescription(SensorEntityDescription):
    """Describes an HP Printer consumable sensor entity."""

    value_fn: Callable[[HpConsumable], StateType | date]
    ink_tank: bool = False


def _is_ink_tank(consumable: HpConsumable) -> bool:
    """Return True for the ink tank of an HP Smart Tank printer."""
    return consumable.consumable_id.endswith(CDM_INK_TANK_SUFFIX)


def _date(value: datetime | None) -> date | None:
    """Return the date part of a printer-reported timestamp."""
    return value.date() if value else None


SENSORS: tuple[HpPrinterSensorEntityDescription, ...] = (
    HpPrinterSensorEntityDescription(
        key="status",
        translation_key="status",
        device_class=SensorDeviceClass.ENUM,
        # The printer's own "unknown" status maps to Home Assistant's unknown state.
        options=[
            status.value
            for status in HpDeviceStatus
            if status is not HpDeviceStatus.UNKNOWN
        ],
        # Unknown statuses are reported as None, which must not hide the sensor.
        always_create=True,
        value_fn=lambda data: (
            status
            if data.status
            and (status := data.status.status) is not HpDeviceStatus.UNKNOWN
            else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="total_pages",
        translation_key="total_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (
            data.printer_usage.total_impressions if data.printer_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="monochrome_pages",
        translation_key="monochrome_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (
            data.printer_usage.monochrome_impressions if data.printer_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="color_pages",
        translation_key="color_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (
            data.printer_usage.color_impressions if data.printer_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="simplex_sheets",
        translation_key="simplex_sheets",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.printer_usage.simplex_sheets if data.printer_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="duplex_sheets",
        translation_key="duplex_sheets",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.printer_usage.duplex_sheets if data.printer_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="jams",
        translation_key="jams",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (
            data.printer_usage.jam_events if data.printer_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="mispicks",
        translation_key="mispicks",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.printer_usage.mispick_events if data.printer_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="scanned_pages",
        translation_key="scanned_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (
            data.scanner_usage.scan_images if data.scanner_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="scanned_adf_pages",
        translation_key="scanned_adf_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.scanner_usage.adf_images if data.scanner_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="scanned_flatbed_pages",
        translation_key="scanned_flatbed_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.scanner_usage.flatbed_images if data.scanner_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="scanned_duplex_sheets",
        translation_key="scanned_duplex_sheets",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.scanner_usage.duplex_sheets if data.scanner_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="scanner_jams",
        translation_key="scanner_jams",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.scanner_usage.jam_events if data.scanner_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="scanner_mispicks",
        translation_key="scanner_mispicks",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.scanner_usage.mispick_events if data.scanner_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="copied_pages",
        translation_key="copied_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (
            data.copy_usage.total_impressions if data.copy_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="copied_adf_pages",
        translation_key="copied_adf_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.copy_usage.adf_images if data.copy_usage else None,
    ),
    HpPrinterSensorEntityDescription(
        key="copied_flatbed_pages",
        translation_key="copied_flatbed_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.copy_usage.flatbed_images if data.copy_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="copied_monochrome_pages",
        translation_key="copied_monochrome_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.copy_usage.monochrome_impressions if data.copy_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="copied_color_pages",
        translation_key="copied_color_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.copy_usage.color_impressions if data.copy_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="faxed_pages",
        translation_key="faxed_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (
            data.fax_usage.total_impressions if data.fax_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="faxed_adf_pages",
        translation_key="faxed_adf_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.fax_usage.adf_images if data.fax_usage else None,
    ),
    HpPrinterSensorEntityDescription(
        key="faxed_flatbed_pages",
        translation_key="faxed_flatbed_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.fax_usage.flatbed_images if data.fax_usage else None,
    ),
    HpPrinterSensorEntityDescription(
        key="faxed_pc_pages",
        translation_key="faxed_pc_pages",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            data.fax_usage.images_received_from_pc if data.fax_usage else None
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="wifi_signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: next(
            (
                adapter.signal_dbm
                for adapter in data.adapters
                if adapter.signal_dbm is not None
            ),
            None,
        ),
    ),
    HpPrinterSensorEntityDescription(
        key="manufacturing_date",
        translation_key="manufacturing_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            _date(data.device.manufactured_at) if data.device else None
        ),
    ),
)

CONSUMABLE_SENSORS: tuple[HpPrinterConsumableSensorEntityDescription, ...] = (
    HpPrinterConsumableSensorEntityDescription(
        key="level",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda consumable: consumable.percentage_level_remaining,
        ink_tank=True,
    ),
    HpPrinterConsumableSensorEntityDescription(
        key="pages_remaining",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda consumable: consumable.estimated_pages_remaining,
    ),
    HpPrinterConsumableSensorEntityDescription(
        key="pages_printed",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda consumable: consumable.total_impressions,
    ),
    HpPrinterConsumableSensorEntityDescription(
        key="genuine_refills",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda consumable: consumable.genuine_refilled_count,
    ),
    HpPrinterConsumableSensorEntityDescription(
        key="counterfeit_refills",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda consumable: consumable.counterfeit_refilled_count,
    ),
    HpPrinterConsumableSensorEntityDescription(
        key="installation_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda consumable: _date(consumable.installed_at),
    ),
    HpPrinterConsumableSensorEntityDescription(
        key="manufacturing_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda consumable: _date(consumable.manufactured_at),
    ),
    HpPrinterConsumableSensorEntityDescription(
        key="warranty_expiration_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda consumable: _date(consumable.warranty_expires_at),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HpPrinterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the HP Printer sensors from a config entry."""

    coordinator = entry.runtime_data

    # Never forgotten: a consumable sensor stays (unavailable) while its
    # cartridge is out, so re-adding it would duplicate its unique ID.
    known_sensors: set[str] = set()

    def _check_sensors() -> None:
        data = coordinator.data
        current_sensors = {
            description.key
            for description in SENSORS
            if description.always_create or description.value_fn(data) is not None
        } | {
            f"{consumable.consumable_id}_{description.key}"
            for consumable in data.consumables.values()
            if consumable.color is not None
            for description in CONSUMABLE_SENSORS
            if description.ink_tank or not _is_ink_tank(consumable)
            if description.value_fn(consumable) is not None
        }
        new_sensors = current_sensors - known_sensors
        if new_sensors:
            known_sensors.update(new_sensors)
            sensors_list: list[SensorEntity] = [
                HpPrinterSensor(coordinator, sensor_desc)
                for sensor_desc in SENSORS
                if sensor_desc.key in new_sensors
            ]
            consumables_list: list[SensorEntity] = [
                HpPrinterConsumableSensor(coordinator, consumable, consumable_desc)
                for consumable in data.consumables.values()
                for consumable_desc in CONSUMABLE_SENSORS
                if f"{consumable.consumable_id}_{consumable_desc.key}" in new_sensors
            ]
            async_add_entities(sensors_list + consumables_list)

    _check_sensors()
    entry.async_on_unload(coordinator.async_add_listener(_check_sensors))


class HpPrinterSensor(HpPrinterEntity, SensorEntity):
    """Representation of an HP Printer sensor."""

    entity_description: HpPrinterSensorEntityDescription

    def __init__(
        self,
        coordinator: HpPrinterDataUpdateCoordinator,
        description: HpPrinterSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_{description.key}"

    @property
    @override
    def native_value(self) -> StateType | date:
        """Return the current value of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)


class HpPrinterConsumableSensor(HpPrinterEntity, SensorEntity):
    """Representation of a sensor for a single ink or toner consumable."""

    entity_description: HpPrinterConsumableSensorEntityDescription

    def __init__(
        self,
        coordinator: HpPrinterDataUpdateCoordinator,
        consumable: HpConsumable,
        description: HpPrinterConsumableSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._consumable_id = consumable.consumable_id
        self._attr_translation_key = (
            f"{consumable.color}_tank_{description.key}"
            if _is_ink_tank(consumable)
            else f"{consumable.color}_{description.key}"
        )
        self._attr_unique_id = (
            f"{coordinator.config_entry.unique_id}_{consumable.consumable_id}"
            f"_{description.key}"
        )

    @property
    def consumable(self) -> HpConsumable:
        """Return this entity's consumable from the latest coordinator data."""
        return self.coordinator.data.consumables[self._consumable_id]

    @property
    @override
    def available(self) -> bool:
        """Return True when the consumable is still reported by the printer."""
        return (
            super().available
            and self._consumable_id in self.coordinator.data.consumables
        )

    @property
    @override
    def native_value(self) -> StateType | date:
        """Return the current value of the sensor."""
        return self.entity_description.value_fn(self.consumable)
