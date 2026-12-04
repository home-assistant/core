"""The Aladdin Connect Genie integration."""

from genie_partner_sdk.client import AladdinConnectClient

from homeassistant.const import CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import (
    aiohttp_client,
    config_entry_oauth2_flow,
    device_registry as dr,
)

from . import api
from .const import CONFIG_FLOW_MINOR_VERSION, CONFIG_FLOW_VERSION, DOMAIN
from .coordinator import AladdinConnectConfigEntry, AladdinConnectCoordinator

PLATFORMS: list[Platform] = [Platform.COVER, Platform.SENSOR]


async def async_setup_entry(
    hass: HomeAssistant, entry: AladdinConnectConfigEntry
) -> None:
    """Set up Aladdin Connect Genie from a config entry."""
    if CONF_TOKEN not in entry.data:
        # Entries created before the move to OAuth have no token
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="oauth_token_missing",
        )

    implementation = (
        await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, entry
        )
    )

    session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)

    await session.async_ensure_token_valid()

    client = AladdinConnectClient(
        api.AsyncConfigEntryAuth(aiohttp_client.async_get_clientsession(hass), session)
    )

    coordinator = AladdinConnectCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    remove_stale_devices(hass, entry)


async def async_unload_entry(
    hass: HomeAssistant, entry: AladdinConnectConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: AladdinConnectConfigEntry
) -> None:
    """Migrate old config."""
    if config_entry.version < CONFIG_FLOW_VERSION:
        new_data = {**config_entry.data}
        hass.config_entries.async_update_entry(
            config_entry,
            data=new_data,
            version=CONFIG_FLOW_VERSION,
            minor_version=CONFIG_FLOW_MINOR_VERSION,
        )


def remove_stale_devices(
    hass: HomeAssistant,
    config_entry: AladdinConnectConfigEntry,
) -> None:
    """Remove stale devices from device registry."""
    device_registry = dr.async_get(hass)
    device_entries = dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )
    all_device_ids = set(config_entry.runtime_data.data)

    for device_entry in device_entries:
        device_id: str | None = None
        for identifier in device_entry.identifiers:
            if identifier[0] == DOMAIN:
                device_id = identifier[1]
                break

        if device_id and device_id not in all_device_ids:
            device_registry.async_remove_device(device_entry.id)
