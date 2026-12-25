"""Migrate what earlier releases of LIFX registered."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import CONF_SERIAL, DOMAIN, LIFXComponent
from .coordinator import LIFXConfigEntry
from .util import normalize_serial


def _raw_serial(value: str) -> str:
    """Return a serial in raw form, leaving an unrecognized value alone."""
    try:
        return normalize_serial(value)
    except ValueError:
        return value


@callback
def _raw_identifiers(identifiers: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Return the identifiers of a device with its serial in raw form."""
    return {
        (domain, _raw_serial(value) if domain == DOMAIN else value)
        for domain, value in identifiers
    }


@callback
def _raw_unique_id(reg_entity: er.RegistryEntry) -> dict[str, str] | None:
    """Return the update that puts the serial of a unique ID in raw form."""
    serial, separator, key = reg_entity.unique_id.partition("_")
    if (raw_serial := _raw_serial(serial)) == serial:
        return None
    return {"new_unique_id": f"{raw_serial}{separator}{key}"}


async def async_migrate_serials(hass: HomeAssistant, entry: LIFXConfigEntry) -> None:
    """Replace the MAC-formatted serials an entry registered with the actual serial.

    A LIFX serial is not a MAC address and earlier releases stored it colon
    separated, which the device registry then treated as a second identity.
    """
    device_registry = dr.async_get(hass)
    for dev_entry in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if (
            identifiers := _raw_identifiers(dev_entry.identifiers)
        ) != dev_entry.identifiers:
            device_registry.async_update_device(
                dev_entry.id, new_identifiers=identifiers
            )
    await er.async_migrate_entries(hass, entry.entry_id, _raw_unique_id)


@callback
def async_migrate_components(hass: HomeAssistant, entry: LIFXConfigEntry) -> None:
    """Enable and hide the component lights an entry registered disabled.

    Ceiling and Mirror components were disabled by default before they were
    hidden by default. They stay disabled where they would be disabled anyway:
    when the entry disables new entities, or with a disabled main light.
    """
    if entry.pref_disable_new_entities:
        return
    entity_registry = er.async_get(hass)
    serial = entry.data[CONF_SERIAL]
    main_entity_id = entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, serial)
    main = entity_registry.async_get(main_entity_id) if main_entity_id else None
    # A disabled device enables its components again along with itself
    if main is not None and main.disabled_by not in (
        None,
        er.RegistryEntryDisabler.DEVICE,
    ):
        return
    for reg_entity in er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    ):
        if (
            reg_entity.domain == Platform.LIGHT
            and reg_entity.unique_id.removeprefix(f"{serial}_") in LIFXComponent
            and reg_entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        ):
            entity_registry.async_update_entity(
                reg_entity.entity_id,
                disabled_by=None,
                hidden_by=reg_entity.hidden_by or er.RegistryEntryHider.INTEGRATION,
            )
