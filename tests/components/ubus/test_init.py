"""Tests for the OpenWrt (ubus) integration setup, wiring, and migration.

Covers the entry lifecycle (setup, unload, load-time zone validation, the
zone-removal reload chain), the update listener's routing, the legacy-entry
migration suite of §11 (zone decisions, dedupe, registry transfers), entry
removal, and the device-removal guard of §9.
"""

import asyncio
from collections.abc import Iterable
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

from aioubus import PresenceSource, UbusConnectionError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.device_tracker.const import (
    CONF_ASSOCIATED_ZONE,
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    DeviceTrackerEntityStateAttribute,
)
from homeassistant.components.ubus import async_entry_for_router_address
from homeassistant.components.ubus.const import (
    CEV_1,
    CEV_2,
    CEV_3,
    CONF_ZONE,
    DEFAULT_CONSIDER_HOME,
    DOMAIN,
    ISSUE_MIGRATION_CONFLICT,
    ISSUE_MIGRATION_CONFLICT_IDENTICAL,
    ISSUE_MIGRATION_ZONE,
    ISSUE_ZONE_CONTESTED,
    ISSUE_ZONE_MISSING,
    ISSUE_ZONE_UNSET,
    POLL_INTERVAL,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.components.ubus.coordinator import router_config_of
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    ConfigEntry,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    STATE_HOME,
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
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
    router_subentry,
    wifi_presence,
)

OTHER_HOST = "10.0.0.3"


def _cev1_entry(
    hass: HomeAssistant,
    *,
    entry_id: str,
    data: dict[str, Any] | None = None,
    **kwargs: Any,
) -> MockConfigEntry:
    """Add a legacy CEV 1 single-router entry to hass."""
    router_data = data if data is not None else MOCK_CONFIG
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        version=CEV_1,
        data=dict(router_data),
        title=str(router_data[CONF_HOST]),
        **kwargs,
    )
    entry.add_to_hass(hass)
    return entry


