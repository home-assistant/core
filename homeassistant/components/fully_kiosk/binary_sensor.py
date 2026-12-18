"""Fully Kiosk Browser sensor."""

from datetime import datetime
from typing import Any, override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .coordinator import FullyKioskConfigEntry, FullyKioskDataUpdateCoordinator
from .entity import FullyKioskEntity

SENSORS: tuple[BinarySensorEntityDescription, ...] = (
    BinarySensorEntityDescription(
        key="kioskMode",
        translation_key="kiosk_mode",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key="plugged",
        translation_key="plugged_in",
        device_class=BinarySensorDeviceClass.PLUG,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key="isDeviceAdmin",
        translation_key="device_admin",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

MOTION_SENSOR = BinarySensorEntityDescription(
    key="motion",
    device_class=BinarySensorDeviceClass.MOTION,
)

MOTION_EVENT = "onMotion"
# Fully Kiosk Browser only reports when motion is detected, not when it stops.
MOTION_OFF_DELAY = 10


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: FullyKioskConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Fully Kiosk Browser sensor."""
    coordinator = config_entry.runtime_data

    entities: list[BinarySensorEntity] = [
        FullyBinarySensor(coordinator, description)
        for description in SENSORS
        if description.key in coordinator.data
    ]
    # Motion is only reported through MQTT events
    if coordinator.data["settings"].get("mqttEnabled"):
        entities.append(FullyMotionBinarySensor(coordinator))

    async_add_entities(entities)


class FullyBinarySensor(FullyKioskEntity, BinarySensorEntity):
    """Representation of a Fully Kiosk Browser binary sensor."""

    def __init__(
        self,
        coordinator: FullyKioskDataUpdateCoordinator,
        description: BinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.data['deviceID']}-{description.key}"

    @property
    @override
    def is_on(self) -> bool | None:
        """Return if the binary sensor is on."""
        if (value := self.coordinator.data.get(self.entity_description.key)) is None:
            return None
        return bool(value)


class FullyMotionBinarySensor(FullyKioskEntity, BinarySensorEntity):
    """Representation of the Fully Kiosk Browser motion binary sensor."""

    entity_description = MOTION_SENSOR
    _attr_is_on = False

    def __init__(self, coordinator: FullyKioskDataUpdateCoordinator) -> None:
        """Initialize the motion binary sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = (
            f"{coordinator.data['deviceID']}-{self.entity_description.key}"
        )
        self._motion_subscription: CALLBACK_TYPE | None = None
        self._cancel_motion_off: CALLBACK_TYPE | None = None

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        self._motion_subscription = await self.mqtt_subscribe(
            MOTION_EVENT, self._motion_detected
        )

    @property
    @override
    def available(self) -> bool:
        """Return if motion events can be received."""
        return super().available and self._motion_subscription is not None

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Close MQTT subscription and cancel the off timer when removed."""
        await super().async_will_remove_from_hass()
        if self._motion_subscription is not None:
            self._motion_subscription()
            self._motion_subscription = None
        if self._cancel_motion_off is not None:
            self._cancel_motion_off()
            self._cancel_motion_off = None

    @callback
    def _motion_detected(self, **kwargs: Any) -> None:
        """Turn on and restart the timer that turns the sensor off again."""
        if self._cancel_motion_off is not None:
            self._cancel_motion_off()
        self._cancel_motion_off = async_call_later(
            self.hass, MOTION_OFF_DELAY, self._motion_cleared
        )
        self._attr_is_on = True
        self.async_write_ha_state()

    @callback
    def _motion_cleared(self, now: datetime) -> None:
        """Turn off when no motion has been reported for a while."""
        self._cancel_motion_off = None
        self._attr_is_on = False
        self.async_write_ha_state()
