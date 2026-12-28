"""AirOS Binary Sensor component for Home Assistant."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from airos.airos8 import AirOS8Data
from airos.data import AirOSDataBaseClass, GigaBeamData, WaveData
from airos.gigabeam import is_gigabeam
from airos.wave import WAVE_FAMILY

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AirOSConfigEntry, AirOSDataUpdateCoordinator
from .entity import AirOSEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class AirOSBinarySensorEntityDescription[AirOSDataModel: AirOSDataBaseClass](
    BinarySensorEntityDescription,
):
    """Describe an AirOS binary sensor."""

    value_fn: Callable[[AirOSDataModel], bool]


AirOS8BinarySensorEntityDescription = AirOSBinarySensorEntityDescription[AirOS8Data]
DualRadioBinarySensorEntityDescription = AirOSBinarySensorEntityDescription[
    GigaBeamData | WaveData
]

# Wave firmware reports no services
SERVICE_BINARY_SENSORS: tuple[AirOSBinarySensorEntityDescription, ...] = (
    AirOSBinarySensorEntityDescription(
        key="dhcp_client",
        translation_key="dhcp_client",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.services.dhcpc,
    ),
    AirOSBinarySensorEntityDescription(
        key="dhcp_server",
        translation_key="dhcp_server",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.services.dhcpd,
        entity_registry_enabled_default=False,
    ),
    AirOSBinarySensorEntityDescription(
        key="pppoe",
        translation_key="pppoe",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.services.pppoe,
        entity_registry_enabled_default=False,
    ),
)

AIROS8_BINARY_SENSORS: tuple[AirOS8BinarySensorEntityDescription, ...] = (
    AirOS8BinarySensorEntityDescription(
        key="portfw",
        translation_key="port_forwarding",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.portfw,
    ),
    AirOS8BinarySensorEntityDescription(
        key="dhcp6_server",
        translation_key="dhcp6_server",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.services.dhcp6d_stateful,
        entity_registry_enabled_default=False,
    ),
)

DUAL_RADIO_BINARY_SENSORS: tuple[DualRadioBinarySensorEntityDescription, ...] = (
    DualRadioBinarySensorEntityDescription(
        key="radio_60ghz_linked",
        translation_key="radio_60ghz_linked",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda data: data.wireless.radio_60ghz.linked,
    ),
    DualRadioBinarySensorEntityDescription(
        key="radio_5ghz_linked",
        translation_key="radio_5ghz_linked",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda data: data.wireless.radio_5ghz.linked,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: AirOSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the AirOS binary sensors from a config entry."""
    coordinator = config_entry.runtime_data.status

    if coordinator.device_data["family"] == WAVE_FAMILY:
        async_add_entities(
            AirOSBinarySensor(coordinator, description)
            for description in DUAL_RADIO_BINARY_SENSORS
        )
        return

    entities = [
        AirOSBinarySensor(coordinator, description)
        for description in SERVICE_BINARY_SENSORS
    ]

    if is_gigabeam(coordinator.device_data["devmodel"]):
        entities.extend(
            AirOSBinarySensor(coordinator, description)
            for description in DUAL_RADIO_BINARY_SENSORS
        )
    elif coordinator.device_data["fw_major"] == 8:
        entities.extend(
            AirOSBinarySensor(coordinator, description)
            for description in AIROS8_BINARY_SENSORS
        )

    async_add_entities(entities)


class AirOSBinarySensor(AirOSEntity, BinarySensorEntity):
    """Representation of a binary sensor."""

    entity_description: AirOSBinarySensorEntityDescription

    def __init__(
        self,
        coordinator: AirOSDataUpdateCoordinator,
        description: AirOSBinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator)

        self.entity_description = description
        self._attr_unique_id = f"{coordinator.data.derived.mac}_{description.key}"

    @property
    @override
    def is_on(self) -> bool:
        """Return the state of the binary sensor."""
        return self.entity_description.value_fn(self.coordinator.data)