def _cev3_entry(
    hass: HomeAssistant,
    *,
    entry_id: str,
    zone_id: str,
    host: str,
    **kwargs: Any,
) -> MockConfigEntry:
    """Add a CEV 3 zone entry with one router subentry to hass."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        version=CEV_3,
        data={CONF_ZONE: zone_id},
        title=zone_id,
        subentries_data=[router_subentry(host=host)],
        **kwargs,
    )
    entry.add_to_hass(hass)
    return entry


def _add_tracker_entity(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    mac: str,
    *,
    device: dr.DeviceEntry | None = None,
    associated_zone: str | None = None,
) -> er.RegistryEntry:
    """Create a registry tracker owned by the entry, optionally zone-associated."""
    registry = er.async_get(hass)
    entity = registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        mac,
        config_entry=entry,
        device_id=device.id if device is not None else None,
    )
    if associated_zone is not None:
        registry.async_update_entity_options(
            entity.entity_id,
            DEVICE_TRACKER_DOMAIN,
            {CONF_ASSOCIATED_ZONE: associated_zone},
        )
    return entity


# ---------------------------------------------------------------------------
# Entry lifecycle: setup, unload, resilience (§3.1, §9)
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("zone_entities")
async def test_only_wifi_clients_are_polled(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test every update reads only the Wi-Fi clients."""
    get_presence = mock_ubus_client.return_value.get_presence
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    freezer.tick(POLL_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert get_presence.call_args_list == [
        call(sources={PresenceSource.WIFI}),
        call(sources={PresenceSource.WIFI}),
    ]


@pytest.mark.usefixtures("zone_entities", "mock_ubus_client")
async def test_migrate_dhcp_software(hass: HomeAssistant) -> None:
    """Test the legacy DHCP software key is dropped from the migrated router."""
    entry = _cev1_entry(
        hass, entry_id="a", data={**MOCK_CONFIG, "dhcp_software": "odhcpd"}
    )
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == CEV_3
    assert entry.data == {CONF_ZONE: "zone.home"}
    subentry = next(iter(entry.subentries.values()))
    assert subentry.subentry_type == SUBENTRY_TYPE_ROUTER
    assert "dhcp_software" not in subentry.data


@pytest.mark.usefixtures("zone_entities", "mock_ubus_client")
async def test_migrate_legacy_version_2_entry(hass: HomeAssistant) -> None:
    """Test the released flat version-2 entry migrates to the zone schema."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="a",
        version=CEV_2,
        minor_version=1,
        data=dict(MOCK_CONFIG),
        title=MOCK_HOST,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == CEV_3
    assert entry.minor_version == 1
    assert entry.data == {CONF_ZONE: "zone.home"}
    subentry = next(iter(entry.subentries.values()))
    assert subentry.subentry_type == SUBENTRY_TYPE_ROUTER
    assert subentry.data[CONF_HOST] == MOCK_HOST


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A clean setup loads the zone entry and stands up its clients' trackers.

    The unload withdraws the zone and takes the trackers down.
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    for mac in (MAC_PHONE, MAC_LAPTOP):
        entity_id = entity_registry.async_get_entity_id(
            DEVICE_TRACKER_DOMAIN, DOMAIN, mac
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_HOME

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    # Unload takes the trackers down: they stop reporting and fall to
    # unavailable. The registry records stay — the entry still owns them,
    # and a reload stands them up again.
    for mac in (MAC_PHONE, MAC_LAPTOP):
        entity_id = entity_registry.async_get_entity_id(
            DEVICE_TRACKER_DOMAIN, DOMAIN, mac
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE


async def test_unreachable_router_at_setup_still_loads(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A router that cannot answer does not fail setup.

    The installation keeps running and the repair waits for the unreachable
    threshold (§9).
    """
    mock_ubus_client.return_value.get_presence.side_effect = UbusConnectionError("boom")
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_ubus_client.return_value.get_presence.call_count >= 1


@pytest.mark.parametrize(
    ("data", "issue_key", "placeholders"),
    [
        pytest.param({}, ISSUE_ZONE_UNSET, {}, id="no_zone"),
        pytest.param(
            {CONF_ZONE: "zone.gone"},
            ISSUE_ZONE_MISSING,
            {"zone": "zone.gone"},
            id="dead_zone",
        ),
    ],
)
async def test_load_validation_zone_missing(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    data: dict[str, Any],
    issue_key: str,
    placeholders: dict[str, str],
    issue_registry: ir.IssueRegistry,
) -> None:
    """An entry with no zone or a dead zone fails to load with a repair (§3.1).

    No automatic retry: the repair stays until the defect is healed and a
    reload picks the entry up. Each case carries its own translation key —
    the placeholders never hold English prose.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=CEV_3,
        data=data,
        title="Broken",
        subentries_data=[router_subentry()],
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    issue = issue_registry.async_get_issue(DOMAIN, f"{issue_key}_{entry.entry_id}")
    assert issue is not None
    assert issue.translation_placeholders == placeholders


async def test_load_contested_zone(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A zone another loaded entry holds fails the load with a repair (§3.1)."""
    holder = _cev3_entry(hass, entry_id="holder", zone_id="zone.work", host=OTHER_HOST)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert holder.state is ConfigEntryState.LOADED

    claimant = _cev3_entry(
        hass, entry_id="claimant", zone_id="zone.work", host=MOCK_HOST
    )
    assert not await hass.config_entries.async_setup(claimant.entry_id)
    assert claimant.state is ConfigEntryState.SETUP_ERROR
    issue = issue_registry.async_get_issue(
        DOMAIN, f"{ISSUE_ZONE_CONTESTED}_{claimant.entry_id}"
    )
    assert issue is not None


async def test_concurrent_setup_contests_the_zone_once(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Concurrent setups cannot both pass the zone check (§3.1).

    Core sets entries up concurrently: a peer that has not finished loading
    yet is not a loaded holder. Its engine registration — built before setup
    yields — contests the second claimant, so only one entry ever publishes
    the zone. Which check fires depends on the setup interleaving;
    test_mid_setup_peer_contests_the_zone pins the engine path itself.
    """
    _cev3_entry(hass, entry_id="aaa", zone_id="zone.work", host=OTHER_HOST)
    _cev3_entry(hass, entry_id="bbb", zone_id="zone.work", host=MOCK_HOST)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert sum(entry.state is ConfigEntryState.LOADED for entry in entries) == 1
    assert sum(entry.state is ConfigEntryState.SETUP_ERROR for entry in entries) == 1
    loser = next(
        entry for entry in entries if entry.state is ConfigEntryState.SETUP_ERROR
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_ZONE_CONTESTED}_{loser.entry_id}"
        )
        is not None
    )


async def test_mid_setup_peer_contests_the_zone(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A peer registered in the engine mid-setup contests the zone (§3.1).

    The concurrent-setup test cannot pin which check fires: a peer that
    finishes loading first is caught by the loaded-entry lookup instead.
    Hold the peer between its engine registration — built before the first
    await — and its platform setup, the window the loaded lookup misses:
    the claimant can then only be caught by the engine.
    """
    assert await async_setup_component(hass, DOMAIN, {})
    aaa = _cev3_entry(hass, entry_id="aaa", zone_id="zone.work", host=OTHER_HOST)
    bbb = _cev3_entry(hass, entry_id="bbb", zone_id="zone.work", host=MOCK_HOST)

    gate_reached = asyncio.Event()
    release = asyncio.Event()
    real_forward = hass.config_entries.async_forward_entry_setups

    async def _gated_forward(
        entry: ConfigEntry, platforms: Iterable[Platform | str]
    ) -> None:
        """Hold aaa past its engine registration and before platform setup."""
        if entry.entry_id == aaa.entry_id:
            gate_reached.set()
            await release.wait()
        await real_forward(entry, platforms)

    with patch.object(
        hass.config_entries, "async_forward_entry_setups", _gated_forward
    ):
        aaa_task = hass.async_create_background_task(
            hass.config_entries.async_setup(aaa.entry_id), name="test-aaa-setup"
        )
        await asyncio.wait_for(gate_reached.wait(), timeout=5)
        assert aaa.state is ConfigEntryState.SETUP_IN_PROGRESS

        assert not await hass.config_entries.async_setup(bbb.entry_id)
        assert bbb.state is ConfigEntryState.SETUP_ERROR
        assert (
            issue_registry.async_get_issue(
                DOMAIN, f"{ISSUE_ZONE_CONTESTED}_{bbb.entry_id}"
            )
            is not None
        )

        release.set()
        assert await aaa_task

    await hass.async_block_till_done(wait_background_tasks=True)
    assert aaa.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_zone_rename_refreshes_the_reported_name(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
) -> None:
    """A renamed zone refreshes the name the tracker reports (§3.5).

    A non-home verdict caches the zone's friendly name; with polling
    disabled nothing re-evaluates on its own, so the zone listener
    re-evaluates on the rename — otherwise the tracker reports the old
    name indefinitely.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=CEV_3,
        data={CONF_ZONE: "zone.work"},
        title="zone.work",
        subentries_data=[router_subentry(host=MOCK_HOST)],
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    # The polling-disabled first round hangs off a zero-delay follow-up
    # timer: fire it, then let the round settle.
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The polling-disabled follow-up sights the phone in zone.work.
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "Work"

    # The zone is renamed: the cached name is stale until the listener
    # re-evaluates.
    zone = hass.states.get("zone.work")
    hass.states.async_set(
        "zone.work", zone.state, {**zone.attributes, "friendly_name": "Office"}
    )
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "Office"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_zone_geometry_edit_refreshes_in_zones(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
) -> None:
    """A geometry edit on the bound zone refreshes enclosure membership (§3.5).

    `in_zones` leads with the claimed zone and appends the zones that
    enclose it, and enclosure derives from live geometry on every
    evaluation, so an edit that flips enclosure must re-evaluate — with
    polling disabled the listener is the only trigger.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=CEV_3,
        data={CONF_ZONE: "zone.work"},
        title="zone.work",
        subentries_data=[router_subentry(host=MOCK_HOST)],
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    # The polling-disabled first round hangs off a zero-delay follow-up
    # timer: fire it, then let the round settle.
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    # zone.work sits far from zone.home: no zone encloses it yet.
    assert hass.states.get(entity_id).attributes[
        DeviceTrackerEntityStateAttribute.IN_ZONES
    ] == ["zone.work"]

    # Move zone.work inside zone.home: the edit flips enclosure, and the
    # listener must re-evaluate without any poll tick.
    hass.states.async_set(
        "zone.work",
        "work",
        {
            "friendly_name": "Work",
            "latitude": 32.776,
            "longitude": -117.071,
            "radius": 10.0,
            "passive": False,
        },
    )
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).attributes[
        DeviceTrackerEntityStateAttribute.IN_ZONES
    ] == ["zone.work", "zone.home"]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_enclosing_zone_edit_refreshes_in_zones(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
) -> None:
    """A geometry edit on an enclosing zone refreshes enclosure membership (§3.5).

    The bound-zone listener only watches the entry's own zone; an edit on a
    zone that merely encloses it reaches the verdicts through the shared zone
    listener — with polling disabled there is no other re-evaluation.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=CEV_3,
        data={CONF_ZONE: "zone.work"},
        title="zone.work",
        subentries_data=[router_subentry(host=MOCK_HOST)],
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    # The polling-disabled first round hangs off a zero-delay follow-up
    # timer: fire it, then let the round settle.
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    # zone.work sits far from zone.home: no zone encloses it yet.
    assert hass.states.get(entity_id).attributes[
        DeviceTrackerEntityStateAttribute.IN_ZONES
    ] == ["zone.work"]

    # Grow zone.home — the zone that would enclose zone.work, but is not the
    # bound one — over zone.work's center: the shared listener must
    # re-evaluate on an enclosing zone's edit without any poll tick.
    hass.states.async_set(
        "zone.home",
        "home",
        {
            "friendly_name": "Home",
            "latitude": 33.0,
            "longitude": -117.0,
            "radius": 500.0,
            "passive": False,
        },
    )
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).attributes[
        DeviceTrackerEntityStateAttribute.IN_ZONES
    ] == ["zone.work", "zone.home"]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_zone_readd_refreshes_the_reported_name(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """A zone re-added after a blink refreshes verdicts cached across it (§3.5).

    A YAML zone reload removes and re-adds the zone entity; the re-add
    is a state change with no old state, so the listener re-evaluates
    and the cached name does not survive the blink — and the re-check
    still finds the zone back and stands down (§3.1).
    """
    entry = _cev3_entry(
        hass,
        entry_id="reblink",
        zone_id="zone.work",
        host=MOCK_HOST,
        pref_disable_polling=True,
    )
    assert await async_setup_component(hass, DOMAIN, {})
    # The polling-disabled first round hangs off a zero-delay follow-up
    # timer: fire it, then let the round settle.
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "Work"

    # A YAML reload blinks the zone out and back under a new name.
    hass.states.async_remove("zone.work")
    await hass.async_block_till_done()
    hass.states.async_set(
        "zone.work",
        "work",
        {
            "friendly_name": "Office",
            "latitude": 33.0,
            "longitude": -117.0,
            "radius": 100.0,
            "passive": False,
        },
    )
    await hass.async_block_till_done()

    # The re-add re-evaluated the cached verdict; the re-check lands after
    # the blink and stands down.
    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity_id).state == "Office"


async def test_clean_load_deletes_the_entrys_repairs(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A clean load resolves the entry's zone-binding and migration repairs (§9)."""
    mock_config_entry.add_to_hass(hass)
    issue_specs = (
        (ISSUE_ZONE_MISSING, {"zone": "zone.home"}, False),
        (ISSUE_ZONE_UNSET, {}, False),
        (ISSUE_ZONE_CONTESTED, {"zone": "zone.home", "other_entry": "Other"}, False),
        (
            ISSUE_MIGRATION_ZONE,
            {"entry": mock_config_entry.title, "router": MOCK_HOST},
            True,
        ),
        (
            ISSUE_MIGRATION_CONFLICT,
            {
                "entry": mock_config_entry.title,
                "other_entry": "Other",
                "router": MOCK_HOST,
                "differences": "password",
            },
            True,
        ),
    )
    for issue_key, placeholders, is_fixable in issue_specs:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{issue_key}_{mock_config_entry.entry_id}",
            config_entry_id=mock_config_entry.entry_id,
            data={"entry_id": mock_config_entry.entry_id},
            is_fixable=is_fixable,
            is_persistent=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key=issue_key,
            translation_placeholders=placeholders,
        )

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    for issue_key, _placeholders, _is_fixable in issue_specs:
        assert (
            issue_registry.async_get_issue(
                DOMAIN, f"{issue_key}_{mock_config_entry.entry_id}"
            )
            is None
        )


