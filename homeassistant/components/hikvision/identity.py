"""Device identity helpers for Hikvision."""

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
import json
import re
from typing import TYPE_CHECKING, Any
import uuid

from pyhik.constants import SENSOR_MAP

from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_CONFIRMED_ID,
    CONF_DECLINED,
    CONF_DISABLED_FOR_A_MOVE,
    CONF_DISABLED_WITH,
    CONF_OWN_IDS,
    CONF_RANDOM_ID,
    CONF_RECORDER,
    CONF_STABLE_ID,
    DETECTION_KEYS,
    DOMAIN,
    ISSUE_DEVICES,
    ISSUE_ENTITIES,
    ISSUE_ENTRY_ID,
    ISSUE_STREAM_IDS,
)

if TYPE_CHECKING:
    from . import HikvisionConfigEntry

# The names of the events, as the unique IDs of their entities have them.
EVENT_NAMES = frozenset(SENSOR_MAP.values())


def is_random_id_made_up(camera_id: object) -> bool:
    """Return whether pyHik made up the ID it gives, a random one.

    pyHik gives a device's own ID as a string, also one that is a UUID, and only
    one it makes up as a UUID object. Since 0.5.1 that is a stable one derived from
    the serial number or MAC address (version 5), and still a random one (version 4)
    for a device that has neither; before 0.5.1, always a random one.
    """
    return isinstance(camera_id, uuid.UUID) and camera_id.version == 4


def looks_made_up(unique_id: object) -> bool:
    """Return whether a unique ID has the form of a random one pyHik makes up.

    Only a guess, for an entry that did not record where its ID came from: a
    device's own ID can be a random UUID too.
    """
    if unique_id is None:
        return False
    # Entries created before the user flow stored a string kept pyHik's UUID object.
    unique_id = str(unique_id)
    try:
        parsed = uuid.UUID(unique_id)
    except ValueError:
        return False
    return str(parsed) == unique_id and parsed.version == 4


def _looks_derived(device_id: str) -> bool:
    """Return whether an ID has the form of the stable one pyHik 0.5.1 derives."""
    try:
        parsed = uuid.UUID(device_id)
    except ValueError:
        return False
    return str(parsed) == device_id and parsed.version == 5


@callback
def async_earlier_derived_ids(
    hass: HomeAssistant, entry: HikvisionConfigEntry, device_id: str
) -> set[str]:
    """Return the derived IDs the entry's devices and entities are under, but its own.

    A setup with pyHik 0.5.1 registered them before the entry kept its ID: the
    device may now give another one, or a random one.
    """
    prefixes = {
        identifier.partition("_")[0]
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        for domain, identifier in device.identifiers
        if domain == DOMAIN
    } | {
        entity.unique_id.partition("_")[0]
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }
    return {
        prefix for prefix in prefixes if prefix != device_id and _looks_derived(prefix)
    }


def is_made_up_id(entry: HikvisionConfigEntry) -> bool:
    """Return whether an entry's unique ID is a random one pyHik made up.

    pyHik makes up a random UUID, a new one at every connection, for a device whose
    own ID it cannot use: before 0.5.1 for any device whose own ID is too short,
    since then only for one without a usable serial number or MAC address either.
    Such an entry cannot be checked against the device it reaches. Any other ID is,
    including the stable one pyHik 0.5.1 derives from the serial number or MAC
    address: two devices with different derived IDs are different devices.

    Where the ID came from is recorded when the entry is created; an entry created
    before that falls back to the form of its ID.
    """
    if (random_id := entry.data.get(CONF_RANDOM_ID)) is not None:
        return bool(random_id)
    return looks_made_up(entry.unique_id)


def needs_device_confirmation(entry: HikvisionConfigEntry, camera_id: object) -> bool:
    """Return whether the user must confirm the device that answers is the entry's.

    An older entry whose ID has the form of a made-up one, with nothing to show it
    was, can have the device's own ID: a camera that replaced it, at its address,
    would take its devices and entities if it gave a made-up ID. So would one that
    gives another derived ID than the one the user confirmed.
    """
    return isinstance(camera_id, uuid.UUID) and (
        origin_unknown(entry) or another_derived_id(entry, camera_id)
    )


def origin_unknown(entry: HikvisionConfigEntry) -> bool:
    """Return whether an entry's ID looks made up, with nothing to show it was."""
    return CONF_RANDOM_ID not in entry.data and looks_made_up(entry.unique_id)


def another_derived_id(entry: HikvisionConfigEntry, camera_id: object) -> bool:
    """Return whether a device gives another stable ID than the one confirmed.

    Only the user confirmed the device: another one at its address would give
    another ID, derived from its own serial number or MAC address. Also the first
    one after a device confirmed with a random ID, which nothing checked.
    """
    if (confirmed := entry.data.get(CONF_CONFIRMED_ID)) is None:
        # Or the first one a setup learned.
        confirmed = entry.data.get(CONF_STABLE_ID)
    # A random one now is not the confirmed device's either: any device without a
    # serial number or MAC address gives one.
    return confirmed is not None and confirmed_id(camera_id) != confirmed


def confirmed_id(camera_id: object) -> str | bool:
    """Return what records that the user confirmed the device giving this ID.

    A stable ID pyHik derives, which is checked again at the next reauthentication:
    another device would give another one. True for a random one, which cannot be.
    """
    if isinstance(camera_id, uuid.UUID) and not is_random_id_made_up(camera_id):
        return str(camera_id)
    return True


@callback
def async_record_own_id(
    hass: HomeAssistant, entry: HikvisionConfigEntry, camera_id: object
) -> None:
    """Record an ID a device gave as its own, if not the entry's.

    Its copies are not those of a made-up ID, even if it has the form of one: a
    camera that replaced the entry's, at its address, registered them.
    """
    if (
        isinstance(camera_id, uuid.UUID)
        or (own_id := str(camera_id)) == str(entry.unique_id)
        or own_id in (own_ids := entry.data.get(CONF_OWN_IDS, []))
    ):
        return
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_OWN_IDS: [*own_ids, own_id]}
    )


def made_up_prefix(
    identifier: str,
    device_id: str,
    stream_ids: Collection[str] = (),
    own_ids: Collection[str] = (),
) -> tuple[str, str] | None:
    """Split an identifier made with another made-up ID into that ID and the rest.

    The unique IDs and device identifiers start with the device's ID, then "_" and
    the rest, if any. A UUID has no "_" in it.

    The IDs the device gave count too, when they are not the entry's: a setup with
    pyHik 0.5.1 before the entry kept its ID registered them under the stable one
    it derives, which is not random. Not one a device gave as its own.
    """
    if any(
        identifier == known or identifier.startswith(f"{known}_")
        for known in (device_id, *own_ids)
    ):
        # Whole: a device's own ID can have a "_" in it.
        return None
    old_id, separator, rest = identifier.partition("_")
    if (
        old_id == device_id
        or old_id in own_ids
        or (old_id not in stream_ids and not looks_made_up(old_id))
    ):
        return None
    return old_id, separator + rest


