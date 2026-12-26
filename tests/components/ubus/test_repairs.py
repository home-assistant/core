"""Tests for the OpenWrt (ubus) migration repair flows (§11).

Each test drives a CEV 1 entry into MIGRATION_ERROR through the real
migration, then resolves the raised repair through the HTTP fix-flow API.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from aiohttp.test_utils import TestClient
from aioubus import UbusError
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.device_tracker.const import (
    CONF_ASSOCIATED_ZONE,
    DOMAIN as DEVICE_TRACKER_DOMAIN,
)
from homeassistant.components.ubus.const import (
    CEV_3,
    CONF_ZONE,
    DOMAIN,
    ISSUE_MIGRATION_CONFLICT,
    ISSUE_MIGRATION_ZONE,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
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
    MAC_GUEST,
    MAC_LAPTOP,
    MAC_PHONE,
    MOCK_CONFIG,
    MOCK_HOST,
    wifi_presence,
)

OTHER_HOST = "10.0.0.2"


async def _setup_refused_second_entry(
    hass: HomeAssistant, second_data: dict[str, Any]
) -> tuple[MockConfigEntry, MockConfigEntry]:
    """Set up two CEV 1 entries; the first migrates, the second refuses.

    The survivor rule (lowest entry id) makes the outcome deterministic
    under the parallel setup: "first" < "second", so the second entry is
    always the one that refuses.
    """
    first = MockConfigEntry(
        domain=DOMAIN,
        entry_id="first",
        version=1,
        data=dict(MOCK_CONFIG),
        title="First",
    )
    second = MockConfigEntry(
        domain=DOMAIN, entry_id="second", version=1, data=second_data, title="Second"
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert first.state is ConfigEntryState.LOADED
    assert second.state is ConfigEntryState.MIGRATION_ERROR
    return first, second


async def _start_flow(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, issue_id: str
) -> tuple[TestClient, dict[str, Any]]:
    """Set up the repairs component and start the fix flow for an issue."""
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    return client, await start_repair_fix_flow(client, DOMAIN, issue_id)


def _add_tracker_entity(
    hass: HomeAssistant, entry: MockConfigEntry, mac: str, *, associated_zone: str
) -> er.RegistryEntry:
    """Create a registry tracker owned by the entry with a zone association."""
    entity = er.async_get(hass).async_get_or_create(
        DEVICE_TRACKER_DOMAIN, DOMAIN, mac, config_entry=entry
    )
    er.async_get(hass).async_update_entity_options(
        entity.entity_id,
        DEVICE_TRACKER_DOMAIN,
        {CONF_ASSOCIATED_ZONE: associated_zone},
    )
    return entity


# ---------------------------------------------------------------------------
# Zone-decision repair (migration_zone_*)
# ---------------------------------------------------------------------------


async def test_zone_repair_assign_zone(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Assigning a free zone completes the migration: the entry loads (§11).

    This is the first production use of async_retry_migration: the flow
    writes the zone decision into the refused entry's data and lets the
    migration complete itself.
    """
    _, second = await _setup_refused_second_entry(
        hass, {**MOCK_CONFIG, CONF_HOST: OTHER_HOST}
    )
    issue_id = f"{ISSUE_MIGRATION_ZONE}_{second.entry_id}"

    client, result = await _start_flow(hass, hass_client, issue_id)
    assert result["step_id"] == "init"

    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "assign_zone"}
    )
    assert result["step_id"] == "assign_zone"

    result = await process_repair_fix_flow(
        client, result["flow_id"], {CONF_ZONE: "zone.work"}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    assert second.state is ConfigEntryState.LOADED
    assert second.version == CEV_3
    assert second.data == {CONF_ZONE: "zone.work"}
    subentry = next(iter(second.subentries.values()))
    assert subentry.subentry_type == SUBENTRY_TYPE_ROUTER
    assert subentry.data[CONF_HOST] == OTHER_HOST
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_zone_repair_assign_contested_zone(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Assigning a zone another loaded entry holds errors; the repair stays."""
    _, second = await _setup_refused_second_entry(
        hass, {**MOCK_CONFIG, CONF_HOST: OTHER_HOST}
    )
    issue_id = f"{ISSUE_MIGRATION_ZONE}_{second.entry_id}"

    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "assign_zone"}
    )
    # zone.home is held by the entry that migrated ahead of this one.
    result = await process_repair_fix_flow(
        client, result["flow_id"], {CONF_ZONE: "zone.home"}
    )

    assert result["type"] == "form"
    assert result["step_id"] == "assign_zone"
    assert result["errors"] == {"base": "zone_already_bound"}
    assert second.state is ConfigEntryState.MIGRATION_ERROR
    assert CONF_ZONE not in second.data
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None


async def test_zone_repair_consolidate(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Consolidating moves the refused router into the zone.home entry."""
    first, second = await _setup_refused_second_entry(
        hass, {**MOCK_CONFIG, CONF_HOST: OTHER_HOST}
    )
    issue_id = f"{ISSUE_MIGRATION_ZONE}_{second.entry_id}"

    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "consolidate"}
    )

    assert result["type"] == "create_entry"
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_get_entry(second.entry_id) is None
    assert first.state is ConfigEntryState.LOADED
    subentry = next(
        sub for sub in first.subentries.values() if sub.data[CONF_HOST] == OTHER_HOST
    )
    assert subentry.subentry_type == SUBENTRY_TYPE_ROUTER
    assert subentry.title == OTHER_HOST
    assert subentry.unique_id == OTHER_HOST
    assert dict(subentry.data) == {**MOCK_CONFIG, CONF_HOST: OTHER_HOST}
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_zone_repair_consolidate_rejects_an_unmigrated_holder(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
) -> None:
    """A failed Assign-zone retry cannot leave a consolidation destination (§11).

    The retry can leave ``CONF_ZONE`` in a legacy entry still stuck in
    ``MIGRATION_ERROR``. That entry contributes nothing until it resolves,
    so consolidating into it would strand the source's routers under a
    broken entry the holder's own repair can delete with it: the source
    stays intact until the holder migrates.
    """
    first = MockConfigEntry(
        domain=DOMAIN,
        entry_id="first",
        version=1,
        data=dict(MOCK_CONFIG),
        title="First",
    )
    second = MockConfigEntry(
        domain=DOMAIN,
        entry_id="second",
        version=1,
        data={**MOCK_CONFIG, CONF_HOST: OTHER_HOST},
        title="Second",
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    # Both entries refuse on mixed tracker zones: no migrated holder anywhere.
    _add_tracker_entity(hass, first, MAC_PHONE, associated_zone="zone.work")
    _add_tracker_entity(hass, first, MAC_LAPTOP, associated_zone="zone.guest")
    _add_tracker_entity(hass, second, MAC_GUEST, associated_zone="zone.guest")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert first.state is ConfigEntryState.MIGRATION_ERROR
    assert second.state is ConfigEntryState.MIGRATION_ERROR

    # The state a failed Assign-zone retry leaves: the zone decision in the
    # data, the entry still unmigrated.
    hass.config_entries.async_update_entry(
        first, data={**first.data, CONF_ZONE: "zone.home"}
    )

    issue_id = f"{ISSUE_MIGRATION_ZONE}_{second.entry_id}"
    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "consolidate"}
    )

    assert result["type"] == "form"
    assert result["step_id"] == "init"
    assert result["errors"] == {"base": "invalid_state"}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.config_entries.async_get_entry(second.entry_id) is not None
    assert second.state is ConfigEntryState.MIGRATION_ERROR
    assert CONF_ZONE not in second.data
    assert not first.subentries