async def test_zone_entity_removal_fails_the_load_and_heals(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Removing the bound zone entity schedules the reload that fails the entry.

    Healing the zone and reloading picks it up again (§3.1).
    """
    entry = _cev3_entry(hass, entry_id="zoned", zone_id="zone.work", host=OTHER_HOST)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    hass.states.async_remove("zone.work")
    await hass.async_block_till_done()
    # The removal re-checks before reloading: a real deletion reloads once
    # the re-check lands (§3.1).
    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    issue_id = f"{ISSUE_ZONE_MISSING}_{entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    hass.states.async_set(
        "zone.work",
        "work",
        {
            "friendly_name": "Work",
            "latitude": 33.0,
            "longitude": -117.0,
            "radius": 100.0,
            "passive": False,
        },
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_transient_zone_removal_stands_down(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A YAML zone blink does not strand a healthy entry in SETUP_ERROR (§3.1).

    A YAML zone reload removes and re-adds the zone entity within a blink;
    the re-check finds the zone back and stands down — no reload, no repair.
    """
    entry = _cev3_entry(hass, entry_id="blink", zone_id="zone.work", host=OTHER_HOST)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    hass.states.async_remove("zone.work")
    await hass.async_block_till_done()
    hass.states.async_set(
        "zone.work",
        "work",
        {
            "friendly_name": "Work",
            "latitude": 33.0,
            "longitude": -117.0,
            "radius": 100.0,
            "passive": False,
        },
    )

    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert (
        issue_registry.async_get_issue(DOMAIN, f"{ISSUE_ZONE_MISSING}_{entry.entry_id}")
        is None
    )


async def test_zone_removal_reconfigure_picks_a_new_zone(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The deleted-zone repair's first way out.

    The user takes the reconfigure flow to a new zone, the healing reload loads
    the entry cleanly, and the entry's own setup removes the repair (§3.1).
    """
    entry = _cev3_entry(hass, entry_id="reconf", zone_id="zone.work", host=OTHER_HOST)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    hass.states.async_remove("zone.work")
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    issue_id = f"{ISSUE_ZONE_MISSING}_{entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ZONE: "zone.home"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_ZONE] == "zone.home"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


# ---------------------------------------------------------------------------
# The update listener's routing (§4, wiring)
# ---------------------------------------------------------------------------


async def test_subentry_change_routes_to_a_follow_up_round(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A router subentry change re-polls right away.

    It runs through the follow-up round, without a reload (§4, wiring).
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    subentry = next(iter(mock_config_entry.subentries.values()))

    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data={**MOCK_CONFIG, CONF_HOST: OTHER_HOST}
    )
    await hass.async_block_till_done()
    # The follow-up hangs off a deferred timer; run it, then settle its poll.
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The follow-up round re-polled under the new settings.
    assert mock_ubus_client.call_args.args[0] == OTHER_HOST


# ---------------------------------------------------------------------------
# The legacy-entry migration (§11)
# ---------------------------------------------------------------------------


async def test_migration_first_entry_keeps_home(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
) -> None:
    """The first CEV 1 entry keeps zone.home and its title.

    Its router becomes its only subentry and the entry is stamped CEV 3 (§11).
    """
    entry = _cev1_entry(hass, entry_id="first")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == CEV_3
    assert entry.data == {CONF_ZONE: "zone.home"}
    assert entry.title == MOCK_HOST
    subentry = next(iter(entry.subentries.values()))
    assert subentry.subentry_type == SUBENTRY_TYPE_ROUTER
    assert subentry.unique_id == MOCK_HOST
    assert dict(subentry.data) == MOCK_CONFIG


async def test_migration_infers_zone_from_trackers(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
) -> None:
    """Trackers' associated_zone options decide the zone.

    They decide it when they name a single existing zone (§11).
    """
    entry = _cev1_entry(hass, entry_id="first")
    _add_tracker_entity(hass, entry, MAC_PHONE, associated_zone="zone.work")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {CONF_ZONE: "zone.work"}


async def test_migration_mixed_tracker_zones_refuse(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Mixed tracker zone assignments leave the decision to the repair (§11)."""
    entry = _cev1_entry(hass, entry_id="first")
    _add_tracker_entity(hass, entry, MAC_PHONE, associated_zone="zone.work")
    _add_tracker_entity(hass, entry, MAC_LAPTOP, associated_zone="zone.home")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_MIGRATION_ZONE}_{entry.entry_id}"
        )
        is not None
    )


