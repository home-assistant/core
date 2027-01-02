"""Support for LIFX."""

from lifx import Device, LifxError
import probatio

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .const import CONF_SERIAL, DATA_LIFX_MANAGER, DOMAIN, LOGGER
from .coordinator import LIFXConfigEntry, LIFXUpdateCoordinator
from .discovery import async_setup_discovery
from .entity import async_repair_device_registry
from .manager import LIFXManager
from .migration import async_migrate_components, async_migrate_serials
from .repairs import async_deprecate_infrared_select
from .services import async_setup_services
from .util import async_resolve_host, normalize_serial

CONF_SERVER = "server"
CONF_BROADCAST = "broadcast"


INTERFACE_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_SERVER): cv.string,
        probatio.Optional(CONF_PORT): probatio.Port(),
        probatio.Optional(CONF_BROADCAST): cv.string,
    }
)

CONFIG_SCHEMA = probatio.All(
    cv.deprecated(DOMAIN, breaks_in_ha_version="2027.6.0"),
    probatio.Schema(
        {
            DOMAIN: {
                LIGHT_DOMAIN: probatio.Schema(
                    probatio.All(probatio.EnsureList(), [INTERFACE_SCHEMA])
                )
            }
        },
        extra=probatio.ALLOW_EXTRA,
    ),
)


PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
]


def invalid_serial_issue_id(entry_id: str) -> str:
    """Return the repair issue ID for an entry whose serial cannot be migrated."""
    return f"invalid_serial_{entry_id}"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the LIFX component."""
    async_setup_services(hass)
    hass.data[DATA_LIFX_MANAGER] = LIFXManager(hass)
    async_setup_discovery(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: LIFXConfigEntry) -> None:
    """Migrate a LIFX config entry to the current version."""
    if entry.version == 1:
        await _async_migrate_to_version_2(hass, entry)
    # The legacy shared entry stays at version 1 while it is removed
    if entry.version == 2 and entry.minor_version < 2:
        async_migrate_components(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=2)


async def _async_migrate_to_version_2(
    hass: HomeAssistant, entry: LIFXConfigEntry
) -> None:
    """Migrate a LIFX config entry to version 2."""
    if entry.unique_id is None or entry.unique_id == DOMAIN:
        # The shared entry that predates one entry per device holds no host for
        # any of them, so there is nothing to migrate with: it is dropped and
        # its devices are offered again by discovery, which is how they were
        # found in the first place
        LOGGER.debug("Removing the legacy LIFX config entry %s", entry.entry_id)
        hass.async_create_task(hass.config_entries.async_remove(entry.entry_id))
        return

    await async_migrate_serials(hass, entry)
    try:
        serial = normalize_serial(entry.unique_id)
    except ValueError as err:
        # Nothing can make the entry usable, so it is left for the user to
        # remove rather than retried
        ir.async_create_issue(
            hass,
            DOMAIN,
            invalid_serial_issue_id(entry.entry_id),
            config_entry_id=entry.entry_id,
            data={"entry_id": entry.entry_id},
            is_fixable=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key="invalid_serial",
            translation_placeholders={
                "title": entry.title,
                "unique_id": entry.unique_id,
            },
        )
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="invalid_serial",
            translation_placeholders={"unique_id": entry.unique_id},
        ) from err
    hass.config_entries.async_update_entry(
        entry,
        unique_id=serial,
        data={
            CONF_HOST: entry.data[CONF_HOST],
            CONF_SERIAL: serial,
        },
        version=2,
    )


async def async_setup_entry(hass: HomeAssistant, entry: LIFXConfigEntry) -> None:
    """Set up LIFX from a config entry."""
    # The legacy shared entry is being removed by the migration
    if entry.unique_id is None or entry.unique_id == DOMAIN:
        return
    host = entry.data[CONF_HOST]
    try:
        # An entry created before the migration to lifx-async can hold a
        # hostname, which the library rejects, so it is resolved every time
        # rather than rewritten into the entry behind the user's back
        device = await Device.connect(
            ip=await async_resolve_host(hass, host), serial=entry.data[CONF_SERIAL]
        )
    # An unresolvable hostname raises OSError and a serial the library will not
    # accept raises ValueError
    except (LifxError, OSError, ValueError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": host},
        ) from err
    entry.async_on_unload(device.close)

    coordinator = LIFXUpdateCoordinator(hass, entry, device)
    await coordinator.async_config_entry_first_refresh()
    async_repair_device_registry(hass, entry, coordinator.data)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # The issue names the number entity, which only exists once it is set up
    async_deprecate_infrared_select(hass, entry)


async def async_unload_entry(hass: HomeAssistant, entry: LIFXConfigEntry) -> None:
    """Unload a config entry."""
    # The legacy shared entry was never set up
    if entry.unique_id is None or entry.unique_id == DOMAIN:
        return
    manager = hass.data[DATA_LIFX_MANAGER]
    try:
        # The device is about to be closed out from under any running effect
        await manager.async_stop_effects(entry.runtime_data.device)
    except LifxError as err:
        # Restoring the pre-effect state is best effort: an unreachable device
        # is the usual reason an entry is being unloaded in the first place
        LOGGER.debug("Could not stop the effects running on %s: %s", entry.title, err)
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
