"""Tests for the OpenWrt (ubus) device tracker.

Covers the state and attribute contract (§3.5, §3.2), the engine subscription
lifecycle and bootstrap (§4, §12), the manual-refresh request (§7), the
should_poll suppression, the enabled-ness battery (R10), the suppressed
``associated_zone`` option (design 8), the naming and lease behaviour (§1),
and the legacy YAML platform import (§11).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aioubus import (
    HostapdClients,
    UbusConnectionError,
    UbusNoDataError,
    parse_dnsmasq_leases,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.device_tracker.const import (
    CONF_ASSOCIATED_ZONE,
    DOMAIN as DEVICE_TRACKER_DOMAIN,
)
from homeassistant.components.ubus.const import (
    CONF_DHCP_SOFTWARE,
    CONF_ZONE,
    DEFAULT_CONSIDER_HOME,
    DOMAIN,
    POLL_INTERVAL,
)
from homeassistant.components.ubus.coordinator import (
    LEASE_REREAD_INTERVAL,
    UbusConfigEntry,
)
from homeassistant.components.ubus.device_tracker import UbusScannerEntity
from homeassistant.components.ubus.engine import PresenceEngine
from homeassistant.config_entries import (
    RELOAD_AFTER_UPDATE_DELAY,
    SOURCE_IMPORT,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_USERNAME,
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
    MAC_GUEST,
    MAC_LAPTOP,
    MAC_PHONE,
    MOCK_CONFIG,
    MOCK_HOST,
    authorized_on_all_interfaces,
    router_subentry,
)

OTHER_HOST = "10.0.0.3"


def _entity_id(hass: HomeAssistant, mac: str) -> str | None:
    """Return the tracker's entity id for a MAC."""
    return er.async_get(hass).async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, mac)


def _state(hass: HomeAssistant, mac: str) -> Any:
    """Return the tracker's state object for a MAC."""
    entity_id = _entity_id(hass, mac)
    assert entity_id is not None
    return hass.states.get(entity_id)


@contextmanager
def _count_constructions(built: list[str]) -> Iterator[None]:
    """Patch the tracker's constructor to record which MACs it builds.

    Entity construction is the work a rejected disabled add repeats on every
    sighting when the controller keeps no registry-only bookkeeping (R10).
    """
    real_init = UbusScannerEntity.__init__

    def counting_init(
        self: UbusScannerEntity,
        hass: HomeAssistant,
        engine: PresenceEngine,
        config_entry: UbusConfigEntry,
        mac: str,
    ) -> None:
        built.append(mac)
        real_init(self, hass, engine, config_entry, mac)

    with patch.object(UbusScannerEntity, "__init__", counting_init):
        yield


