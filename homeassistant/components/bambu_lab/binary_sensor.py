"""Binary sensor platform for the Bambu Lab integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from aiobambulab import (
    Ams,
    AmsFeature,
    BambuLabClient,
    ExtruderPosition,
    PrinterFeature,
    PrinterState,
    TrayState,
)

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import BambuLabConfigEntry
from .const import DOMAIN
from .entity import (
    BambuLabAmsEntity,
    BambuLabAmsSlotEntity,
    BambuLabEntity,
    BambuLabExternalSpoolEntity,
)

# The printer pushes its state, there is nothing to limit.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class BambuLabBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describe a Bambu Lab binary sensor."""

    feature: PrinterFeature
    is_on_fn: Callable[[PrinterState], bool | None]


BINARY_SENSORS: tuple[BambuLabBinarySensorEntityDescription, ...] = (
    BambuLabBinarySensorEntityDescription(
        key="door",
        device_class=BinarySensorDeviceClass.DOOR,
        entity_category=EntityCategory.DIAGNOSTIC,
        feature=PrinterFeature.DOOR_SENSOR,
        is_on_fn=lambda state: state.door_open,
    ),
    BambuLabBinarySensorEntityDescription(
        key="top_cover",
        translation_key="top_cover",
        device_class=BinarySensorDeviceClass.OPENING,
        entity_category=EntityCategory.DIAGNOSTIC,
        feature=PrinterFeature.TOP_COVER_SENSOR,
        is_on_fn=lambda state: state.top_cover_open,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BambuLabConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors of a Bambu Lab printer."""
    client = entry.runtime_data

    printer_device_id = dr.async_get_device_id_by_identifier(
        hass, (DOMAIN, client.serial), config_entry_id=entry.entry_id
    )

    entities: list[BinarySensorEntity] = [
        BambuLabBinarySensor(client, description)
        for description in BINARY_SENSORS
        if description.feature in client.features
    ]
    entities += (
        BambuLabAmsDryingBinarySensor(client, printer_device_id, ams)
        for ams in client.state.ams.values()
        if AmsFeature.DRYING in client.ams_features(ams.id)
    )
    entities += (
        BambuLabExternalSpoolLoadedBinarySensor(client, printer_device_id, position)
        for position in client.state.external_spools
    )
    entities += (
        BambuLabAmsSlotLoadedBinarySensor(client, printer_device_id, ams, tray_id)
        for ams in client.state.ams.values()
        if ams.model is not None
        for tray_id in ams.trays
    )
    async_add_entities(entities)


class BambuLabBinarySensor(BambuLabEntity, BinarySensorEntity):
    """A binary sensor of a Bambu Lab printer."""

    entity_description: BambuLabBinarySensorEntityDescription

    def __init__(
        self,
        client: BambuLabClient,
        description: BambuLabBinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(client)
        self.entity_description = description
        self._attr_unique_id = f"{client.serial}_{description.key}"

    @override
    @property
    def is_on(self) -> bool | None:
        """Return whether the binary sensor is on."""
        return self.entity_description.is_on_fn(self._client.state)


class BambuLabAmsDryingBinarySensor(BambuLabAmsEntity, BinarySensorEntity):
    """Whether an AMS dries its filament."""

    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_translation_key = "drying"

    def __init__(
        self, client: BambuLabClient, printer_device_id: str, ams: Ams
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(client, printer_device_id, ams)
        self._attr_unique_id = f"{self._ams_key}_drying"

    @override
    @property
    def is_on(self) -> bool | None:
        """Return whether the AMS dries its filament."""
        return self._ams.drying


class BambuLabExternalSpoolLoadedBinarySensor(
    BambuLabExternalSpoolEntity, BinarySensorEntity
):
    """Whether the filament of an external spool is loaded in the printer."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "external_spool_loaded"

    def __init__(
        self,
        client: BambuLabClient,
        printer_device_id: str,
        position: ExtruderPosition,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(client, printer_device_id, position)
        self._attr_unique_id = f"{self._spool_key}_loaded"

    @override
    @property
    def is_on(self) -> bool:
        """Return whether the filament of the spool is loaded."""
        return self._spool.state is TrayState.LOADED


class BambuLabAmsSlotLoadedBinarySensor(BambuLabAmsSlotEntity, BinarySensorEntity):
    """Whether the filament in a slot of an AMS is loaded in the printer."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, client: BambuLabClient, printer_device_id: str, ams: Ams, tray_id: int
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(client, printer_device_id, ams, tray_id, "slot_loaded")
        self._attr_unique_id = f"{self._slot_key}_loaded"

    @override
    @property
    def is_on(self) -> bool:
        """Return whether the filament in the slot is loaded."""
        return self._tray.state is TrayState.LOADED
