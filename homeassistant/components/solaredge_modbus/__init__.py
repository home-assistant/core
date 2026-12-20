"""Support for SolarEdge inverters over Modbus.

The inverter is a Modbus device. This integration does not own its connection:
it borrows a ``ModbusUnit`` from the ``modbus`` integration, which shares one
connection per device between everything talking to it, and hands that unit to
the ``solaredged`` library.
"""

from collections.abc import Set as AbstractSet
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING

from modbus_connection import ModbusUnit
from solaredged import (
    InverterExtended,
    SolarEdge,
    SolarEdgeConnectionError,
    SolarEdgeError,
)

from homeassistant.components.modbus import ModbusDeviceInUseError, async_get_unit
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    ATTACHMENT_SCAN_INTERVAL,
    CONF_SILENT_BLOCKS,
    CONF_UNIT_ID,
    DISCOVERY_SUBSYSTEMS,
    DOMAIN,
    LOGGER,
    READ_TIMEOUT,
    SCAN_INTERVAL,
    SETTINGS_SCAN_INTERVAL,
    SUBSYSTEM_BATTERIES,
    SUBSYSTEM_COMMON,
    SUBSYSTEM_EXPORT_CONTROL,
    SUBSYSTEM_GRID_STATUS,
    SUBSYSTEM_INVERTER,
    SUBSYSTEM_METERS,
    SUBSYSTEM_POWER_CONTROL,
    SUBSYSTEM_STORAGE_CONTROL,
)
from .coordinator import (
    SolarEdgeModbusConfigEntry,
    SolarEdgeModbusDataUpdateCoordinator,
    SolarEdgeModbusRuntimeData,
)
from .entity import attachment_identity, inverter_device_info
from .helpers import create_modbus_params

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(
    hass: HomeAssistant, entry: SolarEdgeModbusConfigEntry
) -> None:
    """Set up SolarEdge Modbus from a config entry."""
    serial_number = entry.unique_id
    if TYPE_CHECKING:
        assert serial_number is not None

    try:
        unit = async_get_unit(
            hass, entry, create_modbus_params(entry.data), entry.data[CONF_UNIT_ID]
        )
    except ModbusDeviceInUseError as err:
        # The device is already in use over different link settings, which one
        # shared connection cannot honour.
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="link_settings_in_use",
            translation_placeholders={"error": str(err)},
        ) from err

    # Set before probing opens the connection: raising the timeout on an open
    # link tears down and reopens the socket, and some SolarEdge inverters
    # refuse or ignore a new TCP connection right after the previous one closed.
    unit.require_timeout(READ_TIMEOUT)

    # Blocks that were still silent on the last attachment check are taken for
    # absent, so setting up does not wait out a timeout for each. The first
    # check after setup asks them for real again, which is where a block that
    # has started answering is found.
    known_silent = _known_silent_blocks(entry)

    try:
        solaredge = await SolarEdge.async_probe(unit, assume_absent=known_silent)
    except SolarEdgeConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="communication_error",
            translation_placeholders={"error": str(err)},
        ) from err
    except SolarEdgeError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="no_solaredge_device",
        ) from err

    readings = SolarEdgeModbusDataUpdateCoordinator(
        hass,
        entry,
        solaredge,
        unit,
        poll=solaredge.async_update_readings,
        interval=SCAN_INTERVAL,
        label="readings",
    )
    settings = SolarEdgeModbusDataUpdateCoordinator(
        hass,
        entry,
        solaredge,
        unit,
        poll=solaredge.async_update_settings,
        interval=SETTINGS_SCAN_INTERVAL,
        label="settings",
    )

    await readings.async_config_entry_first_refresh()

    # Identity arrives with that first read, and a poll can come back without
    # it. Nothing can be checked then, so try again rather than accept the
    # entry: an address or device ID can end up pointing at another inverter (a
    # reused DHCP lease, a changed setting), and every identity here derives
    # from the entry's serial number.
    if SUBSYSTEM_COMMON in readings.data.failed:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="identity_unavailable",
        )

    # The platforms read a component's DID once, so without it the phase
    # entities would stay missing until a reload.
    measuring = {SUBSYSTEM_INVERTER}
    measuring.update(f"meters[{index}]" for index in range(len(solaredge.meters)))
    measuring.update(f"batteries[{index}]" for index in range(len(solaredge.batteries)))
    if measuring & readings.data.failed.keys():
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="measurements_unavailable",
        )

    # Registered up front: a meter sub-device can only name the inverter it
    # hangs off once that device has an ID.
    device_info = inverter_device_info(solaredge, serial_number)
    inverter = dr.async_get(hass).async_get_or_create_from_info(
        config_entry_id=entry.entry_id, device_info=device_info
    )
    # The readings poll already proved the link; a control block that refuses
    # one read leaves its own entities unavailable instead of failing setup.
    await settings.async_refresh()

    entry.runtime_data = SolarEdgeModbusRuntimeData(
        readings=readings,
        settings=settings,
        device_info=device_info,
        inverter_device_id=inverter.id,
        attachments=_attachment_identities(solaredge),
        slot_named_meters=_slot_named_meters(hass, entry, solaredge, serial_number),
    )

    silent = solaredge.unresponsive_blocks & _probed_blocks(solaredge).keys()
    if newly_silent := silent - known_silent:
        if entry.pref_disable_polling:
            LOGGER.warning(
                "%s did not answer for %s while probing, so the entities"
                " those would carry are missing",
                entry.title,
                " and ".join(sorted(newly_silent)),
            )
        else:
            LOGGER.warning(
                "%s did not answer for %s while probing, so the entities"
                " those would carry are missing; this is looked at again in"
                " %s minutes",
                entry.title,
                " and ".join(sorted(newly_silent)),
                int(ATTACHMENT_SCAN_INTERVAL.total_seconds() // 60),
            )

    _async_remove_stale_devices(hass, entry, solaredge, serial_number, silent=silent)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # What is wired to the inverter is read while setting up, so a meter or
    # battery added or removed later needs the entry to load again to be seen.
    if not entry.pref_disable_polling:
        entry.async_on_unload(
            async_track_time_interval(
                hass,
                partial(_async_reload_when_attachments_change, hass, entry, unit),
                ATTACHMENT_SCAN_INTERVAL,
            )
        )


def _settleable_blocks(blocks: AbstractSet[str]) -> frozenset[str]:
    """Return the silent blocks from `blocks` that can be settled as absent.

    Blocks that finding hardware depends on are never settled on their own,
    except batteries when storage control is also silent (meaning the inverter
    does not serve the 57xxx StorEdge register space at all).
    """
    settled = frozenset(blocks) - DISCOVERY_SUBSYSTEMS
    if SUBSYSTEM_STORAGE_CONTROL in settled and SUBSYSTEM_BATTERIES in blocks:
        return settled | {SUBSYSTEM_BATTERIES}
    return settled


def _known_silent_blocks(entry: SolarEdgeModbusConfigEntry) -> frozenset[str]:
    """Return the blocks the last attachment check settled as silent.

    Blocks that finding hardware depends on are never settled on their own, so
    one stored by anything else is not taken for absent either.
    """
    return _settleable_blocks(frozenset(entry.data.get(CONF_SILENT_BLOCKS, ())))


def _attachment_identities(solaredge: SolarEdge) -> frozenset[str]:
    """Return what the meters and batteries attached right now are known by."""
    return frozenset(
        [
            *(
                f"meter_{attachment_identity(solaredge.meters, index)}"
                for index in range(1, len(solaredge.meters) + 1)
            ),
            *(
                f"battery_{attachment_identity(solaredge.batteries, index)}"
                for index in range(1, len(solaredge.batteries) + 1)
            ),
        ]
    )


def _slot_named_meters(
    hass: HomeAssistant,
    entry: SolarEdgeModbusConfigEntry,
    solaredge: SolarEdge,
    serial_number: str,
) -> frozenset[int]:
    """Return the slots of meters that keep the name they had before.

    Every meter used to be named for its slot. One whose device still has that
    name keeps it; any other name was either chosen by this integration for
    where the meter is installed, or set by the user, who keeps theirs anyway.
    """
    names = {
        identifier: device.name
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        for identifier in device.identifiers
    }
    return frozenset(
        index
        for index in range(1, len(solaredge.meters) + 1)
        if names.get(
            (
                DOMAIN,
                f"{serial_number}_meter_{attachment_identity(solaredge.meters, index)}",
            )
        )
        == f"Meter {index}"
    )


def _probed_blocks(solaredge: SolarEdge) -> dict[str, int]:
    """Return what probing found, as far as this entry is built on it.

    A block that answers decides which entities exist, and probing happens once
    while setting up, so a block that was silent then leaves its platform empty
    until the entry loads again. Counted rather than flagged, so what is there
    once reads the same as what can be there three times.
    """
    return {
        SUBSYSTEM_METERS: len(solaredge.meters),
        SUBSYSTEM_BATTERIES: len(solaredge.batteries),
        SUBSYSTEM_GRID_STATUS: isinstance(solaredge.inverter, InverterExtended),
        SUBSYSTEM_STORAGE_CONTROL: solaredge.storage_control is not None,
        SUBSYSTEM_EXPORT_CONTROL: solaredge.export_control is not None,
        SUBSYSTEM_POWER_CONTROL: solaredge.power_control is not None,
    }


async def _async_reload_when_attachments_change(
    hass: HomeAssistant,
    entry: SolarEdgeModbusConfigEntry,
    unit: ModbusUnit,
    _now: datetime,
) -> None:
    """Reload the entry when the hardware wired to the inverter changed."""
    solaredge = entry.runtime_data.solaredge

    # Swapping one meter for another leaves the count alone, but the polls have
    # been reading the new one's serial number since it was wired in.
    if _attachment_identities(solaredge) != entry.runtime_data.attachments:
        LOGGER.info(
            "%s: what is attached changed, reloading to pick that up",
            entry.title,
        )
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return

    try:
        probed = await SolarEdge.async_probe(
            unit, assume_absent=entry.runtime_data.settled_silent_blocks
        )
    except SolarEdgeError as err:
        # Nothing to conclude from a probe that did not finish; the coordinators
        # report an inverter that stopped answering.
        LOGGER.debug("%s: could not probe for attached hardware: %s", entry.title, err)
        return

    # Silent while setting up and silent again here. A block that answered at
    # setup and merely blipped now is not settled, or one timeout would hide a
    # later removal until the entry loads again. Blocks that finding hardware
    # depends on are never settled: picking up what was wired in later is what
    # asking is for.
    settled = _settleable_blocks(
        probed.unresponsive_blocks & solaredge.unresponsive_blocks
    )
    entry.runtime_data.settled_silent_blocks = settled

    # Kept with the entry for the next setup, before a reload below can start
    # one: a block that answered here must not be taken for absent by it. Only
    # blocks whose return this check reloads for are kept: any other block that
    # started answering later would stay unseen until something else reloaded.
    kept = settled & _probed_blocks(probed).keys()
    if kept != _known_silent_blocks(entry):
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_SILENT_BLOCKS: sorted(kept)}
        )

    known = _probed_blocks(solaredge)
    for name, found in _probed_blocks(probed).items():
        if found == known[name]:
            continue
        # A block that stayed silent is taken for absent, which is not the same
        # as the inverter saying it is gone, and reloading on that would drop a
        # device, or a whole platform, over one timeout.
        if found < known[name] and name in probed.unresponsive_blocks:
            continue

        LOGGER.info(
            "%s: %s went from %s to %s, reloading to pick that up",
            entry.title,
            name,
            known[name],
            found,
        )
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return


