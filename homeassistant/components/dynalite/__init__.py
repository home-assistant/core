"""Support for the Dynalite networks."""

import re
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.typing import ConfigType

from .bridge import DynaliteBridge
from .const import CONF_AREA, CONF_CHANNEL, DEFAULT_PORT, DOMAIN, LOGGER, PLATFORMS
from .convert_config import convert_config
from .panel import async_register_dynalite_frontend
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type DynaliteConfigEntry = ConfigEntry[DynaliteBridge]

_DEVICE_UNIQUE_ID = re.compile(
    r"dynalite_area_(?P<area>\d+)"
    r"(?:_channel_(?P<channel>\d+)|_preset_\d+|_room_switch|_time_cover)"
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Dynalite platform."""
    async_setup_services(hass)

    await async_register_dynalite_frontend(hass)

    return True


async def async_entry_changed(hass: HomeAssistant, entry: DynaliteConfigEntry) -> None:
    """Reload entry since the data has changed."""
    bridge = entry.runtime_data
    if (entry.data[CONF_HOST], entry.data.get(CONF_PORT, DEFAULT_PORT)) != (
        bridge.host,
        bridge.port,
    ):
        # The library can't move its connection, so set up the entry again
        LOGGER.debug("Reloading entry %s for a new gateway address", entry.data)
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    removed = bridge.config_at_device_removal
    if removed is not None and removed != entry.data:
        # The library never re-adds a device it already created, so a removed
        # device only comes back after a full reload.
        LOGGER.debug("Reloading entry %s after a device removal", entry.data)
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    LOGGER.debug("Reconfiguring entry %s", entry.data)
    bridge.reload_config(entry.data)
    LOGGER.debug("Reconfiguring entry finished %s", entry.data)


async def async_setup_entry(hass: HomeAssistant, entry: DynaliteConfigEntry) -> None:
    """Set up a bridge from a config entry."""
    LOGGER.debug("Setting up entry %s", entry.data)
    bridge = DynaliteBridge(hass, convert_config(entry.data))

    if not await bridge.async_setup():
        raise ConfigEntryNotReady(f"Could not set up bridge at {bridge.host}")

    entry.runtime_data = bridge
    entry.async_on_unload(bridge.async_reset)
    entry.async_on_unload(entry.add_update_listener(async_entry_changed))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: DynaliteConfigEntry) -> None:
    """Unload a config entry."""
    LOGGER.debug("Unloading entry %s", entry.data)
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: DynaliteConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Allow removing a device whose area or channel is no longer configured."""
    if entry.state is not ConfigEntryState.LOADED:
        return False
    if any(
        identifier[0] == DOMAIN and _is_configured(entry, identifier[1])
        for identifier in device_entry.identifiers
    ):
        return False
    entry.runtime_data.config_at_device_removal = entry.data
    return True


def _as_int(value: Any) -> int | None:
    """Return a config key as an integer, or None if it is not numeric."""
    try:
        return int(value)
    except ValueError, TypeError:
        return None


def _is_configured(entry: DynaliteConfigEntry, unique_id: str) -> bool:
    """Return if the config still contains the area or channel of a device."""
    if not (match := _DEVICE_UNIQUE_ID.fullmatch(unique_id)):
        return True
    area = int(match["area"])
    # The config can hold aliases of one area, such as "181" and "0181"
    area_confs = [
        conf or {}
        for key, conf in (entry.data.get(CONF_AREA) or {}).items()
        if _as_int(key) == area
    ]
    if not area_confs:
        return False
    if match["channel"] is None:
        return True
    return int(match["channel"]) in {
        _as_int(channel)
        for conf in area_confs
        for channel in conf.get(CONF_CHANNEL) or {}
    }
