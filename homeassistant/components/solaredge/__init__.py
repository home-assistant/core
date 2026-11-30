"""The SolarEdge integration."""

from homeassistant.const import CONF_API_KEY, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)

from .const import CONF_SITE_ID, DATA_MODULES_COORDINATOR, DOMAIN
from .coordinator import SolarEdgeModulesCoordinator, SolarEdgeV2Coordinator
from .types import SolarEdgeConfigEntry, SolarEdgeData
from .v2_runtime import battery_serials

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: SolarEdgeConfigEntry) -> None:
    """Set up SolarEdge from a config entry."""
    entry.runtime_data = SolarEdgeData()

    if entry.data.get("api_version") == 2:
        implementation = await async_get_config_entry_implementation(hass, entry)
        v2_coordinator = SolarEdgeV2Coordinator(
            hass, entry, OAuth2Session(hass, entry, implementation)
        )
        await v2_coordinator.async_config_entry_first_refresh()
        entry.runtime_data["v2_coordinator"] = v2_coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    elif CONF_API_KEY in entry.data:
        # SolarEdge retired API keys; reauthentication links the site with OAuth.
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="api_key_retired"
        )

    # Setup for username/password (modules statistics)
    if CONF_USERNAME in entry.data:
        coordinator = SolarEdgeModulesCoordinator(hass, entry)
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data[DATA_MODULES_COORDINATOR] = coordinator


async def async_unload_entry(hass: HomeAssistant, entry: SolarEdgeConfigEntry) -> None:
    """Unload SolarEdge config entry."""
    if "v2_coordinator" not in entry.runtime_data:
        return  # Nothing to unload

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: SolarEdgeConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Allow removing only devices the site no longer reports."""
    if config_entry.data.get("api_version") != 2:
        return True
    site_id = config_entry.data[CONF_SITE_ID]
    current = {site_id}
    # Home Assistant removes runtime_data when the entry is unloaded.
    runtime_data = getattr(config_entry, "runtime_data", None) or {}
    if coordinator := runtime_data.get("v2_coordinator"):
        current.update(
            f"{site_id}_{serial}"
            for serial in battery_serials(coordinator.state["inventory"])
        )
    return not any(
        domain == DOMAIN and identifier in current
        for domain, identifier in device_entry.identifiers
    )