def declined_copy(registry_id: str, rest: str = "") -> str:
    """Return the key of a declined copy: a device's is per identity it holds."""
    return registry_id + rest


def oldest[_T](
    candidates: Iterable[_T],
    created_at: Callable[[_T], datetime],
    disabled: Callable[[_T], bool],
) -> _T | None:
    """Return the candidate registered first, or None if it is not the one to keep.

    Registry entries older than the date of creation were all given the same
    one when it was added, so several can share the earliest date: none of them
    is then known to be the first, and the order of the registry tells nothing.

    Nor is a first one that is disabled while a later one is not: the user may
    have gone on with the later one, and keeping the first would leave its
    entities disabled.
    """
    candidates = list(candidates)
    first = min(created_at(candidate) for candidate in candidates)
    earliest = [c for c in candidates if created_at(c) == first]
    if len(earliest) != 1:
        return None
    if disabled(earliest[0]) and not all(map(disabled, candidates)):
        return None
    return earliest[0]


def _not_a_copy(
    device: dr.DeviceEntry,
    device_id: str,
    stream_ids: Collection[str],
    own_ids: Collection[str],
    complete: Collection[str],
) -> bool:
    """Return whether a device is not a copy, whatever other identity it holds.

    Another device's, which gave its own ID, one that holds a complete ID, or one
    no made-up ID is.
    """
    return any(
        domain == DOMAIN and (_under(identifier, own_ids) or identifier in complete)
        for domain, identifier in device.identifiers
    ) or _holds_a_native_id(device, device_id, stream_ids, own_ids)


@callback
def async_earlier_devices(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    device_id: str,
    stream_ids: Collection[str] = (),
) -> dict[str, list[tuple[dr.DeviceEntry, tuple[str, str]]]]:
    """Return the entry's devices registered under earlier made-up IDs.

    Each with the identifier it has under such an ID, grouped by the rest of the
    identifier: the device, or a channel of it, that the entry's ID now stands for.
    Also those under the IDs the device gave (see made_up_prefix).
    """
    groups: dict[str, list[tuple[dr.DeviceEntry, tuple[str, str]]]] = {}
    own_ids = own_ids_of(entry)
    complete = _async_complete_ids(hass, entry, device_id, stream_ids, own_ids)
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id):
        if _not_a_copy(device, device_id, stream_ids, own_ids, complete):
            continue
        # One copy per device and rest, under an ID the device gave if it has one:
        # a device under two earlier IDs is not two copies.
        found: dict[str, tuple[str, str]] = {}
        for domain, identifier in sorted(device.identifiers):
            if (
                domain == DOMAIN
                and identifier not in complete
                and (
                    split := made_up_prefix(identifier, device_id, stream_ids, own_ids)
                )
                # Not a device that is already the one of the entry's ID: it is not
                # a copy of itself.
                and (DOMAIN, device_id + split[1]) not in device.identifiers
                and (split[1] not in found or split[0] in stream_ids)
            ):
                found[split[1]] = (domain, identifier)
        for rest, earlier_identifier in found.items():
            groups.setdefault(rest, []).append((device, earlier_identifier))
    return groups


@callback
def async_earlier_entities(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    device_id: str,
    stream_ids: Collection[str] = (),
) -> dict[tuple[str, str], list[er.RegistryEntry]]:
    """Return the entry's entities registered under earlier made-up IDs.

    Grouped by their platform and the rest of their unique ID: the entity that the
    entry's ID now stands for. Also those under the IDs the device gave (see
    made_up_prefix).
    """
    groups: dict[tuple[str, str], list[er.RegistryEntry]] = {}
    own_ids = own_ids_of(entry)
    complete = _async_complete_ids(hass, entry, device_id, stream_ids, own_ids)
    # The IDs a device that is not a copy holds besides its own: its entities, also
    # those under a random alias of it, are that device's.
    held = {
        identifier
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        if _not_a_copy(device, device_id, stream_ids, own_ids, complete)
        for domain, identifier in device.identifiers
        if domain == DOMAIN
    }
    for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        if not _under(entity.unique_id, complete | held) and (
            split := made_up_prefix(entity.unique_id, device_id, stream_ids, own_ids)
        ):
            groups.setdefault((entity.domain, split[1]), []).append(entity)
    return groups


@callback
def _async_complete_ids(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    device_id: str,
    stream_ids: Collection[str],
    own_ids: Collection[str],
) -> set[str]:
    """Return the complete IDs of devices that only start with a made-up ID.

    A device identifier is the device's ID, or a channel of it: "_<digits>"
    after it. One with another rest after an earlier made-up ID is a device's own,
    such as "<uuid>_camera", registered before such IDs were recorded: it and
    its entities are that device's, not copies of the entry's.

    So is one with "_<digits>" after it that nothing shows to be a channel: a
    channel is registered as one, linked through its NVR, the entry has a device
    of that ID, or the entry is an NVR's, with channels of its own.
    """
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    registered = {
        identifier
        for device in devices
        for domain, identifier in device.identifiers
        if domain == DOMAIN
    }
    has_channels = _has_nvr(devices) or any(
        re.fullmatch(rf"{re.escape(device_id)}_\d+", identifier)
        for identifier in registered
    )
    return {
        identifier
        for device in devices
        for domain, identifier in device.identifiers
        if domain == DOMAIN
        and (split := made_up_prefix(identifier, device_id, stream_ids, own_ids))
        and split[1]
        and (
            re.fullmatch(r"_\d+", split[1]) is None
            # Registered as a standalone camera: its own ID, whatever the entry is.
            or _standalone_camera(device)
            or not (
                has_channels or _registered_as_channel(device) or split[0] in registered
            )
        )
    }


@callback
def async_keep_a_made_up_id(
    hass: HomeAssistant, entry: HikvisionConfigEntry, camera_id: object
) -> None:
    """Give an entry without an ID the first one made up for it, as it was.

    pyHik makes up another one at each connection: the next setup, as the reload of
    a recorder found, would register replacements under it.
    """
    if entry.unique_id is None and is_random_id_made_up(camera_id):
        hass.config_entries.async_update_entry(
            entry,
            unique_id=str(camera_id),
            data={**entry.data, CONF_RANDOM_ID: True},
        )