def _async_remove_stale_devices(
    hass: HomeAssistant,
    entry: SolarEdgeModbusConfigEntry,
    solaredge: SolarEdge,
    serial_number: str,
    *,
    silent: AbstractSet[str],
) -> None:
    """Remove devices for meters and batteries no longer attached.

    A block that stayed silent while probing is taken for absent, and silence
    is not the inverter saying its hardware is gone. Devices of that kind stay
    where they are; the kind that did answer is still cleaned up.
    """
    current = {(DOMAIN, serial_number)}
    current.update(
        (
            DOMAIN,
            f"{serial_number}_meter_{attachment_identity(solaredge.meters, index)}",
        )
        for index in range(1, len(solaredge.meters) + 1)
    )
    current.update(
        (
            DOMAIN,
            f"{serial_number}_battery_{attachment_identity(solaredge.batteries, index)}",
        )
        for index in range(1, len(solaredge.batteries) + 1)
    )

    unproven = tuple(
        f"{serial_number}_{kind}_"
        for block, kind in (
            (SUBSYSTEM_BATTERIES, "battery"),
            (SUBSYSTEM_METERS, "meter"),
        )
        if block in silent
    )

    device_registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if current.intersection(device.identifiers):
            continue
        if any(identifier.startswith(unproven) for _, identifier in device.identifiers):
            continue
        device_registry.async_remove_device(device.id)


async def async_unload_entry(
    hass: HomeAssistant, entry: SolarEdgeModbusConfigEntry
) -> None:
    """Unload SolarEdge Modbus config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
