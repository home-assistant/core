"""The Govee Light local integration."""

from errno import EADDRINUSE, EADDRNOTAVAIL, EMFILE, ENETDOWN, ENETUNREACH, ENOBUFS
from functools import partial
import logging
from typing import TYPE_CHECKING, Any

from govee_local_api.controller import LISTENING_PORT

from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import CONF_IP_ADDRESS, CONF_MODEL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import (
    device_registry as dr,
    discovery_flow,
    entity_registry as er,
)

from .const import CONF_FINGERPRINT, CONF_LEGACY_LAMPS, DOMAIN
from .coordinator import (
    GoveeLocalApiCoordinator,
    GoveeLocalConfigEntry,
    GoveeLocalRuntimeData,
    NoListeningAddressesError,
    async_acquire_coordinator,
    async_release_coordinator,
)

PLATFORMS: list[Platform] = [Platform.LIGHT]

# Bind errors that clear up on their own (port freed, adapter back, resources
# released); anything else needs user intervention and must not retry.
TRANSIENT_BIND_ERRNOS = frozenset(
    {EADDRINUSE, EADDRNOTAVAIL, EMFILE, ENETDOWN, ENETUNREACH, ENOBUFS}
)

_LOGGER = logging.getLogger(__name__)


async def async_migrate_entry(
    hass: HomeAssistant, entry: GoveeLocalConfigEntry
) -> None:
    """Migrate a config entry to version 2."""
    if entry.version == 1:
        # Version 1 was a single entry for every lamp. It becomes the entry of
        # its first lamp, and keeps the others until they have their own entry.
        lamps = {
            identifier[1]: (
                device_entry.model_id or device_entry.model or identifier[1]
            )
            for device_entry in dr.async_entries_for_config_entry(
                dr.async_get(hass), entry.entry_id
            )
            for identifier in device_entry.identifiers
            if identifier[0] == DOMAIN
        }
        if not lamps:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="no_devices_registered",
            )
        fingerprint, model = next(iter(lamps.items()))
        del lamps[fingerprint]
        data: dict[str, Any] = {CONF_IP_ADDRESS: None}
        if lamps:
            data[CONF_LEGACY_LAMPS] = lamps
        hass.config_entries.async_update_entry(
            entry, unique_id=fingerprint, title=model, data=data, version=2
        )


async def async_setup_entry(hass: HomeAssistant, entry: GoveeLocalConfigEntry) -> None:
    """Set up Govee light local from a config entry."""

    _async_create_legacy_lamp_entries(hass, entry)
    # Before acquiring, so a split lamp is not left to the entry it came from.
    _async_adopt_registry_entries(hass, entry)
    coordinator = await _async_acquire_coordinator(hass)
    entry.async_on_unload(partial(async_release_coordinator, hass, coordinator))

    if TYPE_CHECKING:
        assert entry.unique_id is not None

    device = await coordinator.async_wait_for_device(
        entry.unique_id, entry.data[CONF_IP_ADDRESS]
    )
    if device is None:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="device_not_responding",
        )
    entry.async_on_unload(partial(coordinator.remove_device, device))
    entry.async_on_unload(coordinator.async_add_entry(entry))
    if device.ip != entry.data[CONF_IP_ADDRESS]:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_IP_ADDRESS: device.ip}
        )

    entry.runtime_data = GoveeLocalRuntimeData(coordinator, device)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


@callback
def _async_create_legacy_lamp_entries(
    hass: HomeAssistant, entry: GoveeLocalConfigEntry
) -> None:
    """Add the lamps the entry for every lamp still has.

    Repeated on every setup, so a restart before the flows ran loses none.
    """
    for fingerprint, model in entry.data.get(CONF_LEGACY_LAMPS, {}).items():
        if hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, fingerprint):
            continue
        discovery_flow.async_create_flow(
            hass,
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data={
                CONF_IP_ADDRESS: None,
                CONF_FINGERPRINT: fingerprint,
                CONF_MODEL: model,
            },
        )


async def _async_acquire_coordinator(hass: HomeAssistant) -> GoveeLocalApiCoordinator:
    """Acquire the shared coordinator, mapping failures to setup errors."""
    try:
        return await async_acquire_coordinator(hass)
    except NoListeningAddressesError as ex:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="no_listening_addresses"
        ) from ex
    except OSError as ex:
        # No address bound. Adapters are enumerated once at startup, so retry
        # rather than fail: a late or stale adapter recovers on the next attempt.
        if ex.errno == EADDRINUSE:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="port_in_use",
                translation_placeholders={"port": LISTENING_PORT},
            ) from ex
        if ex.errno in TRANSIENT_BIND_ERRNOS:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="bind_failed",
                translation_placeholders={"error": ex.strerror or str(ex)},
            ) from ex
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="bind_failed",
            translation_placeholders={"error": ex.strerror or str(ex)},
        ) from ex


@callback
def _async_adopt_registry_entries(
    hass: HomeAssistant, entry: GoveeLocalConfigEntry
) -> None:
    """Take over the lamp's device and entities from the entry it was split from."""
    if TYPE_CHECKING:
        assert entry.unique_id is not None
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    for other_entry in hass.config_entries.async_entries(DOMAIN):
        if other_entry.entry_id == entry.entry_id:
            continue
        _async_remove_legacy_lamp(hass, other_entry, entry.unique_id)
        if (
            device_entry := device_registry.async_get_device_by_identifier(
                (DOMAIN, entry.unique_id), other_entry.entry_id
            )
        ) is None:
            continue
        # Entities move first: moving the device removes the entities that
        # still belong to its previous config entry.
        for entity_entry in er.async_entries_for_device(
            entity_registry, device_entry.id, include_disabled_entities=True
        ):
            if entity_entry.config_entry_id == other_entry.entry_id:
                entity_registry.async_update_entity(
                    entity_entry.entity_id, config_entry_id=entry.entry_id
                )

        hass.config_entries.async_update_entry(
            entry,
            pref_disable_new_entities=other_entry.pref_disable_new_entities,
            pref_disable_polling=other_entry.pref_disable_polling,
        )
        device_registry.async_update_device(
            device_entry.id, new_config_entry_id=entry.entry_id
        )


@callback
def _async_remove_legacy_lamp(
    hass: HomeAssistant, entry: GoveeLocalConfigEntry, fingerprint: str
) -> None:
    """Drop a lamp that has its own entry from the lamps the entry still has."""
    lamps = entry.data.get(CONF_LEGACY_LAMPS, {})
    if fingerprint not in lamps:
        return
    data = {key: value for key, value in entry.data.items() if key != CONF_LEGACY_LAMPS}
    if remaining := {key: model for key, model in lamps.items() if key != fingerprint}:
        data[CONF_LEGACY_LAMPS] = remaining
    hass.config_entries.async_update_entry(entry, data=data)


async def async_unload_entry(hass: HomeAssistant, entry: GoveeLocalConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: GoveeLocalConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Allow removing a lamp left over from the entry for every lamp."""
    return (DOMAIN, config_entry.unique_id) not in device_entry.identifiers