async def test_zone_repair_consolidate_rejects_a_disabled_legacy_holder(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
) -> None:
    """A disabled legacy holder is unmigrated too: the source stays intact (§11).

    A disabled entry is NOT_LOADED, not in MIGRATION_ERROR, yet still legacy:
    consolidating into it would strand the source's router under an entry
    that never loads, and later lose its configuration with it. The repair
    errors and changes nothing.
    """
    holder = MockConfigEntry(
        domain=DOMAIN,
        entry_id="holder",
        version=1,
        data={**MOCK_CONFIG, CONF_ZONE: "zone.home"},
        title="Holder",
        disabled_by=ConfigEntryDisabler.USER,
    )
    second = MockConfigEntry(
        domain=DOMAIN,
        entry_id="second",
        version=1,
        data={**MOCK_CONFIG, CONF_HOST: OTHER_HOST},
        title="Second",
    )
    holder.add_to_hass(hass)
    second.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert holder.state is ConfigEntryState.NOT_LOADED
    assert second.state is ConfigEntryState.MIGRATION_ERROR

    issue_id = f"{ISSUE_MIGRATION_ZONE}_{second.entry_id}"
    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "consolidate"}
    )

    assert result["type"] == "form"
    assert result["step_id"] == "init"
    assert result["errors"] == {"base": "invalid_state"}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.config_entries.async_get_entry(second.entry_id) is not None
    assert second.state is ConfigEntryState.MIGRATION_ERROR
    assert CONF_ZONE not in second.data
    assert not holder.subentries