async def test_migration_mixed_named_and_default_tracker_zones_refuse(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A named zone mixed with a tracker inheriting zone.home is mixed (§11).

    A tracker whose options name no zone reports for zone.home by default, so
    it counts alongside the named zone and leaves the decision to the repair
    instead of the entry taking the named zone.
    """
    entry = _cev1_entry(hass, entry_id="first")
    _add_tracker_entity(hass, entry, MAC_PHONE, associated_zone="zone.work")
    _add_tracker_entity(hass, entry, MAC_LAPTOP)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_MIGRATION_ZONE}_{entry.entry_id}"
        )
        is not None
    )


async def test_migration_dead_tracker_zone_refuses(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """An assignment naming a zone that no longer exists leaves the decision to the repair (§11)."""
    entry = _cev1_entry(hass, entry_id="first")
    _add_tracker_entity(hass, entry, MAC_PHONE, associated_zone="zone.gone")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_MIGRATION_ZONE}_{entry.entry_id}"
        )
        is not None
    )


async def test_migration_second_entry_refuses(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Only the lowest-ID enabled pending entry takes a zone.

    The next one refuses and lands in MIGRATION_ERROR with the zone repair
    (§11).
    """
    first = _cev1_entry(hass, entry_id="first")
    second = _cev1_entry(
        hass, entry_id="second", data={**MOCK_CONFIG, CONF_HOST: OTHER_HOST}
    )
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert first.state is ConfigEntryState.LOADED
    assert second.state is ConfigEntryState.MIGRATION_ERROR
    assert second.version == CEV_1
    assert CONF_ZONE not in second.data
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_MIGRATION_ZONE}_{second.entry_id}"
        )
        is not None
    )