@callback
def async_record_random_id(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    camera_id: object,
    *,
    learn_derived: bool = True,
) -> None:
    """Record where an older entry's ID came from, once the device settles it.

    A made-up ID the device answers with settles nothing alone: a camera that
    replaced the entry's, at its address, could give one too.

    Only a setup learns the first derived ID: a flow may abort once the device
    is checked, and another device's would stay recorded.
    """
    # Removed meanwhile, as a flow can find.
    if hass.config_entries.async_get_entry(entry.entry_id) is not entry:
        return
    own = not isinstance(camera_id, uuid.UUID) and str(camera_id) == str(
        entry.unique_id
    )
    if CONF_RANDOM_ID in entry.data:
        # Whatever marked it random: a device gives only its own ID as a string.
        if own and entry.data[CONF_RANDOM_ID]:
            data = {**entry.data, CONF_RANDOM_ID: False}
            data.pop(CONF_CONFIRMED_ID, None)
            data.pop(CONF_STABLE_ID, None)
            hass.config_entries.async_update_entry(entry, data=data)
            # Its copies are not those of a made-up ID: nothing to choose from.
            ir.async_delete_issue(
                hass, DOMAIN, ambiguous_identities_issue_id(entry.entry_id)
            )
        elif learn_derived:
            async_learn_derived_id(hass, entry, camera_id)
        return
    if own:
        random_id = False
    elif (
        isinstance(camera_id, uuid.UUID)
        and looks_made_up(entry.unique_id)
        # Not copies under this derived ID: a camera that replaced the entry's
        # gives it too, and they would only show it had set up here before.
        and _async_has_earlier_made_up_ids(hass, entry)
    ):
        random_id = True
    else:
        return
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_RANDOM_ID: random_id}
    )
    if random_id and learn_derived:
        _async_record_first_derived_id(hass, entry, camera_id)


@callback
def async_learn_derived_id(
    hass: HomeAssistant, entry: HikvisionConfigEntry, camera_id: object
) -> None:
    """Record the first derived ID of an entry with a random one, if none yet.

    A setup learns it once the device is checked as the entry's: another entry's,
    met at the address for a while, would keep it recorded here.
    """
    if (
        entry.data.get(CONF_RANDOM_ID)
        and CONF_CONFIRMED_ID not in entry.data
        and CONF_STABLE_ID not in entry.data
    ):
        _async_record_first_derived_id(hass, entry, camera_id)


def _async_record_first_derived_id(
    hass: HomeAssistant, entry: HikvisionConfigEntry, camera_id: object
) -> None:
    """Record the first derived ID a device gives an entry with a random one.

    Its entities are under the random ID, which nothing checks: a camera that
    replaced it, at its address, would take them. One giving another derived ID is
    to be confirmed then, as for an entry the user confirmed.
    """
    if (derived := confirmed_id(camera_id)) is not True:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_STABLE_ID: derived}
        )


@callback
def _async_has_earlier_made_up_ids(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> bool:
    """Return whether the entry has devices or entities of other made-up IDs."""
    device_id = str(entry.unique_id)
    return bool(
        async_earlier_devices(hass, entry, device_id)
        or async_earlier_entities(hass, entry, device_id)
    )


# What a move to a disabled device, or its disabled entry, disables an entity with.
_DERIVED_DISABLERS = (
    er.RegistryEntryDisabler.DEVICE,
    er.RegistryEntryDisabler.CONFIG_ENTRY,
    er.RegistryEntryDisabler.INTEGRATION,
)

# The entities that were enabled before a move to a disabled device disabled them,
# by config entry: see async_link_entity.
_ENABLED_BEFORE_A_MOVE: HassKey[dict[str, set[str]]] = HassKey(
    f"{DOMAIN}_enabled_before_a_move"
)


@callback
def async_keep_disabled_through_a_move(
    hass: HomeAssistant, entry: HikvisionConfigEntry, entity: er.RegistryEntry
) -> None:
    """Keep an entity its disabled device disabled, as the platforms move it.

    Moved to an enabled device, it would be enabled too.
    """
    # Recorded first: nothing would give it back otherwise.
    _async_track_disabled_for_a_move(hass, entry.entry_id, entity)
    er.async_get(hass).async_update_entity(
        entity.entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION
    )


@callback
def _async_track_disabled_for_a_move(
    hass: HomeAssistant, entry_id: str, entity: er.RegistryEntry
) -> None:
    """Record an entity disabled for a move, with the device it was on.

    Only the first time: a later move starts from a device it was moved to.
    """
    if (entry := hass.config_entries.async_get_entry(entry_id)) is None:
        return
    moves: dict[str, str | None] = entry.data.get(CONF_DISABLED_FOR_A_MOVE, {})
    if entity.id not in moves:
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_DISABLED_FOR_A_MOVE: {**moves, entity.id: entity.device_id},
            },
        )


@callback
def async_restore_device_disabled(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> None:
    """Give back to their device the entities that did not move after all.

    Once the platforms are set up, or once a setup or a repair ended without them:
    one they did not move stays on its disabled device, which enabling again must
    enable it too. One whose device the user enabled meanwhile is enabled with it.
    """
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    # Those moved through a disabled device were dealt with by their last move, but
    # the entities of a channel with no device yet, left on a disabled NVR: they
    # wait for the device the platforms register, enabled as they were.
    device_id = str(entry.unique_id)
    for registry_id in hass.data.get(_ENABLED_BEFORE_A_MOVE, {}).pop(
        entry.entry_id, set()
    ):
        if (
            (entity := ent_reg.entities.get_entry(registry_id)) is not None
            # Only as the move left it: not one the user disabled meanwhile.
            and entity.disabled_by in _DERIVED_DISABLERS
            and entity.device_id is not None
            and isinstance(nvr := dev_reg.async_get(entity.device_id), dr.DeviceEntry)
            and _disabled_itself(nvr)
            # On the NVR, as a channel with no device yet: not on its own device,
            # nor on a camera, which registers none for its "_1" IDs. A recorder
            # that reports the type of a camera is an NVR too.
            and (nvr.model == "NVR" or entry.data.get(CONF_RECORDER, False))
            and (DOMAIN, device_id) in nvr.identifiers
            and entity.unique_id.startswith(f"{device_id}_")
            and (channel := _channel_in(entity.unique_id.removeprefix(device_id)))
            is not None
            and dev_reg.async_get_device_by_identifier(
                (DOMAIN, device_id + channel), entry.entry_id
            )
            is None
        ):
            ent_reg.async_update_entity(
                entity.entity_id, device_id=None, disabled_by=None
            )
    if not (devices := entry.data.get(CONF_DISABLED_FOR_A_MOVE)):
        return
    hass.config_entries.async_update_entry(
        entry,
        data={
            key: value
            for key, value in entry.data.items()
            if key != CONF_DISABLED_FOR_A_MOVE
        },
    )
    # By registry ID: another integration's entity moved with a device is tracked
    # too.
    for registry_id in devices:
        if (
            (entity := ent_reg.async_get(registry_id)) is None
            or entity.disabled_by is not er.RegistryEntryDisabler.INTEGRATION
            or entity.device_id is None
            or (device := dev_reg.async_get(entity.device_id)) is None
        ):
            continue
        former = devices[entity.id]
        moved = former is not None and entity.device_id != former
        former_device = dev_reg.async_get(former) if former is not None else None
        if _disabled_itself(device):
            ent_reg.async_update_entity(
                entity.entity_id, disabled_by=er.RegistryEntryDisabler.DEVICE
            )
        elif moved and former_device is None:
            # Off a device removed, as a repair replaces one: kept disabled.
            continue
        elif moved and former_device is not None and _disabled_itself(former_device):
            # Moved off its disabled device: enabled once that device is.
            _async_wait_for_device(hass, entry, entity.id, former_device.id)
        else:
            # Not moved, or off a device enabled meanwhile: enabled, or disabled
            # with its entry, as the registry derives it.
            ent_reg.async_update_entity(entity.entity_id, disabled_by=None)


@callback
def _async_wait_for_device(
    hass: HomeAssistant, entry: HikvisionConfigEntry, registry_id: str, device_id: str
) -> None:
    """Record an entity a move left disabled, to enable with its former device."""
    waiting: dict[str, str] = entry.data.get(CONF_DISABLED_WITH, {})
    if waiting.get(registry_id) != device_id:
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_DISABLED_WITH: {**waiting, registry_id: device_id},
            },
        )