async def test_zone_repair_consolidate_defers_absence_until_the_added_router_answers(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Consolidation adopts trackers without attesting absence from the old table (§11).

    The added router has not answered, so the holder republishes its zone as
    not complete before the transfer: the transferred device stands up
    unavailable, and a failed first poll cannot preserve an absence the zone
    cannot vouch for.
    """
    first, second = await _setup_refused_second_entry(
        hass, {**MOCK_CONFIG, CONF_HOST: OTHER_HOST}
    )
    mac = "02:11:22:33:44:66"
    device = device_registry.async_get_or_create(
        config_entry_id=second.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac)},
    )
    entity = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN, DOMAIN, mac, config_entry=second, device_id=device.id
    )
    entity_id = entity.entity_id

    # The added router's client fails its first poll: the zone must not vouch
    # for the transferred device's absence until that router answers.
    def _client_by_host(host: str, *args: Any, **kwargs: Any) -> AsyncMock:
        client = AsyncMock()
        if host == OTHER_HOST:
            client.get_presence.side_effect = UbusError("no route to host")
        else:
            client.get_presence.return_value = wifi_presence(
                {MAC_PHONE: "my-phone", MAC_LAPTOP: "my-laptop"}
            )
        return client

    mock_ubus_client.side_effect = _client_by_host

    issue_id = f"{ISSUE_MIGRATION_ZONE}_{second.entry_id}"
    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "consolidate"}
    )

    assert result["type"] == "create_entry"
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_get_entry(second.entry_id) is None
    assert first.state is ConfigEntryState.LOADED
    moved = entity_registry.async_get(entity_id)
    assert moved is not None
    assert moved.config_entry_id == first.entry_id
    tracker_state = hass.states.get(entity_id)
    assert tracker_state is not None
    # The added router never answered: no absence attestation and no not_home
    # — the tracker stands up unavailable until that router's table arrives.
    assert tracker_state.state == STATE_UNAVAILABLE


async def test_zone_repair_consolidate_home_free_retries(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """With zone.home free again, consolidating retries the migration instead."""
    first, second = await _setup_refused_second_entry(
        hass, {**MOCK_CONFIG, CONF_HOST: OTHER_HOST}
    )
    await hass.config_entries.async_remove(first.entry_id)
    await hass.async_block_till_done()
    issue_id = f"{ISSUE_MIGRATION_ZONE}_{second.entry_id}"

    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "consolidate"}
    )

    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert second.state is ConfigEntryState.LOADED
    assert second.version == CEV_3
    assert second.data == {CONF_ZONE: "zone.home"}
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_zone_repair_consolidate_home_free_resolves_mixed_tracker_zones(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Consolidate records the decision when tracker options caused the refusal.

    A retry on unchanged data would re-run the tracker inference and refuse
    again: the mixed ``associated_zone`` options that caused the refusal are
    not a zone decision, so the consolidate choice is written into the entry
    before the migration retries (§11).
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="first",
        version=1,
        data=dict(MOCK_CONFIG),
        title="First",
    )
    entry.add_to_hass(hass)
    _add_tracker_entity(hass, entry, MAC_PHONE, associated_zone="zone.work")
    _add_tracker_entity(hass, entry, MAC_LAPTOP, associated_zone="zone.home")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    issue_id = f"{ISSUE_MIGRATION_ZONE}_{entry.entry_id}"

    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "consolidate"}
    )

    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == CEV_3
    assert entry.data == {CONF_ZONE: "zone.home"}
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


# ---------------------------------------------------------------------------
# Duplicate-conflict repair (migration_conflict_*)
# ---------------------------------------------------------------------------


async def _setup_conflicting_pair(
    hass: HomeAssistant,
) -> tuple[MockConfigEntry, MockConfigEntry]:
    """Set up two CEV 1 entries on one address with different passwords."""
    return await _setup_refused_second_entry(
        hass, {**MOCK_CONFIG, CONF_PASSWORD: "omega-secret"}
    )


async def test_conflict_repair_merge(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Merging adopts the survivor's config and removes the refused entry."""
    first, second = await _setup_conflicting_pair(hass)
    issue_id = f"{ISSUE_MIGRATION_CONFLICT}_{second.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    # The placeholders name the differing keys only — never a value, and
    # never a secret such as the password (§11).
    assert issue.translation_placeholders["differences"] == CONF_PASSWORD
    assert "omega-secret" not in str(issue.translation_placeholders)

    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "merge"}
    )

    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    assert hass.config_entries.async_get_entry(second.entry_id) is None
    assert first.state is ConfigEntryState.LOADED
    assert first.version == CEV_3
    survivor_router = next(
        sub for sub in first.subentries.values() if sub.data[CONF_HOST] == MOCK_HOST
    )
    assert survivor_router.data[CONF_PASSWORD] == "password"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_conflict_repair_merge_adopts_transferred_trackers(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """The merge adopts the survivor's engine, not just its registries (§11).

    The refused entry's offline tracker — a MAC the survivor's router never
    answers with — is re-parented and adopted into the loaded survivor's
    engine: it stands up with a verdict instead of remaining a registry
    ghost until the client is re-sighted.
    """
    first, second = await _setup_conflicting_pair(hass)
    mac = "02:11:22:33:44:55"
    device = device_registry.async_get_or_create(
        config_entry_id=second.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac)},
    )
    entity = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        mac,
        config_entry=second,
        device_id=device.id,
    )
    entity_id = entity.entity_id
    device_id = device.id
    issue_id = f"{ISSUE_MIGRATION_CONFLICT}_{second.entry_id}"

    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "merge"}
    )

    assert result["type"] == "create_entry"
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_get_entry(second.entry_id) is None
    moved = entity_registry.async_get(entity_id)
    assert moved is not None
    assert moved.config_entry_id == first.entry_id
    moved_device = device_registry.async_get(device_id)
    assert moved_device is not None
    assert moved_device.config_entry_id == first.entry_id
    # The engine adopted the transfer: the survivor's published tables
    # attest the device's absence at once — a live tracker reading not_home
    # instead of a registry ghost.
    tracker_state = hass.states.get(entity_id)
    assert tracker_state is not None
    assert tracker_state.state == STATE_NOT_HOME


