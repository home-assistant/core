"""Tests for the OpenWrt (ubus) integration setup."""

import asyncio
from datetime import datetime, timedelta
import logging
import threading
import time
from types import MappingProxyType
from typing import Any
from unittest.mock import DEFAULT, AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.device_tracker.const import DEFAULT_CONSIDER_HOME
from homeassistant.components.ubus import async_unload_entry, hub as ubus_hub
from homeassistant.components.ubus.const import (
    DATA_UBUS,
    DOMAIN,
    HUB_TITLE,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.components.ubus.coordinator import (
    REQUEST_TIMEOUT,
    UbusDataUpdateCoordinator,
)
from homeassistant.components.ubus.device_tracker import UbusScannerEntity
from homeassistant.components.ubus.hub import hub_manager
from homeassistant.config_entries import (
    ConfigEntries,
    ConfigEntry,
    ConfigEntryDisabler,
    ConfigEntryError,
    ConfigEntryState,
    ConfigSubentry,
    OperationNotAllowed,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    STATE_HOME,
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    MAC_LAPTOP,
    MAC_PHONE,
    MOCK_CONFIG,
    MOCK_HOST,
    MOCK_HOST_B,
    MOCK_HOST_C,
    MOCK_HOST_CONFIG_B,
    MOCK_HOST_CONFIG_C,
    router_subentry_data,
)


async def test_setup_creates_single_coordinator(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test setup creates a single coordinator polling every router."""
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    assert two_router_hub.state is ConfigEntryState.LOADED
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 1
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1


async def test_setup_entry_without_subentries(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test a hub without routers sets up without polling any router."""
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(domain=DOMAIN, data={}, title=HUB_TITLE)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 0
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 0


async def test_router_added_during_first_refresh_polls_immediately(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test a router added while the first refresh polls is polled right away.

    The update listener is registered before the first refresh, so a
    router imported while the hub's first refresh polls the other
    routers triggers an immediate refresh instead of waiting a full
    interval for the periodic tick.
    """
    _mock, ubus = mock_ubus_by_host
    entry = mock_config_entry
    entry.add_to_hass(hass)

    # Hold the first refresh in the worker while the second router is
    # added, so the addition lands while the first refresh polls.
    poll_started = threading.Event()
    release = threading.Event()
    connect = ubus[MOCK_HOST].connect
    original_connect = connect.side_effect

    def hold_connect() -> str:
        poll_started.set()
        release.wait()
        return original_connect()

    connect.side_effect = hold_connect

    setup_task = asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
    assert await hass.async_add_executor_job(poll_started.wait, 10)
    try:
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(MOCK_HOST_CONFIG_B),
                subentry_type=SUBENTRY_TYPE_ROUTER,
                title=MOCK_HOST_B,
                unique_id=MOCK_HOST_B,
            ),
        )
    finally:
        release.set()
    assert await setup_task
    await hass.async_block_till_done(wait_background_tasks=True)

    # The added router was polled right away, not on the next tick.
    assert ubus[MOCK_HOST_B].connect.call_count >= 1


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_reenabled_entry_racing_hub_reload_merges_into_hub(
    hass: HomeAssistant,
) -> None:
    """Test an entry re-enabled during a hub reload merges into the hub.

    The startup consolidation may have run before a hub existed, so a
    late entry set up while the hub reloads must wait for the hub
    instead of starting its own coordinator, or the two entries would
    track separate presence views.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        disabled_by=ConfigEntryDisabler.USER,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    # The component is set up before the hub, so the startup
    # consolidation consolidates nothing.
    assert await async_setup_component(hass, DOMAIN, {})
    assert await hass.config_entries.async_set_disabled_by(hub.entry_id, None)
    await hass.async_block_till_done()
    assert hub.state is ConfigEntryState.LOADED

    # The legacy entry appears only after the hub is set up: a disabled
    # entry added before would have been consolidated into the hub on
    # its first setup.
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)

    # Hold the reload open between the hub's unload and its setup: the
    # side effect gates the hub's unload and then falls through to the
    # real one, so the platforms are actually unloaded when it releases.
    unloaded = asyncio.Event()
    proceed = asyncio.Event()

    async def hold_unload(hass: HomeAssistant, entry: ConfigEntry) -> Any:
        unloaded.set()
        await proceed.wait()
        return DEFAULT

    with patch(
        "homeassistant.components.ubus.async_unload_entry",
        AsyncMock(wraps=async_unload_entry, side_effect=hold_unload),
    ):
        reload_task = asyncio.create_task(
            hass.config_entries.async_reload(hub.entry_id)
        )
        await unloaded.wait()
        setup_task = asyncio.create_task(
            hass.config_entries.async_set_disabled_by(legacy.entry_id, None)
        )
        proceed.set()
        await asyncio.gather(reload_task, setup_task)
    await hass.async_block_till_done()

    # The legacy entry merged into the hub instead of keeping its own
    # coordinator: the hub is loaded, holds both routers, and the
    # legacy entry is gone.
    assert hub.state is ConfigEntryState.LOADED
    assert [entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)] == [
        hub.entry_id
    ]
    assert {subentry.title for subentry in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_collision_only_entry_merge_normalizes_tracker_ids(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a collision-only merge reloads the hub to normalize tracker ids.

    A late entry on the hub's own router transfers its trackers without
    adding a subentry; its tracker predates MAC normalization, so the
    hub's post-transfer reload must normalize it, or the raw-case id
    stays registered alongside the hub's lowercase trackers.
    """
    _mock, ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done()

    # The late entry's router collides with the hub's, so the merge
    # transfers trackers only; its tracker carries the router's raw case.
    late = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000C",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    late.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=late.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE.upper())},
    )
    entity_entry = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=late,
        device_id=device.id,
    )

    await hass.config_entries.async_setup(late.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The late entry merged into the hub, and the post-transfer reload
    # normalized the transferred tracker's unique id.
    assert [entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)] == [
        hub.entry_id
    ]
    assert (
        entity_registry.async_get_entity_id(
            DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE.upper()
        )
        is None
    )
    assert entity_registry.async_get(entity_entry.entity_id).unique_id == MAC_PHONE


async def test_hub_merge_skips_candidate_reenabled_mid_loop(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test the hub's merge skips a candidate which re-enables mid-loop.

    The candidate list is consumed before the loop runs, so a candidate
    which is re-enabled while the hub migrates another entry must be
    skipped on sight: it waits on the hub's setup lock through its own
    merge, and migrating it in turn would deadlock both setups.
    """
    _mock, _ubus = mock_ubus_by_host
    # Legacy entries which exist before any enabled entry: the startup
    # consolidation skips them, and a hub set up later merges them in
    # its entry setup.
    blocked = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
        disabled_by=ConfigEntryDisabler.USER,
    )
    blocked.add_to_hass(hass)
    re_enabled = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_C,
        title=MOCK_HOST_C,
        entry_id="00000000000000000000000000C",
        disabled_by=ConfigEntryDisabler.USER,
    )
    re_enabled.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)

    # Hold the hub's migration of the first candidate open.
    original_unload = hass.config_entries.async_unload
    held = asyncio.Event()
    release = asyncio.Event()

    async def hold_unload(entry_id: str, _lock: bool = True) -> bool:
        if entry_id == blocked.entry_id:
            held.set()
            await release.wait()
        return await original_unload(entry_id, _lock=_lock)

    with patch.object(hass.config_entries, "async_unload", hold_unload):
        setup_task = asyncio.create_task(hass.config_entries.async_setup(hub.entry_id))
        async with asyncio.timeout(10):
            await held.wait()
        reenable_task = asyncio.create_task(
            hass.config_entries.async_set_disabled_by(re_enabled.entry_id, None)
        )
        # The re-enabled entry merges into the hub and waits on its setup
        # lock; let the hub reach it in its stale candidate list.
        async with asyncio.timeout(10):
            while re_enabled.state is not ConfigEntryState.SETUP_IN_PROGRESS:
                await asyncio.sleep(0)
        release.set()
        async with asyncio.timeout(10):
            await asyncio.gather(setup_task, reenable_task)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The hub loaded, merged both routers, and the re-enabled entry was
    # removed by its own merge: no second coordinator was started.
    assert hub.state is ConfigEntryState.LOADED
    assert [entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)] == [
        hub.entry_id
    ]
    assert {subentry.title for subentry in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
        MOCK_HOST_C,
    }


