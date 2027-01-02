"""The Coolmaster integration."""

from pycoolmasternet_async import CoolMasterNet

from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import (
    CONF_READ_TIMEOUT,
    CONF_SEND_WAKEUP_PROMPT,
    CONF_SWING_SUPPORT,
    DEFAULT_READ_TIMEOUT,
    DOMAIN,
    SWING_SUPPORT_READ_TIMEOUT,
)
from .coordinator import CoolmasterConfigEntry, CoolmasterDataUpdateCoordinator

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.CLIMATE, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: CoolmasterConfigEntry) -> None:
    """Set up Coolmaster from a config entry."""
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]
    send_wakeup_prompt = entry.data.get(CONF_SEND_WAKEUP_PROMPT, False)
    swing_support = entry.data.get(CONF_SWING_SUPPORT, False)
    # Swing support adds a request per unit, done in parallel, which slows
    # down the bridge's responses, so it needs a longer default timeout.
    read_timeout = entry.data.get(
        CONF_READ_TIMEOUT,
        SWING_SUPPORT_READ_TIMEOUT if swing_support else DEFAULT_READ_TIMEOUT,
    )
    coolmaster = CoolMasterNet(
        host,
        port,
        send_initial_line_feed=send_wakeup_prompt,
        read_timeout=read_timeout,
        swing_support=swing_support,
    )
    try:
        info = await coolmaster.info()
        if not info:
            raise ConfigEntryNotReady
    except OSError as error:
        raise ConfigEntryNotReady from error
    coordinator = CoolmasterDataUpdateCoordinator(hass, entry, coolmaster, info)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await _async_migrate_unique_ids(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def _async_migrate_unique_ids(
    hass: HomeAssistant, entry: CoolmasterConfigEntry
) -> None:
    """Migrate entities and devices to config-entry-scoped unique IDs.

    Unique IDs used to be the raw unit ID (e.g. L5.002). Unit IDs are only
    unique within a single CoolMasterNet device, so two devices reporting
    the same unit IDs collided and the second device's entities were
    silently dropped.
    """
    prefix = f"{entry.entry_id}-"

    @callback
    def _migrate(entity_entry: er.RegistryEntry) -> dict[str, str] | None:
        if entity_entry.unique_id.startswith(prefix):
            return None
        return {"new_unique_id": f"{prefix}{entity_entry.unique_id}"}

    await er.async_migrate_entries(hass, entry.entry_id, _migrate)

    dev_reg = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        # Prefix every identifier owned by this entry, including units that
        # are currently not reported (e.g. offline), so a returning unit
        # reuses its migrated device instead of creating a duplicate.
        new_identifiers = {
            (domain, ident)
            if domain != DOMAIN or ident.startswith(prefix)
            else (domain, f"{prefix}{ident}")
            for domain, ident in device.identifiers
        }
        if new_identifiers != device.identifiers:
            dev_reg.async_update_device(device.id, new_identifiers=new_identifiers)


async def async_unload_entry(hass: HomeAssistant, entry: CoolmasterConfigEntry) -> None:
    """Unload a Coolmaster config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: CoolmasterConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Remove a config entry from a device."""
    return not device_entry.identifiers.intersection(
        (DOMAIN, f"{config_entry.entry_id}-{unit_id}")
        for unit_id in config_entry.runtime_data.data
    )