async def test_conflict_repair_remove(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Removing deletes the refused entry and leaves the survivor loaded."""
    first, second = await _setup_conflicting_pair(hass)
    issue_id = f"{ISSUE_MIGRATION_CONFLICT}_{second.entry_id}"

    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "remove"}
    )

    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    assert hass.config_entries.async_get_entry(second.entry_id) is None
    assert first.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_conflict_repair_merge_survivor_gone_retries(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """With the survivor gone, merging retries the migration for this entry."""
    first, second = await _setup_conflicting_pair(hass)
    await hass.config_entries.async_remove(first.entry_id)
    await hass.async_block_till_done()
    issue_id = f"{ISSUE_MIGRATION_CONFLICT}_{second.entry_id}"

    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "merge"}
    )

    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert second.state is ConfigEntryState.LOADED
    assert second.version == CEV_3
    assert second.data == {CONF_ZONE: "zone.home"}
    subentry = next(iter(second.subentries.values()))
    assert subentry.data[CONF_PASSWORD] == "omega-secret"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_conflict_repair_remove_transfers_registry_records(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Removing the refused entry transfers its registry records before the purge.

    The survivor keeps the device and tracker instead of the records being
    deleted with an entry that never loads again (§11).
    """
    first, second = await _setup_conflicting_pair(hass)
    issue_id = f"{ISSUE_MIGRATION_CONFLICT}_{second.entry_id}"

    # A MAC the survivor's router never answers with, so the transfer takes the
    # move path — the device re-parents under the survivor — rather than folding
    # into a device the survivor already sighted from the same router.
    mac = "02:11:22:33:44:55"
    device = device_registry.async_get_or_create(
        config_entry_id=second.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac)},
    )
    entity = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        mac,
        config_entry=second,
        device_id=device.id,
    )
    entity_id = entity.entity_id
    device_id = device.id

    client, result = await _start_flow(hass, hass_client, issue_id)
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"resolution": "remove"}
    )

    assert result["type"] == "create_entry"
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_get_entry(second.entry_id) is None
    moved_entity = entity_registry.async_get(entity_id)
    assert moved_entity is not None
    assert moved_entity.config_entry_id == first.entry_id
    moved_device = device_registry.async_get(device_id)
    assert moved_device is not None
    assert moved_device.config_entry_id == first.entry_id


# ---------------------------------------------------------------------------
# Stale repairs
# ---------------------------------------------------------------------------


async def test_stale_repair_dismissed_when_entry_loaded(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """An issue whose entry is no longer in MIGRATION_ERROR is dismissed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="solo",
        version=1,
        data=dict(MOCK_CONFIG),
        title="Solo",
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    issue_id = f"{ISSUE_MIGRATION_ZONE}_{entry.entry_id}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        data={"entry_id": entry.entry_id, "kind": "zone"},
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_MIGRATION_ZONE,
        translation_placeholders={"entry": entry.title, "router": MOCK_HOST},
    )

    _client, result = await _start_flow(hass, hass_client, issue_id)

    assert result["type"] == "create_entry"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_stale_repair_dismissed_when_entry_gone(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """An issue whose entry no longer exists is dismissed without a form."""
    # The integration must be loaded for its repairs platform to be found.
    assert await async_setup_component(hass, DOMAIN, {})
    issue_id = f"{ISSUE_MIGRATION_ZONE}_gone"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        data={"entry_id": "gone", "kind": "zone"},
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_MIGRATION_ZONE,
        translation_placeholders={"entry": "Gone", "router": "10.0.0.9"},
    )

    _client, result = await _start_flow(hass, hass_client, issue_id)

    assert result["type"] == "create_entry"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