async def test_late_merge_hub_disabled_mid_merge_keeps_entrant(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the merge finds the hub disabled by a recheck under its lock.

    The hub is disabled while the entrant waits on the hub's setup lock
    to merge into it: the merge re-checks the hub under the lock, finds
    it disabled, and leaves the entrant in place instead of merging its
    routers into a hub which polls nothing. The entrant then takes the
    hub and consolidates the disabled one.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert hub.state is ConfigEntryState.LOADED

    # An unloaded hub keeps its reservation, so the entrant's setup is a
    # late merge which queues on the hub's setup lock.
    assert await hass.config_entries.async_unload(hub.entry_id)
    await hass.async_block_till_done()
    entrant = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    entrant.add_to_hass(hass)

    held = asyncio.Event()
    release = asyncio.Event()

    async def hold_lock() -> None:
        async with hub.setup_lock:
            held.set()
            await release.wait()

    holder = hass.async_create_task(hold_lock())
    await held.wait()
    setup_task = hass.async_create_task(
        hass.config_entries.async_setup(entrant.entry_id)
    )
    async with asyncio.timeout(10):
        while entrant.state is not ConfigEntryState.SETUP_IN_PROGRESS:
            await asyncio.sleep(0)
    disable = hass.async_create_task(
        hass.config_entries.async_set_disabled_by(
            hub.entry_id, ConfigEntryDisabler.USER
        )
    )
    # The flag flips before the disable touches the hub's lock, so
    # waiting on it guarantees the merge's recheck under the lock sees it.
    async with asyncio.timeout(10):
        while hub.disabled_by is None:
            await asyncio.sleep(0)
    release.set()
    async with asyncio.timeout(10):
        await asyncio.gather(holder, disable, setup_task)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The merge found the hub disabled and left the entrant in place: it
    # took the hub, kept its own router, and consolidated the disabled
    # hub's router with the warning which clears when its subentry goes.
    assert entrant.state is ConfigEntryState.LOADED
    assert hass.config_entries.async_entries(DOMAIN) == [entrant]
    assert {subentry.unique_id for subentry in entrant.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    subentry = next(
        subentry
        for subentry in entrant.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_disabled_entry_{subentry.subentry_id}"
        )
        is not None
    )


async def test_migration_survives_candidate_removal_winning_lock_queue(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the migration skips a candidate a removal wins the lock over.

    A removal queued on the candidate's setup lock before the migration
    runs wins it first, so the candidate is gone by the time the
    migration's unload looks it up: the migration skips it instead of
    aborting the setup with an unknown entry.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    candidate = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    candidate.add_to_hass(hass)

    # Hold the candidate's setup lock so both the removal and the
    # migration queue on it; the removal was created first, so it wins.
    held = asyncio.Event()
    release = asyncio.Event()

    async def hold_lock() -> None:
        async with candidate.setup_lock:
            held.set()
            await release.wait()

    holder = hass.async_create_task(hold_lock())
    await held.wait()
    removal = hass.async_create_task(
        hass.config_entries.async_remove(candidate.entry_id)
    )
    # The removal is still queued on the lock the holder holds when the
    # migration reaches the candidate, so the candidate is still
    # registered when the migration lists the entries; the migration must
    # cope with it disappearing before it wins the lock itself.
    listed = asyncio.Event()
    real_entries = ConfigEntries.async_entries

    def gate_entries(
        domain: str | None = None,
        include_ignore: bool = True,
        include_disabled: bool = True,
    ) -> list[ConfigEntry]:
        if domain == DOMAIN:
            listed.set()
        return real_entries(
            hass.config_entries, domain, include_ignore, include_disabled
        )

    with patch.object(ConfigEntries, "async_entries", side_effect=gate_entries):
        setup_task = hass.async_create_task(async_setup_component(hass, DOMAIN, {}))
        async with asyncio.timeout(10):
            await listed.wait()
        release.set()
        async with asyncio.timeout(10):
            await asyncio.gather(holder, removal, setup_task)

    # The removal won the lock, so the candidate is gone, the migration
    # left the hub untouched, and nothing is left to repair.
    assert hub.state is ConfigEntryState.LOADED
    assert hass.config_entries.async_get_entry(candidate.entry_id) is None
    assert hub.data == {}
    assert {subentry.title for subentry in hub.subentries.values()} == {MOCK_HOST}
    assert issue_registry.issues == {}


async def test_merge_into_failed_unload_hub_defers_removal(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a merge into a hub which cannot be unloaded still completes.

    A hub in a failed-unload state cannot be reloaded, so the merge
    transfers to it anyway and defers the entrant's removal; the user
    sees the hub's own failed-unload state, and no repair is left
    behind.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert hub.state is ConfigEntryState.LOADED

    # A failed platform unload leaves the hub in a failed-unload state,
    # from which a reload cannot start at all.
    with patch.object(
        ConfigEntries, "async_unload_platforms_or_raise", side_effect=ConfigEntryError
    ):
        assert not await hass.config_entries.async_unload(hub.entry_id)
    await hass.async_block_till_done()
    assert hub.state is ConfigEntryState.FAILED_UNLOAD

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The merge transferred the router to the hub which still cannot be
    # reloaded: the hub holds it, the legacy entry is gone, and nothing
    # is left to repair.
    assert {subentry.title for subentry in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    assert hass.config_entries.async_get_entry(legacy.entry_id) is None
    assert hub.state is ConfigEntryState.FAILED_UNLOAD
    assert issue_registry.issues == {}


async def test_late_merge_hub_removal_winning_lock_queue_keeps_entrant(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the merge leaves the entrant in place when a hub removal wins its lock.

    A removal queued on the hub's setup lock before the merge runs
    wins it first, so the hub is gone by the time the merge re-checks
    it under the lock: the entrant keeps its data and takes the hub
    for itself, setting up standalone instead of merging into a hole.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert hub.state is ConfigEntryState.LOADED

    # The entrant appears only after the hub is set up, so the startup
    # consolidation has nothing to merge: its setup is a late merge.
    entrant = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    entrant.add_to_hass(hass)

    # Hold the hub's setup lock so both the removal and the merge queue
    # on it; the removal was created first, so it wins.
    held = asyncio.Event()
    release = asyncio.Event()

    async def hold_lock() -> None:
        async with hub.setup_lock:
            held.set()
            await release.wait()

    holder = hass.async_create_task(hold_lock())
    await held.wait()
    removal = hass.async_create_task(hass.config_entries.async_remove(hub.entry_id))
    setup_task = hass.async_create_task(
        hass.config_entries.async_setup(entrant.entry_id)
    )
    # The entrant merges into the hub and waits on its setup lock; let
    # the merge queue behind the removal before the release.
    async with asyncio.timeout(10):
        while entrant.state is not ConfigEntryState.SETUP_IN_PROGRESS:
            await asyncio.sleep(0)
    release.set()
    async with asyncio.timeout(10):
        await asyncio.gather(holder, removal, setup_task)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The removal won the lock, so the merge found no hub: the entrant
    # keeps its data, reserves the hub itself, and is loaded with its
    # own coordinator.
    assert hass.config_entries.async_get_entry(hub.entry_id) is None
    assert entrant.state is ConfigEntryState.LOADED
    assert hass.data[DATA_UBUS].hub is entrant
    assert issue_registry.issues == {}


async def test_late_merge_hub_removed_after_transfer_leaves_no_repair(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a merge whose hub is removed after the transfer repairs nothing.

    A removal which wins the hub's setup lock between the merge's
    settle reload and its normalizing reload takes the hub with the
    merged routers: the normalizing reload finds no hub, and no repair
    is left on an entry which is gone.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert hub.state is ConfigEntryState.LOADED

    # The entrant appears only after the hub is set up, so the startup
    # consolidation has nothing to merge: its setup is a late merge.
    entrant = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    entrant.add_to_hass(hass)

    # Hold the hub's setup lock so the merge's settle reload queues on
    # it, with a removal queued behind the merge; the release lets the
    # settle reload through, then the removal, then the normalizing
    # reload, so the transfer commits to a hub which is going.
    held = asyncio.Event()
    release = asyncio.Event()

    async def hold_lock() -> None:
        async with hub.setup_lock:
            held.set()
            await release.wait()

    holder = hass.async_create_task(hold_lock())
    await held.wait()
    setup_task = hass.async_create_task(
        hass.config_entries.async_setup(entrant.entry_id)
    )
    async with asyncio.timeout(10):
        while entrant.state is not ConfigEntryState.SETUP_IN_PROGRESS:
            await asyncio.sleep(0)
    removal = hass.async_create_task(hass.config_entries.async_remove(hub.entry_id))
    release.set()
    async with asyncio.timeout(10):
        await asyncio.gather(holder, removal, setup_task)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The removal took the hub with the entrant's routers, and the
    # entrant went with it: nothing was left to repair.
    assert hass.config_entries.async_get_entry(hub.entry_id) is None
    assert hass.config_entries.async_get_entry(entrant.entry_id) is None
    assert issue_registry.issues == {}


async def test_two_entrants_waiting_on_removed_hub_merge_into_one(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test two entrants waiting on a removed hub end up on one coordinator.

    Both entrants merge into the hub, whose removal wins the lock queue
    they queue on. The first to re-check claims the hub, and the second
    merges into the first instead of claiming a second hub, which would
    start two coordinators for the same install.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert hub.state is ConfigEntryState.LOADED

    # The entrants appear only after the hub is set up, so the startup
    # consolidation has nothing to merge: their setups are late merges.
    entrant_1 = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    entrant_1.add_to_hass(hass)
    entrant_2 = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_C,
        title=MOCK_HOST_C,
        entry_id="00000000000000000000000000C",
    )
    entrant_2.add_to_hass(hass)

    # Hold the hub's setup lock so the removal and both merges queue on
    # it; the removal was created first, so it wins.
    held = asyncio.Event()
    release = asyncio.Event()

    async def hold_lock() -> None:
        async with hub.setup_lock:
            held.set()
            await release.wait()

    holder = hass.async_create_task(hold_lock())
    await held.wait()
    removal = hass.async_create_task(hass.config_entries.async_remove(hub.entry_id))
    setup_1 = hass.async_create_task(
        hass.config_entries.async_setup(entrant_1.entry_id)
    )
    setup_2 = hass.async_create_task(
        hass.config_entries.async_setup(entrant_2.entry_id)
    )
    # Both entrants are mid-merge on the hub's lock before it is gone.
    manager = hub_manager(hass)
    async with asyncio.timeout(10):
        while len(manager._merging) < 2:
            await asyncio.sleep(0)
    release.set()
    async with asyncio.timeout(10):
        await asyncio.gather(holder, removal, setup_1, setup_2)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The first entrant claimed the hub; the second merged into it.
    assert hass.config_entries.async_get_entry(hub.entry_id) is None
    assert entrant_1.state is ConfigEntryState.LOADED
    assert hass.config_entries.async_get_entry(entrant_2.entry_id) is None
    assert manager.hub is entrant_1
    assert {subentry.unique_id for subentry in entrant_1.subentries.values()} == {
        MOCK_HOST_B,
        MOCK_HOST_C,
    }


async def test_consolidation_covers_hub_and_migrating_entry_only(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device consolidation covers the hub and the migrating entry only.

    A device on a third entry which shares an identity is consolidated
    by that entry's own migration, not this one, and a device which an
    earlier consolidation in this migration kept is re-read from the
    registry, so the identities moved into it survive its own
    consolidation.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    # The hub's device carries both clients' connections, as do the
    # migrating entry's two devices, one per client; the third entry's
    # device shares the first client's connection.
    hub_device = device_registry.async_get_or_create(
        config_entry_id=hub.entry_id,
        connections={
            (dr.CONNECTION_NETWORK_MAC, MAC_PHONE),
            (dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP),
        },
    )
    migrator = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_C,
        title=MOCK_HOST_C,
        entry_id="00000000000000000000000000C",
    )
    migrator.add_to_hass(hass)
    migrator_device_a = device_registry.async_get_or_create(
        config_entry_id=migrator.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    migrator_device_b = device_registry.async_get_or_create(
        config_entry_id=migrator.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP)},
    )
    # The user named device b, so it is established over the others.
    device_registry.async_update_device(migrator_device_b.id, name_by_user="Device B")
    bystander = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    bystander.add_to_hass(hass)
    bystander_device = device_registry.async_get_or_create(
        config_entry_id=bystander.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )

    assert await hass.config_entries.async_setup(migrator.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The migrator is gone, and its established device kept the group's
    # merged connections on the hub.
    assert hass.config_entries.async_get_entry(migrator.entry_id) is None
    survivor = device_registry.async_get(migrator_device_b.id)
    assert survivor is not None
    assert survivor.config_entry_id == hub.entry_id
    assert survivor.connections == {
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE),
        (dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP),
    }
    assert device_registry.async_get(hub_device.id) is None
    assert device_registry.async_get(migrator_device_a.id) is None
    # The third entry's device is consolidated by its own migration.
    bystander_kept = device_registry.async_get(bystander_device.id)
    assert bystander_kept is not None
    assert bystander_kept.config_entry_id == bystander.entry_id


async def test_consolidation_skips_disabled_entry_in_failed_unload(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the consolidation skips a disabled entry in a failed unload.

    A disabled entry in a transient state is skipped instead of
    merged: it is re-checked quiescent immediately before the
    consolidation waits on its setup lock, and a quiescent candidate
    merges on the next pass.
    """
    _mock, _ubus = mock_ubus_by_host
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done()

    # A failed platform unload on the disable's reload leaves the
    # entry disabled in a failed-unload state.
    with patch.object(
        ConfigEntries, "async_unload_platforms_or_raise", side_effect=ConfigEntryError
    ):
        assert not await hass.config_entries.async_set_disabled_by(
            legacy.entry_id, ConfigEntryDisabler.USER
        )
    await hass.async_block_till_done()
    assert legacy.state is ConfigEntryState.FAILED_UNLOAD
    assert legacy.disabled_by is ConfigEntryDisabler.USER

    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done()

    # The consolidation skipped the failed-unload candidate: its
    # router is still on its own entry, and nothing was left to repair.
    assert legacy.state is ConfigEntryState.FAILED_UNLOAD
    assert {subentry.title for subentry in legacy.subentries.values()} == {MOCK_HOST_B}
    assert {subentry.title for subentry in hub.subentries.values()} == {MOCK_HOST}
    assert issue_registry.issues == {}


async def test_consolidation_skips_disabled_entry_in_unload_race(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the consolidation skips a candidate a concurrent unload holds.

    A candidate which stops being quiescent after the recheck is
    skipped instead of waited on: its concurrent operation settles it
    on its own, and waiting on its lock from the hub's setup could wait
    on the hub in turn.
    """
    _mock, _ubus = mock_ubus_by_host
    candidate = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
        disabled_by=ConfigEntryDisabler.USER,
    )
    candidate.add_to_hass(hass)
    # The component is set up before the hub, so the startup
    # consolidation elects no hub and consolidates nothing.
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)

    original_unload = hass.config_entries.async_unload

    async def refuse_candidate(entry_id: str, _lock: bool = True) -> bool:
        if entry_id == candidate.entry_id:
            raise OperationNotAllowed("simulated concurrent state")
        return await original_unload(entry_id, _lock=_lock)

    with patch.object(hass.config_entries, "async_unload", refuse_candidate):
        assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done()

    # The consolidation skipped the candidate instead of aborting the
    # hub's setup: the candidate is untouched, and nothing was left to
    # repair.
    assert hub.state is ConfigEntryState.LOADED
    assert hass.config_entries.async_get_entry(candidate.entry_id) is candidate
    assert candidate.disabled_by is ConfigEntryDisabler.USER
    assert candidate.data == MOCK_HOST_CONFIG_B
    assert candidate.state is ConfigEntryState.NOT_LOADED
    assert {subentry.title for subentry in hub.subentries.values()} == {MOCK_HOST}
    assert issue_registry.issues == {}


async def test_consolidation_retries_disabled_entry_after_hub_claim(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the consolidation re-runs for a candidate which settles after the claim.

    If a new hub takes over while the old hub is UNLOAD_IN_PROGRESS,
    the consolidation skips it, as waiting on its setup lock from the
    hub's setup could wait on the hub in turn; without a re-run the old
    entry would keep the shared tracker unique ids, preventing the new
    hub from reporting those clients until a reload or restart. The
    skip schedules the re-run, which consolidates the entry once its
    unload settles.
    """
    _mock, _ubus = mock_ubus_by_host
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    # The startup migration made the legacy entry the hub, so its router
    # is its own subentry and its reservation is what the next setup
    # must take over.
    assert legacy.state is ConfigEntryState.LOADED
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)

    original_unload = hass.config_entries.async_unload
    held = asyncio.Event()
    release = asyncio.Event()

    async def hold_unload(entry_id: str, _lock: bool = True) -> bool:
        if entry_id == legacy.entry_id:
            held.set()
            await release.wait()
        return await original_unload(entry_id, _lock=_lock)

    with (
        patch.object(hass.config_entries, "async_unload", hold_unload),
        patch.object(ubus_hub, "_CONSOLIDATION_RETRY_DELAY", 0.05),
    ):
        disable_task = asyncio.create_task(
            hass.config_entries.async_set_disabled_by(
                legacy.entry_id, ConfigEntryDisabler.USER
            )
        )
        async with asyncio.timeout(10):
            await held.wait()
        # The old hub is mid-unload: setting up the new hub claims it,
        # skips the candidate, and the skip schedules the re-run.
        assert await hass.config_entries.async_setup(hub.entry_id)
        release.set()
        await disable_task
        await hass.async_block_till_done(wait_background_tasks=True)

    # The re-run consolidated the settled candidate: its router is on
    # the hub, the entry is gone, and the disabled-entry warning is the
    # only record of its previous off state.
    assert hub.state is ConfigEntryState.LOADED
    assert {subentry.title for subentry in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    assert hass.config_entries.async_get_entry(legacy.entry_id) is None
    moved = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.title == MOCK_HOST_B
    )
    assert set(issue_registry.issues) == {
        (DOMAIN, f"migration_disabled_entry_{moved.subentry_id}")
    }


async def test_hub_property_excludes_merging_entries(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test the hub election ignores an entry which is merging into the hub.

    The hub's removal clears the reservation while the entrant is still
    waiting on the hub's lock to merge, so the election which runs then
    must not pick the entrant: it is owned by the merge in flight, and
    merging it into itself would wait on its own setup lock.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert hub.state is ConfigEntryState.LOADED
    entrant = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    entrant.add_to_hass(hass)

    # Hold the hub's setup lock so the entrant's merge queues on it,
    # with a removal queued ahead of the merge.
    held = asyncio.Event()
    release = asyncio.Event()

    async def hold_lock() -> None:
        async with hub.setup_lock:
            held.set()
            await release.wait()

    holder = hass.async_create_task(hold_lock())
    await held.wait()
    real_remove = ConfigEntries.async_remove
    elected: list[ConfigEntry | None] = []

    async def remove_and_evaluate(entry_id: str) -> dict[str, Any]:
        if entry_id == hub.entry_id:
            # The removal holds the hub's lock, so the entrant is still
            # mid-merge when the reservation clears.
            result = await real_remove(hass.config_entries, entry_id)
            elected.append(hass.data[DATA_UBUS].hub)
            return result
        return await real_remove(hass.config_entries, entry_id)

    with patch.object(ConfigEntries, "async_remove", side_effect=remove_and_evaluate):
        removal = hass.async_create_task(hass.config_entries.async_remove(hub.entry_id))
        setup_task = hass.async_create_task(
            hass.config_entries.async_setup(entrant.entry_id)
        )
        async with asyncio.timeout(10):
            while entrant.state is not ConfigEntryState.SETUP_IN_PROGRESS:
                await asyncio.sleep(0)
        release.set()
        async with asyncio.timeout(10):
            await asyncio.gather(holder, removal, setup_task)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The election saw only the merging entrant, so it returned no hub
    # instead of it; the entrant then took the hub for itself.
    assert elected == [None]
    assert hass.config_entries.async_get_entry(hub.entry_id) is None
    assert entrant.state is ConfigEntryState.LOADED
    assert hass.data[DATA_UBUS].hub is entrant


async def test_entry_setup_refuses_newer_schema_entries(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test an entry on a newer schema is never merged nor made the hub.

    After a rollback, an entry written by a newer release cannot be
    read by this one; core rejects the migration before the
    integration runs, so the entry is left for the release which owns
    its schema, and the hub keeps its own routers.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_C,
        title=MOCK_HOST_C,
        entry_id="00000000000000000000000000C",
        version=3,
    )
    legacy.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    # The entry was left in place, on the schema which owns it.
    assert legacy.state is ConfigEntryState.MIGRATION_ERROR
    assert legacy.data == MOCK_HOST_CONFIG_C
    assert legacy.version == 3
    # The hub keeps its own router; the newer entry's host is not on it.
    assert hub.state is ConfigEntryState.LOADED
    assert MOCK_HOST_C not in {
        subentry.unique_id for subentry in hub.subentries.values()
    }
    assert hub_manager(hass).hub is hub


async def test_collision_notice_survives_hub_removal(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the collision notice is a log line which survives the hub's removal.

    The hub can be removed between the transfer and the notice: the
    merge removes the colliding entry last, and a removal which takes
    the hub with it leaves no entry to link a repair to, so the notice
    is logged instead, which is safe without the hub.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    real_remove = ConfigEntries.async_remove

    async def take_the_hub_first(entry_id: str) -> dict[str, Any]:
        # The user removes the hub while the collision repair would
        # link to it.
        if entry_id == legacy.entry_id:
            await real_remove(hass.config_entries, hub.entry_id)
        return await real_remove(hass.config_entries, entry_id)

    with patch.object(ConfigEntries, "async_remove", side_effect=take_the_hub_first):
        assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    # The hub went with its routers, so the colliding entry was
    # removed and nothing was left to repair; the log still records
    # the host the hub kept.
    assert hass.config_entries.async_get_entry(hub.entry_id) is None
    assert hass.config_entries.async_get_entry(legacy.entry_id) is None
    assert issue_registry.issues == {}
    assert any(
        f"Host {MOCK_HOST} already exists on the hub" in record.message
        for record in caplog.records
    )


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_host_collision_issue_keeps_differing_configuration_visible(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a colliding router with differing settings leaves a repair issue.

    The merge keeps the hub's copy of a colliding router and discards
    the duplicate's configuration with the entry: when the two
    configurations differ, the lost settings are recorded on the kept
    subentry as a persistent issue, so the user can restore them if
    the hub's configuration does not reach the router.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    duplicate = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG, CONF_USERNAME: "other", CONF_SSL: True},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    duplicate.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    # The duplicate's entry is removed with its configuration, but the
    # settings which differ from the kept configuration survive on the
    # issue, next to the kept values the user can compare against.
    assert hass.config_entries.async_get_entry(duplicate.entry_id) is None
    kept = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    issue = issue_registry.async_get_issue(
        DOMAIN, f"migration_host_collision_{kept.subentry_id}"
    )
    assert issue is not None
    assert issue.is_persistent
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.translation_key == "migration_host_collision"
    assert issue.config_entry_id == hub.entry_id
    assert issue.config_subentry_id == kept.subentry_id
    assert issue.translation_placeholders["host"] == MOCK_HOST
    assert issue.data == {
        "kept username": "root",
        "discarded username": "other",
        "kept ssl": False,
        "discarded ssl": True,
    }


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_host_collision_issue_absent_for_identical_configuration(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a colliding router with identical settings leaves no repair issue.

    When the duplicate's configuration matches the kept one, nothing
    is lost with the entry's removal, so no issue is recorded.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    duplicate = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    duplicate.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_get_entry(duplicate.entry_id) is None
    kept = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_host_collision_{kept.subentry_id}"
        )
        is None
    )
    assert issue_registry.issues == {}


@pytest.mark.parametrize(
    ("method", "behavior", "dhcp_software"),
    [
        pytest.param(
            "connect", {"side_effect": TypeError}, "dnsmasq", id="unreachable"
        ),
        pytest.param(
            "connect", {"side_effect": PermissionError}, "dnsmasq", id="access_denied"
        ),
        pytest.param(
            "connect",
            {"side_effect": None, "return_value": None},
            "dnsmasq",
            id="no_session",
        ),
        pytest.param(
            "get_hostapd_clients",
            {"side_effect": PermissionError},
            "dnsmasq",
            id="session_stays_denied",
        ),
        pytest.param(
            "get_hostapd", {"return_value": {}}, "dnsmasq", id="no_hostapd_data"
        ),
        pytest.param(
            "get_hostapd_clients",
            {"side_effect": ConnectionError},
            "dnsmasq",
            id="client_query_error",
        ),
        pytest.param(
            "file_read",
            {"side_effect": ConnectionError},
            "dnsmasq",
            id="dnsmasq_lease_error",
        ),
        pytest.param(
            "get_dhcp_method",
            {"side_effect": ConnectionError},
            "odhcpd",
            id="odhcpd_lease_error",
        ),
    ],
)
async def test_first_refresh_failure_does_not_fail_setup(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    method: str,
    behavior: dict[str, Any],
) -> None:
    """Test an unreadable router is reported unreachable without failing setup."""
    getattr(mock_ubus.return_value, method).configure_mock(**behavior)

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    unreachable = [
        record for record in caplog.records if "is unreachable" in record.getMessage()
    ]
    assert len(unreachable) == 1
    assert MOCK_HOST in unreachable[0].getMessage()


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param({"side_effect": None, "return_value": None}, id="no_session"),
        pytest.param(
            {"side_effect": PermissionError("login denied")},
            id="access_denied",
        ),
    ],
)
async def test_persistent_invalid_credentials_issue(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    failure: dict[str, Any],
) -> None:
    """Test failing credentials open a repair issue, closed on recovery."""
    mock_ubus.return_value.connect.configure_mock(**failure)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    subentry_id = next(iter(mock_config_entry.subentries))
    issue = issue_registry.async_get_issue(DOMAIN, f"invalid_credentials_{subentry_id}")
    assert issue is not None
    assert issue.translation_key == "persistent_invalid_credentials"

    mock_ubus.return_value.connect.configure_mock(
        side_effect=None, return_value="session-id"
    )
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        issue_registry.async_get_issue(DOMAIN, f"invalid_credentials_{subentry_id}")
        is None
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_subentry_added_polls_new_router(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test adding a router subentry is polled right away without a reload."""
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType(MOCK_HOST_CONFIG_B),
            subentry_type=SUBENTRY_TYPE_ROUTER,
            title=MOCK_HOST_B,
            unique_id=MOCK_HOST_B,
        ),
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    # No reload: the entry stays loaded and polls the new router.
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1

    # The new router's clients are tracked.
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_partial_failure_keeps_healthy_routers_reporting(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failing router does not fail the entry or hide healthy data."""
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    # Both routers report, so both clients are home.
    phone_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    laptop_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert hass.states.get(phone_id).state == STATE_HOME
    assert hass.states.get(laptop_id).state == STATE_HOME

    # Router B becomes unreachable.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The entry stays healthy: the other router still reports.
    # The phone is still home, reported by the healthy router.
    assert hass.states.get(phone_id).state == STATE_HOME
    # The laptop is only seen by the failing router, so it is unavailable.
    assert hass.states.get(laptop_id).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_hanging_router_does_not_delay_healthy_presence(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a hanging first poll does not delay the healthy routers' presence.

    The entry setup awaits the first refresh, which polls every router;
    the platforms must be set up before it, or a router whose poll hangs
    would hold back the healthy routers' trackers until the request
    timeout.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    release = threading.Event()

    def _gated_clients(interface: str) -> dict:
        release.wait()
        return {"clients": {}}

    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _gated_clients
    two_router_hub.add_to_hass(hass)
    setup_task = hass.async_create_task(
        hass.config_entries.async_setup(two_router_hub.entry_id)
    )
    try:
        # The healthy router settles while the other is still hanging, so
        # its client is home before the setup's refresh can finish.
        async with asyncio.timeout(10):
            while (
                (
                    phone_id := entity_registry.async_get_entity_id(
                        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
                    )
                )
                is None
                or (state := hass.states.get(phone_id)) is None
                or state.state != STATE_HOME
            ):
                await asyncio.sleep(0)
    finally:
        release.set()
    async with asyncio.timeout(10):
        assert await setup_task
    assert two_router_hub.state is ConfigEntryState.LOADED
    assert hass.states.get(phone_id).state == STATE_HOME


async def test_router_unreachable_and_recovery_logged(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a router failure and its recovery are each logged once."""
    caplog.set_level(logging.INFO)
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    # With the other router carrying the tick, router A's failure does not
    # fail the refresh; only the per-router log explains it.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError("down")
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    unreachable = [
        record for record in caplog.records if "is unreachable" in record.getMessage()
    ]
    assert len(unreachable) == 1
    assert MOCK_HOST in unreachable[0].getMessage()

    # The repeated failure stays quiet.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        len(
            [
                record
                for record in caplog.records
                if "is unreachable" in record.getMessage()
            ]
        )
        == 1
    )

    # The recovery is logged once as well.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    recovery = [
        record for record in caplog.records if "reachable again" in record.getMessage()
    ]
    assert len(recovery) == 1
    assert MOCK_HOST in recovery[0].getMessage()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_routers_failing_fails_the_tick(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test every router failing fails the tick and makes trackers unavailable."""
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert hass.states.get(entity_id).state == STATE_HOME

    # Every router becomes unreachable.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # No healthy router can report the client.
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    # The routers recover and the client is home again.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = None
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_router_reconfiguration_discards_stale_stamps(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test reconfiguring a router's host discards the old host's stamps.

    The subentry id survives the host change, so the old host's sightings
    must not be retained and reported as coming from the new host.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # Reconfigure the router to a different host.
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data=MOCK_HOST_CONFIG_C, title=MOCK_HOST_C
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    # The new host has never seen the phone, so the old host's stamps are
    # dropped with it; the tracker is unavailable, not home on the new host.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_credentials_change_preserves_sightings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test updating a router's credentials keeps its sighting history.

    The router's identity is its host, so changing the password must not
    release the stamps; an away client stays grounded on the healthy router
    and reports not_home rather than unavailable.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME

    # The client disconnects, and the router keeps answering without it.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    # The router is healthy, so the absent client is known away.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME

    # Update the password on the same host.
    subentry = next(iter(mock_config_entry.subentries.values()))
    data = dict(subentry.data)
    data[CONF_PASSWORD] = "new-password"
    hass.config_entries.async_update_subentry(mock_config_entry, subentry, data=data)
    await hass.async_block_till_done()

    # The sightings survive the credentials change, as the same router
    # polls successfully; the client stays known away.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_credentials_change_during_tick_keeps_sightings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a credentials change mid-tick keeps the sighting history.

    The tick that started with the old credentials discards its in-flight
    result, but the router still polls the same host, so the stamps stay
    grounded; once polling resumes on the new configuration, the absent
    client reports not_home rather than staying unavailable.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME

    # The client disconnects, and the router keeps answering without it.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME

    poll_started = threading.Event()
    poll_release = threading.Event()

    def gated_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        # Hold the response so the credentials change lands mid-tick.
        poll_started.set()
        poll_release.wait()
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = gated_read

    # Start the next tick and hold it in flight.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(poll_started.wait, 10)

    try:
        # The password changes on the same host while the tick is in flight.
        subentry = next(iter(mock_config_entry.subentries.values()))
        data = dict(subentry.data)
        data[CONF_PASSWORD] = "new-password"
        hass.config_entries.async_update_subentry(
            mock_config_entry, subentry, data=data
        )
    finally:
        poll_release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    # The in-flight result was for the old configuration, so the tick drops
    # it, but the stamps stand on the same host; the refresh it triggers
    # polls successfully, so the client stays known away.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_host_reconfiguration_publishes_new_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test reconfiguring a router's host publishes the new source.

    The same client is seen by the new host under the same subentry id, so
    the trackers are notified of the subentry change itself rather than
    waiting for the client set to change.
    """
    _mock, ubus = mock_ubus_by_host
    clients = {"clients": {MAC_PHONE: {"authorized": True}}}
    ubus[MOCK_HOST].get_hostapd_clients.return_value = clients
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = clients
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # Reconfigure the router to a different host that sees the same client.
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data=MOCK_HOST_CONFIG_B, title=MOCK_HOST_B
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B


async def test_slow_router_does_not_stretch_refresh_interval(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a slow tick schedules the next tick from the tick's start.

    A router which takes twenty seconds to answer must not stretch the
    thirty second period; the next tick is due ten seconds after the
    tick completes, not thirty.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    # The first tick polled both routers.
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1

    poll_started = threading.Event()
    poll_release = threading.Event()

    def slow_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        # Hold the response until the test advances the clock, as a
        # router which takes twenty seconds to answer.
        poll_started.set()
        poll_release.wait()
        return {"clients": {}}

    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = slow_read

    # Start the next tick on the period, and hold it in flight while
    # the router takes twenty seconds to answer.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(poll_started.wait, 10)
    try:
        freezer.tick(timedelta(seconds=20))
    finally:
        poll_release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2

    # The next tick is due ten seconds after the slow tick completed
    # (tick start plus the period), not thirty seconds after it finished.
    # Tick deadlines carry up to a second of grid jitter and
    # async_fire_time_changed covers a half second window, so the margins
    # below are wider than that in both directions.
    freezer.tick(timedelta(seconds=8))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
    freezer.tick(timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3
    freezer.tick(timedelta(seconds=13))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3
    freezer.tick(timedelta(seconds=19))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 4


async def test_overrun_tick_keeps_polling(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test a tick which overruns its interval keeps polling automatically.

    The phase-anchored scheduling clamps an overrun tick's delay to a
    small positive one, so the next tick fires right away and polling
    does not stop until a manual refresh.
    """
    _mock, ubus = mock_ubus_by_host
    reads = 0

    def read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal reads
        reads += 1
        if reads == 2:
            time.sleep(0.7)
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = read
    with patch(
        "homeassistant.components.ubus.coordinator.UPDATE_INTERVAL",
        timedelta(seconds=0.5),
    ):
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        # The second tick takes longer than the interval; the third
        # must fire on its own, without a manual refresh.
        async with asyncio.timeout(5):
            while reads < 3:
                await asyncio.sleep(0.05)


async def test_lease_reread_does_not_stretch_sighting_time(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus: MagicMock,
) -> None:
    """Test a slow lease reread does not stretch the sighting times.

    The observation time is captured when the hostapd client table is
    read, before the lease names are resolved: a lease read which takes
    a while must not stamp the clients it saw at the poll's completion.
    """
    instance = mock_ubus.return_value
    lease_read_at: list[datetime] = []

    def slow_lease_read(*args: Any, **kwargs: Any) -> dict[str, str]:
        time.sleep(0.25)
        lease_read_at.append(dt_util.utcnow())
        return {
            "data": (
                "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *\n"
                "1600000000 11:22:33:44:55:66 192.168.1.11 my-laptop *"
            )
        }

    instance.file_read.side_effect = slow_lease_read
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator: UbusDataUpdateCoordinator = mock_config_entry.runtime_data
    subentry = next(iter(mock_config_entry.subentries.values()))
    stamp = coordinator.data[MAC_PHONE][subentry.subentry_id]
    # The stamp is the client table's observation time, captured before
    # the lease read which took a quarter second after it.
    assert stamp.hostname == "my-phone"
    assert stamp.last_seen <= lease_read_at[0]
    assert lease_read_at[0] - stamp.last_seen > timedelta(seconds=0.1)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_late_stale_sighting_loses_to_fresh_one(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a stale sighting with a higher sequence loses to a fresh one.

    A router whose poll settles late stamps its client table's
    observation time, not its settle time. When its result arrives after
    a newer sighting's, its higher sequence must not select it over the
    newer one or overwrite the newer hostname, and the client stays home
    while the newer sighting is within the keep-home window, whatever
    the stale one says.
    """
    _mock, ubus = mock_ubus_by_host
    slow_router = ubus[MOCK_HOST]
    fast_router = ubus[MOCK_HOST_B]
    slow_lease_started = threading.Event()
    slow_lease_release = threading.Event()
    fast_read_allowed = threading.Event()
    slow_reads = 0
    fast_reads = 0

    def slow_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal slow_reads
        slow_reads += 1
        if slow_reads <= 2:
            return {"clients": {MAC_PHONE: {"authorized": True}}}
        return {"clients": {}}

    slow_lease_reads = 0

    def slow_lease_read(*args: Any, **kwargs: Any) -> dict[str, str]:
        nonlocal slow_lease_reads
        slow_lease_reads += 1
        if slow_lease_reads == 1:
            return {"data": "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 * *\n"}
        slow_lease_started.set()
        slow_lease_release.wait()
        return {"data": "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *\n"}

    def fast_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal fast_reads
        fast_reads += 1
        if fast_reads <= 2:
            if fast_reads == 2:
                fast_read_allowed.wait()
            return {"clients": {MAC_PHONE: {"authorized": True}}}
        return {"clients": {}}

    # The slow router's client gets no hostname on the first read, so it
    # rereads its leases on every tick after the first, and the reread is
    # what settles late.
    with patch(
        "homeassistant.components.ubus.coordinator.LEASE_REREAD_INTERVAL",
        timedelta(seconds=1),
    ):
        slow_router.get_hostapd_clients.side_effect = slow_read
        slow_router.file_read.side_effect = slow_lease_read
        fast_router.get_hostapd_clients.side_effect = fast_read
        fast_router.file_read.return_value = {
            "data": "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 new-name *\n"
        }
        two_router_hub.add_to_hass(hass)
        assert await hass.config_entries.async_setup(two_router_hub.entry_id)
        await hass.async_block_till_done()

        coordinator: UbusDataUpdateCoordinator = two_router_hub.runtime_data
        subentry_slow = next(
            subentry
            for subentry in two_router_hub.subentries.values()
            if subentry.data[CONF_HOST] == MOCK_HOST
        )
        subentry_fast = next(
            subentry
            for subentry in two_router_hub.subentries.values()
            if subentry.data[CONF_HOST] == MOCK_HOST_B
        )

        # Start the next tick, and hold the routers' reads so the slow
        # router observes its client table before the fast router does.
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        assert await hass.async_add_executor_job(slow_lease_started.wait, 10)
        try:
            freezer.tick(timedelta(seconds=1))
            fast_read_allowed.set()
            # Wait for the fast router's sighting to merge before
            # releasing the slow one, so the slow sighting settles
            # after the fresh one.
            fresh_seen = dt_util.utcnow()
            async with asyncio.timeout(10):
                stamp = coordinator.data.get(MAC_PHONE, {}).get(
                    subentry_fast.subentry_id
                )
                while stamp is None or stamp.last_seen != fresh_seen:
                    await asyncio.sleep(0)
                    stamp = coordinator.data.get(MAC_PHONE, {}).get(
                        subentry_fast.subentry_id
                    )
        finally:
            slow_lease_release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

        assert (
            coordinator.data[MAC_PHONE][subentry_slow.subentry_id].last_seen
            < coordinator.data[MAC_PHONE][subentry_fast.subentry_id].last_seen
        )
        # The fresh sighting reports the client and its hostname.
        assert (
            coordinator.data.latest_stamp(MAC_PHONE, coordinator.consider_home())[0]
            == subentry_fast.subentry_id
        )
        assert coordinator.data.known_hostname(MAC_PHONE) == "new-name"

        entity_id = entity_registry.async_get_entity_id(
            DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
        )
        assert entity_id is not None

        # The client leaves every router; only its stamps keep it home.
        # The slow router's sighting expires first; the fresh one is
        # still within its window, so the client stays home.
        freezer.tick(timedelta(seconds=180))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_HOME


async def test_router_addition_refreshes_while_tick_in_flight(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test adding a router subentry polls it right after the tick completes.

    The refresh must not be debounced away while the tick holds the refresh
    lock; the new router is polled without the debounce waiting out.
    """
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    poll_started = threading.Event()
    poll_release = threading.Event()

    def slow_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        # Hold the response until the test releases it.
        poll_started.set()
        poll_release.wait()
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = slow_read

    # Start the next tick and hold it in flight.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(poll_started.wait, 10)

    try:
        # A router is added while the tick is in flight.
        hass.config_entries.async_add_subentry(
            mock_config_entry,
            ConfigSubentry(
                data=MappingProxyType(MOCK_HOST_CONFIG_B),
                subentry_type=SUBENTRY_TYPE_ROUTER,
                title=MOCK_HOST_B,
                unique_id=MOCK_HOST_B,
            ),
        )
    finally:
        poll_release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    # The new router was polled right after the tick, without the clock
    # advancing to the refresh debounce.
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_subentry_removed_releases_its_stamps(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing a router subentry releases its stamps and keeps its trackers."""
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    phone_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    laptop_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert hass.states.get(phone_id).state == STATE_HOME
    assert hass.states.get(laptop_id).state == STATE_HOME

    subentry_b = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    hass.config_entries.async_remove_subentry(two_router_hub, subentry_b.subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The entry stays loaded with its remaining router.
    assert two_router_hub.state is ConfigEntryState.LOADED
    assert len(two_router_hub.subentries) == 1

    # The trackers and devices stay registered to the hub; nothing moves.
    assert (
        entity_registry.async_get(laptop_id).config_entry_id == two_router_hub.entry_id
    )
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP), two_router_hub.entry_id
    )
    # The laptop's stamps were released with its router, so it is
    # unavailable, while the remaining router still reports the phone.
    assert hass.states.get(laptop_id).state == STATE_UNAVAILABLE
    assert hass.states.get(phone_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_midtick_subentry_removal_keeps_client_ungrounded(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing a router mid-tick leaves its newest client ungrounded.

    The removed router's result still settles within the tick, in a
    later batch, and is discarded; the client's newest sighting stood
    on that router, so its absence cannot be verified while the older
    stamp on the remaining router stands: once that stamp expires,
    the tracker is unavailable rather than not_home.
    """
    _mock, ubus = mock_ubus_by_host
    a_started = threading.Event()
    b_started = threading.Event()
    a_release = threading.Event()
    b_release = threading.Event()
    a_reads = 0
    b_reads = 0

    def a_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        # The remaining router: the client on the first tick only.
        nonlocal a_reads
        a_reads += 1
        if a_reads == 1:
            return {"clients": {MAC_PHONE: {"authorized": True}}}
        if a_reads > 2:
            a_started.set()
            a_release.wait()
        return {"clients": {}}

    def b_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        # The removed router: the client's newest sighting.
        nonlocal b_reads
        b_reads += 1
        if b_reads > 2:
            b_started.set()
            b_release.wait()
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = a_read
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = b_read
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    subentry_b = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    coordinator: UbusDataUpdateCoordinator = two_router_hub.runtime_data
    phone_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone_id is not None

    # The client leaves the remaining router; the removed router holds
    # its newest sighting.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        coordinator.data.latest_stamp(MAC_PHONE, coordinator.consider_home())[0]
        == subentry_b.subentry_id
    )

    # Start the next tick; both routers read in parallel. Remove the
    # second router while its result is still held, so the result
    # settles in a later batch and is discarded.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(a_started.wait, 10)
    assert await hass.async_add_executor_job(b_started.wait, 10)
    hass.config_entries.async_remove_subentry(two_router_hub, subentry_b.subentry_id)
    a_release.set()
    b_release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    # The removed router's stamps are gone, and the client is still
    # kept home by the older stamp on the remaining router.
    assert subentry_b.subentry_id not in coordinator.data[MAC_PHONE]
    assert hass.states.get(phone_id).state == STATE_HOME

    # The older stamp expires: the client's absence cannot be verified
    # while its newest sighting stood on the removed router, so the
    # tracker is unavailable rather than not_home.
    freezer.tick(timedelta(seconds=181))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(phone_id).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_disabling_entry_disables_trackers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disabling the hub disables all of its trackers."""
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_registry.async_get(entity_id).disabled_by is None

    await hass.config_entries.async_set_disabled_by(
        mock_config_entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert (
        entity_registry.async_get(entity_id).disabled_by
        is er.RegistryEntryDisabler.CONFIG_ENTRY
    )


@pytest.mark.parametrize(
    ("ssl", "verify_ssl"),
    [
        pytest.param(False, False, id="http"),
        pytest.param(True, False, id="https"),
        pytest.param(True, True, id="https_verified"),
    ],
)
async def test_ubus_client_construction(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    ssl: bool,
    verify_ssl: bool,
) -> None:
    """Test the ubus client uses the subentry's scheme and verification."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(
                {**MOCK_CONFIG, CONF_SSL: ssl, CONF_VERIFY_SSL: verify_ssl}
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    mock_ubus.assert_called_once_with(
        f"{'https' if ssl else 'http'}://{MOCK_HOST}/ubus",
        "root",
        "password",
        verify=verify_ssl,
        timeout=REQUEST_TIMEOUT.total_seconds(),
    )


async def test_ubus_client_defaults_without_ssl_options(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a subentry without the SSL options defaults to HTTP and verification."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    data = dict(subentry.data)
    del data[CONF_SSL]
    del data[CONF_VERIFY_SSL]
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_subentry(mock_config_entry, subentry, data=data)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_ubus.assert_called_once_with(
        f"http://{MOCK_HOST}/ubus",
        "root",
        "password",
        verify=True,
        timeout=REQUEST_TIMEOUT.total_seconds(),
    )


async def test_session_refreshed_after_permission_error(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a dropped session is re-authenticated and the scan retried."""
    mock_ubus.return_value.get_hostapd_clients.side_effect = [
        PermissionError,
        {
            "clients": {
                MAC_PHONE: {"authorized": True},
                MAC_LAPTOP: {"authorized": True},
            }
        },
        {"clients": {}},
    ]

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_ubus.return_value.connect.call_count == 2
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {e.unique_id for e in entries} == {MAC_PHONE, MAC_LAPTOP}


async def test_unload_entry(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the config entry unloads cleanly."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_merged_entry_removal_does_not_log_platform_unload(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test a merged entry's removal does not report a platform unload.

    The merge marks the entry loaded without forwarding platforms, so
    unloading it must skip the platforms: forwarding an unload would
    only log a spurious device-tracker warning for a platform the entry
    never set up.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    migrator = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    migrator.add_to_hass(hass)
    caplog.set_level(logging.WARNING, "homeassistant.components.device_tracker")
    caplog.set_level(logging.WARNING, "homeassistant.components.ubus")
    assert await hass.config_entries.async_setup(migrator.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_get_entry(migrator.entry_id) is None
    assert not any(
        "Ignored unload request for config entry" in message
        for message in caplog.messages
    )
    # The merged entry never assigned runtime_data, so the unload must
    # not raise: a logged exception would leave it failed-unloaded.
    assert not any("Error unloading entry" in message for message in caplog.messages)


@pytest.mark.parametrize(
    "enabled", [pytest.param(False, id="disabled"), pytest.param(True, id="enabled")]
)
async def test_remove_config_entry_device(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    """Test only a client which is not connected can be removed."""
    monkeypatch.setattr(
        UbusScannerEntity, "_attr_entity_registry_enabled_default", enabled
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)
    connection = (dr.CONNECTION_NETWORK_MAC, MAC_PHONE)
    device_entry = device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    assert device_entry is not None

    response = await ws_client.remove_device(device_entry.id)
    assert not response["success"]
    assert device_registry.async_get(device_entry.id)

    clients = mock_ubus.return_value.get_hostapd_clients
    connected = clients.side_effect
    clients.side_effect = lambda interface: {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    # The client stays connected for CONSIDER_HOME after its last stamp,
    # so it can only be removed once that stamp has aged out.
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    assert not device_registry.async_get(device_entry.id)
    assert not entity_registry.async_get_entity_id("device_tracker", DOMAIN, MAC_PHONE)

    # A removed client is tracked again when it reconnects.
    clients.side_effect = connected
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    entity_id = entity_registry.async_get_entity_id("device_tracker", DOMAIN, MAC_PHONE)
    assert entity_id is not None
    assert (hass.states.get(entity_id) is not None) is enabled


async def test_remove_config_entry_device_rejects_child_device(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test removing an unexpected child device is rejected."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})
    parent_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "parent")},
    )
    child_device = device_registry.async_get_or_create_child(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "child")},
        parent_device_id=parent_device.id,
    )
    ws_client = await hass_ws_client(hass)

    response = await ws_client.remove_device(child_device.id)

    assert not response["success"]
    assert device_registry.async_get(child_device.id)


async def test_remove_device_of_unloaded_entry(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test a client device can be removed while the entry is not loaded."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})
    device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_config_entry.entry_id
    )
    assert device_entry is not None
    ws_client = await hass_ws_client(hass)

    response = await ws_client.remove_device(device_entry.id)

    assert response["success"]
    assert not device_registry.async_get(device_entry.id)