# ---------------------------------------------------------------------------
# The state and attribute contract (§3.5, §3.2)
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_state_contract_home_zone_and_attributes(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A home-zone tracker reads ``home`` with the dynamic zone attributes.

    Those are the single-item ``in_zones``, the sighting router as ``source``,
    and the lease hostname (§3.5).
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    state = _state(hass, MAC_PHONE)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["in_zones"] == ["zone.home"]
    assert state.attributes["source"] == MOCK_HOST
    assert state.attributes["host_name"] == "my-phone"
    # An unauthorized client gets no tracker at all.
    assert _entity_id(hass, MAC_GUEST) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_state_zone_friendly_name(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
) -> None:
    """A tracker in a non-home zone reads the zone's friendly name (§3.5)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.work"},
        title="Work",
        subentries_data=[router_subentry(host=OTHER_HOST)],
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    state = _state(hass, MAC_PHONE)
    assert state is not None
    assert state.state == "Work"
    assert state.attributes["in_zones"] == ["zone.work"]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_state_not_home_when_zone_vouches(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The zone vouches the absence when its table drops the client and the retained sighting ages out.

    The tracker reads ``not_home``, empty ``in_zones``, and the ``source``
    attribute disappears (§3.5, §8).
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass, MAC_PHONE).state == STATE_HOME

    mock_ubus_client.return_value.get_hostapd_clients.side_effect = (
        authorized_on_all_interfaces(MAC_LAPTOP)
    )
    freezer.tick(timedelta(seconds=DEFAULT_CONSIDER_HOME + POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = _state(hass, MAC_PHONE)
    assert state.state == STATE_NOT_HOME
    assert state.attributes["in_zones"] == []
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_state_unavailable_when_evidence_expires(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A dead router's frozen table holds the device only while its stamps stay fresh.

    Once the evidence ages out and no zone can vouch (the router is no longer a
    witness), the tracker reads ``unavailable`` (§8 rule 3).
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass, MAC_PHONE).state == STATE_HOME

    mock_ubus_client.return_value.get_hostapd_clients.side_effect = UbusConnectionError(
        "boom"
    )
    freezer.tick(timedelta(seconds=DEFAULT_CONSIDER_HOME + POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = _state(hass, MAC_PHONE)
    assert state.state == STATE_UNAVAILABLE
    # Core strips the entity's own attributes from an unavailable state.
    assert "in_zones" not in state.attributes


# ---------------------------------------------------------------------------
# The engine subscription lifecycle and the manual refresh (§4, §7, §12)
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tracker_subscription_lifecycle(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The tracker subscribes on added, bootstrapping the current verdict.

    It unsubscribes when the platform takes it down (§4, §12).
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    # The subscription bootstrapped the current verdict: the tracker is
    # already reporting the correct state.
    assert _state(hass, MAC_PHONE).state == STATE_HOME

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # The platform took the tracker down with the entry: it stopped
    # reporting and fell to unavailable.
    assert _state(hass, MAC_PHONE).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_manual_refresh_requests_every_zone(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A manual refresh requests a round from every zone that feeds the tracker.

    It returns without waiting for answers (§7).
    """
    mock_config_entry.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.work"},
        title="Work",
        subentries_data=[router_subentry(host=OTHER_HOST)],
    )
    other.add_to_hass(hass)
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert other.state is ConfigEntryState.LOADED

    spy_a = AsyncMock()
    spy_b = AsyncMock()
    with (
        patch.object(mock_config_entry.runtime_data, "async_request_refresh", spy_a),
        patch.object(other.runtime_data, "async_request_refresh", spy_b),
    ):
        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {"entity_id": _entity_id(hass, MAC_PHONE)},
            blocking=True,
        )

    spy_a.assert_awaited_once()
    spy_b.assert_awaited_once()


# ---------------------------------------------------------------------------
# should_poll suppression (the zone model's MRO drops the old suppressor)
# ---------------------------------------------------------------------------


def test_should_poll_is_false() -> None:
    """The tracker never polls.

    The old model's ``CoordinatorEntity`` base suppressed platform polling, and
    the zone model's MRO has no such base — only ``TrackerEntity``'s position
    branch and ``BaseCoordinatorEntity`` set ``should_poll`` False. Without the
    explicit override the tracker would inherit device_tracker's 12-second
    ``SCAN_INTERVAL`` and request a round from every zone coordinator per
    tracker per 12 seconds.
    """
    # The Entity metaclass wraps _attr_* in a property backed by the private
    # __attr_* attribute; the getter is the class-body value.
    assert UbusScannerEntity._attr_should_poll.fget(UbusScannerEntity) is False


# ---------------------------------------------------------------------------
# Enabled-ness (R10)
# ---------------------------------------------------------------------------


