"""The duotecno integration."""

import logging
import re

from duotecno.controller import PyDuotecno
from duotecno.exceptions import InvalidPassword, LoadFailure

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.LIGHT,
    Platform.SWITCH,
]

# Unique ids from before multiple gateways were supported: "<node>-<unit>".
_OLD_UNIQUE_ID = re.compile(r"^\d+-\d+$")


type DuotecnoConfigEntry = ConfigEntry[PyDuotecno]


def id_prefix(entry: DuotecnoConfigEntry) -> str:
    """Prefix of the entity unique ids and device identifiers of a gateway.

    The gateway's fixed hardware address when known, else the config entry id.
    """
    return entry.unique_id or entry.entry_id


async def async_setup_entry(hass: HomeAssistant, entry: DuotecnoConfigEntry) -> None:
    """Set up duotecno from a config entry."""

    controller = PyDuotecno(session=async_get_clientsession(hass))
    try:
        await controller.connect(
            entry.data[CONF_HOST], entry.data[CONF_PORT], entry.data[CONF_PASSWORD]
        )
    except (OSError, InvalidPassword, LoadFailure) as err:
        await controller.disconnect()
        raise ConfigEntryNotReady from err

    # Only loading the installer's export reads the hardware address.
    if controller.gateway_id is None:
        await controller.fetch_gateway_info()
    gateway_id = controller.gateway_id
    if entry.unique_id is not None and gateway_id not in (None, entry.unique_id):
        # Another gateway now answers at this address, e.g. after a DHCP change.
        await controller.disconnect()
        raise ConfigEntryNotReady(
            f"Gateway {gateway_id} answers at {entry.data[CONF_HOST]}, "
            f"expected {entry.unique_id}"
        )

    _async_migrate_ids(hass, entry, gateway_id)

    entry.runtime_data = controller
    entry.async_on_unload(controller.disconnect)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


@callback
def _async_migrate_ids(
    hass: HomeAssistant, entry: DuotecnoConfigEntry, gateway_id: str | None
) -> None:
    """Give entries from before multi-gateway support gateway-scoped ids.

    Old entities ("<node>-<unit>") and devices ("<node>") are renamed in place,
    so their entity ids, history and automations stay as they are.
    """
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    entities = er.async_entries_for_config_entry(ent_reg, entry.entry_id)
    devices = dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
    old_entities = [e for e in entities if _OLD_UNIQUE_ID.match(e.unique_id)]
    old_devices = [
        device
        for device in devices
        if any(
            domain == DOMAIN and identifier.isdigit()
            for domain, identifier in device.identifiers
        )
    ]
    entry_prefix = f"{entry.entry_id}-"
    uses_entry_prefix = any(
        e.unique_id.startswith(entry_prefix) for e in entities
    ) or any(
        domain == DOMAIN and identifier.startswith(entry_prefix)
        for device in devices
        for domain, identifier in device.identifiers
    )

    # The gateway id becomes the entry's unique id only while no entity or
    # device uses the config entry id as its prefix.
    if (
        entry.unique_id is None
        and gateway_id is not None
        and not uses_entry_prefix
        and not any(
            other.unique_id == gateway_id
            for other in hass.config_entries.async_entries(DOMAIN)
        )
    ):
        hass.config_entries.async_update_entry(entry, unique_id=gateway_id)

    if not old_entities and not old_devices:
        return

    prefix = id_prefix(entry)
    _LOGGER.debug(
        "Migrating %s entities and %s devices to id prefix %s",
        len(old_entities),
        len(old_devices),
        prefix,
    )
    for entity in old_entities:
        ent_reg.async_update_entity(
            entity.entity_id, new_unique_id=f"{prefix}-{entity.unique_id}"
        )
    for device in old_devices:
        dev_reg.async_update_device(
            device.id,
            new_identifiers={
                (domain, f"{prefix}-{identifier}")
                if domain == DOMAIN and identifier.isdigit()
                else (domain, identifier)
                for domain, identifier in device.identifiers
            },
        )


async def async_unload_entry(hass: HomeAssistant, entry: DuotecnoConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
