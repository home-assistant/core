"""Support for Blink system camera control."""

import logging
from typing import TYPE_CHECKING, override

from homeassistant.components.automation import automations_with_entity
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.components.script import scripts_with_entity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DEFAULT_BRAND,
    DOMAIN,
    TYPE_BATTERY,
    TYPE_CAMERA_ARMED,
    TYPE_MOTION_DETECTED,
)
from .coordinator import BlinkConfigEntry, BlinkUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

BINARY_SENSORS_TYPES: tuple[BinarySensorEntityDescription, ...] = (
    BinarySensorEntityDescription(
        key=TYPE_BATTERY,
        device_class=BinarySensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key=TYPE_MOTION_DETECTED,
        device_class=BinarySensorDeviceClass.MOTION,
    ),
)

DEPRECATED_CAMERA_ARMED = BinarySensorEntityDescription(
    key=TYPE_CAMERA_ARMED,
    translation_key="camera_armed",
    entity_registry_enabled_default=False,
)


@callback
def _async_check_deprecated_camera_armed(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, serial: str
) -> bool:
    """Return whether the deprecated camera armed sensor should still be created."""
    unique_id = f"{serial}-{TYPE_CAMERA_ARMED}"
    issue_id = f"deprecated_camera_armed_{serial}"
    entity_id = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, unique_id
    )
    if entity_id is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return False

    items = [
        f"- `{item}`"
        for item in (
            *automations_with_entity(hass, entity_id),
            *scripts_with_entity(hass, entity_id),
        )
    ]
    entity_entry = entity_registry.async_get(entity_id)

    if TYPE_CHECKING:
        assert entity_entry is not None

    if (
        entity_entry.disabled_by
        in (er.RegistryEntryDisabler.INTEGRATION, er.RegistryEntryDisabler.USER)
        and not items
    ):
        entity_registry.async_remove(entity_id)
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return False

    placeholders = {"entity_id": entity_id}
    if items:
        placeholders["items"] = "\n".join(items)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        breaks_in_ha_version="2027.7.0",
        config_entry_id=entity_entry.config_entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=(
            "deprecated_camera_armed_used" if items else "deprecated_camera_armed"
        ),
        translation_placeholders=placeholders,
    )
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BlinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the blink binary sensors."""

    coordinator = config_entry.runtime_data
    entity_registry = er.async_get(hass)
    starting = hass.state is not CoreState.running
    deferred: list[str] = []

    entities = [
        BlinkBinarySensor(coordinator, name, description)
        for name, camera in coordinator.api.cameras.items()
        for description in BINARY_SENSORS_TYPES
        if description.key != TYPE_BATTERY
        or camera.attributes.get(TYPE_BATTERY) is not None
        or (
            not camera.online
            and entity_registry.async_get_entity_id(
                Platform.BINARY_SENSOR, DOMAIN, f"{camera.serial}-{TYPE_BATTERY}"
            )
            is not None
        )
    ]
    for name, camera in coordinator.api.cameras.items():
        serial = camera.serial
        if (
            camera.online
            and camera.attributes.get(TYPE_BATTERY) is None
            and (
                entity_id := entity_registry.async_get_entity_id(
                    Platform.BINARY_SENSOR, DOMAIN, f"{serial}-{TYPE_BATTERY}"
                )
            )
        ):
            entity_registry.async_remove(entity_id)
        if starting:
            create = (
                entity_registry.async_get_entity_id(
                    Platform.BINARY_SENSOR, DOMAIN, f"{serial}-{TYPE_CAMERA_ARMED}"
                )
                is not None
            )
            if create:
                deferred.append(serial)
        else:
            create = _async_check_deprecated_camera_armed(hass, entity_registry, serial)
        if create:
            entities.append(
                BlinkBinarySensor(coordinator, name, DEPRECATED_CAMERA_ARMED)
            )
    async_add_entities(entities)

    if deferred:
        # Automations and scripts are only reliably known once Home Assistant has started.
        @callback
        def _async_check_deferred(_: HomeAssistant) -> None:
            for serial in deferred:
                _async_check_deprecated_camera_armed(hass, entity_registry, serial)

        config_entry.async_on_unload(async_at_started(hass, _async_check_deferred))


class BlinkBinarySensor(CoordinatorEntity[BlinkUpdateCoordinator], BinarySensorEntity):
    """Representation of a Blink binary sensor."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: BlinkUpdateCoordinator,
        camera,
        description: BinarySensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._camera = coordinator.api.cameras[camera]
        serial = self._camera.serial
        self._attr_unique_id = f"{serial}-{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            serial_number=serial,
            name=camera,
            manufacturer=DEFAULT_BRAND,
            model=self._camera.camera_type,
        )
        self._update_attrs()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Handle removal of the entity."""
        # Core does not reload the config entry when an entity is disabled or
        # deleted. It clears the registry entry before a deletion calls this.
        if self.entity_description.key == TYPE_CAMERA_ARMED and (
            self.registry_entry is None
            or self.registry_entry.disabled_by is er.RegistryEntryDisabler.USER
        ):
            _async_check_deprecated_camera_armed(
                self.hass, er.async_get(self.hass), self._camera.serial
            )
        await super().async_will_remove_from_hass()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle update from data coordinator."""
        self._update_attrs()
        super()._handle_coordinator_update()

    @callback
    def _update_attrs(self) -> None:
        """Update attributes for binary sensor."""
        is_on = self._camera.attributes[self.entity_description.key]
        _LOGGER.debug(
            "'%s' %s = %s",
            self._camera.attributes["name"],
            self.entity_description.key,
            is_on,
        )
        if self.entity_description.key == TYPE_BATTERY and is_on is not None:
            is_on = is_on != "ok"
        self._attr_is_on = is_on