async def test_pref_disable_new_entities_creates_disabled_tracker(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
) -> None:
    """With "Enable newly added entities" off the tracker is created disabled.

    The registry entry and device exist, with no state and no subscription —
    while the engine still tracks the client (R10).
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        subentries_data=[router_subentry()],
        pref_disable_new_entities=True,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = _entity_id(hass, MAC_PHONE)
    assert entity_id is not None
    registry_entry = entity_registry.async_get(entity_id)
    assert registry_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert _state(hass, MAC_PHONE) is None
    assert (
        device_registry.async_get_device_by_connection(
            (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), entry.entry_id
        )
        is not None
    )
    # The engine still tracks the client behind the disabled tracker.
    engine = hass.data[DOMAIN]
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    # Re-sighting the client does not stand the tracker up: the direction
    # stays registry reuse only — no state, no lifecycle, no duplicate.
    for _ in range(3):
        freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass, MAC_PHONE) is None
    phone_entries = [
        e
        for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if e.unique_id == MAC_PHONE
    ]
    assert len(phone_entries) == 1
    assert phone_entries[0].disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME


async def test_new_tracker_is_born_disabled_by_default(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A client first spotted on a default entry is born disabled.

    Core's ``ScannerEntity`` creates scanned trackers disabled by default and
    ubus inherits that — the user enables the trackers they want to use, and
    the engine still tracks every client behind the disabled tracker.
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = _entity_id(hass, MAC_PHONE)
    assert entity_id is not None
    assert (
        entity_registry.async_get(entity_id).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )
    assert _state(hass, MAC_PHONE) is None
    # The engine still tracks the client behind the disabled tracker.
    engine = hass.data[DOMAIN]
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_enabling_tracker_reloads_entry_and_feeds_state(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Enabling a tracker schedules its entry's reload.

    The reload re-stands the entity and its subscribe bootstrap hands over the
    current presence (§9, R10).
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = _entity_id(hass, MAC_PHONE)
    assert _state(hass, MAC_PHONE) is not None

    # The user disables the tracker: its state goes away.
    entity_registry.async_update_entity(
        entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert _state(hass, MAC_PHONE) is None

    # Enabling it schedules the batched entry reload.
    entity_registry.async_update_entity(entity_id, disabled_by=None)
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get(entity_id).disabled_by is None
    state = _state(hass, MAC_PHONE)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.parametrize(
    ("start_pref", "end_pref"),
    [
        pytest.param(False, True, id="off_to_on"),
        pytest.param(True, False, id="on_to_off"),
    ],
)
async def test_setting_flip_leaves_existing_trackers(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    start_pref: bool,
    end_pref: bool,
    entity_registry: er.EntityRegistry,
) -> None:
    """Flipping the entry's "Enable newly added entities" setting leaves existing trackers untouched.

    It does so in both directions: the setting governs only newly created
    entities (R10).
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        subentries_data=[router_subentry()],
        pref_disable_new_entities=start_pref,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = _entity_id(hass, MAC_PHONE)
    assert entity_id is not None
    before = entity_registry.async_get(entity_id).disabled_by

    hass.config_entries.async_update_entry(entry, pref_disable_new_entities=end_pref)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id).disabled_by == before


