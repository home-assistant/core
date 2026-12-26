"""The duotecno integration."""

import logging
import re

from duotecno.controller import PyDuotecno
from duotecno.exceptions import InvalidPassword, LoadFailure

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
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

# Ids from before multiple gateways were supported.
_OLD_ENTITY_ID = re.compile(r"^\d+-\d+$")  # "<node>-<unit>"
_OLD_DEVICE_ID = re.compile(r"^\d+$")  # "<node>"


type DuotecnoConfigEntry = ConfigEntry[PyDuotecno]


def id_prefix(entry: DuotecnoConfigEntry) -> str:
    """Prefix of the entity unique ids and device identifiers of a gateway.

    The gateway's fixed hardware address when known, else the config entry id.
    """
    return entry.unique_id or entry.entry_id


async def async_setup_entry(hass: HomeAssistant, entry: DuotecnoConfigEntry) -> None:
    """Set up duotecno from a config entry."""

    controller = PyDuotecno(session=async_get_clientsession(hass))
    # Also runs when the setup below fails or is cancelled.
    entry.async_on_unload(controller.disconnect)
    try:
        await controller.connect(
            entry.data[CONF_HOST], entry.data[CONF_PORT], entry.data[CONF_PASSWORD]
        )
        # Only loading the installer's export reads the hardware address.
        if controller.gateway_id is None:
            await controller.fetch_gateway_info()
    except (OSError, InvalidPassword, LoadFailure) as err:
        raise ConfigEntryNotReady from err

    gateway_id = controller.gateway_id
    if entry.unique_id is not None and gateway_id != entry.unique_id:
        # Another gateway may answer at this address now, e.g. after a DHCP
        # change; also when it doesn't tell its hardware address.
        raise ConfigEntryNotReady(
            f"Gateway {gateway_id or 'without a hardware address'} answers at "
            f"{entry.data[CONF_HOST]}, expected {entry.unique_id}"
        )

    if (
        entry.unique_id is None
        and gateway_id is not None
        and any(
            other.unique_id == gateway_id
            for other in hass.config_entries.async_entries(DOMAIN)
        )
    ):
        raise ConfigEntryError(f"Gateway {gateway_id} is already set up")

    _async_migrate_ids(hass, entry, gateway_id)

    entry.runtime_data = controller
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


@callback
def _async_migrate_ids(
    hass: HomeAssistant, entry: DuotecnoConfigEntry, gateway_id: str | None
) -> None:
    """Give the entities and devices of a gateway gateway-scoped ids.

    Ids from before multi-gateway support, and ids prefixed with the config
    entry id while the gateway's hardware address was unknown, are renamed in
    place, so entity ids, history and automations stay as they are.
    """
    if entry.unique_id is None and gateway_id is not None:
        hass.config_entries.async_update_entry(entry, unique_id=gateway_id)

    prefix = id_prefix(entry)
    entry_prefix = f"{entry.entry_id}-"

    def new_id(old_id: str, old_format: re.Pattern[str]) -> str | None:
        if old_format.match(old_id):
            return f"{prefix}-{old_id}"
        if prefix != entry.entry_id and old_id.startswith(entry_prefix):
            return f"{prefix}-{old_id.removeprefix(entry_prefix)}"
        return None

    ent_reg = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if (unique_id := new_id(entity.unique_id, _OLD_ENTITY_ID)) is not None:
            _LOGGER.debug("Migrating %s to %s", entity.unique_id, unique_id)
            ent_reg.async_update_entity(entity.entity_id, new_unique_id=unique_id)

    dev_reg = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        identifiers = {
            (domain, new_id(identifier, _OLD_DEVICE_ID) or identifier)
            if domain == DOMAIN
            else (domain, identifier)
            for domain, identifier in device.identifiers
        }
        if identifiers != device.identifiers:
            dev_reg.async_update_device(device.id, new_identifiers=identifiers)


async def async_unload_entry(hass: HomeAssistant, entry: DuotecnoConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