@callback
def async_enable_with_former_devices(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> None:
    """Enable the entities a move left disabled whose former device is enabled.

    As the registry enables those of a device enabled again. Not one the user
    disabled since.
    """
    if not (waiting := entry.data.get(CONF_DISABLED_WITH)):
        return
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    left: dict[str, str] = {}
    for registry_id, device_id in waiting.items():
        if (
            entity := ent_reg.entities.get_entry(registry_id)
        ) is None or entity.disabled_by is not er.RegistryEntryDisabler.INTEGRATION:
            continue
        if (former := dev_reg.async_get(device_id)) is None:
            # Removed: kept disabled, as the user disabled it with that device.
            continue
        if _disabled_itself(former):
            left[registry_id] = device_id
        else:
            # Disabled again with its device or entry, if they are, as the registry
            # derives it: enabled with them then.
            ent_reg.async_update_entity(entity.entity_id, disabled_by=None)
    if left != waiting:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_DISABLED_WITH: left}
        )


@callback
def async_track_former_devices(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> Callable[[], None]:
    """Enable the entities a move left disabled as their former device is enabled.

    Return what stops it.
    """

    @callback
    def _async_device_updated(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        if (
            event.data["action"] in ("update", "remove")
            and event.data["device_id"]
            in entry.data.get(CONF_DISABLED_WITH, {}).values()
        ):
            async_enable_with_former_devices(hass, entry)

    return hass.bus.async_listen(
        dr.EVENT_DEVICE_REGISTRY_UPDATED, _async_device_updated
    )


@callback
def async_move_device(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    old_identifier: tuple[str, str],
    new_identifier: tuple[str, str],
) -> None:
    """Give a device the identifier of the entry's ID in place of an earlier one."""
    dev_reg = dr.async_get(hass)
    # As it is now: an earlier move may have changed its identifiers.
    if (current := dev_reg.async_get(device.id)) is None:
        return
    dev_reg.async_update_device(
        device.id,
        new_identifiers=(set(current.identifiers) - {old_identifier})
        | {new_identifier},
    )


# The ends of the unique IDs of the detection switches, after the channel.
_DETECTION_SUFFIXES = frozenset(DETECTION_KEYS.values())


def _channel_in(rest: str) -> str | None:
    """Return the channel that an entity's unique ID names, if it names one.

    After the device's ID, the unique ID of a camera is "_<channel>", with
    "_substream" after it for the substream, that of an image setting of an
    attached camera "_<channel>_image_<setting>", that of a detection switch
    "_<channel>_<detection>", and that of an event "_<event>_<channel>": a channel
    is "_<channel>". An alarm input or output of an attached camera, read through
    the NVR's proxy, has an ID of channel x 100 + port: "_alarm_input_<ID>",
    "_alarm_input_state_<ID>" or "_alarm_output_<ID>". Anything else names none,
    such as a setting of the device itself, or another camera's complete ID that
    starts with "_<digits>_".
    """
    if not rest.startswith("_"):
        # Another device's ID that only starts like it, as "CAMERA21" of "CAMERA".
        return None
    if (match := re.fullmatch(r"(_\d+)(?:_substream|_image_.+)?", rest)) is not None:
        return match.group(1)
    number, _, detection = rest[1:].partition("_")
    if number.isdigit() and detection in _DETECTION_SUFFIXES:
        return f"_{number}"
    if (
        port := re.fullmatch(r"_alarm_(?:input|input_state|output)_(\d+)", rest)
    ) is not None:
        # The NVR's own ports are numbered from 1.
        camera = int(port.group(1)) // 100
        return f"_{camera}" if camera else None
    event, separator, channel = rest[1:].rpartition("_")
    if separator and channel.isdigit() and event in EVENT_NAMES:
        return f"_{channel}"
    return None


@callback
def _async_channel_entities_on_the_recorder(
    hass: HomeAssistant, entry: HikvisionConfigEntry, device_id: str
) -> tuple[dr.DeviceEntry | None, list[tuple[er.RegistryEntry, str]]]:
    """Return the recorder's device, and the entities of channels on it.

    Only those on the recorder's device: one on a channel device already stays
    there, as it is.
    """
    recorder = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, device_id), entry.entry_id
    )
    if recorder is None:
        return None, []
    return recorder, [
        (entity, channel)
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
        if entity.device_id == recorder.id
        and entity.unique_id.startswith(device_id)
        and (channel := _channel_in(entity.unique_id.removeprefix(device_id)))
        is not None
    ]


@callback
def async_keep_disabled_on_the_recorder(
    hass: HomeAssistant, entry: HikvisionConfigEntry, device_id: str
) -> None:
    """Keep disabled the entities of channels the disabled recorder disabled.

    Before the platforms of a recorder set up as an NVR: they move the entities
    of each camera to its device, which they register enabled. Given back to the
    recorder's device if they stay on it, as when it is the channel's too (see
    async_restore_device_disabled). Not those of a channel that has a device:
    a setup as a camera, as before the recorder was found out again, moved them
    from it, and they follow it again.
    """
    dev_reg = dr.async_get(hass)
    for entity, channel in _async_channel_entities_on_the_recorder(
        hass, entry, device_id
    )[1]:
        if (
            entity.disabled_by is er.RegistryEntryDisabler.DEVICE
            and dev_reg.async_get_device_by_identifier(
                (DOMAIN, device_id + channel), entry.entry_id
            )
            is None
        ):
            async_keep_disabled_through_a_move(hass, entry, entity)


