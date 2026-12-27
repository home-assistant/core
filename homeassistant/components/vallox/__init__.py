"""Support for Vallox ventilation units."""

import ipaddress

import probatio
from vallox_websocket_api import Vallox

from homeassistant.const import CONF_HOST, CONF_NAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import DEFAULT_NAME, DOMAIN
from .coordinator import ValloxConfigEntry, ValloxDataUpdateCoordinator
from .services import async_setup_services

CONFIG_SCHEMA = probatio.Schema(
    probatio.All(
        cv.deprecated(DOMAIN),
        {
            DOMAIN: probatio.Schema(
                {
                    probatio.Required(CONF_HOST): probatio.All(
                        ipaddress.ip_address, cv.string
                    ),
                    probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
                }
            )
        },
    ),
    extra=probatio.ALLOW_EXTRA,
)

PLATFORMS: list[str] = [
    Platform.BINARY_SENSOR,
    Platform.DATE,
    Platform.FAN,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]


@callback
def _async_try_set_unique_id_from_device(
    hass: HomeAssistant, entry: ValloxConfigEntry
) -> None:
    """Try to set the unique ID of an entry that was created before entries had one.

    An entry is supposed to have only a single device, identified by the UUID of its
    unit. If that is the case, use this UUID as the unique ID.
    """
    device_registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    if len(devices) != 1:
        return

    uuid = next(
        identifier for domain, identifier in devices[0].identifiers if domain == DOMAIN
    )

    # Do not set the unique ID if another entry has the same unit, for example because
    # it was added again at a new address. Only one entry can have the ID, and without
    # connecting to the unit first, it is unclear which entry has the right address.
    if any(
        other_entry.unique_id == uuid
        or device_registry.async_get_device_by_identifier(
            (DOMAIN, uuid), other_entry.entry_id
        )
        for other_entry in hass.config_entries.async_entries(DOMAIN)
        if other_entry is not entry
    ):
        return

    hass.config_entries.async_update_entry(entry, unique_id=uuid)


@callback
def _async_set_unique_id_from_unit(
    hass: HomeAssistant, entry: ValloxConfigEntry, uuid: str
) -> None:
    """Set the unique ID of a legacy entry to the UUID of the unit that answers."""
    # An unknown unit must not replace the devices of the entry.
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    if devices and not any((DOMAIN, uuid) in device.identifiers for device in devices):
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="different_unit",
            translation_placeholders={"host": entry.data[CONF_HOST]},
        )

    # Corner case: another entry already has the same unit.
    if other_entry := hass.config_entries.async_entry_for_domain_unique_id(
        DOMAIN, uuid
    ):
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="duplicate_entry",
            translation_placeholders={"host": other_entry.data[CONF_HOST]},
        )

    hass.config_entries.async_update_entry(entry, unique_id=uuid)


@callback
def _async_remove_stale_devices(
    hass: HomeAssistant, entry: ValloxConfigEntry, uuid: str
) -> None:
    """Remove stale devices.

    Legacy entries can have more than one device, for example after replacing a unit.
    """
    device_registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if (DOMAIN, uuid) not in device.identifiers:
            device_registry.async_remove_device(device.id)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Vallox integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ValloxConfigEntry) -> None:
    """Set up the client and boot the platforms."""
    host = entry.data[CONF_HOST]

    if entry.unique_id is None:
        # Do this before connecting. If the unit's address has changed, the entry needs
        # a unique ID to be reconfigured.
        _async_try_set_unique_id_from_device(hass, entry)

    client = Vallox(host)

    coordinator = ValloxDataUpdateCoordinator(hass, entry, client)

    await coordinator.async_config_entry_first_refresh()

    uuid = str(coordinator.data.uuid)
    if entry.unique_id is None:
        _async_set_unique_id_from_unit(hass, entry, uuid)

    _async_remove_stale_devices(hass, entry, uuid)

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: ValloxConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
