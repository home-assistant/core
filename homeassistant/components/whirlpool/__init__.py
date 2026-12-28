"""The Whirlpool Appliances integration."""

from aiohttp import ClientError
from whirlpool.appliancesmanager import AppliancesManager
from whirlpool.auth import AccountLockedError as WhirlpoolAccountLocked, Auth
from whirlpool.backendselector import BackendSelector

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_REGION, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import BRANDS_CONF_MAP, CONF_BRAND, DOMAIN, REGIONS_CONF_MAP

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
]

type WhirlpoolConfigEntry = ConfigEntry[AppliancesManager]


async def async_setup_entry(hass: HomeAssistant, entry: WhirlpoolConfigEntry) -> None:
    """Set up Whirlpool Sixth Sense from a config entry."""
    session = async_get_clientsession(hass)
    region = REGIONS_CONF_MAP[entry.data.get(CONF_REGION, "EU")]
    brand = BRANDS_CONF_MAP[entry.data.get(CONF_BRAND, "Whirlpool")]
    backend_selector = BackendSelector(brand, region)

    auth = Auth(
        backend_selector, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD], session
    )
    try:
        await auth.do_auth(store=False)
    except (ClientError, TimeoutError) as ex:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from ex
    except WhirlpoolAccountLocked as ex:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="account_locked"
        ) from ex

    if not auth.is_access_token_valid():
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        )

    appliances_manager = AppliancesManager(backend_selector, auth, session)
    if not await appliances_manager.connect():
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        )

    entry.runtime_data = appliances_manager

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: WhirlpoolConfigEntry) -> None:
    """Unload a config entry."""
    await entry.runtime_data.disconnect()
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: WhirlpoolConfigEntry) -> None:
    """Migrate an old config entry."""
    if entry.version == 1 and entry.minor_version < 2:
        entity_registry = er.async_get(hass)

        @callback
        def _migrate_unique_id(
            entity_entry: er.RegistryEntry,
        ) -> dict[str, str] | None:
            """Remove the upper oven cavity suffix from the unique ID."""
            if not entity_entry.unique_id.endswith("_upper"):
                return None
            new_unique_id = entity_entry.unique_id.removesuffix("_upper")
            # Make sure a conflicting entity is removed. It can exist if the oven was
            # reported as single-cavity in the past and later as dual-cavity.
            if stale_entity_id := entity_registry.async_get_entity_id(
                entity_entry.domain, DOMAIN, new_unique_id
            ):
                entity_registry.async_remove(stale_entity_id)
            return {"new_unique_id": new_unique_id}

        await er.async_migrate_entries(hass, entry.entry_id, _migrate_unique_id)
        hass.config_entries.async_update_entry(entry, minor_version=2)