@callback
def async_channels_to_place_as_the_recorder(
    hass: HomeAssistant, entry: HikvisionConfigEntry, device_id: str
) -> dict[str, set[str]]:
    """Return the channels whose entities are on the recorder's device, with them.

    Before the platforms of a recorder set up as an NVR, which move them to a device
    for each camera it reports, registered then or before (see
    async_keep_channels_as_on_the_recorder). By registry ID.
    """
    channels: dict[str, set[str]] = {}
    for entity, channel in _async_channel_entities_on_the_recorder(
        hass, entry, device_id
    )[1]:
        channels.setdefault(channel, set()).add(entity.id)
    return channels


@callback
def async_keep_channels_as_on_the_recorder(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    device_id: str,
    channels: Mapping[str, Collection[str]],
) -> None:
    """Keep the cameras of a recorder in its area, and with its labels.

    Set up as an NVR, its platforms move the entities of each of its cameras to a
    device of their own, registered in no area and with no label: one in
    the recorder's area, or with its labels, would leave them. Once they are set up,
    the devices they registered for these channels get the recorder's; a channel
    no camera is reported for gets no device. An area the user gave one while the
    setup ran is kept, and so are its labels, with the recorder's added. Only for
    a channel whose entities did move: one left on the recorder, such as the event
    of a camera no longer reported, would copy them again at every setup, also
    once the user cleared them.
    """
    dev_reg = dr.async_get(hass)
    recorder = dev_reg.async_get_device_by_identifier(
        (DOMAIN, device_id), entry.entry_id
    )
    if recorder is None or (recorder.area_id is None and not recorder.labels):
        return
    ent_reg = er.async_get(hass)
    for channel, entity_ids in channels.items():
        if (
            device := dev_reg.async_get_device_by_identifier(
                (DOMAIN, device_id + channel), entry.entry_id
            )
        ) is not None and any(
            (entity := ent_reg.async_get(entity_id)) is not None
            and entity.device_id == device.id
            for entity_id in entity_ids
        ):
            # Area and label targets do not follow via_device_id: without the
            # recorder's, they would no longer reach the camera's entities.
            dev_reg.async_update_device(
                device.id,
                area_id=device.area_id or recorder.area_id,
                # Added to the channel's own: each targets its entities.
                labels=device.labels | recorder.labels,
            )


def _channel_named(rest: str, channels: Collection[str]) -> str | None:
    """Return the channel an entity's unique ID names, if it is one of these."""
    if (channel := _channel_in(rest)) is not None and channel in channels:
        return channel
    return None


def names_channel(unique_id: str, device_id: str, channels: Collection[str]) -> bool:
    """Return whether a unique ID of the device's ID names one of these channels."""
    return (
        unique_id.startswith(device_id)
        and _channel_named(unique_id.removeprefix(device_id), channels) is not None
    )


def ambiguous_identities_issue_id(entry_id: str) -> str:
    """Return the ID of the repair issue that asks which earlier identity to keep."""
    return f"ambiguous_identities_{entry_id}"


def unconfirmed_id_issue_id(entry_id: str) -> str:
    """Return the ID of the repair issue that asks whether the device is the same."""
    return f"unconfirmed_id_{entry_id}"


def encode_ambiguous_identities(
    entry_id: str,
    devices: list[str],
    entities: list[list[str]],
    stream_ids: list[str],
) -> dict[str, str | int | float | None]:
    """Return the data of the repair issue for these devices and entities.

    A device is the rest of its identifier, an entity its platform and the rest of
    its unique ID. Issue data holds plain values only, so the lists are JSON. Kept
    with them: the IDs the device gave, whose copies are offered too.
    """
    return {
        ISSUE_ENTRY_ID: entry_id,
        ISSUE_DEVICES: json.dumps(devices),
        ISSUE_ENTITIES: json.dumps(entities),
        ISSUE_STREAM_IDS: json.dumps(stream_ids),
    }


def decode_ambiguous_identities(
    data: Mapping[str, object],
) -> tuple[list[str], list[list[str]]]:
    """Return the devices and entities that the data of the repair issue holds."""
    return (
        json.loads(str(data[ISSUE_DEVICES])),
        json.loads(str(data[ISSUE_ENTITIES])),
    )


def own_ids_of(entry: HikvisionConfigEntry) -> list[str]:
    """Return the IDs devices at the entry's address gave as their own."""
    return entry.data.get(CONF_OWN_IDS, [])


@callback
def current_own_ids(hass: HomeAssistant, entry: HikvisionConfigEntry) -> set[str]:
    """Return the IDs devices gave as their own that the entry still has.

    Held by its setup, or with entities or devices under them. The others are
    history, of a device met at the entry's address for a while: kept to tell its
    copies apart, they do not make the device the entry's.
    """
    if not (own_ids := own_ids_of(entry)):
        return set()
    held = hass.data.get(_HELD_IDS, {})
    registered = [
        entity.unique_id
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    ] + [
        identifier
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        for domain, identifier in device.identifiers
        if domain == DOMAIN
    ]
    # Each registered one is under the longest complete ID it starts with: not
    # under a shorter one, another device's.
    complete = {str(entry.unique_id), *own_ids}
    return {
        own_id
        for own_id in own_ids
        if held.get(own_id) == entry.entry_id
        or any(_of_id(known, own_id, complete) for known in registered)
    }


def stream_ids_of(data: Mapping[str, object]) -> list[str]:
    """Return the IDs the device gave that the data of the repair issue holds."""
    return json.loads(str(data[ISSUE_STREAM_IDS]))


