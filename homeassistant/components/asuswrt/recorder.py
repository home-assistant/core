"""Recorder platform for AsusWrt."""

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, SENSORS_CONNECTED_DEVICE

LEGACY_UNIT_DEVICES = "Devices"


@callback
def async_custom_equivalent_units(
    hass: HomeAssistant,
) -> dict[str, dict[str | None, str]]:
    """Return custom equivalent units per entity id.

    The devices connected sensor reported the unit "Devices" before its unit
    was translated. The translated unit depends on the language, so the
    legacy unit maps to the unit the sensor reports now.
    """
    entity_registry = er.async_get(hass)

    return {
        registry_entry.entity_id: {LEGACY_UNIT_DEVICES: unit}
        for config_entry in hass.config_entries.async_entries(DOMAIN)
        for registry_entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        if registry_entry.domain == SENSOR_DOMAIN
        and registry_entry.unique_id.endswith(SENSORS_CONNECTED_DEVICE[0])
        and (state := hass.states.get(registry_entry.entity_id)) is not None
        and (unit := state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT))
    }