async def test_migration_second_entry_refuses_when_first_took_another_zone(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A later entry never auto-takes a zone by fall-through (§11).

    The first entry keeps the first-entry slot even after migrating with an
    inferred non-home zone: the second refuses and resolves its zone through
    the repair, even though zone.home is free.
    """
    first = _cev1_entry(hass, entry_id="aaa")
    second = _cev1_entry(
        hass, entry_id="bbb", data={**MOCK_CONFIG, CONF_HOST: OTHER_HOST}
    )
    _add_tracker_entity(hass, first, MAC_PHONE, associated_zone="zone.work")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert first.state is ConfigEntryState.LOADED
    assert first.data[CONF_ZONE] == "zone.work"
    assert second.state is ConfigEntryState.MIGRATION_ERROR
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_MIGRATION_ZONE}_{second.entry_id}"
        )
        is not None
    )


async def test_migration_refuses_when_a_cev3_entry_holds_home(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A CEV 1 entry refuses instead of contesting an existing zone.home binding.

    It arrives after a CEV 3 entry already holds zone.home (§11).
    """
    holder = _cev3_entry(hass, entry_id="holder", zone_id="zone.home", host=OTHER_HOST)
    legacy = _cev1_entry(hass, entry_id="legacy")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert holder.state is ConfigEntryState.LOADED
    assert legacy.state is ConfigEntryState.MIGRATION_ERROR
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_MIGRATION_ZONE}_{legacy.entry_id}"
        )
        is not None
    )


async def test_migration_duplicate_address_conflict(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The lower ID migrates when two entries on one address differ.

    The later one refuses with the conflict repair naming the differing keys —
    never a value, and never a secret (§11).
    """
    first = _cev1_entry(hass, entry_id="alpha")
    second = _cev1_entry(
        hass,
        entry_id="omega",
        data={**MOCK_CONFIG, CONF_PASSWORD: "omega-secret"},
    )
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert first.state is ConfigEntryState.LOADED
    assert second.state is ConfigEntryState.MIGRATION_ERROR
    issue = issue_registry.async_get_issue(
        DOMAIN, f"{ISSUE_MIGRATION_CONFLICT}_{second.entry_id}"
    )
    assert issue is not None
    assert issue.translation_placeholders["differences"] == CONF_PASSWORD
    assert "omega-secret" not in str(issue.translation_placeholders)


async def test_migration_identical_duplicate_repair_names_the_failed_removal(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """An identical duplicate whose removal failed gets identical wording.

    The dedupe pass removes identical duplicates before migration; when its
    removal fails, the conflict repair must not claim the configurations
    differ — it carries the identical variant, with no differences
    placeholder at all (§11).
    """
    first = _cev1_entry(hass, entry_id="alpha")
    second = _cev1_entry(hass, entry_id="omega")
    with patch.object(
        type(hass.config_entries), "async_remove", side_effect=RuntimeError("boom")
    ):
        assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert first.state is ConfigEntryState.LOADED
    assert second.state is ConfigEntryState.MIGRATION_ERROR
    issue = issue_registry.async_get_issue(
        DOMAIN, f"{ISSUE_MIGRATION_CONFLICT}_{second.entry_id}"
    )
    assert issue is not None
    assert issue.translation_key == ISSUE_MIGRATION_CONFLICT_IDENTICAL
    assert "differences" not in issue.translation_placeholders


async def test_migration_disabled_duplicate_does_not_block_the_enabled_entry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A disabled lower-ID duplicate cannot block the enabled entry (§11).

    The enabled entry migrates and keeps the address; the disabled one stays
    dormant, and no conflict issue is raised against the enabled one.
    """
    disabled = _cev1_entry(
        hass,
        entry_id="a_disabled",
        data={**MOCK_CONFIG, CONF_PASSWORD: "disabled-secret"},
        disabled_by=ConfigEntryDisabler.USER,
    )
    enabled = _cev1_entry(hass, entry_id="b_enabled")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert enabled.state is ConfigEntryState.LOADED
    assert disabled.state is ConfigEntryState.NOT_LOADED
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_MIGRATION_CONFLICT}_{enabled.entry_id}"
        )
        is None
    )


@pytest.mark.parametrize(
    ("owner_id", "pending_id"),
    [
        pytest.param("a_owner", "z_pending", id="owner_lowest_id"),
        pytest.param("z_owner", "a_pending", id="owner_highest_id"),
    ],
)
async def test_router_address_owner_is_the_migrated_entry(
    hass: HomeAssistant,
    owner_id: str,
    pending_id: str,
) -> None:
    """The migrated entry wins the address ranking regardless of ID (§11).

    The migration's duplicate rule consumes the ranking's winner as the
    authoritative owner: with the legacy entry ranked first, a pending
    duplicate could complete migration into an address the migrated owner
    already holds.
    """
    owner = _cev3_entry(hass, entry_id=owner_id, zone_id="zone.work", host=MOCK_HOST)
    _cev1_entry(hass, entry_id=pending_id)
    assert async_entry_for_router_address(hass, MOCK_HOST) is owner


async def test_router_address_owner_outranks_a_pending_even_when_disabled(
    hass: HomeAssistant,
) -> None:
    """The migrated owner is honored regardless of ID *or enabled state* (§11)."""
    owner = _cev3_entry(
        hass,
        entry_id="z_owner",
        zone_id="zone.work",
        host=MOCK_HOST,
        disabled_by=ConfigEntryDisabler.USER,
    )
    _cev1_entry(hass, entry_id="a_pending")
    assert async_entry_for_router_address(hass, MOCK_HOST) is owner