@callback
def async_link_to_kept_devices(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    device_id: str,
    stream_ids: Collection[str] = (),
    *,
    before_platforms: bool = False,
) -> None:
    """Link the entry's entities and channel devices to the devices of its ID.

    An entity of the entry's ID goes to the device of its camera or channel, and
    each channel is linked through the NVR. Run again once the platforms are set
    up: they register the channel devices that none was kept for. Before them, one
    of a channel with no device yet stays where it is: on the NVR for a while, it
    would take the NVR's disabled state.
    """
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    # The device of the entry's ID for each camera or channel, by the rest of its
    # identifier; and the camera or channel each of the entry's devices is for.
    kept: dict[str, str] = {}
    rest_of: dict[str, str] = {}
    own_ids = own_ids_of(entry)
    # The complete IDs of other devices that start with the entry's, as an older
    # setup registered them before their own IDs were recorded: not channels.
    others: set[str] = set()
    devices = dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
    nvr = _has_nvr(devices)
    for device in devices:
        native = _holds_a_native_id(device, device_id, stream_ids, own_ids)
        for domain, identifier in device.identifiers:
            if domain != DOMAIN or _under(identifier, own_ids):
                # Another device's own, also one that starts with the entry's ID.
                continue
            rest = identifier.removeprefix(device_id)
            if identifier == device_id or (
                identifier.startswith(f"{device_id}_")
                and re.fullmatch(r"_\d+", rest) is not None
                # Not a camera's own ID that only ends as a channel's would.
                and _registered_as_channel(device, nvr)
            ):
                kept[rest] = device.id
                rest_of[device.id] = rest
            elif identifier.startswith(f"{device_id}_"):
                others.add(identifier)
            elif not native and (
                split := made_up_prefix(identifier, device_id, stream_ids, own_ids)
            ):
                # Not another device's that holds an earlier ID too: its entities
                # stay on it.
                rest_of.setdefault(device.id, split[1])
    main = kept.get("")
    main_device = dev_reg.async_get(main) if main is not None else None
    # Only an NVR has channels: those kept from when the device was one are not
    # the cameras of a standalone camera, whose entities are all on its device.
    # A recorder that reports a camera type is one, as its entry records.
    is_nvr = bool(entry.data.get(CONF_RECORDER)) or (
        isinstance(main_device, dr.DeviceEntry) and main_device.model == "NVR"
    )
    for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if (
            made_up_prefix(entity.unique_id, device_id, stream_ids, own_ids) is not None
            # Another device's own: it stays with the identity it is under.
            or _under(entity.unique_id, own_ids)
            or _under(entity.unique_id, others)
        ):
            continue
        id_rest = (
            entity.unique_id.removeprefix(device_id)
            # The ID whole: not a longer one that only starts with it.
            if _under(entity.unique_id, (device_id,))
            else None
        )
        if (
            # Only the platforms that follow register that device.
            before_platforms
            and is_nvr
            and id_rest is not None
            and entity.disabled_by is er.RegistryEntryDisabler.DEVICE
            and (named_channel := _channel_in(id_rest)) is not None
            and named_channel not in kept
        ):
            # The platforms register the device of its channel, enabled, and the
            # entity on it: that would enable it too.
            async_keep_disabled_through_a_move(hass, entry, entity)
            continue
        target: str | None
        if is_nvr and id_rest is not None:
            # By its unique ID: the device it is on may be stale, or shared by the
            # NVR and a channel. Those of no kept channel go to the NVR.
            named = _channel_named(id_rest, kept)
            if (
                named is None
                and _channel_in(id_rest)
                and (
                    before_platforms
                    # An enabled one would be disabled with a disabled NVR, and
                    # kept so on the channel a setup registers: it waits for it.
                    or (entity.disabled_by is None and _disabled_itself(main_device))
                )
            ):
                if entity.device_id not in (None, main):
                    # Not left on a copy that was not chosen: deleting that would
                    # delete it too. Disabled by none of them here (see above).
                    ent_reg.async_update_entity(entity.entity_id, device_id=None)
                continue
            target = kept[named] if named is not None else main
        elif id_rest is not None:
            # By its unique ID, also with a device: one the camera no longer
            # reports can be on a replaced device kept for another identity, and
            # deleting that device would delete it.
            target = main
        elif (
            entity.device_id is None
            or (entity_rest := rest_of.get(entity.device_id)) is None
        ):
            continue
        else:
            target = kept.get(entity_rest) if is_nvr else main
        if target is not None and target != entity.device_id:
            async_link_entity(hass, entry, entity, target)
    if not is_nvr or main is None:
        return
    if isinstance(main_device, dr.DeviceEntry) and linked_through(
        dev_reg, main_device, set(kept.values()) - {main}
    ):
        # Kept from when it was linked through one of its channels, directly or
        # not: linked back through it, that channel would make a loop.
        dev_reg.async_update_device(main, via_device_id=None)
    for rest, channel_id in kept.items():
        if (
            rest
            # Not one that is the NVR too: a device cannot be linked through itself.
            and channel_id != main
            and isinstance(channel := dev_reg.async_get(channel_id), dr.DeviceEntry)
            # Unlinked too: removing an earlier NVR unlinks its channels.
            and channel.via_device_id != main
        ):
            dev_reg.async_update_device(channel_id, via_device_id=main)


def linked_through(
    dev_reg: dr.DeviceRegistry, device: dr.DeviceEntry, ids: Collection[str]
) -> bool:
    """Return whether one of these devices is among those a device is linked through.

    Its parent, the parent of that one, and so on.
    """
    seen: set[str] = set()
    parent = device.via_device_id
    while parent is not None and parent not in seen:
        if parent in ids:
            return True
        seen.add(parent)
        parent = (
            linked.via_device_id
            if isinstance(linked := dev_reg.async_get(parent), dr.DeviceEntry)
            else None
        )
    return False


def _of_id(identifier: str, device_id: str, others: Collection[str]) -> bool:
    """Return whether an identifier or unique ID is a device ID's, or under it.

    Not one under a longer complete ID among others that starts with the device
    ID and "_": another device's.
    """
    if identifier == device_id:
        return True
    return identifier.startswith(f"{device_id}_") and not any(
        known != device_id
        and known.startswith(f"{device_id}_")
        and _under(identifier, (known,))
        for known in others
    )


def _holds_a_native_id(
    device: dr.DeviceEntry,
    device_id: str,
    stream_ids: Collection[str],
    own_ids: Collection[str],
) -> bool:
    """Return whether a device holds an ID that is neither the entry's nor made up.

    Another device's own, registered before such IDs were recorded, as a legacy
    device can hold besides a random alias: it is that device's.
    """
    return any(
        domain == DOMAIN
        and not _under(identifier, (device_id, *own_ids))
        and made_up_prefix(identifier, device_id, stream_ids, own_ids) is None
        for domain, identifier in device.identifiers
    )


def _registered_as_channel(device: dr.DeviceEntry, of_an_nvr: bool = False) -> bool:
    """Return whether a device was registered as a channel of an NVR.

    As the platforms register one: with its model, linked through the NVR; or
    any of an entry whose device is an NVR. An ID that only ends with "_<digits>"
    can be a standalone camera's own.
    """
    return (
        (of_an_nvr and not _standalone_camera(device))
        or device.model == "NVR channel"
        or device.via_device_id is not None
    )


def _standalone_camera(device: dr.DeviceEntry) -> bool:
    """Return whether a device was registered as a camera of its own.

    With the model its camera gave, not linked through an NVR: not a channel,
    even in an entry that also has an NVR.
    """
    return (
        device.model not in (None, "NVR", "NVR channel")
        and device.via_device_id is None
    )


def _has_nvr(devices: Iterable[dr.DeviceEntry]) -> bool:
    """Return whether one of an entry's devices is an NVR."""
    return any(device.model == "NVR" for device in devices)


def _under(identifier: str, ids: Collection[str]) -> bool:
    """Return whether an identifier or unique ID is one of these IDs, or under one."""
    return any(
        identifier == known or identifier.startswith(f"{known}_") for known in ids
    )


def _disabled_itself(device: dr.AnyDeviceEntry | None) -> bool:
    """Return whether a device is disabled, not only with its disabled entry."""
    return device is not None and device.disabled_by not in (
        None,
        dr.DeviceEntryDisabler.CONFIG_ENTRY,
    )


