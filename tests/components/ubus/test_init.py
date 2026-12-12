"""Tests for the OpenWrt (ubus) integration setup."""

import asyncio
from datetime import datetime, timedelta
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
from homeassistant.components.ubus import async_unload_entry, hub as ubus_hub
from homeassistant.components.ubus.const import (
    DATA_UBUS,
    DOMAIN,
    HUB_TITLE,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.components.ubus.coordinator import (
    UPDATE_INTERVAL,
    UbusDataUpdateCoordinator,
)
from homeassistant.components.ubus.device_tracker import UbusScannerEntity
from homeassistant.components.ubus.hub import hub_manager
from homeassistant.components.ubus.poll_queue import poll_queue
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
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.update_coordinator import UpdateFailed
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
    HeldPolls,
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
    await hass.async_block_till_done(wait_background_tasks=True)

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
    await hass.async_block_till_done(wait_background_tasks=True)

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

    # Hold the first refresh's poll while the second router is added,
    # so the addition lands while the first refresh polls.
    with HeldPolls(ubus, hass) as held:
        setup_task = asyncio.create_task(
            hass.config_entries.async_setup(entry.entry_id)
        )
        await held.await_started(MOCK_HOST)
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(MOCK_HOST_CONFIG_B),
                subentry_type=SUBENTRY_TYPE_ROUTER,
                title=MOCK_HOST_B,
                unique_id=MOCK_HOST_B,
            ),
        )
        await held.settle(MOCK_HOST)
        # The addition's follow-up refresh polls the new router,
        # skipping the first one, whose poll is still in flight.
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST_B)
        assert await setup_task
        await hass.async_block_till_done(wait_background_tasks=True)

    # The added router was polled right away, not on the next tick.
    assert ubus[MOCK_HOST_B].connect.call_count >= 1


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_polling_disabled_initial_refresh_chases_a_stale_poll_skip(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the follow-up retries an initial refresh a stale poll skipped.

    A reload during the old coordinator's poll: the queue outlives the
    coordinator, so the new setup's first submit busy-skips the host
    and the old settle is discarded by the shut-down coordinator. With
    polling disabled neither a tick nor a follow-up would otherwise
    retry and the trackers stand unavailable; the entry-owned follow-up
    runs the first refresh and chases the skip once the old poll
    settles.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        pref_disable_polling=True,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)
    with HeldPolls(ubus, hass) as held:
        setup_task = asyncio.create_task(
            hass.config_entries.async_setup(entry.entry_id)
        )
        # The first refresh's poll is held in flight.
        await held.await_started(MOCK_HOST)
        await setup_task
        # The reload's new setup busy-skips the host the old poll
        # holds, and its follow-up waits the old poll out.
        assert await hass.config_entries.async_reload(entry.entry_id)
        await held.settle(MOCK_HOST)
        # The chase re-submits the host once the old poll settled.
        await held.await_started(MOCK_HOST)
        await held.settle(MOCK_HOST)

    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_reenabled_entry_racing_hub_reload_merges_into_hub(
    hass: HomeAssistant,
) -> None:
    """Test an entry re-enabled during a hub reload merges into the hub.

    The startup consolidation runs as the hub is enabled, before the
    late entry exists, so a late entry set up while the hub reloads
    must wait for the hub instead of starting its own coordinator, or
    the two entries would track separate presence views.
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
    assert await hass.config_entries.async_set_disabled_by(hub.entry_id, None)
    await hass.async_block_till_done(wait_background_tasks=True)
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
    await hass.async_block_till_done(wait_background_tasks=True)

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


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_differing_collision_entry_merge_skips_hub_reload(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an entry merge of only differing-collision routers skips the hub reload.

    A router which collides with the hub's and whose settings differ is
    kept on the entrant, so the merge moves nothing to the hub: its
    reload is skipped, as it would tear down the hub's trackers and
    repeat every router login to reject the same collision the previous
    restart already rejected. The entrant sets up standalone, and the
    collision is recorded on the hub as a repair.
    """
    mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = hub.runtime_data

    # The late entry's only router collides with the hub's on differing
    # settings, so the merge keeps it on the entrant.
    duplicate = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
        subentries_data=[
            router_subentry_data(
                {**MOCK_CONFIG, CONF_USERNAME: "other", CONF_SSL: True}
            )
        ],
    )
    duplicate.add_to_hass(hass)

    await hass.config_entries.async_setup(duplicate.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The duplicate is kept in place with its configuration, and the
    # hub is not reloaded: its coordinator survives, and the hub's
    # router login is not repeated.
    assert duplicate.state is ConfigEntryState.LOADED
    assert duplicate.subentries
    assert hub.state is ConfigEntryState.LOADED
    assert hub.runtime_data is coordinator
    assert mock.call_count == 2
    kept = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    issue = issue_registry.async_get_issue(
        DOMAIN, f"migration_host_collision_{kept.subentry_id}"
    )
    assert issue is not None
    assert issue.config_entry_id == hub.entry_id
    assert issue.config_subentry_id == kept.subentry_id
    assert issue.translation_placeholders == {
        "host": MOCK_HOST,
        "differences": "SSL: False → True; username: root → other",
    }


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_shell_merge_preserves_polling_disabled_hub(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test merging an empty shell leaves the hub's polling preference.

    A routerless leftover with the default polling-enabled preference
    reaches the shell-path reconciliation, and would flip the
    polling-disabled hub on, enabling every hub router plus its warning
    and a refresh. The shell absorbs nothing, so the preference stands.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        pref_disable_polling=True,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hub.state is ConfigEntryState.LOADED

    shell = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title="Shell",
        entry_id="00000000000000000000000000B",
    )
    shell.add_to_hass(hass)
    assert await hass.config_entries.async_setup(shell.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The shell merged and is gone; the hub kept its polling preference,
    # enabled no router against it, and left nothing to repair.
    assert hass.config_entries.async_get_entry(shell.entry_id) is None
    assert hub.pref_disable_polling
    assert hub.state is ConfigEntryState.LOADED
    assert issue_registry.issues == {}


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_identical_collision_shell_still_reconciles_polling(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a shell whose absorbed identical collisions still reconcile.

    The absorbed duplicates' source preference counts for the routers
    the merge absorbed: an entrant which polled on its own flips the
    polling-disabled hub on, even though the identical collisions left
    the entrant a shell with nothing created.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        pref_disable_polling=True,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    duplicate = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    duplicate.add_to_hass(hass)
    assert await hass.config_entries.async_setup(duplicate.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The identical collision left the entrant a shell and was removed;
    # its absorbed router polled on its own entry, so the hub's
    # preference flipped and the hub's routers carry the warning.
    assert hass.config_entries.async_get_entry(duplicate.entry_id) is None
    assert not hub.pref_disable_polling
    assert hub.state is ConfigEntryState.LOADED
    kept = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_polling_enabled_{kept.subentry_id}"
        )
        is not None
    )


async def test_failed_migration_preserves_polling_disabled_hub(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a failed startup migration does not move the hub's polling.

    A legacy entry whose unload fails is left in place polling its own
    routers, so the hub absorbs nothing from it and its preference does
    not move the hub's; counting the failed entry as absorbed would turn
    a polling-disabled hub's polling back on for every router.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        pref_disable_polling=True,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)

    original_unload = hass.config_entries.async_unload

    async def refuse_legacy(entry_id: str, _lock: bool = True) -> bool:
        if entry_id == legacy.entry_id:
            return False
        return await original_unload(entry_id, _lock=_lock)

    with patch.object(hass.config_entries, "async_unload", refuse_legacy):
        await hub_manager(hass).async_migrate()
    await hass.async_block_till_done(wait_background_tasks=True)

    # The migration left the legacy entry in place with its routers and
    # a repair pointing at the failure; the hub absorbed nothing, so its
    # polling preference stands.
    assert hass.config_entries.async_get_entry(legacy.entry_id) is legacy
    assert legacy.data == MOCK_HOST_CONFIG_B
    assert legacy.state is ConfigEntryState.NOT_LOADED
    assert hub.pref_disable_polling
    assert set(issue_registry.issues) == {
        (DOMAIN, f"migration_failed_{legacy.entry_id}")
    }


async def test_shell_migration_preserves_polling_disabled_hub(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an empty startup shell does not move the hub's polling.

    A leftover shell with the default polling-enabled preference is
    removed having transferred nothing, so the hub absorbs nothing from
    it and its preference does not move the hub's; counting it as
    absorbed would turn a polling-disabled hub's polling back on for
    every router.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        pref_disable_polling=True,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    shell = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title="Shell",
        entry_id="00000000000000000000000000B",
    )
    shell.add_to_hass(hass)
    await hub_manager(hass).async_migrate()
    await hass.async_block_till_done(wait_background_tasks=True)

    # The migration removed the shell without transferring a router; the
    # hub absorbed nothing, so its polling preference stands.
    assert hass.config_entries.async_get_entry(shell.entry_id) is None
    assert hub.pref_disable_polling
    assert issue_registry.issues == {}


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
    # The startup consolidation must run with no enabled entry, so
    # it elects no hub and leaves the disabled candidates to the
    # hub's entry setup under test; an entry setup would run the
    # migration with the hub present and absorb them itself.
    # pylint: disable-next=home-assistant-tests-setup-component-config-entry
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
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
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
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
        setup_task = hass.async_create_task(
            hass.config_entries.async_setup(hub.entry_id)
        )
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
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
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
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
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
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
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
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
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
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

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
    await hass.async_block_till_done(wait_background_tasks=True)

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
    await hass.async_block_till_done(wait_background_tasks=True)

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
    # The consolidation under test must be the first pass touching
    # the candidate: an entry setup would run the startup migration
    # with the hub present, which would try to absorb the candidate
    # and leave a migration-failed repair for the refused unload.
    # pylint: disable-next=home-assistant-tests-setup-component-config-entry
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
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
    await hass.async_block_till_done(wait_background_tasks=True)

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
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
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


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_consolidation_reconciles_polling_for_disabled_entry(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test consolidating a disabled entry reconciles the hub's polling.

    When every entry was disabled at startup, a polling-disabled hub
    enabled later absorbs a disabled entry's polling-enabled router in
    its claim's consolidation; without the reconciliation the router
    keeps only the initial poll and its clients eventually become
    not_home, so the hub's preference flips on with the warning on the
    hub's own routers, as in the other merge paths.
    """
    candidate = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
        disabled_by=ConfigEntryDisabler.USER,
    )
    candidate.add_to_hass(hass)
    # The startup migration must run with no enabled entry, so it elects
    # no hub and leaves the candidate to the hub's claim under test.
    # pylint: disable-next=home-assistant-tests-setup-component-config-entry
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        pref_disable_polling=True,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The consolidation absorbed the candidate's polling-enabled router:
    # the hub's preference flipped on, the candidate is gone, and the
    # hub's own routers carry the warning while the moved router carries
    # the disabled-entry one.
    assert hub.state is ConfigEntryState.LOADED
    assert hass.config_entries.async_get_entry(candidate.entry_id) is None
    assert not hub.pref_disable_polling
    assert {subentry.title for subentry in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    own = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    moved = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.title == MOCK_HOST_B
    )
    assert set(issue_registry.issues) == {
        (DOMAIN, f"migration_disabled_entry_{moved.subentry_id}"),
        (DOMAIN, f"migration_polling_enabled_{own.subentry_id}"),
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
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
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


async def test_entry_setup_clears_the_merging_mark_when_the_merge_fails(
    hass: HomeAssistant,
) -> None:
    """Test a failed merge leaves no merging mark behind.

    The mark is taken before the merge transfers, so a merge which
    raises must still clear it: a mark left behind would skip the
    entry from every later consolidation and migration.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        entry_id="00000000000000000000000000A",
    )
    hub.add_to_hass(hass)
    entrant = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    entrant.add_to_hass(hass)
    manager = hub_manager(hass)

    # The hub's entry setup reserves the hub, so the entrant's setup
    # merges into it; the merge fails, and the failure propagates out
    # of the setup.
    assert await manager.async_entry_setup(hub) is False
    with (
        patch.object(
            manager, "_async_merge_entrant", side_effect=RuntimeError("the merge fails")
        ),
        pytest.raises(RuntimeError, match="the merge fails"),
    ):
        await manager.async_entry_setup(entrant)
    # The mark is cleared despite the failure, so the entry stays
    # eligible for the next consolidation.
    assert entrant.entry_id not in manager._merging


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
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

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
        # The migration removes the hub with its routers, so the
        # setup started for it returns the entry unloaded.
        await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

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

    The merge keeps the hub's copy of a colliding router, and the
    duplicate's entry is kept in place with its configuration when the
    two differ, so the differing settings are recorded on the kept
    subentry as a persistent issue, where the user can compare them
    against the kept configuration and resolve the conflict.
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
        data={
            **MOCK_CONFIG,
            CONF_USERNAME: "other",
            CONF_SSL: True,
            CONF_PASSWORD: "wrong",
        },
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    duplicate.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The duplicate's entry survives with its configuration, and the
    # settings which differ from the kept configuration are recorded on
    # the kept subentry's issue, next to the kept values the user can
    # compare against.
    assert hass.config_entries.async_get_entry(duplicate.entry_id) is duplicate
    assert duplicate.state is ConfigEntryState.LOADED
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
    # The repair shows the other entry's settings next to the kept
    # ones, so the comparison it asks for is possible; the placeholders
    # carry only data, the password named without its value.
    assert issue.translation_placeholders == {
        "host": MOCK_HOST,
        "differences": "password; SSL: False → True; username: root → other",
    }
    assert issue.data == {
        "kept username": "root",
        "other username": "other",
        "kept ssl": False,
        "other ssl": True,
    }


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_host_collision_kept_duplicate_removed_clears_repair(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test removing the kept colliding entry clears the collision repair.

    The repair points at the conflict between the two entries'
    configurations, so it is cleared when the other entry is removed:
    the hub keeps its router, and nothing is left to resolve.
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
        data={**MOCK_CONFIG, CONF_USERNAME: "other"},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    duplicate.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    kept = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    issue_id = f"migration_host_collision_{kept.subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    await hass.config_entries.async_remove(duplicate.entry_id)
    await hass.async_block_till_done()

    assert hass.config_entries.async_get_entry(duplicate.entry_id) is None
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert issue_registry.issues == {}
    assert {sub.unique_id for sub in hub.subentries.values()} == {MOCK_HOST}


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_host_collision_repair_cleared_when_remerge_completes(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test re-merging a matched configuration clears the collision repair.

    The repair's advice is to make both configurations match and
    restart: the startup migration then merges the duplicate and
    removes it, and with no entry left holding the host against the
    hub's copy, the repair is cleared with the entry, which is
    emptied by the merge before its removal.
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
        data={**MOCK_CONFIG, CONF_USERNAME: "other"},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    duplicate.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    kept = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    issue_id = f"migration_host_collision_{kept.subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # The duplicate's router is changed to match the kept one, then
    # the migration runs again as it would at the next startup.
    other_subentry = next(iter(duplicate.subentries.values()))
    result = await duplicate.start_subentry_reconfigure_flow(
        hass, other_subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=MOCK_CONFIG
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)

    await hub_manager(hass).async_migrate()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_get_entry(duplicate.entry_id) is None
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert issue_registry.issues == {}
    assert {sub.unique_id for sub in hub.subentries.values()} == {MOCK_HOST}


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_host_collision_issue_absent_for_omitted_default_settings(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a duplicate which omits the stored defaults leaves no repair issue.

    A legacy entry omits the SSL settings the config flow now always
    stores; the runtime reads the omitted settings as their defaults,
    so a hub entry which stores the defaults explicitly does not
    differ from the duplicate, and the merge discards it without a
    repair.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    legacy = dict(MOCK_CONFIG)
    del legacy[CONF_SSL]
    del legacy[CONF_VERIFY_SSL]
    duplicate = MockConfigEntry(
        domain=DOMAIN,
        data=legacy,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    duplicate.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The duplicate is discarded with the entry; its omitted settings
    # read as the defaults the hub stores, so nothing is lost.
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
    assert await hass.config_entries.async_setup(hub.entry_id)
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
    await hass.async_block_till_done(wait_background_tasks=True)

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
    await hass.async_block_till_done(wait_background_tasks=True)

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
    await hass.async_block_till_done(wait_background_tasks=True)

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

    The poll that started with the old credentials settles discarded
    against the newer settings, and the reconfigure's follow-up skips
    the host as in flight: the stamps stay grounded on the same host,
    and the absent client reports not_home on the next tick's fresh
    poll rather than staying unavailable.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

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

    # Start the next tick and hold its poll in flight.
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        # The password changes on the same host while the tick is in
        # flight.
        subentry = next(iter(mock_config_entry.subentries.values()))
        data = dict(subentry.data)
        data[CONF_PASSWORD] = "new-password"
        hass.config_entries.async_update_subentry(
            mock_config_entry, subentry, data=data
        )
        await hass.async_block_till_done()
        # The tick's poll settles discarded, as it stood for the old
        # settings; the reconfigure's follow-up skipped the host as
        # in flight, so the next tick polls the same host fresh.
        await held.settle(MOCK_HOST)
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The in-flight result stood for the old configuration, so its
    # settle discarded it; the same host polls fresh on the next tick,
    # so the client stays known away.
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
    await hass.async_block_till_done(wait_background_tasks=True)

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
    """Test a slow router does not stretch the refresh interval.

    A router which takes twenty seconds to answer must not stretch the
    thirty second period: the tick submits its polls and returns, and
    the next tick is due on the interval from the tick's start, not
    from the slow poll's settle.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The first tick polled both routers.
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1

    # Start the next tick on the period, and hold the slow router's
    # poll in flight while the router takes twenty seconds to answer.
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST)
        # The router takes twenty seconds to answer.
        freezer.tick(timedelta(seconds=20))
        await held.settle(MOCK_HOST_B)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2

    # The next tick is due ten seconds after the slow tick started
    # (tick start plus the period), not thirty seconds after it finished.
    # Tick scheduling carries up to a second of grid jitter and
    # async_fire_time_changed covers a half second window, so the margins
    # below are wider than that in both directions.
    freezer.tick(timedelta(seconds=8))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
    freezer.tick(timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3
    freezer.tick(timedelta(seconds=13))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3
    freezer.tick(timedelta(seconds=19))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 4


async def test_presence_publishes_at_each_settle(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the presence publishes at each settle, not only at the tick's end.

    A router's fresh view must reach the coordinator's data while the
    tick's other polls are still in flight, so a slow router does not
    hold the fleet's data hostage to its own settle.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = two_router_hub.runtime_data

    # The coordinator's listeners fire at every publication, the
    # settled polls' included.
    published = asyncio.Event()
    coordinator.async_add_listener(published.set)

    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST)
        async with asyncio.timeout(10):
            await published.wait()
        published.clear()
        presence = coordinator.data
        # A's view republishes while B is still polling.
        assert MAC_LAPTOP in presence
        assert MAC_PHONE not in presence
        # B sees a client it did not see before.
        ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
            "clients": {MAC_PHONE: {"authorized": True}}
        }
        await held.settle(MOCK_HOST_B)
        async with asyncio.timeout(10):
            await published.wait()
        presence = coordinator.data
        assert MAC_LAPTOP in presence
        assert MAC_PHONE in presence

    await hass.async_block_till_done(wait_background_tasks=True)
    presence = coordinator.data
    assert MAC_LAPTOP in presence
    assert MAC_PHONE in presence


async def test_complete_publishes_at_each_settle(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test completeness publishes at each settle, in-flight views included.

    A router whose poll is still in flight stands on its last
    successful view, so it does not block completeness; a settle that
    fails does.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = two_router_hub.runtime_data

    published = asyncio.Event()
    coordinator.async_add_listener(published.set)

    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST)
        async with asyncio.timeout(10):
            await published.wait()
        published.clear()
        # B is still in flight, standing on its last tick's view.
        assert coordinator.data.complete
        held.fail(MOCK_HOST_B, UpdateFailed("the held poll failed"))
        await held.settle(MOCK_HOST_B)
        async with asyncio.timeout(10):
            await published.wait()
        # B's failure blocks completeness.
        assert not coordinator.data.complete

    await hass.async_block_till_done(wait_background_tasks=True)
    assert not coordinator.data.complete


async def test_poll_overrunning_the_interval_keeps_the_ticks_running(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll which outruns the interval keeps the ticks flowing.

    The tick no longer waits for its polls to settle, so a poll which
    outruns the interval cannot stall the schedule: the next tick
    fires on its due time, skips the host as in flight, and re-polls
    it on the following tick once its earlier poll has settled.
    """
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Start the next tick on the period, and hold its poll past the
    # tick's interval, so the round overruns it.
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        # The next tick's deadline passes while the poll is still
        # held: the tick skips the host as in flight instead of
        # stalling, and the schedule keeps running.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        assert "a poll for it is already in flight" in caplog.text
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2

    # The overrun tick's skip does not stall the schedule: the next
    # tick fires on its deadline and re-polls the host, which has
    # settled.
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3


async def test_lease_reread_does_not_stretch_sighting_time(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a slow lease reread does not stretch the sighting times.

    The observation time is captured when the hostapd client table is
    read, before the lease names are resolved: a lease read which takes
    a while must not stamp the clients it saw at the poll's completion.
    """
    instance = mock_ubus.return_value
    lease_read_at: list[datetime] = []
    fixture_clients = instance.get_hostapd_clients.side_effect
    client_read = asyncio.Event()

    def stamped_clients(interface: str) -> dict[str, Any]:
        # Wake the test once the client table is read, so it can
        # advance the frozen clock past it.
        hass.loop.call_soon_threadsafe(client_read.set)
        return fixture_clients(interface)

    # The lease read blocks until the test advances the frozen clock
    # past the client table read, instead of spinning the executor
    # thread.
    lease_release = threading.Event()

    def slow_lease_read(*args: Any, **kwargs: Any) -> dict[str, str]:
        # Hold the poll until the test advances the clock past the
        # client table read, as a lease read which takes two seconds.
        lease_release.wait(timeout=30)
        lease_read_at.append(dt_util.utcnow())
        return {
            "data": (
                "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *\n"
                "1600000000 11:22:33:44:55:66 192.168.1.11 my-laptop *"
            )
        }

    instance.get_hostapd_clients.side_effect = stamped_clients
    instance.file_read.side_effect = slow_lease_read
    mock_config_entry.add_to_hass(hass)
    setup_task = asyncio.create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    # The client table is read at the setup's first poll; the lease
    # read holds the poll until the clock advances.
    await client_read.wait()
    poll = poll_queue(hass).async_pending_poll(MOCK_HOST)
    assert poll is not None
    freezer.tick(timedelta(seconds=2))
    lease_release.set()
    assert await setup_task
    # Await the in-flight poll, so its settle callback publishes the
    # stamp before it is read.
    await poll
    await hass.async_block_till_done()

    coordinator: UbusDataUpdateCoordinator = mock_config_entry.runtime_data
    subentry = next(iter(mock_config_entry.subentries.values()))
    stamp = coordinator.data[MAC_PHONE][subentry.subentry_id]
    # The stamp is the client table's observation time, captured before
    # the lease read which ran two seconds after it.
    assert stamp.hostname == "my-phone"
    assert stamp.last_seen <= lease_read_at[0]
    assert lease_read_at[0] - stamp.last_seen > timedelta(seconds=0.1)


async def test_router_addition_refreshes_while_tick_in_flight(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test adding a router subentry polls it without the next tick.

    The addition's follow-up refresh polls the new router at once,
    while the tick's poll of the existing router is still in flight.
    """
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Start the next tick and hold its poll in flight.
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        # A router is added while the tick's poll is in flight.
        hass.config_entries.async_add_subentry(
            mock_config_entry,
            ConfigSubentry(
                data=MappingProxyType(MOCK_HOST_CONFIG_B),
                subentry_type=SUBENTRY_TYPE_ROUTER,
                title=MOCK_HOST_B,
                unique_id=MOCK_HOST_B,
            ),
        )
        # The tick's poll settles; the follow-up refresh then polls
        # the new router.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST_B)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The new router was polled by the follow-up, without the clock
    # advancing to the next tick.
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_subentry_removal_releases_stamps_and_keeps_tracker(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing a router releases its stamps and keeps its trackers.

    The client last seen only on the removed router reports not home on
    the remaining router's complete view, with the entry still loaded
    and the client's tracker and device registered to the hub; the
    client reports home again when a remaining router sees it.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    phone_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    laptop_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert hass.states.get(phone_id).state == STATE_HOME
    laptop_state = hass.states.get(laptop_id)
    assert laptop_state.state == STATE_HOME
    assert laptop_state.attributes["source"] == MOCK_HOST_B

    subentry_b = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    hass.config_entries.async_remove_subentry(two_router_hub, subentry_b.subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The entry stays loaded with its remaining router, and the laptop's
    # tracker and device stay registered to the hub.
    assert two_router_hub.state is ConfigEntryState.LOADED
    assert len(two_router_hub.subentries) == 1
    assert (
        entity_registry.async_get(laptop_id).config_entry_id == two_router_hub.entry_id
    )
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP), two_router_hub.entry_id
    )

    # The laptop's stamps were released with its router, so the remaining
    # router's complete view establishes its absence, while the remaining
    # router still reports the phone.
    laptop_state = hass.states.get(laptop_id)
    assert laptop_state.state == STATE_NOT_HOME
    assert "source" not in laptop_state.attributes
    assert hass.states.get(phone_id).state == STATE_HOME

    # The laptop is seen again by the remaining router.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {
            MAC_PHONE: {"authorized": True},
            MAC_LAPTOP: {"authorized": True},
        }
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    laptop_state = hass.states.get(laptop_id)
    assert laptop_state.state == STATE_HOME
    assert laptop_state.attributes["source"] == MOCK_HOST


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_midtick_subentry_removal_keeps_client_on_older_stamp(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing a router mid-tick drops its newest stamp.

    The removed router's poll is still in flight when the subentry
    goes, so its late settle is discarded: the client's newest
    sighting stood on that router, and the older stamp on the
    remaining router keeps it home until it expires, after which the
    remaining router's complete view establishes the absence.
    """
    _mock, ubus = mock_ubus_by_host
    a_reads = 0

    def a_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        # The remaining router: the client on the first tick only.
        nonlocal a_reads
        a_reads += 1
        if a_reads == 1:
            return {"clients": {MAC_PHONE: {"authorized": True}}}
        return {"clients": {}}

    # The removed router: the client's newest sighting.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = a_read
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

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

    # Start the next tick; both routers poll in parallel. Remove the
    # second router while its poll is still held, so the poll settles
    # after the removal and is discarded.
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        hass.config_entries.async_remove_subentry(
            two_router_hub, subentry_b.subentry_id
        )
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_B)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The removed router's stamps are gone, and the client is still
    # kept home by the older stamp on the remaining router.
    assert subentry_b.subentry_id not in coordinator.data[MAC_PHONE]
    assert hass.states.get(phone_id).state == STATE_HOME

    # The older stamp expires; the remaining healthy router's complete
    # view establishes the client's absence.
    freezer.tick(timedelta(seconds=181))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(phone_id).state == STATE_NOT_HOME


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
    await hass.async_block_till_done(wait_background_tasks=True)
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
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_ubus.assert_called_once_with(
        f"{'https' if ssl else 'http'}://{MOCK_HOST}/ubus",
        "root",
        "password",
        verify=verify_ssl,
        timeout=UPDATE_INTERVAL.total_seconds(),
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
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_ubus.assert_called_once_with(
        f"http://{MOCK_HOST}/ubus",
        "root",
        "password",
        verify=True,
        timeout=UPDATE_INTERVAL.total_seconds(),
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
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_ubus.return_value.connect.call_count == 2
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {e.unique_id for e in entries} == {MAC_PHONE, MAC_LAPTOP}


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_new_router_interface_is_discovered_on_next_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an interface added to the router is discovered on the next poll."""
    _mock, ubus = mock_ubus_by_host
    router = ubus[MOCK_HOST]
    router.get_hostapd.return_value = {"hostapd.wlan0": {}}
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    phone_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone_id is not None

    # The router gains a second interface, with the laptop on it.
    router.get_hostapd.return_value = {"hostapd.wlan0": {}, "hostapd.wlan1": {}}

    def clients(interface: str) -> dict:
        if interface == "hostapd.wlan1":
            return {"clients": {MAC_LAPTOP: {"authorized": True}}}
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    router.get_hostapd_clients.side_effect = clients
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The interface list was re-read, so the laptop is now tracked.
    laptop_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop_id is not None
    state = hass.states.get(laptop_id)
    assert state is not None
    assert state.state == STATE_HOME


async def test_unload_entry(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the config entry unloads cleanly."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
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
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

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
    await hass.async_block_till_done(wait_background_tasks=True)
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
    await hass.async_block_till_done(wait_background_tasks=True)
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
    await hass.async_block_till_done(wait_background_tasks=True)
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
