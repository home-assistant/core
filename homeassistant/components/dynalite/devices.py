"""Devices for the Dynalite integration.

A config entry is one Dynet network, shown as a service device. Each Dynet area
is a child device of it, and holds the area's entities.
"""

import re
from typing import Any

from homeassistant.components.automation import (
    DOMAIN as AUTOMATION_DOMAIN,
    automations_with_device,
)
from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN, scripts_with_device
from homeassistant.const import ATTR_RESTORED, CONF_NAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .bridge import DynaliteBridge, DynaliteConfigEntry
from .const import CONF_AREA, CONF_AUTO_DISCOVER, CONF_TEMPLATE, DOMAIN, LOGGER

# Device identifiers only need to be unique within a config entry
NETWORK_IDENTIFIER = (DOMAIN, "network")
# Unique IDs of the entities that autodiscovery can add, without the entry's ID
_DISCOVERABLE = re.compile(r"^area_(\d+)_(channel|preset)_(\d+)$")


def area_identifier(area: int) -> tuple[str, str]:
    """Return the device identifier of a Dynet area."""
    return (DOMAIN, f"area_{area}")


def area_configs(entry: DynaliteConfigEntry) -> dict[int, dict[str, Any]]:
    """Return the settings of the configured areas, by area number.

    Keys can be zero-padded, and an area without settings can be stored as None.
    """
    return {
        int(area): config or {}
        for area, config in (entry.data.get(CONF_AREA) or {}).items()
        if str(area).isdecimal()
    }


@callback
def async_create_network_device(
    hass: HomeAssistant, entry: DynaliteConfigEntry
) -> dr.DeviceEntry:
    """Create or update the device of the network."""
    return dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        entry_type=dr.DeviceEntryType.SERVICE,
        identifiers={NETWORK_IDENTIFIER},
        manufacturer="Dynalite",
        name=entry.title,
    )


@callback
def async_update_area_names(hass: HomeAssistant, entry: DynaliteConfigEntry) -> None:
    """Rename the devices of areas that got another name in the config.

    Home Assistant only takes a device's name from its entities when they are
    added. A name that the user gave the device stays.
    """
    dev_reg = dr.async_get(hass)
    for area, config in area_configs(entry).items():
        device = dev_reg.async_get_child_device_by_identifier(
            area_identifier(area), entry.entry_id
        )
        name = config.get(CONF_NAME, f"Area {area}")
        if device and device.name != name:
            dev_reg.async_update_child_device(device.id, name=name)


def is_removable_device(entry: DynaliteConfigEntry, device: dr.AnyDeviceEntry) -> bool:
    """Return if the user may delete a device.

    That is an area that is no longer configured, or a device left over from the
    migration to one device per area.
    """
    if isinstance(device, dr.ChildDeviceEntry):
        return not any(
            area_identifier(area) in device.identifiers for area in area_configs(entry)
        )
    return NETWORK_IDENTIFIER not in device.identifiers


@callback
def async_get_unconfigured_entities(
    hass: HomeAssistant, entry: DynaliteConfigEntry, bridge: DynaliteBridge
) -> list[er.RegistryEntry]:
    """Return the entities that the config no longer has.

    The bridge must not have its platforms yet, as it gives them its devices.
    """
    configured = {
        (platform, bridge.entity_unique_id(device.unique_id))
        for platform, devices in bridge.waiting_devices.items()
        for device in devices
    }
    configured_ids = {unique_id for _, unique_id in configured}
    areas = area_configs(entry)
    unconfigured: list[er.RegistryEntry] = []
    for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        if (entity.domain, entity.unique_id) in configured:
            continue
        if (
            entry.data.get(CONF_AUTO_DISCOVER)
            # Else it is configured as another type
            and entity.unique_id not in configured_ids
            and (
                match := _DISCOVERABLE.match(
                    entity.unique_id.removeprefix(f"{entry.entry_id}_")
                )
            )
            # A template hides what is discovered in its area
            and not areas.get(int(match[1]), {}).get(CONF_TEMPLATE)
        ):
            # It was found on the bus, and may be found again
            continue
        unconfigured.append(entity)
    return unconfigured


@callback
def async_remove_unconfigured_entities(
    hass: HomeAssistant, entry: DynaliteConfigEntry, bridge: DynaliteBridge
) -> None:
    """Remove entities that the config no longer has, before the platforms load.

    The bridge removes them when a config is applied in place. This is for
    changes that were not, such as ones saved while the gateway was unreachable.
    """
    for entity in async_get_unconfigured_entities(hass, entry, bridge):
        LOGGER.debug("Removing %s, which is not configured", entity.entity_id)
        er.async_get(hass).async_remove(entity.entity_id)


@callback
def async_remove_hidden_entities(
    hass: HomeAssistant, entry: DynaliteConfigEntry
) -> None:
    """Remove discovered entities that an area's new template hides.

    The bridge only removes the ones that were seen on the bus since it started.
    """
    areas = area_configs(entry)
    ent_reg = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        match = _DISCOVERABLE.match(entity.unique_id.removeprefix(f"{entry.entry_id}_"))
        if not match:
            continue
        area = areas.get(int(match[1]), {})
        configured = {int(number) for number in area.get(match[2]) or {}}
        if area.get(CONF_TEMPLATE) and int(match[3]) not in configured:
            LOGGER.debug("Removing %s, which a template hides", entity.entity_id)
            ent_reg.async_remove(entity.entity_id)


def _has_unknown_references(hass: HomeAssistant) -> bool:
    """Return if the devices that an automation or script uses are unknown.

    That is one that is disabled in the entity registry, or that is not valid. One
    that was deleted can stay in the entity registry, and doesn't count.
    """
    domains = (AUTOMATION_DOMAIN, SCRIPT_DOMAIN)
    return any(
        entity.disabled and entity.domain in domains
        for entity in er.async_get(hass).entities.values()
    ) or any(
        state.state == STATE_UNAVAILABLE
        and not (
            state.attributes.get(ATTR_RESTORED)
            and state.domain in hass.config.components
        )
        for state in hass.states.async_all(domains)
    )


@callback
def async_remove_leftover_devices(
    hass: HomeAssistant, entry: DynaliteConfigEntry
) -> None:
    """Remove devices that the migration to one device per area left empty.

    Ones that an automation or script uses are kept until the user deletes them,
    so the user can see what the automation was for. This can only run once
    automations and scripts are loaded.
    """
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    if _has_unknown_references(hass):
        return
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        if (
            NETWORK_IDENTIFIER in device.identifiers
            or er.async_entries_for_device(
                ent_reg, device.id, include_disabled_entities=True
            )
            or automations_with_device(hass, device.id)
            or scripts_with_device(hass, device.id)
        ):
            continue
        LOGGER.debug("Removing unused device %s", device.name)
        dev_reg.async_remove_device(device.id)