def _disabled_by_its_device(
    dev_reg: dr.DeviceRegistry, entity: er.RegistryEntry
) -> bool:
    """Return whether an entity is disabled by its device, disabled itself.

    Not only with its disabled entry: the registry derives the entity's state again
    when the entry is enabled, also for another entry's entity on the device.
    """
    return (
        entity.disabled_by
        in (er.RegistryEntryDisabler.DEVICE, er.RegistryEntryDisabler.CONFIG_ENTRY)
        and entity.device_id is not None
        and _disabled_itself(dev_reg.async_get(entity.device_id))
    )


@callback
def async_link_entity(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    entity: er.RegistryEntry,
    device_id: str | None,
    new_unique_id: str | None = None,
) -> None:
    """Link an entity to another device, still disabled if its device disabled it.

    The registry would enable it on a device that is not disabled, or on none.
    Such a move is tracked: async_restore_device_disabled disables it by its device
    again once it is back on a disabled one. In the data of the Hikvision entry that
    moves it, also for another integration's entity, which that entry's restore
    forgets.
    """
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    changes: dict[str, Any] = {"device_id": device_id}
    if new_unique_id is not None:
        changes["new_unique_id"] = new_unique_id
    to_disabled = device_id is not None and _disabled_itself(
        dev_reg.async_get(device_id)
    )
    enabled_before = hass.data.setdefault(_ENABLED_BEFORE_A_MOVE, {}).setdefault(
        entry.entry_id, set()
    )
    if entity.disabled_by is None and to_disabled:
        # The registry disables it with that device: a later move off it, as a
        # repair makes, gives back its state from before.
        enabled_before.add(entity.id)
    elif entity.id in enabled_before and not to_disabled:
        enabled_before.discard(entity.id)
        if entity.disabled_by in _DERIVED_DISABLERS:
            # Not one the user disabled since.
            changes["disabled_by"] = None
    elif _disabled_by_its_device(dev_reg, entity) and not to_disabled:
        changes["disabled_by"] = er.RegistryEntryDisabler.INTEGRATION
        _async_track_disabled_for_a_move(hass, entry.entry_id, entity)
    ent_reg.async_update_entity(entity.entity_id, **changes)


@dataclass(frozen=True, slots=True)
class _Earlier:
    """What tells whether earlier copies can be adopted."""

    given: set[str]
    not_given: set[str]
    declined: set[str]

    def undecided(self, prefixes: set[str]) -> bool:
        """Return whether copies under these IDs are for the user to choose from."""
        return bool(prefixes & self.not_given) or (
            bool(prefixes & self.given) and len(prefixes) > 1
        )

    def not_offered(self, copies: Iterable[tuple[str, str]]) -> bool:
        """Return whether a copy, by registry ID and the ID it is under, is new."""
        return any(
            old_id in self.given and copy_id not in self.declined
            for copy_id, old_id in copies
        )


@callback
def _async_adopt_made_up_devices(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    device_id: str,
    stream_ids: list[str],
    earlier: _Earlier,
) -> tuple[list[str], set[str]]:
    """Move the first copy of each earlier device to the entry's own ID.

    Return the devices to ask about, and the registry IDs of the copies left
    undecided.
    """
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, ambiguous_identities_issue_id(entry.entry_id)
    )
    pending = (
        set(decode_ambiguous_identities(issue.data)[0])
        if issue is not None and issue.data is not None
        else set()
    )
    dev_reg = dr.async_get(hass)
    taken = {
        identifier
        for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
        for identifier in device.identifiers
    }
    ambiguous: list[str] = []
    undecided: set[str] = set()
    for rest, devices in async_earlier_devices(
        hass, entry, device_id, stream_ids
    ).items():
        new_identifier = (DOMAIN, device_id + rest)
        if new_identifier in taken:
            if earlier.not_offered(
                (declined_copy(device.id, rest), identifier.partition("_")[0])
                for device, (_, identifier) in devices
            ):
                ambiguous.append(rest)
            if rest in pending or rest in ambiguous:
                undecided.update(device.id for device, _ in devices)
            continue
        # Not one the user declined in a repair, once the kept one is gone.
        if not (
            devices := [
                item
                for item in devices
                if declined_copy(item[0].id, rest) not in earlier.declined
            ]
        ):
            continue
        if (
            earlier.undecided(
                {identifier.partition("_")[0] for _, (_, identifier) in devices}
            )
            or (
                first_device := oldest(
                    devices,
                    lambda item: item[0].created_at,
                    lambda item: item[0].disabled_by is not None,
                )
            )
            is None
        ):
            ambiguous.append(rest)
            undecided.update(device.id for device, _ in devices)
            continue
        async_move_device(hass, *first_device, new_identifier)
    return ambiguous, undecided


@callback
def _async_adopt_made_up_entities(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    device_id: str,
    stream_ids: list[str],
    earlier: _Earlier,
    undecided: set[str],
) -> list[list[str]]:
    """Move the first copy of each earlier entity to the entry's own ID.

    Not one its undecided device disabled. Return the entities to ask about.
    """
    ent_reg = er.async_get(hass)
    ambiguous: list[list[str]] = []
    for (domain, rest), entities in async_earlier_entities(
        hass, entry, device_id, stream_ids
    ).items():
        new_unique_id = device_id + rest
        if ent_reg.async_get_entity_id(domain, DOMAIN, new_unique_id) is not None:
            if earlier.not_offered(
                (entity.id, entity.unique_id.partition("_")[0]) for entity in entities
            ):
                ambiguous.append([domain, rest])
            continue
        if not (
            entities := [
                entity for entity in entities if entity.id not in earlier.declined
            ]
        ):
            continue
        if earlier.undecided(
            {entity.unique_id.partition("_")[0] for entity in entities}
        ):
            ambiguous.append([domain, rest])
            continue
        if (
            first_entity := oldest(
                entities,
                lambda entity: entity.created_at,
                lambda entity: entity.disabled_by is not None,
            )
        ) is None or (
            first_entity.disabled_by is er.RegistryEntryDisabler.DEVICE
            and first_entity.device_id in undecided
        ):
            ambiguous.append([domain, rest])
            continue
        ent_reg.async_update_entity(first_entity.entity_id, new_unique_id=new_unique_id)
    return ambiguous


@callback
def _async_adopt_made_up_identities(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    device_id: str,
    stream_ids: list[str],
    not_given: set[str],
) -> None:
    """Move the devices and entities of earlier made-up IDs to the entry's own ID.

    The first copy registered of each is moved; the repair issue asks instead
    when that cannot be told safely, as for a copy under a derived ID the device
    does not give now.
    """
    earlier = _Earlier(
        set(stream_ids), not_given, set(entry.data.get(CONF_DECLINED, ()))
    )
    devices, undecided = _async_adopt_made_up_devices(
        hass, entry, device_id, stream_ids, earlier
    )
    entities = _async_adopt_made_up_entities(
        hass, entry, device_id, stream_ids, earlier, undecided
    )
    if devices or entities:
        _async_ask_which_identities_to_keep(hass, entry, devices, entities, stream_ids)


