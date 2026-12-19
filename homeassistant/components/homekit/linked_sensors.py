"""Sensors on the same device that HomeKit links to an accessory."""

from typing import Any

from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
)
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN, EventDeviceClass
from homeassistant.components.fan import DOMAIN as FAN_DOMAIN
from homeassistant.components.humidifier import DOMAIN as HUMIDIFIER_DOMAIN
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN, SensorDeviceClass
from homeassistant.const import CONF_TYPE
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er

from .const import (
    ATTR_BATTERY_CHARGING,
    ATTR_BATTERY_LEVEL,
    CONF_LINKED_BATTERY_CHARGING_SENSOR,
    CONF_LINKED_BATTERY_SENSOR,
    CONF_LINKED_DOORBELL_SENSOR,
    CONF_LINKED_HUMIDITY_SENSOR,
    CONF_LINKED_MOTION_SENSOR,
    CONF_LINKED_PM25_SENSOR,
    CONF_LINKED_TEMPERATURE_SENSOR,
    TYPE_AIR_PURIFIER,
)

type DeviceLookup = dict[tuple[str, str | None], str]

BATTERY_CHARGING_SENSOR = (
    BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass.BATTERY_CHARGING,
)
BATTERY_SENSOR = (SENSOR_DOMAIN, SensorDeviceClass.BATTERY)
MOTION_EVENT_SENSOR = (EVENT_DOMAIN, EventDeviceClass.MOTION)
MOTION_SENSOR = (BINARY_SENSOR_DOMAIN, BinarySensorDeviceClass.MOTION)
DOORBELL_EVENT_SENSOR = (EVENT_DOMAIN, EventDeviceClass.DOORBELL)
HUMIDITY_SENSOR = (SENSOR_DOMAIN, SensorDeviceClass.HUMIDITY)
TEMPERATURE_SENSOR = (SENSOR_DOMAIN, SensorDeviceClass.TEMPERATURE)
PM25_SENSOR = (SENSOR_DOMAIN, SensorDeviceClass.PM25)


@callback
def async_device_lookup(
    ent_reg: er.EntityRegistry, device_id: str, unique_only: bool = True
) -> DeviceLookup:
    """Return the entity of each domain and device class on a device.

    With unique_only, a kind with more than one entity is left out, since
    there is no telling which one belongs to the accessory. Without it, the
    last one wins, as it always did.
    """
    found: dict[tuple[str, str | None], str | None] = {}
    for entry in er.async_entries_for_device(ent_reg, device_id):
        key = (entry.domain, entry.device_class or entry.original_device_class)
        found[key] = None if unique_only and key in found else entry.entity_id
    return {key: entity_id for key, entity_id in found.items() if entity_id}


def linked_sensors(
    ent_reg_ent: er.RegistryEntry, lookup: DeviceLookup, state: State
) -> dict[str, Any]:
    """Return the linked sensors, and the type they imply, for an entity."""
    if (ent_reg_ent.device_class or ent_reg_ent.original_device_class) in (
        BinarySensorDeviceClass.BATTERY_CHARGING,
        SensorDeviceClass.BATTERY,
    ):
        return {}
    domain = state.domain
    attributes = state.attributes
    linked: dict[str, Any] = {}
    if ATTR_BATTERY_CHARGING not in attributes and (
        entity_id := lookup.get(BATTERY_CHARGING_SENSOR)
    ):
        linked[CONF_LINKED_BATTERY_CHARGING_SENSOR] = entity_id
    if ATTR_BATTERY_LEVEL not in attributes and (
        entity_id := lookup.get(BATTERY_SENSOR)
    ):
        linked[CONF_LINKED_BATTERY_SENSOR] = entity_id
    if domain == CAMERA_DOMAIN and (
        entity_id := lookup.get(MOTION_EVENT_SENSOR) or lookup.get(MOTION_SENSOR)
    ):
        linked[CONF_LINKED_MOTION_SENSOR] = entity_id
    if domain in (CAMERA_DOMAIN, LOCK_DOMAIN) and (
        entity_id := lookup.get(DOORBELL_EVENT_SENSOR)
    ):
        linked[CONF_LINKED_DOORBELL_SENSOR] = entity_id
    if domain in (FAN_DOMAIN, HUMIDIFIER_DOMAIN) and (
        entity_id := lookup.get(HUMIDITY_SENSOR)
    ):
        linked[CONF_LINKED_HUMIDITY_SENSOR] = entity_id
    if domain == FAN_DOMAIN:
        if entity_id := lookup.get(PM25_SENSOR):
            linked[CONF_TYPE] = TYPE_AIR_PURIFIER
            linked[CONF_LINKED_PM25_SENSOR] = entity_id
        if entity_id := lookup.get(TEMPERATURE_SENSOR):
            linked[CONF_LINKED_TEMPERATURE_SENSOR] = entity_id
    return linked


@callback
def async_detect_linked_sensors(
    hass: HomeAssistant, entity_id: str, unique_only: bool = True
) -> dict[str, Any]:
    """Return the linked sensors found on the device of an entity."""
    ent_reg = er.async_get(hass)
    if (
        (state := hass.states.get(entity_id)) is None
        or (ent_reg_ent := ent_reg.async_get(entity_id)) is None
        or ent_reg_ent.device_id is None
    ):
        return {}
    return linked_sensors(
        ent_reg_ent,
        async_device_lookup(ent_reg, ent_reg_ent.device_id, unique_only),
        state,
    )
