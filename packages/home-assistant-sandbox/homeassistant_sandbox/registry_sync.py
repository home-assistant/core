"""Apply what the user enabled and disabled on main to the worker's registries."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.typing import Undefined
from homeassistant.util import dt as dt_util, uuid as uuid_util

from ._proto import sandbox_pb2 as pb
from .messages import device_info_from_proto


@callback
def async_apply_registry_state(
    hass: HomeAssistant, entry: ConfigEntry, state: pb.RegistryState, *, setup: bool
) -> None:
    """Follow main's registries.

    Entities and devices that this worker does not know yet go to the deleted items of
    its registries. Core takes the ID and disabled_by from there once the integration
    provides them, and until then the integration does not see them.

    Main enables things by reloading the entry, so only a setup enables them here.
    """
    _apply_devices(hass, entry, state, setup)
    _apply_entities(hass, entry, state, setup)


def _apply_devices(
    hass: HomeAssistant, entry: ConfigEntry, state: pb.RegistryState, setup: bool
) -> None:
    registry = dr.async_get(hass)
    deleted = registry._deleted_devices  # noqa: SLF001
    for device_id, deleted_device in list(deleted.items()):
        if deleted_device.config_entry_id == entry.entry_id:
            del deleted[device_id]

    disabled: set[str] = set()
    for msg in state.disabled_devices:
        info = device_info_from_proto(msg) or {}
        identifiers = info.get("identifiers", set())
        connections = info.get("connections", set())
        if devices := registry.async_get_devices(
            identifiers=identifiers,
            connections=connections,
            config_entry_id=entry.entry_id,
        ):
            disabled.update(device.id for device in devices)
            continue
        now = dt_util.utcnow()
        device_id = uuid_util.random_uuid_hex()
        deleted[device_id] = dr.DeletedDeviceEntry(
            area_id=None,
            config_entry_id=entry.entry_id,
            config_subentry_id=None,
            connections=connections,
            created_at=now,
            disabled_by=dr.DeviceEntryDisabler.USER,
            domain=entry.domain,
            id=device_id,
            identifiers=identifiers,
            labels=set(),
            modified_at=now,
            name_by_user=None,
            orphaned_timestamp=None,
        )

    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if device.disabled == (device.id in disabled):
            continue
        if not device.disabled:
            registry.async_update_device(
                device.id, disabled_by=dr.DeviceEntryDisabler.USER
            )
        elif setup:
            registry.async_update_device(device.id, disabled_by=None)


def _apply_entities(
    hass: HomeAssistant, entry: ConfigEntry, state: pb.RegistryState, setup: bool
) -> None:
    registry = er.async_get(hass)
    known: set[str] = set()
    for msg in state.entities:
        disabled_by = None
        if msg.HasField("disabled_by"):
            disabled_by = er.RegistryEntryDisabler(msg.disabled_by)
            if disabled_by is er.RegistryEntryDisabler.DEVICE:
                # Core derives this one from the device, which may not exist here.
                disabled_by = er.RegistryEntryDisabler.USER
        key = (msg.domain, entry.domain, msg.unique_id)
        if (entity_id := registry.async_get_entity_id(*key)) is not None:
            known.add(entity_id)
            disabled = registry.entities[entity_id].disabled
            if disabled != (disabled_by is not None) and (setup or not disabled):
                registry.async_update_entity(entity_id, disabled_by=disabled_by)
            continue
        now = dt_util.utcnow()
        previous = registry.deleted_entities.get(key)
        registry.deleted_entities[key] = er.DeletedRegistryEntry(
            aliases=[],
            area_id=None,
            categories={},
            config_entry_id=entry.entry_id,
            config_subentry_id=None,
            created_at=now,
            device_class=None,
            disabled_by=disabled_by,
            entity_id=msg.entity_id,
            hidden_by=Undefined,
            icon=None,
            # Restored states are stored under this ID.
            id=previous.id if previous else uuid_util.random_uuid_hex(),
            labels=set(),
            modified_at=now,
            name=None,
            options=Undefined,
            orphaned_timestamp=None,
            platform=entry.domain,
            unique_id=msg.unique_id,
        )

    if not setup:
        return
    # The user deleted these on main, which gets them back if they still exist.
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.platform == entry.domain and entity.entity_id not in known:
            registry.async_remove(entity.entity_id)