async def test_user_disabled_tracker_survives_reparenting(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A user-disabled tracker survives reparenting still disabled.

    The roam is registry reuse only — no lifecycle events (R10).
    """
    # A's router sights the device; B's starts empty, then roams it over.
    a_client = mock_ubus_client.return_value
    b_client = MagicMock()
    b_client.close = AsyncMock()
    b_client.list_hostapd_interfaces = AsyncMock(return_value=("phy0-ap0",))
    b_client.get_hostapd_clients = AsyncMock(
        return_value=HostapdClients.from_json("phy0-ap0", {"clients": {}})
    )
    b_client.get_dnsmasq_leases = AsyncMock(return_value=())
    mock_ubus_client.side_effect = lambda *args, **kwargs: (
        a_client if args[0] == MOCK_HOST else b_client
    )

    owner = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        subentries_data=[router_subentry()],
    )
    owner.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.work"},
        title="Work",
        subentries_data=[router_subentry(host=OTHER_HOST)],
    )
    other.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = _entity_id(hass, MAC_PHONE)
    assert entity_id is not None
    entity_registry.async_update_entity(
        entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert _state(hass, MAC_PHONE) is None

    # The phone roams out of A's coverage and into B's: A's table stops
    # listing it, B's lists it with a fresh stamp — the entry of the latest
    # sighting owns the tracker (§4), and the handoff re-parents the registry
    # records while the user-disabled tracker stays disabled (R10).
    a_client.get_hostapd_clients.side_effect = authorized_on_all_interfaces(MAC_LAPTOP)
    b_client.get_hostapd_clients.return_value = HostapdClients.from_json(
        "phy0-ap0", {"clients": {MAC_PHONE: {"authorized": True}}}
    )
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    moved = entity_registry.async_get(entity_id)
    assert moved.config_entry_id == other.entry_id
    assert moved.disabled_by is er.RegistryEntryDisabler.USER
    assert device_registry.async_get(moved.device_id).config_entry_id == other.entry_id


@pytest.mark.parametrize(
    ("pref_at_setup", "pref_after_delete", "expected_disabled"),
    [
        pytest.param(False, True, False, id="enabled_returns_enabled"),
        pytest.param(True, False, True, id="disabled_returns_disabled"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_deleted_tracker_recreated_in_state_at_deletion(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    pref_at_setup: bool,
    pref_after_delete: bool,
    expected_disabled: bool,
) -> None:
    """A user-deleted tracker is recreated when the device is spotted again.

    It returns in the enabled state it had at deletion: the registry's
    tombstone wins over the entry's setting in both directions (R10).
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        subentries_data=[router_subentry()],
        pref_disable_new_entities=pref_at_setup,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = _entity_id(hass, MAC_PHONE)
    assert entity_id is not None

    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(
        entry, pref_disable_new_entities=pref_after_delete
    )

    # The next poll re-spots the device and directs the creation again.
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    recreated = entity_registry.async_get(entity_id)
    assert recreated is not None
    assert (recreated.disabled_by is not None) is expected_disabled
    if not expected_disabled:
        assert _state(hass, MAC_PHONE) is not None


async def test_disabled_tracker_is_not_rebuilt_every_sighting(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A born-disabled tracker is memoized, not rebuilt on every sighting.

    Core aborts the platform add while the registry entry is disabled, and
    the abort retires the MAC from the controller's live set — without the
    registry-only bookkeeping every poll reconstructed the entity and
    repeated the platform and registry work (R10).
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        subentries_data=[router_subentry()],
        pref_disable_new_entities=True,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = _entity_id(hass, MAC_PHONE)
    assert entity_id is not None
    assert (
        entity_registry.async_get(entity_id).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )
    assert _state(hass, MAC_PHONE) is None

    built: list[str] = []
    with _count_constructions(built):
        for _ in range(3):
            freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    assert built == []
    assert _state(hass, MAC_PHONE) is None


async def test_enabling_a_disabled_tracker_stands_it_up_at_once(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
) -> None:
    """Enabling the memoized tracker retries the stand-up without a poll.

    The registry listener stands the tracker up at once; Core's batched
    entry reload stays the backstop (RELOAD_AFTER_UPDATE_DELAY).
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        subentries_data=[router_subentry()],
        pref_disable_new_entities=True,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = _entity_id(hass, MAC_PHONE)
    assert entity_id is not None
    assert _state(hass, MAC_PHONE) is None

    built: list[str] = []
    with _count_constructions(built):
        entity_registry.async_update_entity(entity_id, disabled_by=None)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert built == [MAC_PHONE]
        state = _state(hass, MAC_PHONE)
        assert state is not None
        assert state.state == STATE_HOME


async def test_deleted_disabled_tracker_is_recreated_on_next_sighting(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Deleting the memoized tracker's record lets the next sighting recreate it.

    The memo dies with the deletion; the recreated entry's state follows
    R10's tombstone rule, covered by the deleted-tracker test above.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        subentries_data=[router_subentry()],
        pref_disable_new_entities=True,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = _entity_id(hass, MAC_PHONE)
    assert entity_id is not None
    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()

    built: list[str] = []
    with _count_constructions(built):
        freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert MAC_PHONE in built
    assert entity_registry.async_get(entity_id) is not None


async def test_renamed_disabled_tracker_memo_follows_the_rename(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A rename re-keys the memo so a later deletion still recreates the tracker.

    The registry rename event names the previous ID as old_entity_id; without
    following it the memo keeps the obsolete ID and the deletion is missed,
    blocking the R10 recreation for good.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        subentries_data=[router_subentry()],
        pref_disable_new_entities=True,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = _entity_id(hass, MAC_PHONE)
    assert entity_id is not None

    renamed = "device_tracker.renamed_phone"
    entity_registry.async_update_entity(entity_id, new_entity_id=renamed)
    await hass.async_block_till_done()
    entity_registry.async_remove(renamed)
    await hass.async_block_till_done()

    built: list[str] = []
    with _count_constructions(built):
        freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert MAC_PHONE in built


async def test_disabled_tracker_device_name_follows_the_router(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The memoized path still applies the latest hostname to the device.

    The platform add that would carry the device info is skipped while the
    tracker is disabled, so the controller refreshes the name through the
    device registry directly (R10). A newly authorized client without a
    lease forces the coordinator's immediate lease reread, and the renamed
    lease gives the phone its new stamp hostname on that poll.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        subentries_data=[router_subentry()],
        pref_disable_new_entities=True,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    connection = (dr.CONNECTION_NETWORK_MAC, MAC_PHONE)

    # The renamed lease plus a newly authorized, lease-less client forces
    # the coordinator's immediate lease reread on the next poll; the merge
    # keeps the laptop's name and the phone's stamp picks up the rename.
    mock_ubus_client.return_value.get_dnsmasq_leases.return_value = (
        parse_dnsmasq_leases(
            "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 renamed-phone *\n"
        )
    )
    mock_ubus_client.return_value.get_hostapd_clients.side_effect = None
    mock_ubus_client.return_value.get_hostapd_clients.return_value = (
        HostapdClients.from_json(
            "phy0-ap0",
            {
                "clients": {
                    MAC_PHONE: {"authorized": True},
                    MAC_GUEST: {"authorized": True},
                }
            },
        )
    )

    built: list[str] = []
    with _count_constructions(built):
        freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert MAC_PHONE not in built  # memoized: still no rebuild
    device = device_registry.async_get_device_by_connection(connection, entry.entry_id)
    assert device is not None
    assert device.name == "renamed-phone"


async def test_migrated_trackers_keep_enabled_state(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Trackers that survive the CEV 1 → CEV 2 migration keep their enabled state (R10)."""
    legacy = MockConfigEntry(
        domain=DOMAIN,
        entry_id="legacy",
        version=1,
        data=dict(MOCK_CONFIG),
        title=MOCK_HOST,
    )
    legacy.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    entity = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=legacy,
        device_id=device.id,
    )
    entity_registry.async_update_entity(
        entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert legacy.state is ConfigEntryState.LOADED
    assert legacy.version == 2
    moved = entity_registry.async_get(entity.entity_id)
    assert moved.disabled_by is er.RegistryEntryDisabler.USER


# ---------------------------------------------------------------------------
# Naming and leases (§1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dhcp_software", "expected_names"),
    [
        pytest.param(
            "dnsmasq", {MAC_PHONE: "my-phone", MAC_LAPTOP: "my-laptop"}, id="dnsmasq"
        ),
        pytest.param(
            "odhcpd", {MAC_PHONE: "my-phone", MAC_LAPTOP: "my-laptop"}, id="odhcpd"
        ),
        pytest.param("none", {MAC_PHONE: MAC_PHONE, MAC_LAPTOP: MAC_LAPTOP}, id="none"),
    ],
)
async def test_authorized_clients_tracked_per_backend(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    dhcp_software: str,
    expected_names: dict[str, str],
) -> None:
    """Authorized clients become devices named per the lease backend.

    An unauthorized client is not tracked.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={**MOCK_CONFIG, CONF_DHCP_SOFTWARE: dhcp_software},
    )

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {e.unique_id for e in entries} == {MAC_PHONE, MAC_LAPTOP}
    devices = {e.unique_id: device_registry.async_get(e.device_id) for e in entries}
    assert {mac: device.name for mac, device in devices.items()} == expected_names
    assert {mac: device.connections for mac, device in devices.items()} == {
        mac: {(dr.CONNECTION_NETWORK_MAC, dr.format_mac(mac))} for mac in expected_names
    }


@pytest.mark.parametrize(
    ("dhcp_software", "method"),
    [
        pytest.param("dnsmasq", "get_dnsmasq_leases", id="dnsmasq"),
        pytest.param("odhcpd", "get_odhcpd_ipv4_leases", id="odhcpd"),
    ],
)
async def test_missing_leases_keep_existing_device_name(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    dhcp_software: str,
    method: str,
) -> None:
    """A failed lease read names only new devices after their MAC.

    An existing device keeps its name.
    """
    getattr(mock_ubus_client.return_value, method).side_effect = UbusNoDataError(
        "no data"
    )
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={**MOCK_CONFIG, CONF_DHCP_SOFTWARE: dhcp_software},
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
        name="my-phone",
    )

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    phone = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_config_entry.entry_id
    )
    laptop = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP), mock_config_entry.entry_id
    )
    assert phone is not None
    assert phone.name == "my-phone"
    assert laptop is not None
    assert laptop.name == MAC_LAPTOP


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_lease_read_error_falls_back_to_mac_names(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Clients are named by MAC while the leases cannot be read.

    They are picked up by hostname once the read works again.
    """
    get_leases = mock_ubus_client.return_value.get_dnsmasq_leases
    get_leases.side_effect = UbusNoDataError("no data")
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    phone = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_config_entry.entry_id
    )
    laptop = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP), mock_config_entry.entry_id
    )
    assert phone is not None and phone.name == MAC_PHONE
    assert laptop is not None and laptop.name == MAC_LAPTOP
    # No hostname is known: the trackers run without the attribute.
    state = _state(hass, MAC_PHONE)
    assert state is not None and "host_name" not in state.attributes

    get_leases.side_effect = None
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get(phone.id).name == "my-phone"
    assert device_registry.async_get(laptop.id).name == "my-laptop"
    state = _state(hass, MAC_PHONE)
    assert state is not None and state.attributes["host_name"] == "my-phone"