@callback
def _async_ask_which_identities_to_keep(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    devices: list[str],
    entities: list[list[str]],
    stream_ids: list[str],
) -> None:
    """Create the repair issue that asks which earlier devices and entities to keep.

    The questions are merged into those of the existing issue: the new copies an
    earlier setup registered would otherwise hide them from the later setups.
    """
    issue_id = ambiguous_identities_issue_id(entry.entry_id)
    if (
        issue := ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    ) is not None and issue.data is not None:
        earlier_devices, earlier_entities = decode_ambiguous_identities(issue.data)
        # One question each: one the camera no longer has is found again by each
        # setup, as nothing takes its place.
        devices = list(dict.fromkeys([*earlier_devices, *devices]))
        entities = [
            list(entity)
            for entity in dict.fromkeys(map(tuple, [*earlier_entities, *entities]))
        ]
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        data=encode_ambiguous_identities(entry.entry_id, devices, entities, stream_ids),
        is_fixable=True,
        # Not raised again by the next setup: its new ones hold the entry's ID.
        is_persistent=True,
        # Meanwhile the automations using the earlier copies have none to act on.
        severity=ir.IssueSeverity.ERROR,
        translation_key="ambiguous_identities",
        translation_placeholders={"name": entry.title},
    )


# The IDs each loaded entry, or one being set up, holds: by ID, the entry ID.
_HELD_IDS: HassKey[dict[str, str]] = HassKey(f"{DOMAIN}_held_ids")


def identity_taken_issue_id(entry_id: str) -> str:
    """Return the ID of the issue of an entry whose device another entry has."""
    return f"identity_taken_{entry_id}"


def recorded_ids_of(entry: HikvisionConfigEntry) -> tuple[str, ...]:
    """Return the device IDs an entry recorded as its device's, besides its own.

    The stable one a setup recorded, and until then the derived one the user
    confirmed the device with: an entry that keeps a random ID may know its device
    only by them.
    """
    confirmed = entry.data.get(CONF_CONFIRMED_ID)
    return tuple(
        recorded
        for recorded in (
            entry.data.get(CONF_STABLE_ID),
            confirmed if isinstance(confirmed, str) else None,
        )
        if recorded is not None
    )


@callback
def held_or_registered_ids(
    hass: HomeAssistant, entry: HikvisionConfigEntry
) -> set[str]:
    """Return the device IDs the entry's setup holds, or its devices have as their own.

    From the setup's check to its unload, a setup that failed included. Those of
    its devices also as an older setup registered them before such IDs were
    recorded: not a channel's, "_<digits>" after its device's ID.
    """
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    nvr = _has_nvr(devices)
    return {
        *(
            known
            for known, holder in hass.data.get(_HELD_IDS, {}).items()
            if holder == entry.entry_id
        ),
        *(
            identifier
            for device in devices
            for domain, identifier in device.identifiers
            if domain == DOMAIN
            and not (
                re.fullmatch(r".+_\d+", identifier)
                and _registered_as_channel(device, nvr)
            )
        ),
    }


@callback
def async_check_identity_owner(
    hass: HomeAssistant, entry: HikvisionConfigEntry, *device_ids: str
) -> None:
    """Stop the setup if another entry has the device's IDs; otherwise hold them.

    The one the entry uses, and the one the device gives. Another entry has them
    once it has entities or devices under them, or holds them: from its check to
    its unload, a setup that fails included. Its platforms would take them over,
    as the registry gives an entity to the entry that registers its unique ID, and
    a second stream would get the device's events. The user decides which entry
    stays.
    """
    issue_id = identity_taken_issue_id(entry.entry_id)
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    held = hass.data.setdefault(_HELD_IDS, {})
    for other in hass.config_entries.async_entries(DOMAIN):
        if other.entry_id == entry.entry_id or other.source == SOURCE_IGNORE:
            continue
        # The complete IDs the other entry is known by: one that starts with this
        # device's ID, then "_", is another device's, not an entity or channel.
        others = {
            str(other.unique_id),
            *own_ids_of(other),
            *held_or_registered_ids(hass, other),
        }
        if (
            # Its own ID, also before it has entities, as while it is disabled.
            str(other.unique_id) in device_ids
            or any(recorded in device_ids for recorded in recorded_ids_of(other))
            or any(held.get(device_id) == other.entry_id for device_id in device_ids)
            or any(
                _of_id(entity.unique_id, device_id, others)
                for entity in er.async_entries_for_config_entry(ent_reg, other.entry_id)
                for device_id in device_ids
            )
            or any(
                identifier[0] == DOMAIN and _of_id(identifier[1], device_id, others)
                for device in dr.async_entries_for_config_entry(dev_reg, other.entry_id)
                for identifier in device.identifiers
                for device_id in device_ids
            )
        ):
            placeholders = {"name": entry.title, "other": other.title}
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                config_entry_id=entry.entry_id,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="identity_taken",
                translation_placeholders=placeholders,
            )
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="identity_taken",
                translation_placeholders=placeholders,
            )
    ir.async_delete_issue(hass, DOMAIN, issue_id)
    for device_id in device_ids:
        held[device_id] = entry.entry_id

    @callback
    def _async_release() -> None:
        for device_id in device_ids:
            if held.get(device_id) == entry.entry_id:
                del held[device_id]

    entry.async_on_unload(_async_release)


@callback
def async_settle_identities(
    hass: HomeAssistant,
    entry: HikvisionConfigEntry,
    device_id: str,
    stream_id: str,
    made_up: bool,
) -> list[str]:
    """Adopt earlier made-up IDs, and give the repair issue this setup's stream ID.

    Return the IDs the device gave whose copies count as earlier ones. The derived
    ones stay until the repair is finished: the device may give a random ID or its
    own one next, and their copies would no longer be asked about.
    """
    issue_id = ambiguous_identities_issue_id(entry.entry_id)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    stream_ids = [stream_id]
    if not made_up:
        return stream_ids
    offered: list[str] = []
    if issue is not None and issue.data is not None:
        offered = stream_ids_of(issue.data)
        stream_ids += [
            given
            for given in offered
            if given != stream_id and not looks_made_up(given)
        ]
    # Found in the registry too: the device may never give them again.
    not_given = async_earlier_derived_ids(hass, entry, device_id) - {stream_id}
    stream_ids += sorted(not_given - set(stream_ids))
    if issue is not None and issue.data is not None and stream_ids != offered:
        _async_ask_which_identities_to_keep(hass, entry, [], [], stream_ids)
    _async_adopt_made_up_identities(hass, entry, device_id, stream_ids, not_given)
    return stream_ids
