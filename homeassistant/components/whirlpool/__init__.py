"""The Whirlpool Appliances integration."""

from aiohttp import ClientError
from whirlpool.appliancesmanager import AppliancesManager
from whirlpool.auth import AccountLockedError as WhirlpoolAccountLocked, Auth
from whirlpool.backendselector import BackendSelector
from whirlpool.oven import Cavity as OvenCavity

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_REGION, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import BRANDS_CONF_MAP, CONF_BRAND, DOMAIN, REGIONS_CONF_MAP
from .entity import WhirlpoolOvenEntity

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.FAN,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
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

    # A 504 on the owned-appliance list can look like an empty account.
    # Retry instead of loading with no devices and leaving entities unavailable.
    if not (
        appliances_manager.aircons
        or appliances_manager.washers
        or appliances_manager.dryers
        or appliances_manager.ovens
        or appliances_manager.microwaves
        or appliances_manager.refrigerators
        or appliances_manager.unsupported_appliances
    ):
        await appliances_manager.disconnect()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        )

    entry.runtime_data = appliances_manager

    _async_migrate_single_oven_unique_ids(hass, entry)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: WhirlpoolConfigEntry) -> None:
    """Unload a config entry."""
    await entry.runtime_data.disconnect()
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


@callback
def _async_migrate_single_oven_unique_ids(
    hass: HomeAssistant, entry: WhirlpoolConfigEntry
) -> None:
    """Add the cavity suffix to the unique IDs of single-cavity ovens."""
    entity_registry = er.async_get(hass)
    entity_entries = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    for oven in entry.runtime_data.ovens:
        cavities = [
            cavity for cavity in OvenCavity if oven.get_oven_cavity_exists(cavity)
        ]
        # Old IDs have no suffix when only one cavity was detected, whichever it was.
        # If both are detected now, we can't tell which one an old ID was for.
        if len(cavities) != 1:
            continue
        suffix = WhirlpoolOvenEntity.unique_id_cavity_suffix(cavities[0])
        for entity_entry in entity_entries:
            unique_id = entity_entry.unique_id
            if not unique_id.startswith(f"{oven.said}-") or unique_id.endswith(
                ("_upper", "_lower")
            ):
                continue
            new_unique_id = f"{unique_id}{suffix}"
            # If both cavities were detected in the past, an entity with the right ID
            # already exists, so there is nothing to migrate.
            if entity_registry.async_get_entity_id(
                entity_entry.domain, DOMAIN, new_unique_id
            ):
                continue
            entity_registry.async_update_entity(
                entity_entry.entity_id, new_unique_id=new_unique_id
            )