async def test_migration_recorded_zone_still_answers_to_the_address_rule(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The recorded-zone path refuses a router another entry wins (§11).

    A CEV 1 entry whose data already carries a zone decision completes
    through the migration's first path; the address rule guards that path
    too, so an entry cannot take a router an already-migrated entry owns
    and report the same router from a different zone.
    """
    _cev3_entry(hass, entry_id="alpha", zone_id="zone.home", host=MOCK_HOST)
    refused = _cev1_entry(
        hass,
        entry_id="omega",
        data={**MOCK_CONFIG, CONF_ZONE: "zone.work"},
    )
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert refused.state is ConfigEntryState.MIGRATION_ERROR
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_MIGRATION_CONFLICT}_{refused.entry_id}"
        )
        is not None
    )


async def test_yaml_import_migrates_on_the_same_startup(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
) -> None:
    """The YAML import creates a CEV 1 entry.

    The migration machinery migrates it at once, on the same startup (§11).
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_CONFIG
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["version"] == CEV_1
    await hass.async_block_till_done(wait_background_tasks=True)

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.version == CEV_3
    assert entry.data == {CONF_ZONE: "zone.home"}
    assert entry.state is ConfigEntryState.LOADED


# ---------------------------------------------------------------------------
# Dedupe (§11)
# ---------------------------------------------------------------------------


async def test_dedupe_removes_identical_duplicates(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
) -> None:
    """Identical CEV 1 duplicates are removed globally before migration, with no repair.

    The survivor migrates and loads (§11).
    """
    survivor = _cev1_entry(hass, entry_id="a_survivor")
    _cev1_entry(hass, entry_id="b_duplicate")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert [entry.entry_id for entry in entries] == [survivor.entry_id]
    assert survivor.state is ConfigEntryState.LOADED
    assert survivor.version == CEV_3


async def test_dedupe_removes_identical_legacy_version_2_duplicates(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
) -> None:
    """Identical released version-2 duplicates dedupe like CEV 1 ones (§11)."""
    survivor = MockConfigEntry(
        domain=DOMAIN,
        entry_id="a_survivor",
        version=CEV_2,
        minor_version=1,
        data=dict(MOCK_CONFIG),
        title=MOCK_HOST,
    )
    survivor.add_to_hass(hass)
    duplicate = MockConfigEntry(
        domain=DOMAIN,
        entry_id="b_duplicate",
        version=CEV_2,
        minor_version=1,
        data=dict(MOCK_CONFIG),
        title=MOCK_HOST,
    )
    duplicate.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert [entry.entry_id for entry in entries] == [survivor.entry_id]
    assert survivor.state is ConfigEntryState.LOADED
    assert survivor.version == CEV_3


async def test_dedupe_prefers_the_enabled_entry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
) -> None:
    """The survivor is the lowest-ID enabled entry when there is one.

    It is so even when a disabled duplicate has the lower ID (§11).
    """
    disabled = _cev1_entry(
        hass, entry_id="a_disabled", disabled_by=ConfigEntryDisabler.USER
    )
    enabled = _cev1_entry(hass, entry_id="b_enabled")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert [entry.entry_id for entry in entries] == [enabled.entry_id]
    assert disabled.entry_id not in {entry.entry_id for entry in entries}
    assert enabled.state is ConfigEntryState.LOADED


