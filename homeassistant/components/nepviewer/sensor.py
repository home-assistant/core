"""Sensor platform for the NEPViewer integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import override

from aionepviewer import Device, DeviceStatisticsOverview, Module, SiteOverview

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.unit_conversion import EnergyConverter, PowerConverter

from .const import DOMAIN
from .coordinator import NepViewerConfigEntry, NepViewerCoordinator
from .entity import NepViewerEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class NepViewerSensorEntityDescription[_DataT](SensorEntityDescription):
    """Describes a NEPViewer sensor."""

    value_fn: Callable[[_DataT], float]


def _watts(value: float, unit: str) -> float:
    """Convert a power from the unit NEPViewer reports it in."""
    return PowerConverter.convert(value, unit, UnitOfPower.WATT)


def _kilowatt_hours(value: float, unit: str) -> float:
    """Convert an energy from the unit NEPViewer reports it in."""
    return EnergyConverter.convert(value, unit, UnitOfEnergy.KILO_WATT_HOUR)


SITE_SENSOR_DESCRIPTIONS: tuple[NepViewerSensorEntityDescription[SiteOverview], ...] = (
    NepViewerSensorEntityDescription(
        key="current_power",
        translation_key="current_power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: _watts(
            data.energy.pv_panel.power, data.energy.pv_panel.power_unit
        ),
    ),
    NepViewerSensorEntityDescription(
        key="energy_today",
        translation_key="energy_today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda data: _kilowatt_hours(
            data.production.today, data.production.today_unit
        ),
    ),
    NepViewerSensorEntityDescription(
        key="energy_total",
        translation_key="energy_total",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda data: _kilowatt_hours(
            data.production.total, data.production.total_unit
        ),
    ),
)

DEVICE_SENSOR_DESCRIPTIONS: tuple[
    NepViewerSensorEntityDescription[DeviceStatisticsOverview], ...
] = (
    NepViewerSensorEntityDescription(
        key="current_power",
        translation_key="current_power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: _watts(data.total_now, data.total_now_unit),
    ),
    NepViewerSensorEntityDescription(
        key="energy_today",
        translation_key="energy_today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda data: _kilowatt_hours(
            data.production.today, data.production.today_unit
        ),
    ),
    NepViewerSensorEntityDescription(
        key="energy_total",
        translation_key="energy_total",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda data: _kilowatt_hours(
            data.production.total, data.production.total_unit
        ),
    ),
)

LAST_REPORTED_DESCRIPTION = SensorEntityDescription(
    key="last_reported",
    translation_key="last_reported",
    device_class=SensorDeviceClass.TIMESTAMP,
    entity_category=EntityCategory.DIAGNOSTIC,
)

MODULE_SENSOR_DESCRIPTIONS: tuple[NepViewerSensorEntityDescription[Module], ...] = (
    NepViewerSensorEntityDescription(
        key="current_power",
        translation_key="current_power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: _watts(data.now, data.now_unit),
    ),
    NepViewerSensorEntityDescription(
        key="energy_today",
        translation_key="energy_today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda data: _kilowatt_hours(data.today_power, data.today_power_unit),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NepViewerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up NEPViewer sensors from a config entry."""
    coordinator = entry.runtime_data

    entities: list[SensorEntity] = [
        NepViewerSiteSensorEntity(coordinator, site.sid, description)
        for site in coordinator.sites
        for description in SITE_SENSOR_DESCRIPTIONS
    ]
    entities.extend(
        NepViewerDeviceSensorEntity(coordinator, device, description)
        for device in coordinator.devices
        for description in DEVICE_SENSOR_DESCRIPTIONS
    )
    entities.extend(
        NepViewerLastReportedSensorEntity(
            coordinator, device, LAST_REPORTED_DESCRIPTION
        )
        for device in coordinator.devices
    )
    panels = [
        (device, plc_sn)
        for device in sorted(coordinator.devices, key=lambda device: device.sn)
        for plc_sn in sorted(coordinator.data.device_modules.get(device.sn, {}))
    ]
    entities.extend(
        NepViewerModuleSensorEntity(coordinator, device, plc_sn, description, number)
        for number, (device, plc_sn) in enumerate(panels, start=1)
        for description in MODULE_SENSOR_DESCRIPTIONS
    )
    async_add_entities(entities)


class NepViewerSiteSensorEntity(NepViewerEntity, SensorEntity):
    """A sensor entity for a NEPViewer site."""

    entity_description: NepViewerSensorEntityDescription[SiteOverview]

    @property
    @override
    def available(self) -> bool:
        """Return if the site is reporting."""
        return super().available and self.coordinator.is_site_reporting(
            self._identifier
        )

    @property
    @override
    def native_value(self) -> float:
        """Return the sensor value."""
        return self.entity_description.value_fn(
            self.coordinator.data.site_overviews[self._identifier]
        )


class NepViewerDeviceSensorEntity(NepViewerEntity, SensorEntity):
    """A sensor entity for a NEPViewer gateway or microinverter."""

    entity_description: NepViewerSensorEntityDescription[DeviceStatisticsOverview]

    def __init__(
        self,
        coordinator: NepViewerCoordinator,
        device: Device,
        description: NepViewerSensorEntityDescription[DeviceStatisticsOverview],
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device.sn, description)
        self._device = device

    @property
    @override
    def available(self) -> bool:
        """Return if the device is reporting."""
        return super().available and self.coordinator.is_device_reporting(self._device)

    @property
    @override
    def native_value(self) -> float:
        """Return the sensor value."""
        return self.entity_description.value_fn(
            self.coordinator.data.device_overviews[self._identifier]
        )


class NepViewerLastReportedSensorEntity(NepViewerEntity, SensorEntity):
    """A sensor for when a device last reported, available even if it stopped."""

    def __init__(
        self,
        coordinator: NepViewerCoordinator,
        device: Device,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device.sn, description)
        self._device = device

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return when the device last reported."""
        return self.coordinator.last_reported(self._device)


class NepViewerModuleSensorEntity(NepViewerEntity, SensorEntity):
    """A sensor entity for a single panel (PLC module) of a microinverter."""

    entity_description: NepViewerSensorEntityDescription[Module]

    def __init__(
        self,
        coordinator: NepViewerCoordinator,
        device: Device,
        plc_sn: str,
        description: NepViewerSensorEntityDescription[Module],
        number: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, plc_sn, description)
        self._device = device
        site_detail = coordinator.site_details.get(device.sid)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, plc_sn)},
            translation_key="panel",
            translation_placeholders={"number": str(number)},
            manufacturer=(site_detail and site_detail.pv_remark) or None,
            model=(site_detail and site_detail.panel_model) or None,
            serial_number=plc_sn,
            via_device_id=dr.async_get_device_id_by_identifier(
                coordinator.hass,
                (DOMAIN, device.sn),
                config_entry_id=coordinator.config_entry.entry_id,
            ),
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the panel is reporting."""
        return (
            super().available
            and self.coordinator.is_device_reporting(self._device)
            and self._identifier
            in self.coordinator.data.device_modules.get(self._device.sn, {})
        )

    @property
    @override
    def native_value(self) -> float:
        """Return the sensor value."""
        return self.entity_description.value_fn(
            self.coordinator.data.device_modules[self._device.sn][self._identifier]
        )
