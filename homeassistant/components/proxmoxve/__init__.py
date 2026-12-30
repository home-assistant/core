"""Support for Proxmox VE."""

import asyncio
import logging

from homeassistant.const import CONF_TOKEN, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import (
    AUTH_OTHER,
    AUTH_PAM,
    AUTH_PVE,
    CONF_AUTH_METHOD,
    CONF_REALM,
    DEFAULT_REALM,
    DOMAIN,
)
from .coordinator import (
    ProxmoxAgentCoordinator,
    ProxmoxConfigEntry,
    ProxmoxGuestMacCoordinator,
    ProxmoxRuntimeData,
    ProxmoxSoftwareCoordinator,
    ProxmoxStatusCoordinator,
    node_device_info,
)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.UPDATE,
]


_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> None:
    """Set up a ProxmoxVE from a config entry."""
    status_coordinator = ProxmoxStatusCoordinator(hass, entry)
    await status_coordinator.async_config_entry_first_refresh()
    software_coordinator = ProxmoxSoftwareCoordinator(hass, entry, status_coordinator)
    agent_coordinator = ProxmoxAgentCoordinator(hass, entry, status_coordinator)
    guest_mac_coordinator = ProxmoxGuestMacCoordinator(hass, entry, status_coordinator)
    await asyncio.gather(
        software_coordinator.async_config_entry_first_refresh(),
        # Guest agents are optional, so failing to ping them does not fail the setup
        agent_coordinator.async_refresh(),
    )

    entry.runtime_data = ProxmoxRuntimeData(
        status=status_coordinator,
        software=software_coordinator,
        agent=agent_coordinator,
        guest_macs=guest_mac_coordinator,
    )

    # Register node devices before forwarding platforms so that child devices
    # (VMs, containers, storages) can deterministically resolve their via_device.
    device_registry = dr.async_get(hass)
    for node_data in status_coordinator.data.values():
        device_registry.async_get_or_create_from_info(
            config_entry_id=entry.entry_id,
            device_info=node_device_info(status_coordinator, node_data),
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Read the MACs once the guest devices exist, without holding up the setup
    entry.async_create_background_task(
        hass, guest_mac_coordinator.async_refresh(), f"{DOMAIN}_guest_macs"
    )


async def async_migrate_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> None:
    """Migrate old config entries."""

    # Migration for only the old binary sensors to new unique_id format
    if entry.version < 2:
        ent_reg = er.async_get(hass)
        for entity_entry in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
            new_unique_id = (
                f"{entry.entry_id}_{entity_entry.unique_id.split('_')[-2]}_status"
            )

            _LOGGER.debug(
                "Migrating entity %s from old unique_id %s to new unique_id %s",
                entity_entry.entity_id,
                entity_entry.unique_id,
                new_unique_id,
            )
            ent_reg.async_update_entity(
                entity_entry.entity_id, new_unique_id=new_unique_id
            )

        hass.config_entries.async_update_entry(entry, version=2)

    # Migration for additional configuration options added to support API tokens
    if entry.version < 3:
        data = dict(entry.data)
        # If CONF_REALM wasn't there yet, extract from username
        if CONF_REALM not in data:
            data[CONF_REALM] = DEFAULT_REALM
            if "@" in data.get(CONF_USERNAME, ""):
                username, realm = data[CONF_USERNAME].split("@", 1)
                data[CONF_USERNAME] = username
                data[CONF_REALM] = realm

        realm = data[CONF_REALM]

        # If the realm is one of the base providers,
        # set the provider to match the realm.
        data[CONF_AUTH_METHOD] = realm if realm in (AUTH_PAM, AUTH_PVE) else AUTH_OTHER
        data.setdefault(CONF_TOKEN, False)

        hass.config_entries.async_update_entry(entry, data=data, version=3)


async def async_unload_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