async def test_dedupe_transfers_registry_records(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """The duplicate's registry records transfer to the survivor before its removal.

    The transfer keeps the entity id (§11).
    """
    survivor = _cev1_entry(hass, entry_id="a_survivor")
    duplicate = _cev1_entry(hass, entry_id="b_duplicate")
    device = device_registry.async_get_or_create(
        config_entry_id=duplicate.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    entity = _add_tracker_entity(hass, duplicate, MAC_PHONE, device=device)
    entity_id = entity.entity_id

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    moved_entity = entity_registry.async_get(entity_id)
    assert moved_entity is not None
    assert moved_entity.config_entry_id == survivor.entry_id
    moved_device = device_registry.async_get(device.id)
    assert moved_device is not None
    assert moved_device.config_entry_id == survivor.entry_id


async def test_dedupe_removal_failure_leaves_entries_whole(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    monkeypatch: pytest.MonkeyPatch,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A removal that fails leaves the entry whole.

    The pass continues and the migration's refusal provides the visibility
    (§11).
    """
    survivor = _cev1_entry(hass, entry_id="a_survivor")
    duplicate = _cev1_entry(hass, entry_id="b_duplicate")

    async def _boom(entry_id: str) -> None:
        raise OSError("cannot remove")

    monkeypatch.setattr(hass.config_entries, "async_remove", _boom)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert {entry.entry_id for entry in entries} == {
        survivor.entry_id,
        duplicate.entry_id,
    }
    assert survivor.state is ConfigEntryState.LOADED
    assert duplicate.state is ConfigEntryState.MIGRATION_ERROR
    # The survivor now configures the address through its migrated subentry,
    # so the duplicate meets the address rule first: the conflict repair.
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_MIGRATION_CONFLICT}_{duplicate.entry_id}"
        )
        is not None
    )


def test_router_config_of_matches_equivalent_addresses() -> None:
    """The shared migration/repair lookup compares addresses in canonical form (§3.1).

    A survivor storing the bracketed form still matches the bare IPv6 the
    conflict repair looks up, in both its legacy data and its subentries, so
    Merge folds the config instead of failing with an invalid state.
    """
    survivor = MockConfigEntry(
        domain=DOMAIN,
        version=CEV_3,
        data={CONF_ZONE: "zone.home"},
        subentries_data=[router_subentry(host="[fd00::1]")],
    )
    config = router_config_of(survivor, "fd00::1")
    assert config is not None
    assert config[CONF_HOST] == "[fd00::1]"
    assert router_config_of(survivor, "10.9.9.9") is None

    legacy = MockConfigEntry(
        domain=DOMAIN,
        version=CEV_1,
        data={**MOCK_CONFIG, CONF_HOST: "[fd00::1]"},
        title="bracketed",
    )
    assert router_config_of(legacy, "fd00::1") == {
        **MOCK_CONFIG,
        CONF_HOST: "[fd00::1]",
    }


# ---------------------------------------------------------------------------
# Entry removal (§9)
# ---------------------------------------------------------------------------


async def test_remove_entry_moves_trackers_to_a_survivor(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Removing an entry moves its trackers and their devices to a surviving entry.

    The move keeps the entity and device ids and the user's customizations
    (§4).
    """
    # Only the owner sights the device: the survivor's router answers with an
    # empty table. The poll is awaited by the coordinator, so it must be
    # awaitable: a plain MagicMock's answer would fail the poll with a
    # TypeError and turn the survivor into a failing router.
    owner_client = mock_ubus_client.return_value
    survivor_client = MagicMock()
    survivor_client.close = AsyncMock()
    survivor_client.get_presence = AsyncMock(return_value=wifi_presence({}))
    mock_ubus_client.side_effect = lambda *args, **kwargs: (
        owner_client if args[0] == MOCK_HOST else survivor_client
    )

    owner = _cev3_entry(hass, entry_id="owner", zone_id="zone.work", host=MOCK_HOST)
    survivor = _cev3_entry(
        hass, entry_id="survivor", zone_id="zone.home", host=OTHER_HOST
    )
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert owner.state is ConfigEntryState.LOADED
    assert survivor.state is ConfigEntryState.LOADED
    # The survivor really answered its empty table: a failing poll would never
    # reach the presence read.
    survivor_client.get_presence.assert_awaited_once()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert entity_registry.async_get(entity_id).config_entry_id == owner.entry_id
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), owner.entry_id
    )
    assert device is not None
    assert device.config_entry_id == owner.entry_id
    device_registry.async_update_device(device.id, name_by_user="My Phone")

    await hass.config_entries.async_remove(owner.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    moved = entity_registry.async_get(entity_id)
    assert moved is not None, "the tracker moved instead of being purged"
    assert moved.config_entry_id == survivor.entry_id
    # The device transferred too — same id, re-parented, customization kept —
    # rather than the survivor minting a fresh one while the purge took the
    # old device's id, name, labels, and area (§4, Ownership).
    moved_device = device_registry.async_get(device.id)
    assert moved_device is not None
    assert moved_device.config_entry_id == survivor.entry_id
    assert moved_device.name_by_user == "My Phone"


async def test_remove_entry_moves_client_devices_whose_trackers_were_deleted(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A client device moves to the survivor even when its tracker was deleted.

    The transfer list is the departing entry's registry records (§4,
    Ownership): the deletion's purge deletes the device with the entry and
    device automations lose it, unless the device record moves first — but
    the deleted tracker is not resurrected (R10).
    """
    # Only the owner sights the device: the survivor's router answers with an
    # empty table.
    owner_client = mock_ubus_client.return_value
    survivor_client = MagicMock()
    survivor_client.close = AsyncMock()
    survivor_client.get_presence = AsyncMock(return_value=wifi_presence({}))
    mock_ubus_client.side_effect = lambda *args, **kwargs: (
        owner_client if args[0] == MOCK_HOST else survivor_client
    )

    owner = _cev3_entry(hass, entry_id="owner", zone_id="zone.work", host=MOCK_HOST)
    survivor = _cev3_entry(
        hass, entry_id="survivor", zone_id="zone.home", host=OTHER_HOST
    )
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert owner.state is ConfigEntryState.LOADED
    assert survivor.state is ConfigEntryState.LOADED

    # The user deletes the tracker; the device record stays behind the owner.
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    entity_registry.async_remove(entity_id)
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), owner.entry_id
    )
    assert device is not None
    device_registry.async_update_device(device.id, name_by_user="My Phone")

    await hass.config_entries.async_remove(owner.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The device moved to the survivor — id, customization and all — while
    # the deleted tracker stayed deleted (R10).
    moved = device_registry.async_get(device.id)
    assert moved is not None
    assert moved.config_entry_id == survivor.entry_id
    assert moved.name_by_user == "My Phone"
    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE)
        is None
    )


async def test_remove_entry_moves_client_devices_to_a_configured_entry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """With no loaded survivor, a deleted tracker's device still re-parents.

    The records move to the other configured entry and stand up when it loads
    and seeds the merge from its registry (§4, Ownership) — the deletion's
    purge must not delete the device record with the entry.
    """
    owner = _cev3_entry(hass, entry_id="owner", zone_id="zone.work", host=MOCK_HOST)
    other = _cev3_entry(
        hass,
        entry_id="other",
        zone_id="zone.home",
        host=OTHER_HOST,
        disabled_by=ConfigEntryDisabler.USER,
    )
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert owner.state is ConfigEntryState.LOADED
    assert other.state is ConfigEntryState.NOT_LOADED

    # The user deletes the tracker; the device record stays behind the owner.
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    entity_registry.async_remove(entity_id)
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), owner.entry_id
    )
    assert device is not None

    await hass.config_entries.async_remove(owner.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    moved = device_registry.async_get(device.id)
    assert moved is not None
    assert moved.config_entry_id == other.entry_id


async def test_remove_entry_leaves_another_entrys_tracker_for_the_mac_alone(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Removing an entry does not reparent another entry's tracker for the same MAC.

    The owner's orphan device — its tracker was deleted — moves to the
    survivor, but the third entry's tracker stays its own: entity, device
    link and engine ownership included. The client is offline, so no sighting
    picks a different survivor (§4, Ownership).
    """
    # Both routers answer with an empty table: the client is never sighted.
    owner_client = MagicMock()
    owner_client.close = AsyncMock()
    owner_client.get_presence = AsyncMock(return_value=wifi_presence({}))
    survivor_client = MagicMock()
    survivor_client.close = AsyncMock()
    survivor_client.get_presence = AsyncMock(return_value=wifi_presence({}))
    mock_ubus_client.side_effect = lambda *args, **kwargs: (
        owner_client if args[0] == MOCK_HOST else survivor_client
    )

    owner = _cev3_entry(hass, entry_id="owner", zone_id="zone.work", host=MOCK_HOST)
    survivor = _cev3_entry(
        hass, entry_id="survivor", zone_id="zone.home", host=OTHER_HOST
    )
    # A third entry owns the tracker for the same MAC. It never loads, so its
    # registry records are constructed directly; its own zone keeps the
    # survivor's zone-holder check from seeing a collision.
    hass.states.async_set(
        "zone.office",
        "office",
        {
            "friendly_name": "Office",
            "latitude": 33.0,
            "longitude": -117.0,
            "radius": 50.0,
            "passive": False,
        },
    )
    third = _cev3_entry(
        hass,
        entry_id="third",
        zone_id="zone.office",
        host="10.99.0.1",
        disabled_by=ConfigEntryDisabler.USER,
    )
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert owner.state is ConfigEntryState.LOADED
    assert survivor.state is ConfigEntryState.LOADED

    # The owner's orphan device: a device record with no tracker entity.
    owner_device = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
        name="Orphan Phone",
    )
    # The third entry's tracker and its device for the same MAC.
    third_device = device_registry.async_get_or_create(
        config_entry_id=third.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
        name="Third Phone",
    )
    entity = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=third,
        device_id=third_device.id,
    )

    await hass.config_entries.async_remove(owner.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The orphan device moved to the survivor...
    moved = device_registry.async_get(owner_device.id)
    assert moved is not None
    assert moved.config_entry_id == survivor.entry_id
    # ...while the third entry's tracker stayed its own: not re-parented,
    # not unlinked, and its device untouched.
    kept = entity_registry.async_get(entity.entity_id)
    assert kept is not None
    assert kept.config_entry_id == third.entry_id
    assert kept.device_id == third_device.id
    assert device_registry.async_get(third_device.id) is not None


async def test_remove_last_entry_retires_seen_and_attests_absence(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Removing the last entry that saw a device retires its zone from Seen(D) permanently.

    The device attests its absence instead of vetoing until a restart (§9).
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    engine = hass.data[DOMAIN]
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The trackers die with the entry...
    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE)
        is None
    )
    # ...and the retired zone no longer vetoes the device's absence.
    verdict = engine.async_get_verdict(MAC_PHONE)
    assert verdict.state == STATE_NOT_HOME
    assert verdict.available is True


