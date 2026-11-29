"""Tests for the OpenWrt (ubus) integration setup."""

import asyncio
from datetime import timedelta
import logging
import threading
from types import MappingProxyType
from typing import Any
from unittest.mock import DEFAULT, AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.device_tracker.const import DEFAULT_CONSIDER_HOME
from homeassistant.components.ubus import async_unload_entry
from homeassistant.components.ubus.const import (
    DATA_UBUS,
    DOMAIN,
    HUB_TITLE,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.components.ubus.coordinator import REQUEST_TIMEOUT
from homeassistant.components.ubus.device_tracker import UbusScannerEntity
from homeassistant.components.ubus.hub import HubLifecycleManager
from homeassistant.config_entries import (
    ConfigEntries,
    ConfigEntry,
    ConfigEntryDisabler,
    ConfigEntryError,
    ConfigEntryState,
    ConfigSubentry,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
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


async def test_reenabled_entry_racing_hub_reload_merges_into_hub(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test an entry re-enabled during a hub reload merges into the hub.

    The startup consolidation may have run before a hub existed, so a
    late entry set up while the hub reloads must wait for the hub
    instead of starting its own coordinator, or the two entries would
    track separate presence views.
    """
    _mock, _ubus = mock_ubus_by_host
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


async def test_merge_into_failed_unload_hub_repairs_and_defers_removal(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a merge into a hub which cannot unload repairs instead of aborting.

    A hub in a failed-unload state cannot be reloaded at all, so the
    merge's reload raises instead of returning False: the merge still
    completes, with the repair on the hub and the removal deferred.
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

    # The merge transferred the router before the reload failed: the hub
    # holds it, the legacy entry is gone, and the repair points at the hub.
    assert {subentry.title for subentry in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    assert hass.config_entries.async_get_entry(legacy.entry_id) is None
    assert hub.state is ConfigEntryState.FAILED_UNLOAD
    issues = [
        issue
        for issue in issue_registry.issues.values()
        if issue.translation_key == "migration_hub_reload_failed"
    ]
    assert [issue.config_entry_id for issue in issues] == [hub.entry_id]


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
    read by this one; merging it would transfer data this release
    cannot parse, so it is left for the release which owns its schema.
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
    manager = HubLifecycleManager(hass)
    hass.data[DATA_UBUS] = manager
    assert await manager.async_entry_setup(hub) is False
    assert await manager.async_entry_setup(legacy) is False

    # The entry was left in place, on the schema which owns it.
    assert legacy.data == MOCK_HOST_CONFIG_C
    assert legacy.version == 3
    assert legacy.entry_id not in manager._merging
    assert MOCK_HOST_C not in {
        subentry.unique_id for subentry in hub.subentries.values()
    }
    assert manager.hub is hub
    await hass.async_block_till_done()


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