async def test_device_renamed_when_hostname_appears(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A client without a known hostname is renamed once it has one.

    The leases are not reread once every client has a hostname.
    """
    get_leases = mock_ubus_client.return_value.get_dnsmasq_leases
    leases = get_leases.return_value
    get_leases.side_effect = UbusNoDataError("no data")
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    phone = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_config_entry.entry_id
    )
    assert phone is not None
    assert phone.name == MAC_PHONE

    get_leases.configure_mock(side_effect=None, return_value=leases)
    freezer.tick(LEASE_REREAD_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get(phone.id).name == "my-phone"

    read_count = get_leases.call_count
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert get_leases.call_count == read_count


async def test_lease_reread_throttled(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The leases are reread for new clients without a hostname, else only periodically (§1)."""
    get_leases = mock_ubus_client.return_value.get_dnsmasq_leases
    get_leases.return_value = parse_dnsmasq_leases(
        "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *\n"
        "1600000000 11:22:33:44:55:66 192.168.1.11 * *"
    )
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert get_leases.call_count == 1

    # Polls while the laptop stays unnamed do not reread: the throttle holds.
    for _ in range(3):
        freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert get_leases.call_count == 1

    # The periodic reread fires once the interval elapses.
    freezer.tick(LEASE_REREAD_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert get_leases.call_count == 2

    # A new client without a hostname triggers an immediate reread.
    mock_ubus_client.return_value.get_hostapd_clients.side_effect = (
        authorized_on_all_interfaces(MAC_PHONE, MAC_LAPTOP, MAC_GUEST)
    )
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert get_leases.call_count == 3


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_empty_lease_reread_keeps_known_hostnames(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A lease reread without a known client keeps its hostname."""
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    # A new client without a hostname triggers a reread, which is empty.
    get_leases = mock_ubus_client.return_value.get_dnsmasq_leases
    get_leases.return_value = ()
    mock_ubus_client.return_value.get_hostapd_clients.side_effect = (
        authorized_on_all_interfaces(MAC_PHONE, MAC_LAPTOP, MAC_GUEST)
    )
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert get_leases.call_count == 2
    state = _state(hass, MAC_PHONE)
    assert state is not None
    assert state.attributes["host_name"] == "my-phone"
    phone = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_config_entry.entry_id
    )
    assert phone is not None
    assert phone.name == "my-phone"


# ---------------------------------------------------------------------------
# The suppressed associated_zone option (design 8)
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_associated_zone_option_suppressed(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    zone_entities: None,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The inherited ``associated_zone`` option is retired.

    A stale option on the tracker raises no missing-zone repair and leaves the
    engine-driven state untouched (§3.2).
    """
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = _entity_id(hass, MAC_PHONE)
    assert entity_id is not None
    entity_registry.async_update_entity_options(
        entity_id,
        DEVICE_TRACKER_DOMAIN,
        {CONF_ASSOCIATED_ZONE: "zone.gone"},
    )
    await hass.async_block_till_done()

    assert not any(
        issue.translation_key == "associated_zone_missing"
        for issue in issue_registry.issues.values()
    )
    state = _state(hass, MAC_PHONE)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["in_zones"] == ["zone.home"]


# ---------------------------------------------------------------------------
# The legacy YAML platform import (§11)
# ---------------------------------------------------------------------------


async def test_setup_scanner_imports_yaml(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The legacy YAML platform imports itself into a config entry.

    The migration machinery migrates it on the same startup (§11).
    """
    assert await async_setup_component(
        hass,
        "device_tracker",
        {
            "device_tracker": [
                {
                    "platform": DOMAIN,
                    CONF_HOST: MOCK_HOST,
                    CONF_USERNAME: "root",
                    CONF_PASSWORD: "password",
                }
            ]
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.source == SOURCE_IMPORT
    # The import creates a CEV 1 entry; the same-startup migration converts
    # it into the zone entry.
    assert entry.version == 2
    assert entry.data == {CONF_ZONE: "zone.home"}
    subentry = next(iter(entry.subentries.values()))
    assert subentry.data[CONF_HOST] == MOCK_HOST
    # The deprecation notice for the YAML platform is raised.
    assert (
        issue_registry.async_get_issue("homeassistant", f"deprecated_yaml_{DOMAIN}")
        is not None
    )


async def test_setup_scanner_creates_issue_on_cannot_connect(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A YAML import that cannot log in raises the import repair.

    It creates no entry.
    """
    mock_ubus_client.return_value.login.side_effect = UbusConnectionError("boom")

    assert await async_setup_component(
        hass,
        "device_tracker",
        {
            "device_tracker": [
                {
                    "platform": DOMAIN,
                    CONF_HOST: MOCK_HOST,
                    CONF_USERNAME: "root",
                    CONF_PASSWORD: "password",
                }
            ]
        },
    )
    await hass.async_block_till_done()

    assert not hass.config_entries.async_entries(DOMAIN)
    issue = issue_registry.async_get_issue(DOMAIN, "yaml_import_cannot_connect")
    assert issue is not None
    assert issue.translation_placeholders == {"host": MOCK_HOST}