# ---------------------------------------------------------------------------
# The device-removal guard (§9, R8)
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_remove_config_entry_device(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Only a client that is not currently connected can be removed.

    A removed client is tracked again when it reconnects (§9, R8).
    """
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

    # The phone is connected: the removal is refused.
    response = await ws_client.remove_device(device_entry.id)
    assert not response["success"]
    assert device_registry.async_get(device_entry.id)

    # The phone drops off the table: the retained view keeps it listed
    # through the grace period, so the claim holds and the removal is still
    # refused (§8 rule 1: listed AND fresh).
    get_presence = mock_ubus_client.return_value.get_presence
    connected = get_presence.return_value
    get_presence.return_value = wifi_presence({MAC_LAPTOP: "my-laptop"})
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert not response["success"]
    assert device_registry.async_get(device_entry.id)

    # The sighting ages out: the retained stamp is pruned, the claim drops,
    # and the device can be removed.
    freezer.tick(timedelta(seconds=DEFAULT_CONSIDER_HOME + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    assert not device_registry.async_get(device_entry.id)
    assert not entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )

    # A removed client is tracked again when it reconnects.
    get_presence.return_value = connected
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id) is not None


@pytest.mark.usefixtures("zone_entities")
async def test_remove_device_connected_to_other_entry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client another entry sees connected cannot be removed.

    The guard is engine-wide (§9, R8): removal is refused while any loaded
    zone holds a fresh claim — including when the sighting comes from the
    entry that does not own the device.
    """
    for entry in (mock_config_entry, mock_ap_entry):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)
    connection = (dr.CONNECTION_NETWORK_MAC, MAC_PHONE)
    device_entry = device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    assert device_entry is not None

    # The main entry drops the phone while the access point sees it: the
    # hand-off moves the device to the reporting entry, and the removal is
    # refused while the access point's claim is fresh.
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_LAPTOP: "my-laptop"}
    )
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert not response["success"]
    assert device_registry.async_get(device_entry.id)

    # The access point drops the phone: the retained view keeps it listed
    # through the grace period, so the claim holds and the removal is still
    # refused (§8 rule 1: listed AND fresh).
    mock_ap_client.get_presence.return_value = wifi_presence({})
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert not response["success"]
    assert device_registry.async_get(device_entry.id)

    # The claim ages out: the removal succeeds and the device is gone.
    freezer.tick(timedelta(seconds=DEFAULT_CONSIDER_HOME + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    assert not device_registry.async_get(device_entry.id)

    # The entry which sees the client next tracks it again.
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get_device_by_connection(
        connection, mock_ap_entry.entry_id
    )


async def test_remove_config_entry_device_rejects_child_device(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Removing an unexpected child device is rejected."""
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
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """A client device can be removed while the entry is not loaded.

    No zone claims it, so nothing is connected (§9, R8).
    """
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
