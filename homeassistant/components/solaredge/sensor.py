"""Support for SolarEdge Monitoring API."""

from collections.abc import Mapping
from typing import Any, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SolarEdgeV2Coordinator
from .types import SolarEdgeConfigEntry
from .v2_runtime import INVENTORY, PERIODS

SENSOR_TYPES = [
    SensorEntityDescription(
        key="lifetime_energy",
        translation_key="lifetime_energy",
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="energy_this_year",
        translation_key="energy_this_year",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="energy_this_month",
        translation_key="energy_this_month",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="energy_today",
        translation_key="energy_today",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="current_power",
        translation_key="current_power",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
    ),
    SensorEntityDescription(
        key="site_details",
        translation_key="site_details",
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="meters",
        translation_key="meters",
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="sensors",
        translation_key="sensors",
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="gateways",
        translation_key="gateways",
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="batteries",
        translation_key="batteries",
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="inverters",
        translation_key="inverters",
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="power_consumption",
        translation_key="power_consumption",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.POWER,
    ),
    SensorEntityDescription(
        key="solar_power",
        translation_key="solar_power",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.POWER,
    ),
    SensorEntityDescription(
        key="grid_power",
        translation_key="grid_power",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.POWER,
    ),
    SensorEntityDescription(
        key="storage_power",
        translation_key="storage_power",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.POWER,
    ),
    SensorEntityDescription(
        key="grid_flow_direction",
        translation_key="grid_flow_direction",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.ENUM,
        options=["export", "import"],
    ),
    SensorEntityDescription(
        key="storage_flow_direction",
        translation_key="storage_flow_direction",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.ENUM,
        options=["charge", "discharge"],
    ),
    SensorEntityDescription(
        key="purchased_energy",
        translation_key="purchased_energy",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="production_energy",
        translation_key="production_energy",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="consumption_energy",
        translation_key="consumption_energy",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="selfconsumption_energy",
        translation_key="selfconsumption_energy",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="feedin_energy",
        translation_key="feedin_energy",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="storage_level",
        translation_key="storage_level",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
    ),
    SensorEntityDescription(
        key="storage_charge_energy",
        translation_key="storage_charge_energy",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="storage_discharge_energy",
        translation_key="storage_discharge_energy",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
]

# Per-battery sensor descriptions, created dynamically per serial number
BATTERY_SENSOR_TYPES = [
    SensorEntityDescription(
        key="battery_charge_energy",
        translation_key="battery_charge_energy",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="battery_discharge_energy",
        translation_key="battery_discharge_energy",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
    ),
    SensorEntityDescription(
        key="battery_state_of_charge",
        translation_key="battery_state_of_charge",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
    ),
    SensorEntityDescription(
        key="battery_power",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SolarEdgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an solarEdge entry."""
    coordinator = entry.runtime_data["v2_coordinator"]
    entities_v2 = [
        SolarEdgeV2Sensor(coordinator, description)
        for description in SENSOR_TYPES
        if description.key in SUPPORTED
    ]
    entities_v2.append(SolarEdgeV2Sensor(coordinator, POWER))
    discovered: set[tuple[str, str]] = set()

    @callback
    def discover_batteries() -> None:
        """Add serial-bound entities once, including recovered inventory."""
        battery_entities = []
        for device in (coordinator.state["inventory"] or {}).get("batteries", []):
            serial = device["serialNumber"]
            for description in BATTERY_SENSOR_TYPES:
                identity = (serial, description.key)
                if identity in discovered:
                    continue
                discovered.add(identity)
                battery_entities.append(
                    SolarEdgeV2Sensor(
                        coordinator,
                        description,
                        serial=serial,
                        unsupported=description.key
                        not in {
                            "battery_charge_energy",
                            "battery_discharge_energy",
                        },
                    )
                )
        if battery_entities:
            async_add_entities(battery_entities)

    entry.async_on_unload(coordinator.async_add_listener(discover_batteries))
    discover_batteries()
    existing = {
        entity.unique_id
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }
    entities_v2.extend(
        SolarEdgeV2Sensor(coordinator, description, unsupported=True)
        for description in SENSOR_TYPES
        if description.key not in SUPPORTED
        and f"{coordinator.site_id}_{description.key}" in existing
    )
    async_add_entities(entities_v2)


ENERGY = SensorEntityDescription(
    key="lifetime_energy",
    translation_key="lifetime_energy",
    device_class=SensorDeviceClass.ENERGY,
    state_class=SensorStateClass.TOTAL_INCREASING,
    native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
)
POWER = SensorEntityDescription(
    key="average_power",
    translation_key="average_power",
    device_class=SensorDeviceClass.POWER,
    state_class=SensorStateClass.MEASUREMENT,
    native_unit_of_measurement=UnitOfPower.WATT,
)
SUPPORTED = {"lifetime_energy", "site_details", *INVENTORY, *PERIODS}


class SolarEdgeV2Sensor(CoordinatorEntity[SolarEdgeV2Coordinator], SensorEntity):
    """Do not relabel instantaneous recorder history with interval averages."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: SolarEdgeV2Coordinator,
        description: SensorEntityDescription,
        unsupported: bool = False,
        serial: str | None = None,
    ) -> None:
        """Retain original native identities and descriptions."""
        super().__init__(coordinator)
        self.entity_description = description
        self.unsupported = unsupported
        self.serial = serial
        self.reading_key = f"{serial}_{description.key}" if serial else description.key
        self._attr_unique_id = (
            coordinator.site_id
            if description.key == "site_details"
            else f"{coordinator.site_id}_{self.reading_key}"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={
                (
                    DOMAIN,
                    f"{coordinator.site_id}_{serial}"
                    if serial
                    else coordinator.site_id,
                )
            },
            manufacturer="SolarEdge",
        )
        if serial:
            self._attr_device_info.update(
                {"name": f"Battery {serial}", "serial_number": serial}
            )

    @property
    @override
    def available(self) -> bool:
        """Unsupported current readings stay unavailable, not fabricated zero."""
        if self.serial and not any(
            device["serialNumber"] == self.serial and device.get("active", True)
            for device in (self.coordinator.state["inventory"] or {}).get(
                "batteries", []
            )
        ):
            return False
        return not self.unsupported and super().available

    @property
    @override
    def native_value(self) -> float | str | None:
        """Expose actual nullable readings or bounded metadata."""
        if self.unsupported:
            return None
        key = self.entity_description.key
        if key == "site_details":
            if (
                self.coordinator.state.get("permissions", {}).get("metadata")
                == "denied"
            ):
                return None
            status = self.coordinator.state["metadata"].get("activationStatus")
            return status.lower() if isinstance(status, str) else None
        if key in INVENTORY:
            inventory = self.coordinator.state["inventory"]
            return len(inventory[key]) if inventory is not None else None
        reading = (self.coordinator.data or {}).get(self.reading_key)
        return reading.value if reading else None

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Differentiate range-end boundaries from source sample timestamps."""
        key = self.entity_description.key
        if self.unsupported:
            return {
                "v2_status": "no_equivalent_basic_reading",
                "history_preserved": True,
            }
        if key == "site_details":
            names = {
                "name": "name",
                "peakPower": "peak_power",
                "installationDate": "installation_date",
                "lastUpdateTime": "last_update_time",
            }
            return {
                new: self.coordinator.state["metadata"][old]
                for old, new in names.items()
                if old in self.coordinator.state["metadata"]
            }
        if key in INVENTORY:
            inventory = self.coordinator.state["inventory"]
            return {key: inventory[key]} if inventory is not None else {}
        reading = (self.coordinator.data or {}).get(self.reading_key)
        if key in PERIODS and not key.startswith("storage_"):
            return {
                "range_end": reading.timestamp.isoformat() if reading else None,
                "range_start": self.coordinator.state["periods"].get(self.reading_key),
                "timestamp_semantics": "requested_range_not_source_sample",
            }
        return {
            "sample_timestamp": reading.timestamp.isoformat()
            if reading and reading.value is not None
            else None,
            "resolution": "QUARTER_HOUR"
            if key == "average_power"
            else "onboard_counter_delta"
            if "charge_energy" in key
            else "onboard_counter",
            "api_mode": "basic_v2",
        }
