"""Tests for the OpenWrt (ubus) device tracker."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
import threading
from types import CoroutineType, MappingProxyType
from typing import Any
from unittest.mock import MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.device_tracker.const import (
    CONF_CONSIDER_HOME,
    DEFAULT_CONSIDER_HOME,
)
from homeassistant.components.ubus import async_unload_entry
from homeassistant.components.ubus.const import (
    DATA_UBUS,
    DOMAIN,
    HUB_TITLE,
    SIGNAL_CLIENTS_UPDATED,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.components.ubus.coordinator import (
    LAST_SEEN_BY_RETENTION_MULTIPLIER,
    LEASE_REREAD_INTERVAL,
    InvalidCredentialsError,
    UbusDataUpdateCoordinator,
)
from homeassistant.components.ubus.device_tracker import UbusScannerEntity
from homeassistant.components.ubus.hub import HubLifecycleManager, _async_reparent
from homeassistant.components.ubus.poll_queue import poll_queue
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    ConfigEntries,
    ConfigEntry,
    ConfigEntryDisabler,
    ConfigEntryError,
    ConfigEntryState,
    ConfigSubentry,
    UnknownEntry,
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
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    event,
    issue_registry as ir,
    label_registry as lr,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    MAC_GUEST,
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


async def _wait_for_tracker_change(hass: HomeAssistant, entity_id: str) -> None:
    """Block until the tracker's state changes, i.e. the tick has finished."""
    state_changed = asyncio.Event()

    @callback
    def _state_changed(_event: Event[EventStateChangedData]) -> None:
        state_changed.set()

    unsub = event.async_track_state_change_event(hass, entity_id, _state_changed)
    try:
        await asyncio.wait_for(state_changed.wait(), timeout=10)
    finally:
        unsub()


async def _yield_until(condition: Callable[[], bool], description: str) -> None:
    """Yield to the loop until the condition holds, failing fast if not."""
    for _ in range(1000):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError(description)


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
async def test_only_authorized_clients_are_tracked(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    expected_names: dict[str, str],
) -> None:
    """Test that authorized clients become entities and names resolve per backend."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    assert {e.unique_id for e in entries} == {MAC_PHONE, MAC_LAPTOP}
    assert MAC_GUEST not in {e.unique_id for e in entries}
    assert {e.original_name for e in entries} == {None}
    devices = {e.unique_id: device_registry.async_get(e.device_id) for e in entries}
    assert {mac: device.name for mac, device in devices.items()} == expected_names
    assert {mac: device.connections for mac, device in devices.items()} == {
        mac: {(dr.CONNECTION_NETWORK_MAC, dr.format_mac(mac))} for mac in expected_names
    }


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_client_present_when_authorized_on_one_interface(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a client appears to be "home" when authorized on at least one interface."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_source_attribute_is_reporting_host(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the source attribute identifies the router the device is connected to."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    for mac in (MAC_PHONE, MAC_LAPTOP):
        entity_id = entity_registry.async_get_entity_id(
            DEVICE_TRACKER_DOMAIN, DOMAIN, mac
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.attributes["source"] == MOCK_HOST

    mock_ubus.return_value.get_hostapd_clients.side_effect = lambda interface: {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    laptop = hass.states.get(
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP)
    )
    assert laptop is not None
    # The laptop's last stamp is still within CONSIDER_HOME, so it stays
    # home.
    assert laptop.state == STATE_HOME
    assert laptop.attributes["source"] == MOCK_HOST

    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    laptop = hass.states.get(
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP)
    )
    assert laptop is not None
    # Once the stamps age out, no router reports the device, so the source
    # attribute is dropped.
    assert laptop.state == STATE_NOT_HOME
    assert "source" not in laptop.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_single_tracker_for_multiple_routers(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client roaming between routers keeps a single tracker.

    Multi-AP roaming must not create a duplicate tracker per router; the
    source attribute follows the router which currently sees the client.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    phone_leases = {"data": "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *"}
    ubus[MOCK_HOST].file_read.return_value = phone_leases
    ubus[MOCK_HOST_B].file_read.return_value = phone_leases
    # The device is connected to router A.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST
    assert state.attributes["host_name"] == "my-phone"
    # One tracker for the MAC, with its device registered to the hub.
    trackers = [
        entry
        for entry in entity_registry.entities.values()
        if entry.domain == DEVICE_TRACKER_DOMAIN and entry.platform == DOMAIN
    ]
    assert len(trackers) == 1
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), two_router_hub.entry_id
    )

    # The device moves to router B; the same tracker is sourced from B.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B

    # The device disconnects from every router, but the tracker stays
    # home while the stamps are recent.
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B

    # Once the stamps age out of CONSIDER_HOME, the tracker leaves.
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_mac_address_case_normalized_across_routers(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test routers reporting the same MAC in different case share one tracker.

    MAC addresses are normalized to lowercase at the source, so however
    a router spells the address, the client gets one tracker under its
    normalized form.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # Router A reports the MAC uppercase, router B lowercase.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE.upper(): {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # One tracker for the client, under its normalized MAC.
    trackers = [
        entry
        for entry in entity_registry.entities.values()
        if entry.domain == DEVICE_TRACKER_DOMAIN and entry.platform == DOMAIN
    ]
    assert len(trackers) == 1
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert (
        entity_registry.async_get_entity_id(
            DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE.upper()
        )
        is None
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_uppercase_unique_id_migrated_to_lowercase(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a tracker created before MAC normalization keeps its entity id.

    A router which reported the MAC in another case created the tracker
    under that raw unique id; it is re-pointed to the normalized form on
    setup, so the entity and its customizations are reused.
    """
    _mock, _ = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)

    # The tracker and device were created before MACs were normalized, so
    # they carry the router's raw case.
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE.upper())},
    )
    entity_entry = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
        device_id=device.id,
    )
    entity_id = entity_entry.entity_id

    router = _mock(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The tracker was reused with its entity id, now under the normalized
    # unique id.
    assert entity_registry.async_get(entity_id) is not None
    assert entity_registry.async_get(entity_id).unique_id == MAC_PHONE
    assert (
        entity_registry.async_get_entity_id(
            DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE.upper()
        )
        is None
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_duplicate_mac_case_trackers_merged(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the established tracker wins when both MAC cases are registered.

    If a tracker exists in both the raw case and the normalized form, the
    established one keeps its entity id and gains the normalized unique id,
    and the duplicate is removed.
    """
    _mock, _ = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE.upper())},
    )
    raw_entry = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
        device_id=device.id,
    )
    raw_id = raw_entry.entity_id
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=entry,
        device_id=device.id,
    )

    router = _mock(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The established tracker kept its entity id and gained the normalized
    # unique id; the duplicate is gone.
    assert entity_registry.async_get(raw_id) is not None
    assert entity_registry.async_get(raw_id).unique_id == MAC_PHONE
    trackers = [
        registry_entry
        for registry_entry in entity_registry.entities.values()
        if registry_entry.domain == DEVICE_TRACKER_DOMAIN
        and registry_entry.platform == DOMAIN
    ]
    assert len(trackers) == 1
    state = hass.states.get(raw_id)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_enabled_tracker_wins_over_disabled_duplicate(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an enabled tracker wins over a disabled duplicate of the other case.

    The established, enabled tracker keeps its entity id and settings,
    while the disabled duplicate created in the other MAC case is removed.
    """
    _mock, _ = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)

    # The established tracker exists under the normalized unique id and is
    # enabled with a user-provided name.
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    established = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=entry,
        device_id=device.id,
        disabled_by=None,
    )
    entity_registry.async_update_entity(established.entity_id, name="Phone")
    # A duplicate in the raw case was created later and is disabled.
    duplicate = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
        device_id=device.id,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )

    router = _mock(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The enabled tracker kept its entity id and settings; the disabled
    # duplicate is gone.
    assert entity_registry.async_get(established.entity_id) is not None
    assert entity_registry.async_get(established.entity_id).disabled_by is None
    assert entity_registry.async_get(established.entity_id).name == "Phone"
    assert entity_registry.async_get(duplicate.entity_id) is None

    state = hass.states.get(established.entity_id)
    assert state is not None
    assert state.state == STATE_HOME


async def test_unique_id_normalization_defers_when_other_entry_owns_the_id(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a raw-case tracker is not renamed or rediscovered while another entry owns the id.

    A failed migration or a newer-schema entry may hold the normalized
    unique id; the registry would raise on the rename and abort the
    whole platform, so the tracker keeps its raw-case id then, and a
    live sighting must not re-assign the other entry's tracker.
    """
    _mock, _ = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)
    # A newer-schema entry which the consolidation leaves in place.
    other = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        version=3,
        entry_id="00000000000000000000000000B",
    )
    other.add_to_hass(hass)
    # The other entry already owns the normalized unique id; this
    # entry's tracker was created before MACs were normalized.
    other_tracker = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=other,
    )
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE.upper())},
    )
    raw_entry = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
        device_id=device.id,
    )

    router = _mock(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
    router.get_hostapd_clients.return_value = {"clients": {}}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The rename was deferred: the tracker keeps the raw-case unique id
    # and its platform loaded, while the other entry's tracker is
    # untouched. The state proves the platform completed; a failed
    # rename aborts it and leaves no tracker state behind.
    assert entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get(raw_entry.entity_id) is not None
    assert entity_registry.async_get(raw_entry.entity_id).unique_id == MAC_PHONE.upper()
    assert entity_registry.async_get(other_tracker.entity_id) is not None
    assert hass.states.get(raw_entry.entity_id) is not None

    # A live sighting must not create or re-assign the entity the other
    # entry owns; this entry's tracker still reports the client.
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        entity_registry.async_get(other_tracker.entity_id).config_entry_id
        == other.entry_id
    )
    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE)
        == other_tracker.entity_id
    )
    state = hass.states.get(raw_entry.entity_id)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_removed_tracker_rediscovered_after_unique_id_normalized(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a raw-case tracker is rediscovered after its unique id is normalized.

    The deferred rename leaves the tracker under the router's raw-case
    unique id while its removal tombstone is keyed by the normalized
    one; an exact-case lookup misses the tombstone, the raw-case MAC
    stands in the tracked set, and the rediscovery under the same
    entity id is suppressed.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)
    # An entry which the consolidation leaves in place, owning the
    # normalized unique id and deferring this entry's rename.
    other = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        version=3,
        entry_id="00000000000000000000000000B",
    )
    other.add_to_hass(hass)
    other_tracker = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=other,
    )
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE.upper())},
    )
    raw_entry = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
        device_id=device.id,
    )

    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The rename was deferred: the tracker keeps its raw-case unique id.
    assert entity_registry.async_get(raw_entry.entity_id).unique_id == MAC_PHONE.upper()
    assert hass.states.get(raw_entry.entity_id).state == STATE_HOME

    # The deferring entry's tracker is removed, releasing the normalized
    # unique id.
    entity_registry.async_remove(other_tracker.entity_id)
    await hass.async_block_till_done()

    # The rename the normalizer performs on a later merge, standing in
    # for it here: the entity is re-pointed to the lowercase unique id
    # while the tracked set still holds the raw case.
    entity_registry.async_update_entity(raw_entry.entity_id, new_unique_id=MAC_PHONE)

    # The removal now leaves a lowercase tombstone; the rediscovery must
    # still run and reuse the entity id.
    entity_registry.async_remove(raw_entry.entity_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE)
        == raw_entry.entity_id
    )
    assert hass.states.get(raw_entry.entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_migration_device_merge_removes_duplicate_tracker(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a merged legacy device and its duplicate tracker are removed.

    The migration reparents the legacy entry's raw-case tracker to the
    hub, which already holds the normalized tracker for the same
    client; the deduplication then removes the duplicate with its
    device merged into the established one.
    """
    _mock, ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    hub.add_to_hass(hass)
    # A legacy entry tracking the same client, with its own device and a
    # raw-case tracker which survives the migration unload.
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    hub_device = device_registry.async_get_or_create(
        config_entry_id=hub.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    device_registry.async_update_device(hub_device.id, name_by_user="Phone")
    established = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=hub,
        device_id=hub_device.id,
    )
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    legacy_tracker = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=legacy,
        device_id=legacy_device.id,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The legacy device was merged into the established one and the
    # duplicate tracker was removed with it; the survivor keeps
    # tracking the client as the entry's only tracker.
    assert hub.state is ConfigEntryState.LOADED
    assert device_registry.async_get(legacy_device.id) is None
    assert entity_registry.async_get(legacy_tracker.entity_id) is None
    assert hass.states.get(established.entity_id).state == STATE_HOME
    trackers = [
        registry_entry
        for registry_entry in entity_registry.entities.values()
        if registry_entry.domain == DEVICE_TRACKER_DOMAIN
        and registry_entry.platform == DOMAIN
    ]
    assert len(trackers) == 1
    assert {tracker.config_entry_id for tracker in trackers} == {hub.entry_id}


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_raw_case_tracker_uses_normalized_mac(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the presence lookup normalizes a raw-case tracker's MAC.

    While MAC normalization is deferred, the tracker keeps its raw-case
    unique id; it is unavailable while no router monitors the client,
    and not home once a healthy router answers without it.
    """
    _mock, _ = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)
    # A newer-schema entry which the consolidation leaves in place owns
    # the normalized unique id, so this entry's tracker keeps its raw
    # case.
    other = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        version=3,
        entry_id="00000000000000000000000000B",
    )
    other.add_to_hass(hass)
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=other,
    )
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE.upper())},
    )
    raw_entry = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
        device_id=device.id,
    )

    router = _mock(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(raw_entry.entity_id).state == STATE_HOME

    # Removing the only router leaves no monitor for the client.
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(raw_entry.entity_id).state == STATE_UNAVAILABLE

    # A healthy replacement router sees no clients; its complete view
    # establishes the phone's absence.
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(MOCK_HOST_CONFIG_B),
            subentry_type=SUBENTRY_TYPE_ROUTER,
            title=MOCK_HOST_B,
            unique_id=MOCK_HOST_B,
        ),
    )
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(raw_entry.entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_derived_disabled_tracker_wins_over_disabled_duplicate(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker disabled only by its entry wins over a disabled duplicate.

    A tracker the user enabled carries the disabled state of its
    temporarily disabled config entry; the migration must not delete it in
    favor of an older integration-disabled duplicate.
    """
    _mock, _ = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )

    # The older duplicate was created by the previous implementation under
    # the raw-case unique id and is disabled by default.
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE.upper())},
    )
    duplicate = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
        device_id=device.id,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )
    freezer.tick(timedelta(hours=1))
    # The user enabled the normalized tracker while the entry is disabled,
    # so it carries the entry's disabled state until the entry is re-enabled.
    established = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=entry,
        device_id=device.id,
        disabled_by=None,
    )
    assert established.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY

    router = _mock(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    # Re-enabling the entry sets it up and clears the derived disabled
    # state.
    assert await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The user-enabled tracker survived; the older disabled duplicate is
    # gone.
    assert entity_registry.async_get(duplicate.entity_id) is None
    assert entity_registry.async_get(established.entity_id) is not None
    assert entity_registry.async_get(established.entity_id).disabled_by is None

    state = hass.states.get(established.entity_id)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_duplicate_device_merged_into_survivors_device(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device left behind by a duplicate tracker is kept on the survivor.

    If the duplicate's device carries the client's name, area and
    automation references, the survivor must be re-attached to it instead
    of a fresh device.
    """
    _mock, _ = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)

    # The established tracker was created before MACs were normalized,
    # without a device.
    survivor = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
    )
    freezer.tick(timedelta(hours=1))
    # The duplicate and its device were created under the normalized case.
    duplicate_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
        name="Phone",
    )
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=entry,
        device_id=duplicate_device.id,
    )

    router = _mock(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The duplicate tracker is gone; the survivor kept its entity id and
    # gained the duplicate's device.
    assert entity_registry.async_get(survivor.entity_id) is not None
    assert entity_registry.async_get(survivor.entity_id).unique_id == MAC_PHONE
    assert (
        entity_registry.async_get(survivor.entity_id).device_id == duplicate_device.id
    )
    assert device_registry.async_get(duplicate_device.id).name == "Phone"

    state = hass.states.get(survivor.entity_id)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_merge_preserves_disabled_entity_on_duplicate_device(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a disabled tracker on the duplicate device survives the merge.

    A duplicate device can host other trackers, for example left behind by
    a previously shared device; the unique id migration must not delete
    their registry entries, so the disabled ones keep their settings.
    """
    _mock, _ = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)

    survivor = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
    )
    freezer.tick(timedelta(hours=1))
    duplicate_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
        name="Phone",
    )
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=entry,
        device_id=duplicate_device.id,
    )
    # The duplicate device also hosts a tracker for another client,
    # which the user disabled.
    disabled = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_LAPTOP,
        config_entry=entry,
        device_id=duplicate_device.id,
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    router = _mock(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The duplicate tracker is gone; the survivor kept its entity id and
    # gained the duplicate's device.
    assert entity_registry.async_get(disabled.entity_id) is not None
    assert (
        entity_registry.async_get(disabled.entity_id).disabled_by
        is er.RegistryEntryDisabler.USER
    )
    assert (
        entity_registry.async_get(survivor.entity_id).device_id == duplicate_device.id
    )
    assert device_registry.async_get(duplicate_device.id).name == "Phone"

    state = hass.states.get(survivor.entity_id)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_merge_moves_duplicate_device_entities_to_survivor_device(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a duplicate device's disabled entities move to the survivor's device.

    The duplicate device is identified without the MAC connection, so it
    does not collapse into the survivor's; the migration deletes it, and
    the disabled entities it still holds move along to the survivor's
    device.
    """
    _mock, _ = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)

    # The established tracker was created before MACs were normalized,
    # on the device which also identifies the laptop.
    survivor_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={
            (dr.CONNECTION_NETWORK_MAC, MAC_PHONE),
            (dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP),
        },
    )
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
        device_id=survivor_device.id,
    )
    freezer.tick(timedelta(hours=1))
    # The duplicate's device is identified without the MAC connection,
    # so it does not collapse into the survivor's.
    duplicate_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, MAC_PHONE)},
    )
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=entry,
        device_id=duplicate_device.id,
    )
    # The duplicate device also hosts the laptop's tracker,
    # which the user disabled.
    disabled = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_LAPTOP,
        config_entry=entry,
        device_id=duplicate_device.id,
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    router = _mock(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The duplicate tracker and its device are gone; the survivor kept
    # its device, and the disabled tracker moved over to it.
    assert device_registry.async_get(survivor_device.id) is not None
    assert device_registry.async_get(duplicate_device.id) is None
    assert entity_registry.async_get(disabled.entity_id) is not None
    assert entity_registry.async_get(disabled.entity_id).disabled_by is (
        er.RegistryEntryDisabler.USER
    )
    assert entity_registry.async_get(disabled.entity_id).device_id == (
        survivor_device.id
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_source_attribute_loses_removed_reporter(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the tracker's state drops with the reporting subentry.

    The removal reconciles and republishes the presence before it
    signals the trackers, so the state no longer stands on the
    removed router's stamp: the remaining router's complete view
    reports the client not home right away, with no source attribute.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["source"] == MOCK_HOST_B

    subentry_b = next(
        sub for sub in entry.subentries.values() if sub.unique_id == MOCK_HOST_B
    )
    hass.config_entries.async_remove_subentry(entry, subentry_b.subentry_id)
    # The removal republishes the reconciled presence right away, so
    # the state is off the removed router's stamp before the
    # removal's refresh runs.
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes

    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_roaming_device_stays_on_single_tracker(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device seen by both routers while roaming stays connected.

    During a handover the old and the new AP report the same client for a
    while; when the old AP drops it, only the new AP's stamp keeps the
    tracker connected.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    leases = {"data": "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *"}
    ubus[MOCK_HOST].file_read.return_value = leases
    ubus[MOCK_HOST_B].file_read.return_value = leases
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # The device is seen by both routers while it roams.
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    # Whoever refreshed last is the reported source while both see the device.
    assert state.attributes["source"] in (MOCK_HOST, MOCK_HOST_B)

    # Router A loses the device; router B keeps reporting it.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_hostname_retained_when_router_has_no_lease(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the hostname survives roaming to a router without a lease.

    A router without a DHCP lease stamps no hostname; the hostname the
    client was last known by on another router is retained instead of
    dropping the host_name attribute.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # Router A knows the phone's hostname from its DHCP leases; router B
    # has no leases at all.
    ubus[MOCK_HOST].file_read.return_value = {
        "data": "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *"
    }
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["source"] == MOCK_HOST
    assert state.attributes["host_name"] == "my-phone"

    # The phone roams to router B, which has no lease for it.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B
    assert state.attributes["host_name"] == "my-phone"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_hostname_dropped_when_lease_cache_resets(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a same-host reconfigure starts the host's view clean.

    The reconfigure rebuilds the host with a clean lease state, and the
    old host's view does not stand for the new one: a fresh read which
    knows no lease stamps the client without a hostname, so the
    host_name attribute is gone until a lease relearns the name.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].file_read.return_value = {
        "data": "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *"
    }
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["host_name"] == "my-phone"

    # The reconfigure of the same host drops the lease cache and the
    # host's view, and the fresh read knows no lease for the phone.
    ubus[MOCK_HOST].file_read.return_value = {"data": ""}
    subentry = next(iter(entry.subentries.values()))
    data = dict(subentry.data)
    data[CONF_PASSWORD] = "new-password"
    hass.config_entries.async_update_subentry(entry, subentry, data=data)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert "host_name" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_dropped_client_goes_not_home_after_consider_home(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a dropped client stays home while its last stamp is recent.

    The dropping router keeps polling after the client drops, but its
    polls do not extend the client's last stamp.
    """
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

    mock_ubus.return_value.get_hostapd_clients.side_effect = lambda interface: {
        "clients": {}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME

    # Once the stamp ages out of CONSIDER_HOME, the client is not home,
    # though the router is still reachable.
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sightings_older_than_consider_home_are_pruned(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client's sightings are pruned once they leave the window.

    The pruning changes no state — the tracker moves not home when the
    stamp ages out and home again on a fresh sighting — it only keeps
    the retained sightings, and with them the per-tick presence scans,
    bounded.
    """
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    coordinator: UbusDataUpdateCoordinator = mock_config_entry.runtime_data

    # The client leaves the router; its stamp still stands, within the
    # window, so it is retained.
    mock_ubus.return_value.get_hostapd_clients.side_effect = lambda interface: {
        "clients": {}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_HOME
    assert MAC_PHONE in coordinator.data

    # Once the stamp leaves the window, it is pruned with it.
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME
    assert MAC_PHONE not in coordinator.data

    # A fresh sighting grounds the client again.
    mock_ubus.return_value.get_hostapd_clients.side_effect = lambda interface: {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_slow_router_does_not_stretch_sighting_times(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test each router's stamps carry its poll's own observation time.

    The slow router is the first subentry, so its stamps would win the
    source by order alone; the observation times must decide instead.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        two_router_hub, options={CONF_CONSIDER_HOME: 5}
    )
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {
            MAC_PHONE: {"authorized": True},
            MAC_LAPTOP: {"authorized": True},
        }
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Start the next tick and hold both routers in flight.
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        # The fast router settles first; the clock has advanced since the
        # tick started, fixing its observation time.
        freezer.tick(timedelta(seconds=10))
        await held.settle(MOCK_HOST_B)
        # The slow router's late answer settles with the tick completing;
        # it must not stretch the sighting times the fast router recorded.
        freezer.tick(timedelta(seconds=10))
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)

    phone_entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone_entity_id is not None
    state = hass.states.get(phone_entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    # The newest observation reports the source, not the subentry order.
    assert state.attributes["source"] == MOCK_HOST
    # The laptop was last seen by the fast router only; the slow router's
    # late answer must not stretch its consider_home window. The fast
    # router's own last answer is also older than the 5 s window by
    # now, so its evidence lapsed and the client is unavailable, not
    # away: an unqueried router establishes no absence.
    laptop_entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop_entity_id is not None
    state = hass.states.get(laptop_entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # The next tick polls both routers fresh.  Their polls are held on
    # separate settles, so the settlements are sequenced by the clock and
    # the fast router's sighting is unambiguously newer than the slow
    # router's; the observation time must decide the source.
    coordinator: UbusDataUpdateCoordinator = two_router_hub.runtime_data
    subentry_a = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )
    stale = coordinator.data[MAC_PHONE][subentry_a.subentry_id].last_seen
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST)
        # The slow router's sighting is stamped before the clock advances
        # to the fast router's newer one.
        freezer.tick(timedelta(seconds=1))
        await held.settle(MOCK_HOST_B)
        # The tick publishes once at its end, with each router's own
        # observation time.
        await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.data[MAC_PHONE][subentry_a.subentry_id].last_seen != stale

    state = hass.states.get(phone_entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B
    state = hass.states.get(laptop_entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    # One poll per router per tick; a second concurrent poll would have
    # called the mocks again.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_options_update_signals_published_presence_mid_tick(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an options update mid-tick signals the published presence.

    The removal republishes the reconciled presence right away, so the
    options update which signals in between sees no stamp of the
    removed router's; the client stands not home while the
    replacement tick polls, and its end publication leaves it there.
    """
    _mock, ubus = mock_ubus_by_host
    entry = two_router_hub
    entry.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    with HeldPolls(ubus, hass) as held:
        # The removal republishes the reconciled presence right away,
        # while its replacement tick starts polling.
        hass.config_entries.async_remove_subentry(entry, subentry_b.subentry_id)
        await held.await_started(MOCK_HOST)
        assert hass.states.get(entity_id).state == STATE_NOT_HOME

        # The options update signals on the already-reconciled
        # presence, so the laptop stands not home.
        hass.config_entries.async_update_entry(
            entry, options={CONF_CONSIDER_HOME: 3600}
        )
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_NOT_HOME
        assert "source" not in state.attributes

        # The replacement tick settles with the empty view; the
        # removal's refresh is its only poll of the router.
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert held.submission_count(MOCK_HOST) == 1
        assert hass.states.get(entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_options_update_signals_shortened_window_mid_tick(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a shortened keep-home window applies while a refresh is pending.

    A reconfigured router's follow-up refresh skips its poll while
    the tick's poll is in flight, so an options change which lands
    in between must signal on its own, as the coordinator reads the
    window live: under the shortened window the sighting is already
    expired.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        options={CONF_CONSIDER_HOME: 60},
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # Start the next tick and hold the router in flight.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}

    with HeldPolls(ubus, hass) as held:
        # The tick's poll is held in flight.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        # The sighting still stands within the old window.
        assert hass.states.get(entity_id).state == STATE_HOME

        # The reconfigure schedules a follow-up whose tick skips the
        # host as in flight; the options change needs no poll, so its
        # signal applies the shortened window right away, and the
        # sighting is already outside it. The router's own last answer
        # is outside the shortened window too, so its evidence lapsed:
        # the client is unavailable, not away.
        subentry = next(iter(entry.subentries.values()))
        hass.config_entries.async_update_subentry(entry, subentry, title="reconfigured")
        hass.config_entries.async_update_entry(entry, options={CONF_CONSIDER_HOME: 5})
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE
        # The tick's poll settles under the stale signature the
        # reconfigure left it with, so it is discarded; the pruned
        # retained view keeps the client away.
        await held.settle(MOCK_HOST)
        # The next tick re-polls under the reconfigured settings, and
        # its empty view stands for the host.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3
    assert hass.states.get(entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_options_update_recomputes_presence_for_the_new_window(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an options change recomputes the presence against the new window.

    The retention scales with the window, so shortening it can lapse a
    reporter record which still stood; the trackers must fall back to
    the fleet's completeness at once, instead of standing on the
    presence the old window published.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
        options={CONF_CONSIDER_HOME: 3600},
    )
    entry.add_to_hass(hass)
    # Router B is down from the start; the phone stands on router A
    # only, so its absence is established against A alone.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The client leaves the router's table, and a reconfigure's
    # follow-up re-polls it, so the router's evidence stands into the
    # stamp's expiry rather than latching.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=60))
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(entry, subentry, title="reconfigured")
    await hass.async_block_till_done(wait_background_tasks=True)

    # The stamp leaves the keep-home window: the reporter record
    # stands the phone away under the window's long retention.
    freezer.tick(timedelta(seconds=3570))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME

    # The window shortens below the record's age: the retention
    # shortens with it, the record lapses, and the phone falls back
    # to the fleet's completeness, which the downed router withholds.
    hass.config_entries.async_update_entry(entry, options={CONF_CONSIDER_HOME: 60})
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_subentry_removal_keeps_remaining_stamps(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing a router stops it from reporting its clients.

    The remaining router's last stamp keeps the tracker home until it
    ages out, while the entry itself stays loaded.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The device moves to router B.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["source"] == MOCK_HOST_B

    # Removing router B stops it from reporting the device, but the
    # tracker stays home while router A's last stamp is recent.
    subentry_b = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    hass.config_entries.async_remove_subentry(two_router_hub, subentry_b.subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # Once the stamp ages out, the remaining healthy router's complete
    # view establishes the device's absence.
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_late_refresh_after_subentry_removal_is_ignored(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a refresh in flight during a subentry removal doesn't stamp its clients."""
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B

    with HeldPolls(ubus, hass) as held:
        # Router B's next poll is held in flight.
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST_B)
        # Wait for router B's poll to be in flight, then remove its subentry.
        subentry_b = next(
            subentry
            for subentry in two_router_hub.subentries.values()
            if subentry.data[CONF_HOST] == MOCK_HOST_B
        )
        hass.config_entries.async_remove_subentry(
            two_router_hub, subentry_b.subentry_id
        )
        # The in-flight tick settles: A's result applies, and B's
        # late result is discarded against the removal.
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_B)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The in-flight refresh finishes after the removal; its result for
    # the removed router is ignored, so the remaining healthy router's
    # complete view establishes the client's absence.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_subentry_removal_prunes_stamps_while_poll_in_flight(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removed router's stamps go at the removal, mid-tick.

    The removal reconciles and publishes the presence right away, so
    the client whose only sighting stood on the removed router is
    reported not home on the remaining router's complete view before
    the in-flight tick ends, and the blocked poll's late result must
    not restore its stamps.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B

    with HeldPolls(ubus, hass) as held:
        # Router B's next poll is held in flight.
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST_B)
        subentry_b = next(
            subentry
            for subentry in two_router_hub.subentries.values()
            if subentry.data[CONF_HOST] == MOCK_HOST_B
        )
        hass.config_entries.async_remove_subentry(
            two_router_hub, subentry_b.subentry_id
        )
        # The removal reconciles and publishes right away, so the
        # stamps are gone before the tick settles.
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_NOT_HOME
        assert "source" not in state.attributes

        # The in-flight tick settles: A's result applies, and B's
        # late result is discarded against the removal.
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_B)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The tick's publication drops the removed router's stamps, and its
    # late poll result must not restore them, so the remaining healthy
    # router's complete view establishes the absence.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("seen_on"),
    [
        pytest.param([MOCK_HOST, MOCK_HOST_B], id="seen_on_both_routers"),
        pytest.param([MOCK_HOST_B], id="seen_only_on_removed_router"),
    ],
)
async def test_removed_router_stamps_pruned_when_all_routers_fail(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    seen_on: list[str],
) -> None:
    """Test removing a router prunes its stamps even when all polls fail.

    A failed tick keeps the routers' old stamps, but the removed
    router's stamps must go with it, or its client would stay home on
    the stamps of a router which is no longer monitored.
    """
    _mock, ubus = mock_ubus_by_host
    for host in seen_on:
        ubus[host].get_hostapd_clients.return_value = {
            "clients": {MAC_PHONE: {"authorized": True}}
        }
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME

    # Let router A's next poll fail and remove router B, so the tick is
    # an all-routers failure.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError
    subentry_b = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    hass.config_entries.async_remove_subentry(two_router_hub, subentry_b.subentry_id)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Router A failed, so the phone's absence cannot be verified; the
    # removed router's stamps must not keep it home.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_slow_router_answer_publishes_without_a_repoll(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a slow router's answer publishes without a re-poll.

    The keep-home window is 5 s, so the client's stamp leaves it
    while the router's poll is held in flight: the router's last
    answer is older than the window too, so its evidence lapsed and
    the pruned view grounds the client unavailable rather than away,
    until the answer settles and publishes the fresh stamp without
    any re-poll. The refreshes are 31 s apart, as the refresh timers
    are staggered up to half a second past the 30 s interval and
    must always be due.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_CONSIDER_HOME: 5}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 1
    # The setup poll runs in the background: let it settle so the
    # tick's poll is the only one in flight.
    await _yield_until(
        lambda: poll_queue(hass).async_pending_poll(MOCK_HOST) is None,
        "the setup poll settled",
    )

    with HeldPolls(ubus, hass) as held:
        # The tick's poll is held, and the stamp leaves the 5 s
        # window while it is in flight: the router's last answer is
        # older than the window too, so its evidence lapsed and the
        # pruned view grounds the client unavailable rather than
        # away, until the poll settles.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
        assert held.submission_count(MOCK_HOST) == 1
        # The held poll settles with a fresh stamp, which its settle
        # publishes right away.
        await held.settle(MOCK_HOST)
        await _yield_until(
            lambda: hass.states.get(entity_id).state == STATE_HOME,
            "the settle published the fresh sighting",
        )

    # One poll ran at setup, and the tick's poll settled into the
    # standing view, so no re-poll was needed.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_responsive_router_result_publishes_without_waiting_for_the_slow_router(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a responsive router's result publishes without waiting for the slow router.

    The refresh publishes as each router settles: the responsive
    router's fresh sighting reaches the trackers at its own settle,
    while the slow router's answer is still in flight, and is
    published once more, reconciled and pruned, when the slow
    router settles as well.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = two_router_hub.runtime_data
    subentry_a = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop is not None
    assert hass.states.get(laptop).attributes["source"] == MOCK_HOST

    # One router's next poll is held; the other sees the client again.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }

    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        # The responsive router settles first, and its settle
        # publishes the fresh sighting while the held router's
        # answer is still in flight.
        await held.settle(MOCK_HOST_B)
        await _yield_until(
            lambda: hass.states.get(laptop).attributes.get("source") == MOCK_HOST_B,
            "the responsive router's settle did not publish the fresh sighting",
        )
        state = hass.states.get(laptop)
        assert state is not None
        assert state.state == STATE_HOME
        assert state.attributes["source"] == MOCK_HOST_B
        # The held router settles; the settle publishes once more,
        # reconciled and pruned, with the responsive router's fresh
        # sighting.
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)
        state = hass.states.get(laptop)
        assert state is not None
        assert state.state == STATE_HOME
        assert state.attributes["source"] == MOCK_HOST_B
        assert coordinator._routers[subentry_a.subentry_id].healthy


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_router_beyond_the_poll_cap_is_skipped_at_debug_level(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a router beyond the poll cap is skipped, logged at debug.

    The cap bounds the polls running in the shared executor, so a
    router beyond it is not polled on the tick. The skip is deferred
    by the cap, not failed — the settle whose poll freed the slot
    drains it at once, so every router is polled on every tick — and
    a healthy large setup hits the cap routinely, so the skip is
    logged at debug: traceable, but not a warning.
    """
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.ubus.poll_queue")
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    # Cap the polls at two, so the trailing router stands beyond the
    # cap on every tick.
    monkeypatch.setattr(
        "homeassistant.components.ubus.poll_queue.MAX_CONCURRENT_POLLS", 2
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The setup's tick polled A and B under the cap and skipped C at
    # debug naming the host and the cap; the settle that freed the
    # slot drained C, so the skip stood no router unpolled for the
    # interval.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 1
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 1
    assert any(
        r.levelname == "DEBUG" and "Skipping poll of 192.168.1.3" in r.getMessage()
        for r in caplog.records
    )

    with HeldPolls(ubus, hass) as held:
        # The tick polls A and B under the cap and skips C again at
        # debug; the cap holds the two polls in flight.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        assert held.submission_count(MOCK_HOST_C) == 0
        assert poll_queue(hass).concurrency == 2
        # A's settle frees the cap, and the drain polls C in the
        # freed slot: no tick stands between the skip and the poll.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST_B)
        await held.settle(MOCK_HOST_C)
        # The settled polls free the cap.
        assert poll_queue(hass).concurrency == 0

    # Every router was polled on the tick: the cap skipped C, the
    # trailing router, and the drain polled it in the slot A's settle
    # freed; B, standing ahead of the cap in the submit order, was
    # never skipped.
    assert "Skipping poll of 192.168.1.2" not in caplog.text
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 2


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_a_settle_drains_one_deferred_router_at_a_time(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test each settle drains one deferred router, without a tick.

    The tick defers every router the cap turns down, and each settle
    spends its freed slot on one of them — the oldest-unserved — so
    a fleet wider than the cap chains its skips into the settles:
    the tick polls one router, and every settle polls the next,
    instead of the deferred routers standing unpolled for a tick.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {"clients": {}}
    # Cap the polls at one, so the tick polls a single router and
    # defers the other two.
    monkeypatch.setattr(
        "homeassistant.components.ubus.poll_queue.MAX_CONCURRENT_POLLS", 1
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The setup's tick polled A and deferred B and C; A's settle
    # drained B, and B's settle drained C: the skips chained into
    # the settles, and every router polled.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 1
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 1

    with HeldPolls(ubus, hass) as held:
        # The tick polls A under the cap and defers B and C.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        assert held.submission_count(MOCK_HOST_B) == 0
        assert held.submission_count(MOCK_HOST_C) == 0
        # A's settle drains B — the oldest-unserved deferred router —
        # without a tick; C stands behind B, so this settle leaves it.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        assert held.submission_count(MOCK_HOST_C) == 0
        # B's settle drains C.
        await held.settle(MOCK_HOST_B)
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST_C)

    # The tick polled A, and the settles drained B and C in their
    # freed slots: every router polled once per tick.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 2


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_a_stale_settle_still_drains_one_deferred_router(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a settle whose result stands for no router still drains one.

    Removing the router whose poll is in flight frees the queue slot
    when the poll settles, but the result is discarded: without a
    drain the freed slot stands unused and the cap-deferred routers
    wait for another settle or the next tick, which with polling
    disabled stands until a manual refresh.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    entry.add_to_hass(hass)
    for host in (MOCK_HOST, MOCK_HOST_B, MOCK_HOST_C):
        ubus[host].get_hostapd_clients.return_value = {"clients": {}}
    # Cap the polls at one, so the tick polls a single router and
    # defers the other two.
    monkeypatch.setattr(
        "homeassistant.components.ubus.poll_queue.MAX_CONCURRENT_POLLS", 1
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The setup's tick polled A and deferred B and C; A's settle
    # drained B, and B's settle drained C.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 1
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 1

    with HeldPolls(ubus, hass) as held:
        # The tick polls A under the cap and defers B and C.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        assert held.submission_count(MOCK_HOST_B) == 0
        # Remove A's router while its poll is in flight, so A's settle
        # stands for no router.
        removed = next(
            subentry
            for subentry in entry.subentries.values()
            if subentry.unique_id == MOCK_HOST
        )
        hass.config_entries.async_remove_subentry(entry, removed.subentry_id)
        # Let the removal's follow-up run first: its tick defers B and
        # C behind A's held poll instead of polling them.
        async with asyncio.timeout(10):
            while (
                removed.subentry_id in entry.runtime_data._routers
                or entry.runtime_data._followup is not None
            ):
                await asyncio.sleep(0)
        # A's stale settle spends its freed slot on B, the oldest
        # deferred router; B's settle drains C.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        assert held.submission_count(MOCK_HOST_C) == 0
        await held.settle(MOCK_HOST_B)
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST_C)

    # A's stale settle drained B and B's settle drained C, without a
    # tick in between: the removed router stands polled no further, and
    # the freed slot was never left unused.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 2


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_host_is_not_repollled_until_its_running_poll_settles(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a router with a running poll is not polled again until it settles.

    The shared queue keeps at most one poll per host in flight, so a
    further refresh skips the host while its poll runs: the two polls
    would race on the host's session and lease state. Once the running
    poll settles, the next tick polls the router fresh.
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
    assert hass.states.get(entity_id).state == STATE_HOME
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 1

    with HeldPolls(ubus, hass) as held:
        # The tick's poll is held in flight.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await hass.async_block_till_done()
        # A further tick skips the host as in flight, so no second
        # poll starts for it while the first runs.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        assert held.submission_count(MOCK_HOST) == 1
        assert "a poll for it is already in flight" in caplog.text
        # Once the running poll settles, the next tick polls the
        # router fresh.
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_subentry_changes_coalesce_into_one_followup_refresh(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test two router changes during one burst poll the routers once.

    A router change polls right away through an entry-owned follow-up
    refresh, one of which is kept pending at a time: a further change
    in the same burst must ride that same follow-up, as its tick reads
    the subentries live and one refresh per change would poll every
    router once per change.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )

    with HeldPolls(ubus, hass) as held:
        # The tick's polls run in the shared queue, both held.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST_B)
        data = dict(subentry_b.data)
        data[CONF_USERNAME] = "changed-once"
        hass.config_entries.async_update_subentry(entry, subentry_b, data=data)
        data = dict(subentry_b.data)
        data[CONF_USERNAME] = "changed-twice"
        hass.config_entries.async_update_subentry(entry, subentry_b, data=data)
        # The first change spawns an entry-owned follow-up refresh,
        # whose tick reads the subentries live, so the two changes
        # ride the same poll: it polls B once, under the latest
        # settings, and skips A as in flight.
        await held.settle(MOCK_HOST)
    # B's follow-up poll settles when the context releases it.
    await hass.async_block_till_done(wait_background_tasks=True)

    # The first refresh polled B once, and the two changes rode one
    # follow-up, which polled it a second time.
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3
    assert subentry_b.data[CONF_USERNAME] == "changed-twice"


async def test_subentry_change_after_followup_rides_next_tick(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a router change the follow-up missed is polled on the next tick.

    A change that lands after the follow-up's tick read the
    subentries cannot ride that poll, as the tick polls the host
    under the settings it read, and its stale settle is discarded
    against the newer settings. The change's own follow-up skips the
    host as in flight, so the settings poll fresh on the next
    interval tick.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )

    with HeldPolls(ubus, hass) as held:
        # The tick's polls run in the shared queue, A held.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST_B)
        data = dict(subentry_b.data)
        data[CONF_USERNAME] = "changed-once"
        hass.config_entries.async_update_subentry(entry, subentry_b, data=data)
        # The change's follow-up refresh reads the subentries and
        # polls B fresh, under the settings it read.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        # A second change lands after the follow-up read the
        # subentries, so it cannot ride its poll, as the tick polled
        # the host under the settings it read.
        data = dict(subentry_b.data)
        data[CONF_USERNAME] = "changed-twice"
        hass.config_entries.async_update_subentry(entry, subentry_b, data=data)
        await held.settle(MOCK_HOST_B)
    # The burst polled B once on the follow-up; the stale settle
    # stands for the settings the subentry no longer polls, and the
    # missed change waits for the interval tick.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3
    # The interval tick polls the reconfigured router; the tick runs as
    # a background task, so wait for it, not just the loop.
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 4
    assert subentry_b.data[CONF_USERNAME] == "changed-twice"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_followup_on_an_empty_hub_stores_a_pending_task(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test a follow-up on an empty hub leaves the pending slot clear.

    With no router to poll, the follow-up's refresh completes without
    suspending: an eagerly started task would finish before the
    assignment stored it, leaving its done task in the pending slot,
    where the coalesce guard would drop every later schedule.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    subentry = next(iter(entry.subentries.values()))

    # The removal's follow-up has no router to poll, so its refresh
    # completes without suspending.
    hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    followup = coordinator._followup
    assert followup is not None
    assert not followup.done()
    # The follow-up's completion clears the pending slot, so the next
    # schedule is not dropped by the coalesce guard.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator._followup is None
    coordinator.async_schedule_subentry_refresh(hass, entry)
    assert coordinator._followup is not None
    assert coordinator._followup is not followup
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_followup_reruns_on_a_missed_change_with_polling_disabled(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a router added while a follow-up polls is polled without a tick.

    With polling disabled, a change which lands after a follow-up's
    tick read the subentries cannot ride that poll, and no interval
    tick exists to poll it: the change's own follow-up refresh polls
    the new router instead of leaving it unqueried.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )

    with HeldPolls(ubus, hass) as held:
        # A reconfigure starts a follow-up, whose tick polls A and B.
        data = dict(subentry_b.data)
        data[CONF_USERNAME] = "changed"
        hass.config_entries.async_update_subentry(entry, subentry_b, data=data)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        # A new router lands after the tick read the subentries, so
        # it cannot ride the follow-up's poll; the addition's own
        # follow-up polls it.
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(MOCK_HOST_CONFIG_C),
                subentry_type=SUBENTRY_TYPE_ROUTER,
                title=MOCK_HOST_C,
                unique_id=MOCK_HOST_C,
            ),
        )
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_B)
        # No interval tick exists; the addition's own follow-up polls
        # the new router.
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST_C)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The missed change was polled by the second follow-up, without a
    # manual refresh, and no follow-up is left pending.
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 1
    assert coordinator._followup is None
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop is not None
    state = hass.states.get(laptop)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_C


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_followup_chases_a_missed_same_host_reconfigure_with_polling_disabled(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a same-host reconfigure the follow-up missed polls fresh.

    With polling disabled, a second edit of the same router which
    lands after a follow-up's tick read the subentries cannot ride
    that poll, as the tick polled the host under the settings it
    read, and its settle is discarded against the newer settings.
    No interval tick exists, so the second edit's own follow-up
    polls the host fresh under the latest settings.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )

    with HeldPolls(ubus, hass) as held:
        # A reconfigure starts a follow-up, whose tick polls A and B.
        data = dict(subentry_b.data)
        data[CONF_USERNAME] = "changed-once"
        hass.config_entries.async_update_subentry(entry, subentry_b, data=data)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        # A second edit of the same router lands after the follow-up
        # read the subentries, so it cannot ride the poll; the edit's
        # own follow-up polls it once the stale poll settles.
        data = dict(subentry_b.data)
        data[CONF_USERNAME] = "changed-twice"
        hass.config_entries.async_update_subentry(entry, subentry_b, data=data)
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_B)
        # No interval tick exists; the second edit's follow-up polls
        # the host fresh under the latest settings.
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST_B)
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The missed change was polled by the second follow-up, without
    # a manual refresh, and no follow-up is left pending.
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3
    assert coordinator._followup is None
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop is not None
    state = hass.states.get(laptop)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tracker_updates_at_settle_before_tick_end(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker's state refreshes at the router's settle.

    The client roams to router B while both polls are held: B's settle
    publishes the reconciled presence right away, so it must update
    the tracker's reporting source while router A is still in flight
    instead of holding the update for the fleet's slowest settle.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        # The client roams to B, which reports it at its settle while
        # A's poll is still held.
        ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
            "clients": {MAC_LAPTOP: {"authorized": True}}
        }
        await held.settle(MOCK_HOST_B)
        # B's settle publishes the reconciled presence right away: the
        # state stays home, only the source flips, so wait for the
        # attribute rather than a state change.
        await _yield_until(
            lambda: hass.states.get(entity_id).attributes.get("source") == MOCK_HOST_B,
            "the tracker did not pick up B's settle",
        )
        # The tick is still running: A's poll is still held.
        assert MOCK_HOST in held.held_hosts()
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_HOME
        assert state.attributes["source"] == MOCK_HOST_B
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_removed_router_with_running_poll_discards_late_sighting(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing a router mid-tick discards its late sighting.

    The router's poll is still held in flight when its subentry is
    removed: the removal publishes the reconciled presence right
    away, and drops the router's state, so the poll's late settle is
    a no-op and its fresh result feeds no merge, or the client would
    report home under a router which no longer exists.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME

    seen: list[str] = []

    @callback
    def _record_state(event: Event[EventStateChangedData]) -> None:
        old_state = event.data["old_state"]
        if (new_state := event.data["new_state"]) is not None and (
            old_state is None or old_state.state != new_state.state
        ):
            seen.append(new_state.state)

    unsub = event.async_track_state_change_event(hass, phone, _record_state)
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST)
        # B's poll is still held; remove B's subentry while it is in
        # flight. The removal reconciles and publishes right away, so
        # the state moves off B's stamp now.
        subentry_b = next(
            subentry
            for subentry in entry.subentries.values()
            if subentry.data[CONF_HOST] == MOCK_HOST_B
        )
        hass.config_entries.async_remove_subentry(entry, subentry_b.subentry_id)
        await hass.async_block_till_done()
        assert hass.states.get(phone).state == STATE_NOT_HOME
        # Settling B's poll must not feed the merge: the subentry is
        # gone, so the settle is discarded and the late fresh view
        # restores no stamps.
        await held.settle(MOCK_HOST_B)
        await hass.async_block_till_done()
        # The removal's refresh polls the remaining router.
        await held.await_started(MOCK_HOST)
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(phone).state == STATE_NOT_HOME
    unsub()

    # The removed router is never polled again, and the client was
    # never reported home again under it.
    freezer.tick(timedelta(seconds=32))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
    assert hass.states.get(phone).state == STATE_NOT_HOME
    assert MOCK_HOST_B not in {
        state.host.host for state in coordinator._routers.values()
    }
    assert STATE_HOME not in seen


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_removed_router_stamps_not_republished_by_later_settle(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a survivor's settle republishes no removed router's stamps.

    The router's subentry is removed while both polls are held in
    flight, so the surviving router settles after the removal: its
    per-settle publication must publish from the standing routers
    only, or the removed router's retained stamps would stand home
    until the tick's end publication drops them.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME

    seen: list[str] = []

    @callback
    def _record_state(event: Event[EventStateChangedData]) -> None:
        old_state = event.data["old_state"]
        if (new_state := event.data["new_state"]) is not None and (
            old_state is None or old_state.state != new_state.state
        ):
            seen.append(new_state.state)

    unsub = event.async_track_state_change_event(hass, phone, _record_state)
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        # Remove B's subentry before either poll settles, so the
        # survivor's settle lands after the removal.
        subentry_b = next(
            subentry
            for subentry in entry.subentries.values()
            if subentry.data[CONF_HOST] == MOCK_HOST_B
        )
        hass.config_entries.async_remove_subentry(entry, subentry_b.subentry_id)
        await hass.async_block_till_done()
        # The survivor settles first, then B's late poll, which the
        # removal's reconcile already dropped.
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_B)
        await hass.async_block_till_done(wait_background_tasks=True)
    unsub()

    # The survivor's settle republished nothing of the removed
    # router's, so the client left home at the removal and never
    # came back.
    assert hass.states.get(phone).state == STATE_NOT_HOME
    assert seen == [STATE_NOT_HOME]
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_removed_router_with_failing_poll_is_discarded_whole(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removed router's failed settle leaves no exception or repair.

    The router's poll is held in flight when its subentry is removed:
    its failed settle must be discarded whole, as the repair it would
    create can no longer link to the subentry, and the remaining
    router's view keeps standing.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME

    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST)
        # B's poll is still held in flight; remove B's subentry while
        # it runs, and make its poll fail with invalid credentials.
        subentry_b = next(
            subentry
            for subentry in entry.subentries.values()
            if subentry.data[CONF_HOST] == MOCK_HOST_B
        )
        hass.config_entries.async_remove_subentry(entry, subentry_b.subentry_id)
        held.fail(MOCK_HOST_B, InvalidCredentialsError("denied"))
        await held.settle(MOCK_HOST_B)
        # The failed settle settles into the discard branch, as the
        # subentry is gone; the removal's refresh polls the remaining
        # router fresh.
        await held.await_started(MOCK_HOST)
        # The failed settle must not have recorded an exception or
        # left a repair behind.
        assert coordinator.last_exception is None
        assert issue_registry.issues == {}
        # The tick published the remaining router's view, which saw
        # the client.
        assert hass.states.get(phone).state == STATE_HOME
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)
        state = hass.states.get(phone)
        assert state is not None
        assert state.state == STATE_HOME
        assert state.attributes.get("source") == MOCK_HOST
        assert entry.subentries and all(
            subentry.data[CONF_HOST] == MOCK_HOST
            for subentry in entry.subentries.values()
        )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rehosted_router_does_not_claim_a_late_sighting(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a rehosted router's late poll refreshes no client stamp.

    The router's host is reconfigured mid-tick while its old poll is
    held in flight: the late settle must be discarded, as its sighting
    is from a host which no longer owns the subentry; standing it up
    would refresh the client's stamp with the old host's view.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {"clients": {}}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop is not None
    assert hass.states.get(laptop).state == STATE_HOME
    assert hass.states.get(laptop).attributes.get("source") == MOCK_HOST

    subentry_a = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )
    stamp = coordinator.data[MAC_LAPTOP][subentry_a.subentry_id].last_seen
    refreshed = False

    @callback
    def _on_publish() -> None:
        # The late settle must not publish a sighting newer than the
        # carried one under the rehosted subentry.
        nonlocal refreshed
        if (
            (per_host := coordinator.data.get(MAC_LAPTOP)) is not None
            and (s := per_host.get(subentry_a.subentry_id)) is not None
            and s.last_seen > stamp
        ):
            refreshed = True

    unsub = coordinator.async_add_listener(_on_publish)
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        # A's poll is still held in flight; reconfigure its host
        # mid-tick.
        hass.config_entries.async_update_subentry(
            entry, subentry_a, data={**subentry_a.data, CONF_HOST: MOCK_HOST_C}
        )
        # The old host settles late, having seen the laptop: the settle
        # must be discarded, refreshing no stamp under the subentry.
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_B)
        # The reconfigure's refresh polls the reconfigured host fresh,
        # and skips B as still in flight: B's empty view already stands
        # from the tick's own settle, so the reconfigured host's empty
        # view completes the fleet and establishes the absence.
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST_C)
        await hass.async_block_till_done(wait_background_tasks=True)
    unsub()
    # The late settle must not have refreshed the client's stamp under
    # the rehosted subentry with the old host's view.
    assert not refreshed
    state = hass.states.get(laptop)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes
    assert coordinator.data.get(MAC_LAPTOP) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_slow_interface_does_not_stretch_earlier_sightings(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a slow interface read does not stretch the earlier sightings.

    The client table is read per interface; a slow later interface must
    not delay the timestamps of the clients seen by the earlier read, or
    their keep-home windows would stretch with the slow interface.
    """
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_CONSIDER_HOME: 15}
    )
    for mac in (MAC_PHONE, MAC_LAPTOP):
        # Trackers for both clients exist before the tick, so their
        # entities exist whatever the window says.
        device = device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            connections={(dr.CONNECTION_NETWORK_MAC, mac)},
        )
        entity_registry.async_get_or_create(
            DEVICE_TRACKER_DOMAIN,
            DOMAIN,
            mac,
            config_entry=mock_config_entry,
            device_id=device.id,
        )
    router = ubus[MOCK_HOST]
    router.get_hostapd.return_value = {"hostapd.wlan0": {}, "hostapd.wlan1": {}}
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The first interface read wakes the test, so it can advance the
    # frozen clock past it; the second read blocks on the event until
    # the test advances it, instead of spinning the executor thread.
    first_read = asyncio.Event()
    second_read_release = threading.Event()

    def _clients(interface: str) -> dict:
        if interface == "hostapd.wlan0":
            hass.loop.call_soon_threadsafe(first_read.set)
            return {"clients": {MAC_PHONE: {"authorized": True}}}
        # The second interface is read only once the test advances the
        # frozen clock 20 s past the tick's start, so the two reads'
        # sightings land in different windows.
        second_read_release.wait(timeout=30)
        return {"clients": {MAC_LAPTOP: {"authorized": True}}}

    router.get_hostapd_clients.side_effect = _clients

    freezer.tick(timedelta(seconds=31))
    tick_started = dt_util.utcnow()
    async_fire_time_changed(hass)
    # The first interface read at the tick; the second waits for the
    # frozen clock to advance.
    await first_read.wait()
    freezer.tick(timedelta(seconds=20))
    second_read_release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    coordinator: UbusDataUpdateCoordinator = mock_config_entry.runtime_data
    subentry = next(iter(mock_config_entry.subentries.values()))
    # The laptop was sighted at the second read. The phone's sighting
    # is past the 15 s window at the publish, so it is pruned with it;
    # a shared timestamp at the slow read would report the phone
    # home still.
    assert coordinator.data[MAC_LAPTOP][
        subentry.subentry_id
    ].last_seen == tick_started + timedelta(seconds=20)
    assert MAC_PHONE not in coordinator.data
    phone_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone_id is not None
    assert hass.states.get(phone_id).state == STATE_NOT_HOME
    laptop_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop_id is not None
    assert hass.states.get(laptop_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_removed_router_failed_poll_does_not_log_unretrieved(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removed router's failed poll has its exception retrieved.

    A poll which fails after its subentry is removed mid-tick is
    discarded without being published, but the queue's settle callback
    still retrieves every poll it started: the failure is retrieved,
    so the future is never collected with an unretrieved exception.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    subentry_b = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError("unreachable")
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError("unreachable")

    polls: list[asyncio.Future] = []
    real_run_in_executor = hass.loop.run_in_executor

    def _capture_polls(*args: Any) -> Any:
        poll = real_run_in_executor(*args)
        polls.append(poll)
        return poll

    with (
        patch.object(hass.loop, "run_in_executor", side_effect=_capture_polls),
        HeldPolls(ubus, hass) as held,
    ):
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST)
        # A has failed; B's poll is still held. Remove B while its
        # poll is in flight, so the failure settles into the discard
        # branch after the removal.
        hass.config_entries.async_remove_subentry(
            two_router_hub, subentry_b.subentry_id
        )
        await held.settle(MOCK_HOST_B)
        # The removal's refresh polls the remaining router, which
        # fails again.
        await held.await_started(MOCK_HOST)
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert len(polls) == 3
    # The queue's settle callback retrieved every poll it started;
    # each failure was retrieved, so collecting the futures logs no
    # never-retrieved exception.
    assert all(not poll._log_traceback for poll in polls)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_away_client_reports_not_home_after_restart(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client no router sees reports not home after a restart."""
    mock_ubus.return_value.get_hostapd_clients.side_effect = lambda interface: {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The client leaves and ages out of the keep-home window.
    mock_ubus.return_value.get_hostapd_clients.side_effect = lambda interface: {
        "clients": {}
    }
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME

    # The restart resets the presence; the restored tracker stays live and
    # the complete, healthy view establishes the client's absence.
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_away_client_unavailable_after_restart_while_router_down(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client stays unavailable after a restart while its router is down."""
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

    laptop_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop_id is not None
    assert hass.states.get(laptop_id).state == STATE_HOME

    # Router B goes down, so the laptop's state is unverifiable.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(laptop_id).state == STATE_UNAVAILABLE

    # The restart resets the presence; the downed router might still see
    # the laptop, so it stays unavailable.
    assert await hass.config_entries.async_reload(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(laptop_id).state == STATE_UNAVAILABLE

    # Router B answers again without the laptop; the complete view
    # establishes the absence.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = None
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(laptop_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_last_router_removal_leaves_client_unmonitored(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing the only router leaves its client unmonitored.

    The client is unavailable while no router monitors it, and not home
    once a healthy replacement router's complete view establishes its
    absence.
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
    assert hass.states.get(entity_id).state == STATE_HOME

    # Removing the only router leaves no monitor; the state is
    # unverifiable.
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_remove_subentry(mock_config_entry, subentry.subentry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    # A healthy replacement router sees no clients; its complete view
    # establishes the phone's absence.
    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType(MOCK_HOST_CONFIG_B),
            subentry_type=SUBENTRY_TYPE_ROUTER,
            title=MOCK_HOST_B,
            unique_id=MOCK_HOST_B,
        ),
    )
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_failed_unload_keeps_client_reported(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a failed unload leaves the router reporting its clients."""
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

    # The platform unload fails, so the entry stays loaded and reporting.
    with patch.object(
        ConfigEntries, "async_unload_platforms_or_raise", side_effect=ConfigEntryError
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tracker_rediscovered_after_device_removal(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker whose device was removed is recreated when the client returns."""
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # The device is on router A.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), two_router_hub.entry_id
    )
    assert device is not None

    # The device leaves router A and is removed from the registry.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    device_registry.async_remove_device(device.id)
    await hass.async_block_till_done()

    # The client reconnects to router B only, so the tracker is recreated.
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert (
        entity_registry.async_get(entity_id).config_entry_id == two_router_hub.entry_id
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_removed_tracker_recreated_with_same_entity_id(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removed tracker is recreated with its original entity ID."""
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The tracker is removed while the client is still connected, so it is
    # recreated and must reuse its entity ID.
    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE)
        == entity_id
    )
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_removed_tracker_not_recreated_when_unavailable(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a deleted tracker is not recreated while unavailable.

    A client whose only reporter goes down stands in no healthy
    router's view, so its absence is not established and it is
    unavailable; a deleted tracker must not be resurrected for it.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        pref_disable_polling=True,
        options={CONF_CONSIDER_HOME: 30},
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The router fails on a re-poll, so its view stops feeding the
    # presence and the phone's absence is no longer established: the
    # client stands unavailable rather than home.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(entry, subentry, title="reconfigured")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    # Deleting the tracker must not recreate it for the unavailable
    # client, which stands in no healthy view.
    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()
    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE)
        is None
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tracker_adopted_when_the_owning_entry_is_removed(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a tracker is adopted when the entry owning its unique id is removed.

    A client skipped because another entry owns its unique id never
    enters the skipping entry's tracked set, so the removal handler's
    lookup covers the presence view too: the slot the removed entry
    released is adopted without a reload, and the unchanged later polls
    of the continuously present client signal nothing.
    """
    _mock, ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # A same-host entrant whose settings differ keeps its router on its
    # own entry, polling the same clients.
    other = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG, CONF_USERNAME: "other"},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    other.add_to_hass(hass)
    assert await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The hub owns the tracker; the collision-kept entry skipped the
    # client because the unique id slot is taken.
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert entity_registry.async_get(entity_id).config_entry_id == hub.entry_id

    # Removing the owning entry releases the slot; the other entry adopts
    # the tracker without a reload.
    await hass.config_entries.async_remove(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    adopted_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert adopted_id is not None
    assert entity_registry.async_get(adopted_id).config_entry_id == other.entry_id
    assert hass.states.get(adopted_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_restored_tracker_adopted_on_entity_add(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a restored tracker is adopted without a new sighting.

    A restored tracker for an unseen client is adopted from the
    registry event, instead of waiting for the client's state to
    change next.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        pref_disable_polling=True,
        options={CONF_CONSIDER_HOME: 30},
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The router fails on a re-poll, so the phone's only reporter drops
    # and the client stands unavailable; deleting the tracker is not
    # recreated for it.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(entry, subentry, title="reconfigured")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()
    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE)
        is None
    )

    # Restoring the tracker in the registry adopts it at once, even
    # though the client is unseen and polling is off.
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        unique_id=MAC_PHONE,
        config_entry=entry,
    )
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id) is not None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_router_failure_names_only_the_clients_it_affects(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    two_router_hub: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a downed router signals only the clients whose state it changes.

    Each router saw a different client, and a restored tracker watches
    a client no router has seen; the downed router's failure drops its
    client's unverifiable view and the restored client's completeness
    fallback, so the signal names those two alone, and the healthy
    router's client stays quiet.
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

    # A restored tracker for a client no router has seen; with the
    # fleet healthy its absence stands on the complete view.
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        unique_id=MAC_GUEST,
        config_entry=two_router_hub,
    )
    await hass.async_block_till_done()
    guest_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_GUEST
    )
    assert guest_id is not None
    assert hass.states.get(guest_id).state == STATE_NOT_HOME

    named: list[set[str] | None] = []

    @callback
    def capture(changed: set[str] | None) -> None:
        named.append(changed)

    async_dispatcher_connect(hass, SIGNAL_CLIENTS_UPDATED, capture)

    # Router B fails; its client's view is dropped as unverifiable,
    # and the unseen client loses its completeness fallback.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # A scoped signal names exactly the two affected clients, in one or
    # two dispatches as the settles order; the healthy router's client
    # is never named, and no dispatch wakes the whole fleet.
    assert all(changed is not None for changed in named)
    assert set().union(*named) == {MAC_LAPTOP.lower(), MAC_GUEST.lower()}
    phone_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    laptop_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert hass.states.get(phone_id).state == STATE_HOME
    assert hass.states.get(laptop_id).state == STATE_UNAVAILABLE
    assert hass.states.get(guest_id).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_expired_older_sighting_does_not_keep_client_home(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an older fresh sighting does not keep the client home.

    A and then B saw the client in the same tick, and B is removed
    once the tick's polls settle: the removal publishes B's stamp away
    at once, so the client stands on A's older sighting, which keeps
    it home only while that stamp is within the window the entry then
    shortens. The next tick's publication prunes the expired stamp and
    grounds the client's absence on the complete view, which the
    re-polls' empty answers keep standing.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
        options={CONF_CONSIDER_HOME: 60},
    )
    entry.add_to_hass(hass)
    for host in (MOCK_HOST, MOCK_HOST_B, MOCK_HOST_C):
        ubus[host].get_hostapd_clients.return_value = {
            "clients": {MAC_PHONE: {"authorized": True}}
        }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    # Let the setup's polls settle, so the tick's polls all start.
    for _ in range(1000):
        if all(
            poll_queue(hass).async_pending_poll(host) is None
            for host in (MOCK_HOST, MOCK_HOST_B, MOCK_HOST_C)
        ):
            break
        await asyncio.sleep(0)
    else:
        raise AssertionError("the setup's polls did not settle")
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The next tick settles the routers one at a time, B after A, and
    # C on an empty table: the client's newest sighting stands on B,
    # which is removed once the tick's polls settle.
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {"clients": {}}
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST)
        # A's poll settled at the tick; advance the clock only before
        # B stamps its newer sighting.
        freezer.tick(timedelta(seconds=1))
        await held.settle(MOCK_HOST_B)
        await held.settle(MOCK_HOST_C)
        # The removal publishes B's stamp away at once, so the client
        # stands on A's older sighting; the shortened window moves A's
        # expiry in front of the next tick.
        ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
        hass.config_entries.async_remove_subentry(entry, subentry_b.subentry_id)
        hass.config_entries.async_update_entry(entry, options={CONF_CONSIDER_HOME: 31})
        await hass.async_block_till_done()
        assert subentry_b.subentry_id not in coordinator.data.get(MAC_PHONE, {})
        assert hass.states.get(entity_id).state == STATE_HOME
        # The removal's refresh polls the remaining routers, held past
        # A's stamp's expiry.
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_C)
        # The held re-polls stand past the window, so the stamp stands
        # stale: its expiry publishes the pruned presence, and the
        # routers' own last answers are older than the window too, so
        # their evidence lapsed and the client is unavailable rather
        # than away until the re-polls settle.
        freezer.tick(timedelta(seconds=32))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
        # The held re-polls settle on empty views; the next interval
        # tick re-polls the routers, and the complete empty view
        # grounds the client's absence.
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_C)
        await hass.async_block_till_done(wait_background_tasks=True)
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_C)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tracker_unavailable_while_all_routers_unreachable(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the tracker is unavailable while every router is unreachable.

    The tracker is unavailable at once when the last reachable router
    fails, even while the client's stamps are still recent, and becomes
    home again when a router recovers and reports the client.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # The device is on router A.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME

    # The device moves to router B, which then becomes unreachable.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B

    # Router A is still reachable, so the tracker is available, and the
    # device stays home on router A's recent stamp.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # Router A becomes unreachable too, so the tracker is unavailable at
    # once, even though the stamps are still recent.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Router B recovers and reports the device again.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tracker_unavailable_while_roamed_to_unreachable_router(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a roamed device is unavailable, not away, while unverifiable.

    The device demonstrably left the reachable router, so it must not be
    reported away while its freshest sighting is on a router which no
    longer updates.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # The device is on router A.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # The device roams to router B, which then becomes unreachable.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B

    # Router B misses a poll; the device stays home on router A's stamp
    # while it is still recent.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # Router A's stamp ages out; the device's freshest sighting is on the
    # unreachable router, so the tracker is unavailable rather than not
    # home.
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes

    # Router B recovers and still reports the device.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tracker_unavailable_while_sole_reporter_unreachable(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker is unavailable while only its reporting router is down.

    A healthy router which never saw the client holds no evidence about
    it, so the tracker is unavailable rather than not home while the
    reporting router misses polls.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # The device is on router B only, so it is the sole reporter.
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B

    # Router B misses a poll while router A stays reachable but has never
    # seen the device, so no healthy router can report it.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Router B recovers and reports the device again.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unrelated_router_failure_does_not_block_established_absence(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an unrelated router's failure does not block an established absence.

    A client whose only reporter is healthy has its absence established
    per client once its sighting ages out, so a downed router which
    never saw it does not hold the tracker at unavailable.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # The device is on router A only; router B never sees it.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # The device leaves router A's view, and router B goes down; the
    # device's stamp on router A is still recent, so it stays home.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # The stamp ages out and router A answers without the device, so the
    # absence is established per client, despite router B being down.
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_absence_established_while_unrelated_router_down(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client's absence is established while an unrelated router is down.

    The downed router never saw the client, so it holds no evidence
    about it; the absence is established by the client's reporter
    alone, without waiting for the downed router to recover.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # Router B is down from the start; the device is on router A only.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # The device leaves router A's view, and its stamp ages out; the
    # absence is established per client, despite router B being down.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_established_absence_withdrawn_when_only_reporter_fails(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an established absence withdraws when the client's only reporter fails.

    The absence was established by the reporter alone, an unrelated
    router being down; the reporter's own failure must still signal
    the tracker, as the fleet's completeness is unchanged with two
    dark routers.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # Router B is down from the start; the device is on router A only.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # The device leaves router A's view, and its stamp ages out; the
    # absence is established per client, despite router B being down.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes

    # Router A fails as well; the client's only reporter is dark, so
    # the absence is no longer established.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reporter_provenance_stands_within_the_retention(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client's reporter provenance stands within the retention.

    A sighting older than the keep-home window but younger than the
    retention still marks its reporter, so the absence is established
    per client, despite an unrelated downed router.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # Router B is down from the start; the device is on router A only.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # The device leaves router A's view, and its sighting ages past
    # the keep-home window, yet within the retention.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(
        LAST_SEEN_BY_RETENTION_MULTIPLIER * DEFAULT_CONSIDER_HOME - timedelta(minutes=3)
    )
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reporter_provenance_pruned_after_the_retention(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client's reporter provenance prunes after the retention.

    A sighting older than the retention no longer marks its reporter,
    so the client is judged as never seen, and the downed router keeps
    the complete view from establishing its absence.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # Router B is down from the start; the device is on router A only.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # The device leaves router A's view, and its sighting ages past
    # the retention.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(
        LAST_SEEN_BY_RETENTION_MULTIPLIER * DEFAULT_CONSIDER_HOME + timedelta(minutes=3)
    )
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reporter_retention_stands_with_polling_disabled(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the reporter record does not lapse, polling disabled.

    With polling disabled the retention is effectively indefinite, so
    the reporter record stands past any deadline: the client stays away
    on the established absence instead of falling back to the fleet's
    completeness as time passes.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    # Router B is down from the start; the phone stands on router A
    # only, so its absence is established against A alone.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The client leaves the router's table, and a reconfigure's
    # follow-up re-polls it; the replace drops the client from the
    # view, and its reporter record establishes the absence.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=60))
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(entry, subentry, title="reconfigured")
    await hass.async_block_till_done(wait_background_tasks=True)

    # The client stands away on the established absence; the keep-home
    # window passing re-evaluates nothing.
    freezer.tick(DEFAULT_CONSIDER_HOME - timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME

    # The reporter record stands past the retention under polling
    # disabled: it does not lapse, so the client stays away on the
    # established absence instead of falling back to the fleet's
    # completeness, which the downed router would withhold.
    freezer.tick(
        LAST_SEEN_BY_RETENTION_MULTIPLIER * DEFAULT_CONSIDER_HOME
        - DEFAULT_CONSIDER_HOME
        + timedelta(minutes=1)
    )
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_stale_settle_still_records_the_reporter(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a sighting which left the window mid-poll still records its reporter.

    The view is pruned to the keep-home window before the presence is
    computed, so a stamp which aged out while its poll was in flight
    would leave no provenance behind; the settle records it within the
    retention, and the router's later failure leaves the client
    unavailable instead of away on the other reporter's strength alone.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
        options={CONF_CONSIDER_HOME: 15},
    )
    entry.add_to_hass(hass)
    clients = {"clients": {MAC_PHONE: {"authorized": True}}}
    ubus[MOCK_HOST].get_hostapd_clients.return_value = clients
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = clients

    # Both polls read their client table and then hold in the lease
    # read, so the test controls when each settles against the clock:
    # the wake fires once the sighting is stamped, before the hold.
    a_read = asyncio.Event()
    b_read = asyncio.Event()
    a_release = threading.Event()
    b_release = threading.Event()

    def held_lease_read(
        read: asyncio.Event, release: threading.Event
    ) -> Callable[..., dict[str, str]]:
        def slow_lease_read(*args: Any, **kwargs: Any) -> dict[str, str]:
            hass.loop.call_soon_threadsafe(read.set)
            release.wait(timeout=30)
            return {"data": ""}

        return slow_lease_read

    ubus[MOCK_HOST].file_read.side_effect = held_lease_read(a_read, a_release)
    ubus[MOCK_HOST_B].file_read.side_effect = held_lease_read(b_read, b_release)
    setup_task = asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
    # Both sightings are stamped before the clock moves.
    await a_read.wait()
    await b_read.wait()
    poll_a = poll_queue(hass).async_pending_poll(MOCK_HOST)
    poll_b = poll_queue(hass).async_pending_poll(MOCK_HOST_B)
    assert poll_a is not None
    assert poll_b is not None
    # B settles first, its sighting fresh: the record stands either way.
    b_release.set()
    await poll_b
    await hass.async_block_till_done()
    # The clock moves past the window while A's poll is still held.
    freezer.tick(timedelta(seconds=20))
    a_release.set()
    await poll_a
    await hass.async_block_till_done()
    assert await setup_task
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    # Neither sighting stands, and router B's last answer is older
    # than the window too: its evidence lapsed, so the client is
    # unavailable rather than away while both routers are still
    # healthy.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Router A fails and router B stops seeing the client: the record
    # A left at the stale settle stands against B's, and the absence
    # is no longer established.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_removed_reporter_falls_back_to_fleet_completeness(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a removed reporter's records fall back to fleet completeness.

    The client's only reporter is removed from the fleet while an
    unrelated router is down: the reporter's records can no longer
    establish the absence, as the downed router's unverifiable view
    may still hold the client.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # Router B is down from the start; the device is on router A only.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # Router A's subentry is removed while router B is still down:
    # the records no longer stand, and the downed router's
    # unverifiable view keeps the absence from being established.
    subentry_a = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )
    hass.config_entries.async_remove_subentry(two_router_hub, subentry_a.subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rehosted_reporter_falls_back_to_fleet_completeness(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a rehosted reporter's records fall back to fleet completeness.

    The client's only reporter is rehosted to a different router
    while an unrelated router is down: the old host's records can no
    longer establish the absence, as the downed router's unverifiable
    view may still hold the client.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # Router B is down from the start; the device is on router A only.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # Router A is rehosted to router C while router B is still down:
    # the old host's records no longer stand, and the downed router's
    # unverifiable view keeps the absence from being established.
    subentry_a = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )
    data = dict(subentry_a.data)
    data[CONF_HOST] = MOCK_HOST_C
    hass.config_entries.async_update_subentry(two_router_hub, subentry_a, data=data)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tracker_available_after_unreachable_router_recovers(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the tracker becomes available when an unreachable router recovers."""
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # The device is on router A.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST

    # The device leaves router A while router B cannot be read.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The tracker is still available, because router A is reachable, and
    # the device stays home while the stamp is recent.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME

    # Router A becomes unreachable too, so the tracker is unavailable at
    # once, even though the stamp is still recent.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Router B recovers with no clients; since no healthy router has seen
    # the device, the tracker stays unavailable.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Router A recovers once its stamp has aged out; the stale stamp
    # makes the tracker available again, reporting not home.
    freezer.tick(DEFAULT_CONSIDER_HOME)
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = None
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME


@pytest.mark.parametrize(
    ("yaml_ssl", "expected"),
    [
        pytest.param({}, {CONF_SSL: False, CONF_VERIFY_SSL: True}, id="defaults"),
        pytest.param(
            {CONF_SSL: True},
            {CONF_SSL: True, CONF_VERIFY_SSL: True},
            id="ssl_verified_by_default",
        ),
        pytest.param(
            {CONF_SSL: True, CONF_VERIFY_SSL: False},
            {CONF_SSL: True, CONF_VERIFY_SSL: False},
            id="ssl_unverified",
        ),
        pytest.param(
            {CONF_SSL: True, CONF_VERIFY_SSL: True},
            {CONF_SSL: True, CONF_VERIFY_SSL: True},
            id="ssl_verified",
        ),
    ],
)
async def test_setup_scanner_imports_yaml(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    yaml_ssl: dict[str, bool],
    expected: dict[str, bool],
) -> None:
    """Test the legacy YAML platform imports itself into a hub entry."""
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
                    **yaml_ssl,
                }
            ]
        },
    )
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].source == SOURCE_IMPORT
    assert entries[0].data == {}
    subentry = next(iter(entries[0].subentries.values()))
    assert dict(subentry.data) == {**MOCK_CONFIG, **expected}


async def test_setup_scanner_creates_issue_on_cannot_connect(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a repair issue is raised when the YAML import cannot connect."""
    mock_ubus.return_value.connect.side_effect = TypeError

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


@pytest.mark.parametrize(
    ("dhcp_software", "method"),
    [
        pytest.param("dnsmasq", "file_read", id="dnsmasq"),
        pytest.param("odhcpd", "get_dhcp_method", id="odhcpd"),
    ],
)
async def test_missing_leases_keep_existing_device_name(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    method: str,
) -> None:
    """Test an empty lease read names only new devices after their MAC."""
    getattr(mock_ubus.return_value, method).return_value = None
    mock_config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
        name="my-phone",
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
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


async def test_missing_uci_config_falls_back_to_mac_names(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test clients are named by MAC while the dnsmasq uci config is missing."""
    mock_ubus.return_value.get_uci_config.return_value = None
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    phone = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_config_entry.entry_id
    )
    assert phone is not None
    assert phone.name == MAC_PHONE
    laptop = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP), mock_config_entry.entry_id
    )
    assert laptop is not None
    assert laptop.name == MAC_LAPTOP

    # The hostnames are picked up on a later read once the config is available.
    mock_ubus.return_value.get_uci_config.return_value = {
        "values": {"cfg01": {"leasefile": "/var/dhcp/dnsmasq.leases"}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get(phone.id).name == "my-phone"
    assert device_registry.async_get(laptop.id).name == "my-laptop"


async def test_moved_leasefile_is_followed_on_lease_reread(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a leasefile moved on the router is re-read from the uci config."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The router moved the leasefile, and the guest joined the network.
    mock_ubus.return_value.get_uci_config.return_value = {
        "values": {"cfg01": {"leasefile": "/var/dhcp/dnsmasq.leases.v2"}}
    }

    def file_read(path: str) -> dict:
        if path == "/var/dhcp/dnsmasq.leases.v2":
            return {"data": ("1600000000 99:88:77:66:55:44 192.168.1.12 my-guest *\n")}
        return {
            "data": (
                "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *\n"
                "1600000000 11:22:33:44:55:66 192.168.1.11 my-laptop *"
            )
        }

    mock_ubus.return_value.file_read.side_effect = file_read

    def hostapd_clients(interface: str) -> dict:
        if interface == "hostapd.wlan0":
            return {
                "clients": {
                    MAC_PHONE: {"authorized": True},
                    MAC_LAPTOP: {"authorized": True},
                }
            }
        return {
            "clients": {
                MAC_PHONE: {"authorized": False},
                MAC_GUEST: {"authorized": True},
            }
        }

    mock_ubus.return_value.get_hostapd_clients.side_effect = hostapd_clients
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    guest = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_GUEST), mock_config_entry.entry_id
    )
    assert guest is not None
    # The lease read followed the move, so the guest got its hostname.
    assert guest.name == "my-guest"


@pytest.mark.parametrize(
    "enabled", [pytest.param(False, id="disabled"), pytest.param(True, id="enabled")]
)
@pytest.mark.parametrize(
    "initial_leases",
    [
        pytest.param(None, id="empty_read"),
        pytest.param({"data": ""}, id="no_leases"),
        pytest.param(
            {"data": "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 * *"},
            id="unknown_hostname",
        ),
    ],
)
async def test_device_renamed_when_hostname_appears(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    monkeypatch: pytest.MonkeyPatch,
    initial_leases: dict[str, Any] | None,
    enabled: bool,
) -> None:
    """Test a client without a known hostname is renamed once it has one."""
    monkeypatch.setattr(
        UbusScannerEntity, "_attr_entity_registry_enabled_default", enabled
    )
    file_read = mock_ubus.return_value.file_read
    leases = file_read.return_value
    file_read.return_value = initial_leases
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert (hass.states.get(entity_id) is not None) is enabled
    phone = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_config_entry.entry_id
    )
    assert phone is not None
    assert phone.name == MAC_PHONE

    file_read.return_value = leases
    freezer.tick(LEASE_REREAD_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    phone = device_registry.async_get(phone.id)
    assert phone is not None
    assert phone.name == "my-phone"

    # The leases are not reread once every client has a hostname.
    read_count = file_read.call_count
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert file_read.call_count == read_count


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_device_renamed_when_latest_stamp_has_no_hostname(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device is renamed from a hostname another router knows.

    The latest stamp comes from a router with no lease for the client,
    so the rename falls back to the hostname a previous stamp recorded.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].file_read.return_value = {
        "data": "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *\n"
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    phone = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), two_router_hub.entry_id
    )
    assert phone is not None
    assert phone.name == MAC_PHONE

    # Router A now sees the phone and learns its hostname from its leases,
    # while the phone's latest stamp still comes from lease-less router B.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    phone = device_registry.async_get(phone.id)
    assert phone is not None
    assert phone.name == "my-phone"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_entity_service_refreshes_the_routers(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test update_entity re-polls the routers, while the trackers do not poll."""
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    # The setup's poll settles in the background: wait for it to
    # publish the phone before asserting on it.
    for _ in range(1000):
        if poll_queue(hass).async_pending_poll(MOCK_HOST) is None:
            break
        await asyncio.sleep(0)
    else:
        raise AssertionError("the setup poll did not settle")

    phone_entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone_entity_id is not None
    assert hass.states.get(phone_entity_id).state == STATE_HOME

    # The laptop connected after the initial poll; the trackers do not
    # poll, so only a manual refresh surfaces it.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {
            MAC_PHONE: {"authorized": True},
            MAC_LAPTOP: {"authorized": True},
        }
    }
    assert await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {"entity_id": phone_entity_id},
        blocking=True,
    )
    # The refresh's poll settles in the background: wait for it to
    # publish the laptop before looking for its tracker.
    for _ in range(1000):
        if poll_queue(hass).async_pending_poll(MOCK_HOST) is None:
            break
        await asyncio.sleep(0)
    else:
        raise AssertionError("the refresh poll did not settle")
    await hass.async_block_till_done()

    laptop_entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop_entity_id is not None
    assert hass.states.get(laptop_entity_id).state == STATE_HOME

    # Every blocking update runs its own round: a request for another
    # tracker polls the routers again rather than returning on the
    # first call's data, so the blocking contract holds at any point
    # in the interval.
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {"entity_id": laptop_entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tracker_recreated_when_client_returns_after_removal(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removed tracker is recreated when its client returns.

    The client returns to the same router within consider_home, so its
    previous stamp keeps the state home; only the fresh sighting signals
    the discovery.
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

    # The client disconnects, and its tracker is removed while it is
    # absent; the stale stamp keeps the tracker home until it expires.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()

    # The client returns to the same router before the stamp expires.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME


async def test_disabled_trackers_not_recreated(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test trackers which are disabled by default are only created once."""
    mock_config_entry.add_to_hass(hass)
    with patch.object(
        UbusScannerEntity,
        "__init__",
        autospec=True,
        side_effect=UbusScannerEntity.__init__,
    ) as mock_init:
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        for _ in range(3):
            freezer.tick(timedelta(seconds=30))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_init.call_count == 2
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {e.disabled_by for e in entries} == {er.RegistryEntryDisabler.INTEGRATION}


async def test_other_entry_device_removal_keeps_tracking(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing another entry's device for a tracked MAC is ignored."""
    mock_config_entry.add_to_hass(hass)
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    other_device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    with patch.object(
        UbusScannerEntity,
        "__init__",
        autospec=True,
        side_effect=UbusScannerEntity.__init__,
    ) as mock_init:
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        device_registry.async_remove_device(other_device.id)
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_init.call_count == 2


async def test_lease_reread_throttled_for_clients_without_hostname(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the leases are reread for new clients, else only periodically."""
    file_read = mock_ubus.return_value.file_read
    file_read.return_value = {
        "data": (
            "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *\n"
            "1600000000 11:22:33:44:55:66 192.168.1.11 * *"
        )
    }
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert file_read.call_count == 1

    for _ in range(3):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert file_read.call_count == 1

    freezer.tick(LEASE_REREAD_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert file_read.call_count == 2

    mock_ubus.return_value.get_hostapd_clients.side_effect = lambda interface: {
        "clients": {
            MAC_PHONE: {"authorized": True},
            MAC_LAPTOP: {"authorized": True},
            MAC_GUEST: {"authorized": True},
        }
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert file_read.call_count == 3


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_empty_lease_reread_keeps_known_hostnames(
    hass: HomeAssistant,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a lease reread without a known client keeps its hostname."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # A new client without a hostname triggers a reread, which is empty.
    file_read = mock_ubus.return_value.file_read
    file_read.return_value = {"data": ""}
    mock_ubus.return_value.get_hostapd_clients.side_effect = lambda interface: {
        "clients": {
            MAC_PHONE: {"authorized": True},
            MAC_LAPTOP: {"authorized": True},
            MAC_GUEST: {"authorized": True},
        }
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert file_read.call_count == 2
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["host_name"] == "my-phone"
    phone = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_config_entry.entry_id
    )
    assert phone is not None
    assert phone.name == "my-phone"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_migration_merges_entries_into_hub(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test legacy entries are merged into the hub with their data as subentries."""
    _mock, ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_entry.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    # A tracker and device the legacy entry created before the migration,
    # which runs in component setup, before any entry is set up.
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=legacy_entry.entry_id,
        connections={
            (dr.CONNECTION_NETWORK_MAC, MAC_PHONE),
            (dr.CONNECTION_UPNP, "00000000-1111"),
        },
    )
    entity = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=legacy_entry,
        device_id=legacy_device.id,
        disabled_by=None,
    )
    entity_id = entity.entity_id
    # A registry entry which is not this integration's tracker: the
    # re-parent skips it, so the entry's removal deletes it with it.
    entity_registry.async_get_or_create(
        "select",
        "mock",
        "mock-select-1",
        config_entry=legacy_entry,
    )
    hub_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Only the hub remains, with a subentry per legacy router.
    assert hass.config_entries.async_entries(DOMAIN) == [hub_entry]
    assert hub_entry.data == {}
    assert {subentry.unique_id for subentry in hub_entry.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    # The tracker was re-parented to the hub with the hub's device.
    assert entity_registry.async_get(entity_id).config_entry_id == hub_entry.entry_id
    assert device_registry.async_get(legacy_device.id) is not None
    assert device_registry.async_get(legacy_device.id).config_entry_id == (
        hub_entry.entry_id
    )
    assert (
        entity_registry.async_get_entity_id("select", "mock", "mock-select-1") is None
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME


async def test_startup_migration_skips_entry_merging_into_hub(
    hass: HomeAssistant,
) -> None:
    """Test the startup migration leaves alone an entry which is merging into the hub.

    The entry's own merge owns it and settles and normalizes the hub
    through public reloads which queue on the hub's setup lock, so
    migrating it in turn would wait on the entry's setup lock which the
    merge waits on in turn.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        entry_id="00000000000000000000000000A",
    )
    hub.add_to_hass(hass)
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    manager = HubLifecycleManager(hass)
    hass.data[DATA_UBUS] = manager

    # The hub's setup reserves the hub, and the legacy entry's setup
    # starts while the startup consolidation is in flight: its merge
    # marks the entry, transfers it in place, and drives the hub's
    # public reloads. The consolidation runs inside one of those
    # reloads, as in the race the skip protects against.
    assert await manager.async_entry_setup(hub) is False
    merging_seen = False
    left_to_its_merge = False

    async def _migrate_during_reload(entry_id: str) -> bool:
        nonlocal merging_seen, left_to_its_merge
        # A successful reload leaves the hub loaded, as real core does.
        hub._async_set_state(hass, ConfigEntryState.LOADED, None)
        merging_seen = legacy.entry_id in manager._merging
        await manager.async_migrate()
        left_to_its_merge = (
            hass.config_entries.async_get_entry(legacy.entry_id) is legacy
        )
        return True

    with patch.object(hass.config_entries, "async_reload", _migrate_during_reload):
        assert await manager.async_entry_setup(legacy) is True
    await hass.async_block_till_done()

    # The merging entry is left to its own merge: the consolidation saw
    # it marked and left it in place, and the merge removed it once its
    # setup finished.
    assert merging_seen
    assert left_to_its_merge
    assert hass.config_entries.async_get_entry(legacy.entry_id) is None
    assert {sub.unique_id for sub in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }


def test_reparent_keeps_earlier_device_match() -> None:
    """Test reparenting consolidates a device the hub matches on one connection.

    The device shares one MAC with the hub's device and holds another
    connection nothing else has: the two devices are consolidated into
    one before anything is claimed, so the match is kept and no member is
    left behind to collide with the survivor's claim.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
    )
    # The device holds two MACs: the phone's is on the hub's device, the
    # guest's is on nothing else.
    legacy_device = MagicMock(spec=dr.DeviceEntry)
    legacy_device.id = "legacy-device"
    legacy_device.config_entry_id = legacy.entry_id
    legacy_device.connections = {
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE),
        (dr.CONNECTION_NETWORK_MAC, MAC_GUEST),
    }
    legacy_device.identifiers = set()
    legacy_device.name_by_user = None
    legacy_device.area_id = None
    legacy_device.disabled_by = None
    legacy_device.created_at = dt_util.utcnow() - timedelta(seconds=1)
    hub_device = MagicMock(spec=dr.DeviceEntry)
    hub_device.id = "hub-device"
    hub_device.config_entry_id = hub.entry_id
    hub_device.connections = {(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)}
    hub_device.identifiers = {(DOMAIN, MAC_PHONE)}
    hub_device.name_by_user = None
    hub_device.area_id = None
    hub_device.disabled_by = None
    hub_device.created_at = dt_util.utcnow()
    device_registry = MagicMock(spec=dr.DeviceRegistry)
    devices = {"legacy-device": legacy_device, "hub-device": hub_device}
    device_registry.devices = list(devices.values())
    device_registry.async_get.side_effect = lambda device_id, **kwargs: devices.get(
        device_id
    )
    entity_registry = MagicMock(spec=er.EntityRegistry)

    with (
        patch.object(
            dr, "async_entries_for_config_entry", return_value=[legacy_device]
        ),
        patch.object(er, "async_entries_for_config_entry", return_value=[]),
        patch.object(er, "async_entries_for_device", return_value=[]),
    ):
        _async_reparent(
            hub,
            legacy,
            device_registry,
            entity_registry,
            {hub.entry_id, legacy.entry_id},
        )

    # The older device survives with the hub device's identity and moves
    # to the hub; the hub device is removed before the claim, so nothing
    # collides.
    device_registry.async_remove_device.assert_called_once_with("hub-device")
    device_registry.async_update_device.assert_has_calls(
        [
            call(
                "legacy-device",
                new_connections=legacy_device.connections,
                new_identifiers=hub_device.identifiers,
            ),
            call("legacy-device", new_config_entry_id=hub.entry_id),
        ]
    )


def test_reparent_consolidates_multiple_device_matches() -> None:
    """Test reparenting merges a device's several hub device matches into one.

    A device which matches two hub devices must consolidate them into one
    first, or moving it into the hub collides with the match left alive
    instead of merging into it.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
    )
    # The device holds two MACs, each on its own hub device.
    legacy_device = MagicMock(spec=dr.DeviceEntry)
    legacy_device.id = "legacy-device"
    legacy_device.config_entry_id = legacy.entry_id
    legacy_device.connections = {
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE),
        (dr.CONNECTION_NETWORK_MAC, MAC_GUEST),
    }
    legacy_device.identifiers = set()
    legacy_device.name_by_user = None
    legacy_device.area_id = None
    legacy_device.disabled_by = None
    legacy_device.created_at = dt_util.utcnow() - timedelta(minutes=1)
    hub_device_a = MagicMock(spec=dr.DeviceEntry)
    hub_device_a.id = "hub-device-a"
    hub_device_a.config_entry_id = hub.entry_id
    hub_device_a.connections = {(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)}
    hub_device_a.identifiers = {(DOMAIN, MAC_PHONE)}
    hub_device_a.name_by_user = None
    hub_device_a.area_id = None
    hub_device_a.disabled_by = None
    hub_device_a.created_at = dt_util.utcnow()
    hub_device_b = MagicMock(spec=dr.DeviceEntry)
    hub_device_b.id = "hub-device-b"
    hub_device_b.config_entry_id = hub.entry_id
    hub_device_b.connections = {(dr.CONNECTION_NETWORK_MAC, MAC_GUEST)}
    hub_device_b.identifiers = {(DOMAIN, MAC_GUEST)}
    hub_device_b.name_by_user = None
    hub_device_b.area_id = None
    hub_device_b.disabled_by = None
    hub_device_b.created_at = dt_util.utcnow() - timedelta(seconds=1)
    device_registry = MagicMock(spec=dr.DeviceRegistry)
    devices = {
        "legacy-device": legacy_device,
        "hub-device-a": hub_device_a,
        "hub-device-b": hub_device_b,
    }
    device_registry.devices = list(devices.values())
    device_registry.async_get.side_effect = lambda device_id, **kwargs: devices.get(
        device_id
    )
    entity_registry = MagicMock(spec=er.EntityRegistry)

    with (
        patch.object(
            dr, "async_entries_for_config_entry", return_value=[legacy_device]
        ),
        patch.object(er, "async_entries_for_config_entry", return_value=[]),
        patch.object(er, "async_entries_for_device", return_value=[]),
    ):
        _async_reparent(
            hub,
            legacy,
            device_registry,
            entity_registry,
            {hub.entry_id, legacy.entry_id},
        )

    # Both hub devices were consolidated into the legacy device, which
    # survived as the older device and moved to the hub with the group's
    # identities, claimed only after the members were removed.
    device_registry.async_remove_device.assert_any_call("hub-device-a")
    device_registry.async_remove_device.assert_any_call("hub-device-b")
    device_registry.async_update_device.assert_any_call(
        "legacy-device",
        new_connections=(
            legacy_device.connections
            | hub_device_a.connections
            | hub_device_b.connections
        ),
        new_identifiers=(
            legacy_device.identifiers
            | hub_device_a.identifiers
            | hub_device_b.identifiers
        ),
    )
    device_registry.async_update_device.assert_any_call(
        "legacy-device", new_config_entry_id=hub.entry_id
    )


def test_reparent_consolidates_sibling_devices_on_migrated_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test reparenting merges a sibling device the group reaches through the hub's.

    The entry's two devices each share a different connection with the
    hub's device, so the group spans all three; a member left behind on
    the entry would collide with the survivor's claim, which is made
    only after every member is removed.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
    )
    hub.add_to_hass(hass)
    legacy.add_to_hass(hass)
    # The entry's two devices each share one connection with the hub's
    # device, which holds both.
    device_registry.async_get_or_create(
        config_entry_id=hub.entry_id,
        connections={
            (dr.CONNECTION_NETWORK_MAC, MAC_PHONE),
            (dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP),
        },
    )
    device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP)},
    )

    _async_reparent(
        hub,
        legacy,
        device_registry,
        entity_registry,
        {hub.entry_id, legacy.entry_id},
    )

    # The group merged into one device on the hub with both connections,
    # so nothing is left on the entry to collide with the claim.
    assert len(device_registry.devices) == 1
    survivor = next(iter(device_registry.devices))
    assert survivor.config_entry_id == hub.entry_id
    assert survivor.connections == {
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE),
        (dr.CONNECTION_NETWORK_MAC, MAC_LAPTOP),
    }


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_late_hub_consolidates_disabled_entries(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a hub created by a YAML import after startup merges disabled entries.

    With every entry disabled the startup consolidation has no hub to
    consolidate into, so a YAML import creates one; disabled entries
    which still hold tracker ids must merge into it, or the old ids
    keep the hub from reporting shared clients.
    """
    _mock, ubus = mock_ubus_by_host
    legacy_a = MockConfigEntry(
        domain=DOMAIN,
        entry_id="00000000000000000000000000A",
        data=MOCK_CONFIG,
        title=MOCK_HOST,
    )
    legacy_a.disabled_by = ConfigEntryDisabler.USER
    legacy_a.add_to_hass(hass)
    legacy_b = MockConfigEntry(
        domain=DOMAIN,
        entry_id="00000000000000000000000000B",
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
    )
    legacy_b.disabled_by = ConfigEntryDisabler.USER
    legacy_b.add_to_hass(hass)

    # The entry tracked the client before it was disabled, so its
    # tracker and device ids remain in the registries.
    device = device_registry.async_get_or_create(
        config_entry_id=legacy_b.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    tracker = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=legacy_b,
        device_id=device.id,
    )
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }

    # The YAML platform import creates the hub, as the startup
    # consolidation ran with every entry disabled.
    assert await async_setup_component(
        hass,
        DEVICE_TRACKER_DOMAIN,
        {
            DEVICE_TRACKER_DOMAIN: [
                {
                    "platform": DOMAIN,
                    CONF_HOST: MOCK_HOST_C,
                    CONF_USERNAME: "root",
                    CONF_PASSWORD: "password",
                }
            ]
        },
    )
    await hass.async_block_till_done()

    # The disabled entries merged into the hub, with a warning per
    # transferred router; the hub polls all three routers.
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    hub = entries[0]
    assert hub.source == SOURCE_IMPORT
    assert hub.state is ConfigEntryState.LOADED
    assert {subentry.unique_id for subentry in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
        MOCK_HOST_C,
    }
    for host in (MOCK_HOST, MOCK_HOST_B):
        subentry = next(
            subentry
            for subentry in hub.subentries.values()
            if subentry.unique_id == host
        )
        issue = issue_registry.async_get_issue(
            DOMAIN, f"migration_disabled_entry_{subentry.subentry_id}"
        )
        assert issue is not None
        assert issue.translation_key == "migration_disabled_entry"
        assert issue.translation_placeholders == {"host": host}

    # The old tracker id now belongs to the hub, so the hub reports
    # the shared client through it.
    assert entity_registry.async_get(tracker.entity_id).config_entry_id == hub.entry_id
    assert device_registry.async_get(device.id).config_entry_id == hub.entry_id
    assert hass.states.get(tracker.entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_late_hub_merge_normalizes_raw_case_tracker_ids(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a raw-case tracker id is normalized when merging into a hub.

    The hub's device tracker already ran its one-time unique-id
    normalization when the hub was set up, so the merge reloads the
    hub to normalize the tracker ids it moves over; left raw, the id
    would track as a duplicate of the lowercase sighting.
    """
    _mock, ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    # A tracker from before MACs were normalized keeps the raw case.
    legacy_tracker = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=legacy,
    )
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }

    # Merging the entry into the loaded hub removes it and leaves one
    # tracker for the client; the transfer's follow-up is a background
    # task, so wait for it to poll the transferred router.
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not hass.config_entries.async_get_entry(legacy.entry_id)
    assert hub.state is ConfigEntryState.LOADED

    # The hub's reload normalized the raw-case id: one tracker for the
    # client, on the hub, with the lowercase unique id and the legacy
    # entity id, instead of a duplicate of the lowercase sighting.
    trackers = [
        registry_entry
        for registry_entry in entity_registry.entities.values()
        if registry_entry.domain == DEVICE_TRACKER_DOMAIN
        and registry_entry.platform == DOMAIN
    ]
    assert len(trackers) == 1
    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE)
        == legacy_tracker.entity_id
    )
    assert (
        entity_registry.async_get_entity_id(
            DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE.upper()
        )
        is None
    )
    assert hass.states.get(legacy_tracker.entity_id).state == STATE_HOME


async def test_late_hub_merge_setup_failure_keeps_entrant(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a hub whose reload fails to set up keeps the entrant.

    The merge drives the hub through a reload, and a failed setup leaves
    the hub unable to poll a merged router: the entrant keeps its
    configuration, sets up standalone on its own coordinator, and a
    repair points at the failed hub, so the next startup migration
    retries the merge once the hub is healthy.
    """
    _mock, ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    real_setup = ConfigEntries.async_setup

    async def fail_hub_setup(entry_id: str, _lock: bool = True) -> bool:
        # The hub's reload fails; model core's bookkeeping, which
        # leaves the entry in SETUP_ERROR. Other entries set up as
        # usual.
        if entry_id == hub.entry_id and not _lock:
            hub._async_set_state(hass, ConfigEntryState.SETUP_ERROR, None)
            return False
        return await real_setup(hass.config_entries, entry_id, _lock=_lock)

    with patch.object(
        ConfigEntries, "async_setup", side_effect=fail_hub_setup
    ) as mock_setup:
        assert await hass.config_entries.async_setup(legacy.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The hub's reload was attempted and failed, and the merge backed
    # off of it: the hub keeps its own router, the entrant polls its
    # own, and the repair points at the failed hub.
    assert any(
        call.args[0] == hub.entry_id and call.kwargs.get("_lock") is False
        for call in mock_setup.call_args_list
    )
    assert hub.state is ConfigEntryState.SETUP_ERROR
    assert {sub.unique_id for sub in hub.subentries.values()} == {MOCK_HOST}
    assert hass.config_entries.async_get_entry(legacy.entry_id) is legacy
    assert legacy.state is ConfigEntryState.LOADED
    subentry = next(iter(legacy.subentries.values()))
    assert subentry.unique_id == MOCK_HOST_B
    assert subentry.data == MOCK_HOST_CONFIG_B
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count > 0
    issue = issue_registry.async_get_issue(
        DOMAIN, f"migration_failed_{legacy.entry_id}"
    )
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.ERROR
    assert issue.translation_key == "migration_failed"
    assert issue.config_entry_id == legacy.entry_id
    assert issue.translation_placeholders == {"host": MOCK_HOST_B}


async def test_late_merge_enables_hub_polling(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test merging a polling entry into a polling-disabled hub flips the hub.

    The subentries cannot carry a polling preference, so the hub's own
    routers start polling with a warning per subentry.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        pref_disable_polling=True,
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    hub_subentry = next(iter(hub.subentries.values()))

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hub.pref_disable_polling is False
    assert hub.state is ConfigEntryState.LOADED
    assert {sub.unique_id for sub in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    issue = issue_registry.async_get_issue(
        DOMAIN, f"migration_polling_enabled_{hub_subentry.subentry_id}"
    )
    assert issue is not None
    assert issue.translation_key == "migration_polling_enabled"
    assert issue.config_subentry_id == hub_subentry.subentry_id


async def test_migration_polling_enabled_issue_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the polling migration warning is fixable with a confirm step.

    Confirming dismisses the warning without changing configuration; the
    issue is linked to the subentry, so deleting the subentry still
    clears it the old way.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        pref_disable_polling=True,
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    hub_subentry = next(iter(hub.subentries.values()))

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    issue_id = f"migration_polling_enabled_{hub_subentry.subentry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.is_fixable is True
    assert hub.pref_disable_polling is False

    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm"

    result = await process_repair_fix_flow(client, result["flow_id"], json={})
    assert result["type"] == FlowResultType.CREATE_ENTRY

    # Dismissing keeps the polling preference; only the warning goes.
    assert hub.pref_disable_polling is False
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_late_collision_only_merge_enables_hub_polling(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a collision-only merge that enables polling arms the hub's tick.

    The duplicate entrant transfers no router, so no subentry change
    signals a refresh; the flipped preference alone must arm the
    periodic tick, which the polling-disabled hub's reload left
    unscheduled.
    """
    _mock, ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        pref_disable_polling=True,
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # An identical duplicate is absorbed, as the hub keeps its copy;
    # a differing collision would keep the entrant in place, where its
    # own preference does not move the hub's.
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hub.pref_disable_polling is False
    assert hub.state is ConfigEntryState.LOADED
    assert {sub.unique_id for sub in hub.subentries.values()} == {MOCK_HOST}

    polls = ubus[MOCK_HOST].get_hostapd_clients.call_count
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count > polls


async def test_late_collision_kept_entrant_does_not_enable_hub_polling(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a collision-kept entrant does not move the hub's polling.

    A same-host entrant whose settings differ keeps its router on its
    own entry, where it keeps polling on its own preference: the merge
    must not flip the hub's polling, as the entrant's preference never
    reached the hub, and must not warn the hub's routers, which the
    change never touched.
    """
    _mock, ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        pref_disable_polling=True,
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG, CONF_USERNAME: "other"},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The entrant keeps its router on its own entry, polling on its
    # own preference; the hub's polling stands disabled, and no
    # warning points at the hub's untouched routers.
    assert hub.pref_disable_polling is True
    assert {sub.unique_id for sub in hub.subentries.values()} == {MOCK_HOST}
    assert all(
        issue.translation_key != "migration_polling_enabled"
        for issue in issue_registry.issues.values()
    )
    assert legacy.state is ConfigEntryState.LOADED
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count > 1


async def test_late_merge_kept_entrant_transfer_enables_hub_polling(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a collision-kept entrant's transfer moves the hub's polling.

    The entrant's colliding router stays on its own entry, but its
    novel router transfers to the hub, where it polls on the hub's
    preference: the entrant's own preference must move the hub's for
    it, or the transferred router would poll off and stand stale. The
    loaded hub's follow-up refresh arms the periodic tick the flip
    enables, as the hub's interval tick stood disarmed on its off
    preference.
    """
    _mock, ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        pref_disable_polling=True,
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    hub_subentry = next(iter(hub.subentries.values()))

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
        subentries_data=[
            router_subentry_data({**MOCK_CONFIG, CONF_USERNAME: "other"}),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    legacy.add_to_hass(hass)
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The colliding router kept the entrant, but its novel router
    # transferred to the hub, where the entrant's polling keeps it
    # fresh: the hub polls, and its untouched router gets the
    # warning.
    assert hub.pref_disable_polling is False
    assert {sub.unique_id for sub in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_C,
    }
    issue = issue_registry.async_get_issue(
        DOMAIN, f"migration_polling_enabled_{hub_subentry.subentry_id}"
    )
    assert issue is not None
    assert issue.translation_key == "migration_polling_enabled"
    assert legacy.state is ConfigEntryState.LOADED
    assert {sub.unique_id for sub in legacy.subentries.values()} == {MOCK_HOST}
    # The follow-up refresh polled the transferred router and armed
    # the periodic tick the flip enabled, so the interval keeps
    # polling it without a restart.
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count > 0
    polls = ubus[MOCK_HOST_C].get_hostapd_clients.call_count
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count > polls


async def test_migration_collision_kept_entry_does_not_enable_hub_polling(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entry the migration keeps in place does not move the hub.

    A legacy entry whose router collides on the hub with differing
    settings keeps its router on its own entry, where it keeps polling
    on its own preference: neither the migration's transfer nor the
    entry's own merge may flip the hub's polling, as the entrant was
    never absorbed, and no warning may point at the hub's routers,
    which the change never touched.
    """
    _mock, ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        pref_disable_polling=True,
    )
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG, CONF_USERNAME: "other"},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    hub.add_to_hass(hass)
    legacy.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The migration left the entrant in place for its own setup, and
    # the setup's merge kept it: its router polls on its own entry, on
    # its own preference, and the hub's polling stands disabled, with
    # no warning on the hub's untouched routers.
    assert hub.pref_disable_polling is True
    assert {sub.unique_id for sub in hub.subentries.values()} == {MOCK_HOST}
    assert all(
        issue.translation_key != "migration_polling_enabled"
        for issue in issue_registry.issues.values()
    )
    assert legacy.state is ConfigEntryState.LOADED
    # The kept entry's first poll may have stood behind the hub's
    # in-flight poll, which the queue skips: let the queue drain, then
    # the kept entry's own tick polls on its own preference, while the
    # hub's tick stands disarmed on its off preference.
    await _yield_until(
        lambda: poll_queue(hass).async_pending_poll(MOCK_HOST) is None,
        "the queue drained",
    )
    polls = ubus[MOCK_HOST].get_hostapd_clients.call_count
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await _yield_until(
        lambda: ubus[MOCK_HOST].get_hostapd_clients.call_count > polls,
        "the kept entry's tick polled on its own preference",
    )


async def test_late_merge_hub_removed_mid_merge(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a hub removal queued while the merge reloads it leaves nothing.

    The removal waits on the hub's setup lock the merge's reload holds,
    so it runs as soon as the merge is done; the hub's routers went
    with it, the merged entry is removed as usual, and no repair is
    left behind.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    real_setup = ConfigEntries.async_setup

    async def setup_and_queue_removal(entry_id: str, _lock: bool = True) -> bool:
        # The user removes the hub while the merge reloads it; the
        # removal queues on the hub's setup lock the merge holds.
        if entry_id == hub.entry_id:
            hass.async_create_task(hass.config_entries.async_remove(hub.entry_id))
        return await real_setup(hass.config_entries, entry_id, _lock=_lock)

    with patch.object(
        ConfigEntries, "async_setup", side_effect=setup_and_queue_removal
    ):
        assert await hass.config_entries.async_setup(legacy.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.async_get_entry(hub.entry_id)
    assert not hass.config_entries.async_get_entry(legacy.entry_id)
    assert issue_registry.issues == {}


async def test_late_hub_merge_waits_for_inflight_reload(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test a late entry setup racing an in-flight hub merge waits for it.

    A late merge reloads the hub, so during the reload the hub is not
    loaded; a second entry set up in that window must wait for the
    merge to finish and merge into the reloaded hub, instead of
    starting a poller of its own.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    legacy_a = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_a.add_to_hass(hass)
    legacy_b = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_C,
        title=MOCK_HOST_C,
        entry_id="00000000000000000000000000C",
    )
    legacy_b.add_to_hass(hass)

    reload_started = asyncio.Event()
    reload_release = asyncio.Event()
    real_setup = ConfigEntries.async_setup

    async def gated_setup(entry_id: str, _lock: bool = True) -> bool:
        # Hold the hub in its unloaded state, so the second setup
        # races the in-flight hub reload.
        if entry_id == hub.entry_id:
            reload_started.set()
            await reload_release.wait()
        return await real_setup(hass.config_entries, entry_id, _lock=_lock)

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_setup",
        side_effect=gated_setup,
    ):
        setup_a = hass.async_create_task(
            hass.config_entries.async_setup(legacy_a.entry_id)
        )
        await reload_started.wait()
        setup_b = hass.async_create_task(
            hass.config_entries.async_setup(legacy_b.entry_id)
        )
        # Let the second setup reach its merge decision while the hub
        # is mid-reload.
        for _ in range(100):
            await asyncio.sleep(0)
            if legacy_b.state is ConfigEntryState.SETUP_IN_PROGRESS:
                break
        assert legacy_b.state is ConfigEntryState.SETUP_IN_PROGRESS
        reload_release.set()
        assert await asyncio.gather(setup_a, setup_b) == [True, True]
    await hass.async_block_till_done()

    # Both late entries merged into the reloaded hub; no second poller.
    assert [entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)] == [
        hub.entry_id
    ]
    assert {subentry.unique_id for subentry in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
        MOCK_HOST_C,
    }


async def test_entry_becomes_hub_after_hub_removal(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test an entry set up after the hub is removed reserves the hub itself.

    The hub identity dies with the hub entry, so a late entry must reserve
    the hub for itself instead of merging into the removed entry.
    """
    _mock, ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await hass.config_entries.async_remove(hub.entry_id)
    await hass.async_block_till_done()

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The late entry reserved the hub for itself and polls its own router.
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.state is ConfigEntryState.LOADED
    assert {sub.unique_id for sub in legacy.subentries.values()} == {MOCK_HOST_B}
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reconfigured_unreachable_router_stays_unhealthy(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test reconfiguring an unreachable router keeps its unhealthy state.

    The health record belongs to the host, so a same-host reconfigure must
    not drop the router's failed flag: missing health defaults to healthy,
    so dropping it would let its stale sightings publish the client home
    before the router answers on the new configuration.
    """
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
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    with HeldPolls(ubus, hass) as held:
        # The router becomes unreachable; its sightings no longer count.
        held.fail(MOCK_HOST, ConnectionError)
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

        # Reconfigure the same host while it is unreachable; the
        # reconfigure's refresh polls it again.
        held.fail(MOCK_HOST, ConnectionError("unreachable"))
        subentry = next(iter(mock_config_entry.subentries.values()))
        data = dict(subentry.data)
        data[CONF_PASSWORD] = "new-password"
        hass.config_entries.async_update_subentry(
            mock_config_entry, subentry, data=data
        )
        await held.await_started(MOCK_HOST)

        # An unrelated entry update signals the trackers while the
        # router's poll is still in flight.
        hass.config_entries.async_update_entry(
            mock_config_entry, options={CONF_CONSIDER_HOME: 300}
        )
        await hass.async_block_till_done()

        # The router never answered on the new configuration, so its
        # stale sighting must not publish the client home.
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("new_data", "recovery_state", "expected_source"),
    [
        pytest.param(
            {**MOCK_CONFIG, CONF_PASSWORD: "new-password"},
            STATE_HOME,
            MOCK_HOST,
            id="same_host",
        ),
        pytest.param(MOCK_HOST_CONFIG_B, STATE_NOT_HOME, None, id="different_host"),
    ],
)
async def test_reconfigure_retains_sightings_only_for_the_same_host(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    new_data: dict[str, Any],
    recovery_state: str,
    expected_source: str | None,
) -> None:
    """Test a mid-tick reconfigure keeps or clears the carried sightings.

    The subentry is reconfigured while its poll is held in flight:
    the poll settles under the stale signature and is discarded, so
    the reconfigured host's first poll is the next one submitted for
    it, and it sees no clients. The carried sightings stand for the
    same host, and are dropped with the old host's records for a new
    one: the client stands home on its carried stamp, and away on
    the complete empty view.
    """
    _mock, ubus = mock_ubus_by_host
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = mock_config_entry.runtime_data
    subentry = next(iter(mock_config_entry.subentries.values()))
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME
    stamp = coordinator.data[MAC_PHONE][subentry.subentry_id].last_seen

    # The next tick's poll is held in flight, and the router no
    # longer sees the client.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        # No poll has settled since the setup, so the published view
        # still stands on the setup stamp, and the client is home.
        assert hass.states.get(entity_id).state == STATE_HOME
        # The subentry is reconfigured mid-tick; its poll settles
        # under the stale signature and is discarded, so the
        # reconfigured host's first poll is the next one submitted
        # for it.
        hass.config_entries.async_update_subentry(
            mock_config_entry, subentry, data={**subentry.data, **new_data}
        )
        await hass.async_block_till_done()
        await held.settle(MOCK_HOST)
        # The reconfigured host's poll stands in flight on the next
        # submit: the reconfigure's refresh started it for a new
        # host, and the next tick does for the same one, whose
        # follow-up rode the in-flight tick poll.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(new_data[CONF_HOST])
        await held.settle(new_data[CONF_HOST])
        await hass.async_block_till_done(wait_background_tasks=True)
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == recovery_state
        assert state.attributes.get("source") == expected_source
        # The recovery poll saw no clients, so a surviving stamp is
        # the carried one, never a fresh one from the reconfigured
        # router.
        stamp_now = coordinator.data.get(MAC_PHONE, {}).get(subentry.subentry_id)
        assert stamp_now is None or stamp_now.last_seen == stamp


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_keep_home_stands_with_polling_disabled(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a no-poll tracker stays home past its keep-home window.

    With polling disabled there is no interval tick to anchor a
    window, so consider_home is effectively indefinite: the sighting
    stands until a poll replaces it. Time passing alone re-evaluates
    nothing, so the tracker stays home rather than lapsing.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The sighting ages past the configured window, but with polling
    # disabled no poll has replaced it, so the evidence stands and the
    # tracker stays home instead of lapsing.
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_keep_home_expiry_signals_with_polling_enabled(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker leaves home on its deadline between ticks.

    With polling enabled the periodic tick can land a full interval past
    the keep-home window, so the expiry must signal on the deadline
    itself, or the tracker stays home in the state machine.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        options={CONF_CONSIDER_HOME: 45},
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The router no longer sees the phone; the first tick is still inside
    # the window, so it re-signals nothing and the tracker stays home.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_HOME

    # The deadline lands between ticks: only the expiry signal can move
    # the tracker out of home before the next one.
    freezer.tick(timedelta(seconds=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_keep_home_expiry_rearms_for_next_deadline(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the expiry signal re-arms for the next keep-home deadline.

    The first deadline's signal must re-arm the timer for the later
    one, or the later client stays home in the state machine past its
    deadline until a tick happens to re-signal.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        options={CONF_CONSIDER_HOME: 45},
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME

    # The phone gives way to the laptop on the next tick, staggering
    # the two stamps and their deadlines. The merge keeps the phone's
    # sighting, but neither client is re-confirmed from here on.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop is not None
    assert hass.states.get(phone).state == STATE_HOME
    assert hass.states.get(laptop).state == STATE_HOME

    # The router sees neither from here, so the phone's deadline
    # arrives first: it leaves home on the established absence, and the
    # signal re-arms for the laptop's later deadline.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(phone).state == STATE_NOT_HOME
    assert hass.states.get(laptop).state == STATE_HOME

    # The re-armed signal reaches the laptop's own window: its stamp
    # leaves it, and the healthy router's re-polled empty view
    # establishes the absence.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(laptop).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_options_change_reschedules_expiry_signal(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test shrinking the keep-home window moves its expiry signal earlier.

    The window lives in the options, so shrinking it must reschedule the
    expiry on the earlier deadline: the pending signal, armed on the
    wider window, would expire the client too late.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        options={CONF_CONSIDER_HOME: 90},
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The router stops seeing the phone; the first tick is still inside
    # the wide window, so the client stands home.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_HOME

    # Shrink the window below the deadline the pending signal was armed
    # on. The client still stands within it, so the signal reschedules
    # to the earlier deadline instead of expiring the client now.
    hass.config_entries.async_update_entry(entry, options={CONF_CONSIDER_HOME: 45})
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_HOME

    # Past the rescheduled deadline, well before the original: the
    # signal fires on the earlier deadline, and the healthy router's
    # re-polled empty view establishes the absence.
    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unload_cancels_expiry_signal(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test unloading the entry cancels the keep-home expiry signal.

    The signal's handler belongs to the coordinator, so it must not
    outlive the entry's unload and fire against a removed coordinator.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    assert coordinator._expiry_handle is not None
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert coordinator._expiry_handle is None


async def test_unloaded_hub_cancels_subentry_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test unloading the hub cancels the subentry change's refresh.

    The refresh is owned by the entry, so unloading the hub mid-poll
    cancels it instead of letting the old coordinator settle the failed
    poll and create a credentials repair for an unloaded entry.
    """
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    subentry = next(iter(mock_config_entry.subentries.values()))

    # Reconfigure the credentials; the update listener refreshes right
    # away, and the refresh's poll is held.
    data = dict(subentry.data)
    data[CONF_PASSWORD] = "new-password"
    with HeldPolls(ubus, hass) as held:
        hass.config_entries.async_update_subentry(
            mock_config_entry, subentry, data=data
        )
        await held.await_started(MOCK_HOST)
        # Unload the hub while the refresh polls; the owned refresh
        # cancels.
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        # The refresh is gone; let the held poll fail with the
        # credentials denial, as the worker would have.
        held.fail(MOCK_HOST, InvalidCredentialsError("denied"))
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The refresh never settled the failed poll, so no repair was created
    # for the unloaded entry.
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"invalid_credentials_{subentry.subentry_id}"
        )
        is None
    )
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reload_discards_a_late_poll_and_repolls_the_host(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll an unload left running settles discarded for the reload.

    The unload cancels the coordinator, not the poll: the poll keeps
    running in the executor, and the reload's first tick skips the
    host as in flight instead of opening a concurrent ubus session,
    as poll() is not reentrant per host. The poll settles for the
    coordinator that started it, which the unload shut down, so its
    result is discarded: the host stands on no evidence until the
    next tick polls it fresh.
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
    assert phone_id is not None
    assert laptop_id is not None

    with HeldPolls(ubus, hass) as held:
        # Start the tick and hold both polls in flight, then let B
        # settle: only A's poll outlives the coordinator.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST_B)
        # The reload unloads the entry, which shuts the coordinator
        # down; A's poll keeps running in the executor. The reload is
        # not a hass task, so block_till_done would hang on it while
        # it waits for the settled poll.
        reload_task = asyncio.create_task(
            hass.config_entries.async_reload(two_router_hub.entry_id)
        )
        # The reload's first tick polls B fresh, but skips A as in
        # flight; B's held call proves the tick has started.
        await held.await_started(MOCK_HOST_B)
        assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_B)
        assert await reload_task
        await hass.async_block_till_done(wait_background_tasks=True)

    # A's poll settled for the shut-down coordinator, so its result
    # stands for nothing: the phone is grounded on no evidence until
    # the next tick polls A fresh, while B's fresh view keeps the
    # laptop home.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3
    assert hass.states.get(phone_id).state == STATE_UNAVAILABLE
    assert hass.states.get(laptop_id).state == STATE_HOME

    # The next tick polls A fresh, and the phone is home again.
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3
    assert hass.states.get(phone_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reconfigured_host_polls_fresh_once_its_stale_poll_settles(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a same-host reconfigure settles stale and re-polls fresh.

    The router's settings change while its poll is running, so the
    in-flight view was produced under settings the subentry no longer
    polls: the follow-up's tick skips the host as in flight instead
    of opening a concurrent session, as poll() is not reentrant per
    host, and publishes the retained view, which still stands for the
    host. The stale poll's result is discarded on its settle, and the
    host polls fresh under the new settings on the next tick.
    """
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = mock_config_entry.runtime_data
    phone_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone_id is not None
    assert hass.states.get(phone_id).state == STATE_HOME
    subentry = next(iter(mock_config_entry.subentries.values()))
    stamp = coordinator.data[MAC_PHONE][subentry.subentry_id].last_seen

    with HeldPolls(ubus, hass) as held:
        # Start the tick and hold its poll in flight, then reconfigure
        # the router's settings mid-tick, the host unchanged.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        hass.config_entries.async_update_subentry(
            mock_config_entry,
            subentry,
            data={**subentry.data, CONF_USERNAME: "other"},
        )
        followup = coordinator._followup
        assert followup is not None
        await followup
        # The follow-up's tick skipped the host as in flight, so the
        # retained view still stands for it, on its pre-reconfigure
        # stamp.
        assert hass.states.get(phone_id).state == STATE_HOME
        assert coordinator.data[MAC_PHONE][subentry.subentry_id].last_seen == stamp
        # The older settings' poll settles; its result stands only
        # for them, so it is discarded, stamping nothing.
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done()
        assert coordinator.data[MAC_PHONE][subentry.subentry_id].last_seen == stamp
        # The next tick polls the host fresh under the new settings.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.settle(MOCK_HOST)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(phone_id).state == STATE_HOME
    assert coordinator.data[MAC_PHONE][subentry.subentry_id].last_seen > stamp


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_followup_chases_a_skipped_reconfigure_with_polling_disabled(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a same-host reconfigure behind a running poll polls fresh, off.

    The router's settings change again while a poll of the same host
    from the first edit is still running: the edit's follow-up skips
    the host as in flight instead of opening a concurrent session, as
    poll() is not reentrant per host, and publishes the retained view.
    With polling disabled no interval tick exists to poll the new
    settings, so the follow-up's missed-change chase waits for the
    in-flight polls to settle, and polls the host fresh under the
    latest settings instead of leaving them unqueried.
    """
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, pref_disable_polling=True)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = mock_config_entry.runtime_data
    subentry = next(iter(mock_config_entry.subentries.values()))
    phone_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone_id is not None
    # The setup's first refresh polled the router, so the phone stands
    # on its setup-time sighting, within the keep-home window.
    assert hass.states.get(phone_id).state == STATE_HOME

    with HeldPolls(ubus, hass) as held:
        # A reconfigure starts a follow-up, whose tick polls the router.
        hass.config_entries.async_update_subentry(
            mock_config_entry,
            subentry,
            data={**subentry.data, CONF_USERNAME: "changed-once"},
        )
        followup = coordinator._followup
        assert followup is not None
        await held.await_started(MOCK_HOST)
        await followup
        # A second edit of the same router lands while the first
        # edit's poll still runs: the edit's follow-up skips the host
        # as in flight, as poll() is not reentrant per host, and its
        # missed-change chase waits for the in-flight poll.
        hass.config_entries.async_update_subentry(
            mock_config_entry,
            subentry,
            data={**subentry.data, CONF_USERNAME: "changed-twice"},
        )
        followup = coordinator._followup
        assert followup is not None
        await hass.async_block_till_done()
        assert "a poll for it is already in flight" in caplog.text
        # The follow-up's tick skipped the host, so it stands pending
        # on its chase while the older settings' poll runs; a settle
        # of it is discarded against the newer settings.
        assert not followup.done()
        ubus[MOCK_HOST].get_hostapd_clients.return_value = {
            "clients": {MAC_LAPTOP: {"authorized": True}}
        }
        await held.settle(MOCK_HOST)
        # The chase polled the host fresh under the new settings,
        # without an interval tick or a manual refresh.
        await held.await_started(MOCK_HOST)
        await held.settle(MOCK_HOST)
        await followup
        await hass.async_block_till_done(wait_background_tasks=True)

    # The chase polled the new settings, and no follow-up is left
    # pending, as the fresh poll polled under the settings the
    # subentry polls. The laptop stands home on the fresh view. The
    # phone, which the fresh poll's replace dropped from the view, is
    # away on the healthy router's established absence.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3
    assert coordinator._followup is None
    laptop_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop_id is not None
    state = hass.states.get(laptop_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST
    state = hass.states.get(phone_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_followup_chase_waits_only_for_the_missed_router(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
) -> None:
    """Test the missed-change chase does not wait on an unrelated router.

    Reconfiguring A while A and B are in flight: the chase's resubmit
    of A is blocked by A's in-flight poll alone, so it waits for that
    poll and a polling slot — not for the whole queue. Settling A
    re-polls it under the latest settings while B's unrelated poll is
    still held, where waiting on the queue would hold A's retry behind
    B and leave the new settings unqueried until B settles.
    """
    _mock, ubus = mock_ubus_by_host
    entry = two_router_hub
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    subentry_a = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )

    with HeldPolls(ubus, hass) as held:
        # The first edit's follow-up polls A and B, and finishes with
        # both holds in flight; the second edit lands behind them.
        hass.config_entries.async_update_subentry(
            entry, subentry_a, data={**subentry_a.data, CONF_USERNAME: "changed-once"}
        )
        followup = coordinator._followup
        assert followup is not None
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await followup
        # The second edit's follow-up skips A as in flight, and its
        # chase waits for A's poll and a slot — not for B's poll.
        hass.config_entries.async_update_subentry(
            entry, subentry_a, data={**subentry_a.data, CONF_USERNAME: "changed-twice"}
        )
        followup = coordinator._followup
        assert followup is not None
        await hass.async_block_till_done()
        assert not followup.done()
        # Settling A's stale-settings poll frees its host while B is
        # still held: the chase resubmits A under the latest settings
        # without waiting for B.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST)
        assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
        assert MOCK_HOST_B in held.held_hosts()
        # The chase's poll applies under the latest settings, and B's
        # unrelated poll settles after it.
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_B)
        await hass.async_block_till_done(wait_background_tasks=True)

    # A was polled under the hold twice more (the stale-settings poll
    # and the chase's), and B only once: the chase did not wait for it.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
    assert coordinator._followup is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tracker_removed_during_unload_is_not_rediscovered(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a tracker removed while its entry unloads is not re-discovered.

    The entry's own registry removal events still fire while it unloads,
    and the tracker's deferred re-discovery must not run in that window:
    the entry is going away, and a tracker re-added in it would outlive
    the unload as a ghost.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert hass.states.get(entity_id) is not None

    real_unload = hass.config_entries.async_unload_platforms_or_raise

    async def remove_and_unload(*args: Any, **kwargs: Any) -> None:
        # The tracker is removed while the unload holds the entry in
        # UNLOAD_IN_PROGRESS; its re-discovery is deferred to a loop
        # callback which fires in the same window.
        entity_registry.async_remove(entity_id)
        await hass.async_block_till_done()
        await real_unload(*args, **kwargs)

    with patch.object(
        hass.config_entries, "async_unload_platforms_or_raise", remove_and_unload
    ):
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    # The re-discovery was skipped while the entry unloaded, so the
    # removal stands.
    assert entity_registry.async_get(entity_id) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_failed_poll_counts_as_unreachable(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed poll counts as unreachable.

    The tick keeps settling the other routers; the failed router
    feeds no presence, so the client it last reported loses its
    grounding and becomes unavailable instead of staying home on its
    stale stamp, while the answered router's client keeps its fresh
    stamp.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert hass.states.get(phone).state == STATE_HOME
    assert hass.states.get(laptop).state == STATE_HOME

    # Hold the tick's polls; the first settles fresh, and the
    # second fails.
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST)
        held.fail(MOCK_HOST_B, UpdateFailed("the held poll failed"))
        await held.settle(MOCK_HOST_B)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The failed router feeds no presence, so its client loses its
    # grounding; the answered router's client keeps its fresh stamp.
    assert hass.states.get(laptop).state == STATE_UNAVAILABLE
    assert hass.states.get(phone).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_away_tracker_unavailable_when_router_fails_mid_refresh(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a stampless tracker goes unavailable at the failure's settle.

    A router failing while the refresh's other poll is still in
    flight must not hold the trackers hostage to the slowest settle:
    the failure's settle publishes the incomplete presence right away,
    so a tracker no router reports goes unavailable on that signal
    instead of standing not_home on the stale completeness until the
    other poll settles.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME

    # The client leaves both routers' tables, and a reconfigure's
    # follow-up re-polls them, so their evidence stands into the
    # stamp's expiry rather than latching.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=60))
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(entry, subentry, title="reconfigured")
    await hass.async_block_till_done(wait_background_tasks=True)

    # The sighting ages past the window on the expiry signal: both
    # routers answered empty after the re-poll, so the tracker is
    # away on the absence they establish.
    freezer.tick(DEFAULT_CONSIDER_HOME - timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(phone).state == STATE_NOT_HOME

    # A manual refresh polls both routers; one fails and settles
    # while the other poll is still held.
    assert await async_setup_component(hass, "homeassistant", {})
    with HeldPolls(ubus, hass) as held:
        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {"entity_id": phone},
        )
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        held.fail(MOCK_HOST, UpdateFailed("the held poll failed"))
        await held.settle(MOCK_HOST)
        # The failure's settle publishes the incomplete presence; the
        # tracker re-evaluates on that signal, before the other poll
        # settles.
        await _yield_until(
            lambda: hass.states.get(phone).state == STATE_UNAVAILABLE,
            "the failure's settle signalled nothing",
        )
        await held.settle(MOCK_HOST_B)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(phone).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_entity_waits_for_the_router_results(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a blocking entity update waits for the routers' results.

    A blocking homeassistant.update_entity call returns after the
    polls settle, so the next automation action reads the refreshed
    presence instead of the submitted-but-unsettled one: the update
    waits for the entry's routers' in-flight polls, while the
    interval tick stays nonblocking and publishes as it stands.
    """
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone_id is not None
    assert hass.states.get(phone_id).state == STATE_HOME
    assert await async_setup_component(hass, "homeassistant", {})

    # The client leaves the router's table, and the sighting ages out:
    # the phone stands away on the routers' empty views.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(phone_id).state == STATE_NOT_HOME

    # The client is back on the table, and the update's poll is held
    # in flight: the call does not return, and the state does not
    # change, until the settle lands.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    with HeldPolls(ubus, hass) as held:
        update = asyncio.create_task(
            hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": phone_id},
                blocking=True,
            )
        )
        await held.await_started(MOCK_HOST)
        # The update task gets the loop to return if it were going to:
        # the submit-and-return path finished within a few yields of
        # the poll starting, so a hundred yields leave no doubt.
        for _ in range(100):
            await asyncio.sleep(0)
        assert not update.done()
        assert hass.states.get(phone_id).state == STATE_NOT_HOME
        await held.settle(MOCK_HOST)
        await update
        # The call returned with the settle applied: the phone stands
        # home read straight after the call, without any yield.
        assert hass.states.get(phone_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_entity_waits_for_cap_deferred_routers(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the blocking update waits for the cap-deferred routers too.

    The tick defers the routers the cap turns down, and each settle's
    drain submits the next deferred router: a one-shot snapshot of the
    in-flight polls returns as soon as the tick's batch settles,
    leaving the caller to read a presence the deferred routers have not
    landed. The update re-snapshots after every batch, so it returns
    only once the last deferred router's poll has settled.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {"clients": {}}
    # Cap the polls at one, so the update's tick polls a single router
    # and defers the other two behind the settles' drains.
    monkeypatch.setattr(
        "homeassistant.components.ubus.poll_queue.MAX_CONCURRENT_POLLS", 1
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME
    assert await async_setup_component(hass, "homeassistant", {})

    # The phone leaves the first router's table, and the sighting ages
    # out on the routers' empty views: the update below brings it back
    # home, and must wait for the settles that land it.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(phone).state == STATE_NOT_HOME

    # The phone is back on the first router's table, and the update's
    # poll is held in flight: the call does not return, and the state
    # does not change, until the settles land.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    with HeldPolls(ubus, hass) as held:
        update = asyncio.create_task(
            hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": phone},
                blocking=True,
            )
        )
        await held.await_started(MOCK_HOST)
        # The tick polls the first router under the cap and defers the
        # other two behind the settles' drains.
        for _ in range(100):
            await asyncio.sleep(0)
        assert not update.done()
        assert hass.states.get(phone).state == STATE_NOT_HOME
        # The first settle drains the second router, which stands in
        # flight: a one-shot wait returned here, the re-snapshot waits
        # for it.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        for _ in range(100):
            await asyncio.sleep(0)
        assert not update.done()
        # The second settle drains the third, and only the third's
        # settle leaves the update nothing to wait for.
        await held.settle(MOCK_HOST_B)
        await held.await_started(MOCK_HOST_C)
        for _ in range(100):
            await asyncio.sleep(0)
        assert not update.done()
        await held.settle(MOCK_HOST_C)
        await update
        # The call returned with the settles applied: the phone stands
        # home read straight after the call, without any yield.
        assert hass.states.get(phone).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_entity_waits_for_its_own_round_not_later_ticks(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the blocking update waits for its own round, not later ticks'.

    With more routers than the cap and the polls held in flight, the
    manual refresh's round polls two routers and defers the third
    behind the settles' drains, and a periodic tick fires while the
    update waits: the tick polls a host whose first poll settled, and
    defers another. The update returns once its own round's polls and
    drains settle: with polls slower than the interval the queue never
    goes idle, and a wait that adopted the tick's polls would block
    the caller and its automation indefinitely.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {"clients": {}}
    # Cap the polls at two, so the update's round polls two routers
    # and defers the third behind the settles' drains.
    monkeypatch.setattr(
        "homeassistant.components.ubus.poll_queue.MAX_CONCURRENT_POLLS", 2
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME
    assert await async_setup_component(hass, "homeassistant", {})

    # The phone leaves the first router's table and the sighting ages
    # out: the phone stands away on the routers' empty views.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(phone).state == STATE_NOT_HOME

    # The phone is back on the third router's table, and the update's
    # round polls are held in flight: the third router stands behind
    # the cap, and only its drain-submitted poll lands the phone.
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    with HeldPolls(ubus, hass) as held:
        update = asyncio.create_task(
            hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": phone},
                blocking=True,
            )
        )
        # The round polls the first two routers and defers the third.
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        # The first settle drains the third router, which stands in
        # flight behind the second router's poll.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST_B)
        # A periodic tick fires while the update waits: the first
        # router's host stands idle, so the tick polls it again, and
        # defers the second behind the cap.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        for _ in range(100):
            await asyncio.sleep(0)
        assert not update.done()
        # The third router's settle lands the phone, and the update's
        # own round stands nothing more: the tick's polls are not its
        # to wait for.
        await held.settle(MOCK_HOST_C)
        for _ in range(100):
            await asyncio.sleep(0)
        assert update.done()
        await update
        # The call returned with the round's settles applied: the
        # phone stands home read straight after the call.
        assert hass.states.get(phone).state == STATE_HOME
        # The tick's poll and the drain of its deferral settle, so no
        # poll stands held at the test's end.
        await held.settle(MOCK_HOST)
        await held.settle(MOCK_HOST_B)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_entity_waits_for_a_deferral_drained_by_an_old_coordinators_settle(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the blocking update waits for a deferral an old coordinator's settle drains.

    After a reload the old coordinator's poll holds the queue's slots
    and its settle stands for no router — the old coordinator has
    shut down — so a drain that only ran on the settling coordinator's
    own results never ran: the new coordinator's deferred router stood
    unpolled, and the manual refresh returned without its result.
    Every settle on the shared queue drains the deferrals, and the
    update waits for the drained router's poll.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    # Cap the polls at one, so the reload's second router stands
    # deferred behind the old poll's slot.
    monkeypatch.setattr(
        "homeassistant.components.ubus.poll_queue.MAX_CONCURRENT_POLLS", 1
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME
    assert await async_setup_component(hass, "homeassistant", {})

    # The next tick's polls are held: the tick polls the first router
    # and defers the second behind the cap.
    with HeldPolls(ubus, hass) as held:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)

        # The reload: the old coordinator shuts down with its poll
        # still in flight, and the new coordinator's first refresh
        # defers the second router behind the in-flight poll. With no
        # poll settled under the new coordinator, the phone stands
        # ungrounded.
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert await hass.config_entries.async_setup(entry.entry_id)
        for _ in range(100):
            await asyncio.sleep(0)
        assert hass.states.get(phone).state == STATE_UNAVAILABLE

        # The manual refresh's round defers the second router behind
        # the old poll. Its settle stands for no router, but it frees
        # the slot: the drain it starts must poll the deferred router,
        # and the update must wait for that poll's result.
        update = asyncio.create_task(
            hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": phone},
                blocking=True,
            )
        )
        await held.settle(MOCK_HOST)
        for _ in range(100):
            await asyncio.sleep(0)
        # The old poll's settle drained the deferred router: its poll
        # stands in flight, and the update waits for it. A drain that
        # only ran on the settling coordinator's own results left the
        # update to return here, without the deferred router's result.
        assert not update.done()
        await held.await_started(MOCK_HOST_B)
        await held.settle(MOCK_HOST_B)
        await update
        # The call returned with the drained poll applied: the phone
        # stands home read straight after the call.
        assert hass.states.get(phone).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_entity_counts_a_deferral_that_settled_mid_wait(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the blocking update counts a deferral that settled mid-wait.

    A deferred router's drain poll can settle while the round's first
    router is still pending; the wait must count that settled poll as
    the deferral's answer, not miss it and keep the caller waiting on
    unrelated later polls — here a periodic tick's poll of a host whose
    first poll settled, held in flight after the round itself stands
    complete.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {"clients": {}}
    # Cap the polls at two, so the update's round polls two routers
    # and defers the third behind the settles' drains.
    monkeypatch.setattr(
        "homeassistant.components.ubus.poll_queue.MAX_CONCURRENT_POLLS", 2
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME
    assert await async_setup_component(hass, "homeassistant", {})

    # The phone leaves the second router's table and the sighting ages
    # out, and comes back: the update's poll of the second router
    # lands it, after the deferral's poll settled mid-wait.
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(phone).state == STATE_NOT_HOME
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }

    with HeldPolls(ubus, hass) as held:
        update = asyncio.create_task(
            hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": phone},
                blocking=True,
            )
        )
        # The round polls the first two routers and defers the third.
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)
        # The first settle drains the third router.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_C)
        # The deferral's poll settles while the second router is still
        # pending: the deferral stands answered.
        await held.settle(MOCK_HOST_C)
        # A periodic tick fires: it polls the first router's host again
        # and defers the third behind the cap — polls the wait's round
        # does not own.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)
        # The second router's settle completes the round: the wait has
        # nothing of its own left, and the tick's held poll is not its
        # to wait for.
        await held.settle(MOCK_HOST_B)
        for _ in range(100):
            await asyncio.sleep(0)
        assert update.done()
        await update
        # The call returned with the round's settles applied: the
        # phone stands home read straight after the call.
        assert hass.states.get(phone).state == STATE_HOME
        # The tick's poll and the drain of its deferral settle, so no
        # poll stands held at the test's end.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST_C)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_entity_waits_for_an_already_running_poll_of_its_router(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the blocking update waits for a poll already running on its router.

    The update's round overlaps the periodic poll of the router's host:
    the queue skips the submit while the host's poll is in flight, and
    the wait must stand that running poll for the router instead of
    returning stale presence before the router answers.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME
    assert await async_setup_component(hass, "homeassistant", {})

    with HeldPolls(ubus, hass) as held:
        # The periodic poll of the router's host is held in flight.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)

        # The update's round overlaps the running poll: the queue
        # skips its submit while the host is in flight.
        update = asyncio.create_task(
            hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": phone},
                blocking=True,
            )
        )
        for _ in range(100):
            await asyncio.sleep(0)
        # The wait stands the running poll for the router: the call has
        # not returned before the router answered. A wait that recorded
        # neither the running poll nor a deferral returned here, on
        # stale presence.
        assert not update.done()

        # The running poll's settle answers the router, and the call
        # returns with its result applied.
        await held.settle(MOCK_HOST)
        await update
        assert hass.states.get(phone).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_entity_counts_a_deferral_drained_into_a_later_rounds_record(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the blocking update counts a deferral drained into a later round's record.

    A periodic tick swaps in its own record before a settle drains a
    cap-deferred router: the drain writes the router's poll into the
    later round's record, which the waiting round does not hold. The
    wait adopts the deferral's poll wherever it stands, and counts its
    settle as the router's answer — not the unrelated later polls that
    stand in flight.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {"clients": {}}
    # Cap the polls at two, so the update's round polls two routers
    # and defers the third behind the settles' drains.
    monkeypatch.setattr(
        "homeassistant.components.ubus.poll_queue.MAX_CONCURRENT_POLLS", 2
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME
    assert await async_setup_component(hass, "homeassistant", {})

    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    with HeldPolls(ubus, hass) as held:
        # The update's round polls the first two routers and defers
        # the third.
        update = asyncio.create_task(
            hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": phone},
                blocking=True,
            )
        )
        await held.await_started(MOCK_HOST)
        await held.await_started(MOCK_HOST_B)

        # A periodic tick swaps in its own record: it skips the two
        # running polls and defers the third behind the cap.
        round_id = coordinator._submit_round
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        for _ in range(100):
            if coordinator._submit_round > round_id:
                break
            await asyncio.sleep(0)
        else:
            raise AssertionError("the tick did not run")

        # The first settle drains the deferred router: its poll is
        # recorded in the tick's record, which the waiting round does
        # not hold. The wait adopts it, and the deferral's settle
        # stands as the router's answer while the second router is
        # still pending.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST_C)

        # A later tick starts a poll of the first router's host and
        # holds it: a poll the waiting round neither submitted nor
        # deferred.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await held.await_started(MOCK_HOST)

        # The second router's settle completes the round: the wait has
        # counted the deferral's answer, and the later tick's held poll
        # is not its to wait for. A wait that saw the deferral's poll
        # only in the later round's record kept waiting here on the
        # unrelated held poll.
        await held.settle(MOCK_HOST_B)
        for _ in range(100):
            await asyncio.sleep(0)
        assert update.done()
        await update
        # The call returned with the round's settles applied: the
        # phone stands home read straight after the call.
        assert hass.states.get(phone).state == STATE_HOME

        # The later tick's poll and the drain of its deferral settle,
        # so no poll stands held at the test's end.
        await held.settle(MOCK_HOST)
        await held.await_started(MOCK_HOST_C)
        await held.settle(MOCK_HOST_C)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("hub_customizations", "legacy_customizations", "expected"),
    [
        pytest.param(
            (None, None), (None, None), ("legacy", "hub"), id="both-uncustomized"
        ),
        pytest.param(
            ("Hub Phone", "hall"),
            (None, None),
            ("hub", "legacy"),
            id="hub-customized",
        ),
        pytest.param(
            (None, None),
            ("My Phone", "bedroom"),
            ("legacy", "hub"),
            id="legacy-customized",
        ),
    ],
)
async def test_migration_device_collision_keeps_established_device(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    hub_customizations: tuple[str | None, str | None],
    legacy_customizations: tuple[str | None, str | None],
    expected: tuple[str, str],
) -> None:
    """Test a device collision keeps the established device's id and data.

    The device the user named or placed in an area is kept over the
    other; when neither is customized the older one wins, so its id,
    name, area and automation references survive the merge.
    """
    _mock, ubus = mock_ubus_by_host
    area_ids = {
        name: area_registry.async_create(name).id for name in ("hall", "bedroom")
    }
    # The hub must be the lowest entry id so it runs the migration.
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_entry.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    # A tracker and device the legacy entry created before the migration,
    # which runs in component setup, before any entry is set up.
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=legacy_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    device_registry.async_update_device(
        legacy_device.id,
        name_by_user=legacy_customizations[0],
        area_id=area_ids.get(legacy_customizations[1]),
    )
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=legacy_entry,
        device_id=legacy_device.id,
        disabled_by=None,
    )
    hub_entry.add_to_hass(hass)
    # The hub already holds a device for the client.
    hub_device = device_registry.async_get_or_create(
        config_entry_id=hub_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    device_registry.async_update_device(
        hub_device.id,
        name_by_user=hub_customizations[0],
        area_id=area_ids.get(hub_customizations[1]),
    )

    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    survivor_key, loser_key = expected
    devices = {"legacy": legacy_device, "hub": hub_device}
    customizations = {"legacy": legacy_customizations, "hub": hub_customizations}
    # The established device keeps its id and customizations.
    survivor = device_registry.async_get(devices[survivor_key].id)
    assert survivor is not None
    assert survivor.name_by_user == customizations[survivor_key][0]
    assert survivor.area_id == area_ids.get(customizations[survivor_key][1])
    assert device_registry.async_get(devices[loser_key].id) is None
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert entity_registry.async_get(entity_id).device_id == devices[survivor_key].id
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_migration_device_collision_keeps_merged_device_settings(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test a device collision unions labels and fills the survivor's gaps.

    A label on the losing device would be lost with it, and a name or
    area which only the loser carries would change name- or
    area-targeted actions, so both move to the survivor: the labels
    unioned, and the survivor's missing name or area filled in from
    the losers when they agree on one.
    """
    _mock, ubus = mock_ubus_by_host
    area = area_registry.async_create("bedroom")
    label_registry.async_create("router 2g")
    label_registry.async_create("phones")
    # The hub must be the lowest entry id so it runs the migration.
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_entry.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    # A named device the legacy entry created before the migration,
    # which runs in component setup, before any entry is set up.
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=legacy_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    device_registry.async_update_device(legacy_device.id, name_by_user="My Phone")
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=legacy_entry,
        device_id=legacy_device.id,
        disabled_by=None,
    )
    hub_entry.add_to_hass(hass)
    # The hub already holds a device for the client, placed in an area
    # and labelled.
    hub_device = device_registry.async_get_or_create(
        config_entry_id=hub_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    device_registry.async_update_device(
        hub_device.id,
        area_id=area.id,
        labels={"router_2g", "phones"},
    )

    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    survivor = device_registry.async_get(legacy_device.id)
    assert survivor is not None
    # The established legacy device wins and keeps its name, and the
    # hub device's area and labels move to it.
    assert survivor.name_by_user == "My Phone"
    assert survivor.area_id == area.id
    assert survivor.labels == {"router_2g", "phones"}
    assert device_registry.async_get(hub_device.id) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("disabled_key", "survivor_key"),
    [
        pytest.param("hub", "legacy", id="hub-disabled"),
        pytest.param("legacy", "hub", id="legacy-disabled"),
    ],
)
async def test_migration_device_collision_merges_disabled_device_away(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    disabled_key: str,
    survivor_key: str,
) -> None:
    """Test a device collision merges away the disabled device.

    The device the user disabled is the one which loses, so the client
    stays visible on the device the user did not hide.
    """
    _mock, ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_entry.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    # A tracker and device the legacy entry created before the migration,
    # which runs in component setup, before any entry is set up.
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=legacy_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=legacy_entry,
        device_id=legacy_device.id,
        disabled_by=None,
    )
    hub_entry.add_to_hass(hass)
    # The hub already holds a device for the client.
    hub_device = device_registry.async_get_or_create(
        config_entry_id=hub_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    devices = {"legacy": legacy_device, "hub": hub_device}
    device_registry.async_update_device(
        devices[disabled_key].id, disabled_by=dr.DeviceEntryDisabler.USER
    )

    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    survivor = device_registry.async_get(devices[survivor_key].id)
    assert survivor is not None
    assert survivor.disabled_by is None
    assert device_registry.async_get(devices[disabled_key].id) is None
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_registry.async_get(entity_id).device_id == survivor.id
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_migration_device_collision_keeps_older_device(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device collision without customizations keeps the older device.

    The older device's id, name, area and automation references survive
    the merge.
    """
    _mock, ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_entry.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    # Neither device is customized; the hub device predates the legacy
    # one, so it is the survivor.
    hub_entry.add_to_hass(hass)
    hub_device = device_registry.async_get_or_create(
        config_entry_id=hub_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    freezer.tick(timedelta(hours=1))
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=legacy_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=legacy_entry,
        device_id=legacy_device.id,
        disabled_by=None,
    )

    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get(hub_device.id) is not None
    assert device_registry.async_get(legacy_device.id) is None
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_registry.async_get(entity_id).device_id == hub_device.id
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_migration_device_collision_keeps_enabled_trackers_device(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test a device collision keeps the established tracker's device.

    The hub holds a disabled tracker with a normalized unique id and the
    legacy entry an enabled tracker with the pre-normalization case, so
    the legacy tracker survives the unique id migration; the merge must
    keep its customized device rather than delete it.
    """
    _mock, ubus = mock_ubus_by_host
    living_room = area_registry.async_create("living-room")
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_entry.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    # Pre-migration state: the legacy tracker predates MAC normalization,
    # so its unique id and device keep the client's raw case.
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=legacy_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    device_registry.async_update_device(
        legacy_device.id,
        name_by_user="My Phone",
        area_id=living_room.id,
    )
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=legacy_entry,
        device_id=legacy_device.id,
        disabled_by=None,
    )
    hub_entry.add_to_hass(hass)
    hub_device = device_registry.async_get_or_create(
        config_entry_id=hub_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=hub_entry,
        device_id=hub_device.id,
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The legacy device survived the merge with its customizations and was
    # re-parented to the hub; the hub's device was deleted.
    assert device_registry.async_get(hub_device.id) is None
    device = device_registry.async_get(legacy_device.id)
    assert device is not None
    assert device.config_entry_id == hub_entry.entry_id
    assert device.name_by_user == "My Phone"
    assert device.area_id == living_room.id
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert entity_registry.async_get(entity_id).device_id == legacy_device.id
    # The disabled hub tracker was removed by the unique id migration,
    # which lower-cased the surviving tracker's unique id.
    assert (
        entity_registry.async_get_entity_id(
            DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE.upper()
        )
        is None
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME


async def test_migration_moves_device_without_tracker(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device whose tracker was deleted moves to the hub with the entry."""
    _mock, ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    for host in (MOCK_HOST, MOCK_HOST_B):
        ubus[host].get_hostapd_clients.return_value = {"clients": {}}
    legacy_entry.add_to_hass(hass)
    # A device the legacy entry created before the migration, whose tracker
    # was deleted and whose client is no longer on any network: removing the
    # entry must not delete the device with it.
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=legacy_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    device_registry.async_update_device(legacy_device.id, name_by_user="My Phone")
    hub_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The entry is gone, but the device survived on the hub, untouched.
    assert hass.config_entries.async_entries(DOMAIN) == [hub_entry]
    device = device_registry.async_get(legacy_device.id)
    assert device is not None
    assert device.config_entry_id == hub_entry.entry_id
    assert device.name_by_user == "My Phone"
    # The client is not connected, so no tracker was recreated.
    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE)
        is None
    )


async def test_migration_disabled_entry_becomes_subentry(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a disabled legacy entry becomes an active subentry with a warning."""
    _mock, _ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG, title=MOCK_HOST)
    disabled_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_HOST_CONFIG_B, title=MOCK_HOST_B
    )
    disabled_entry.disabled_by = ConfigEntryDisabler.USER
    disabled_entry.add_to_hass(hass)
    hub_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_entries(DOMAIN) == [hub_entry]
    assert {subentry.unique_id for subentry in hub_entry.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    subentry = next(
        subentry
        for subentry in hub_entry.subentries.values()
        if subentry.unique_id == MOCK_HOST_B
    )
    issue = issue_registry.async_get_issue(
        DOMAIN, f"migration_disabled_entry_{subentry.subentry_id}"
    )
    assert issue is not None
    assert issue.translation_key == "migration_disabled_entry"
    assert issue.translation_placeholders == {"host": MOCK_HOST_B}
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.is_persistent
    assert issue.config_entry_id == hub_entry.entry_id
    assert issue.config_subentry_id == subentry.subentry_id

    # Deleting the subentry clears the warning.
    hass.config_entries.async_remove_subentry(hub_entry, subentry.subentry_id)
    await hass.async_block_till_done()
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_disabled_entry_{subentry.subentry_id}"
        )
        is None
    )


async def test_migration_disabled_entry_warns_each_transferred_router(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a disabled entry's transferred routers each get a warning.

    The hub polls every subentry, so all of a disabled entry's routers
    start being tracked when it is merged; subentries cannot be
    disabled, so each transferred router gets its own warning.
    """
    _mock, _ubus = mock_ubus_by_host
    legacy_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_HOST_CONFIG_B, title=MOCK_HOST_B
    )
    legacy_entry.add_to_hass(hass)
    disabled_entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    disabled_entry.disabled_by = ConfigEntryDisabler.USER
    disabled_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(legacy_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_entries(DOMAIN) == [legacy_entry]
    assert {subentry.unique_id for subentry in legacy_entry.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
        MOCK_HOST_C,
    }
    # Each of the disabled entry's routers is disclosed, tied to the
    # subentry which now polls it.
    for host in (MOCK_HOST, MOCK_HOST_C):
        subentry = next(
            subentry
            for subentry in legacy_entry.subentries.values()
            if subentry.unique_id == host
        )
        issue = issue_registry.async_get_issue(
            DOMAIN, f"migration_disabled_entry_{subentry.subentry_id}"
        )
        assert issue is not None
        assert issue.translation_placeholders == {"host": host}
        assert issue.config_subentry_id == subentry.subentry_id


async def test_migration_disabled_entry_issue_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the disabled-entry migration warning is fixable with a confirm step.

    Confirming dismisses the warning without touching the migrated
    subentry, which keeps being tracked on the hub.
    """
    _mock, _ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG, title=MOCK_HOST)
    disabled_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_HOST_CONFIG_B, title=MOCK_HOST_B
    )
    disabled_entry.disabled_by = ConfigEntryDisabler.USER
    disabled_entry.add_to_hass(hass)
    hub_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    subentry = next(
        subentry
        for subentry in hub_entry.subentries.values()
        if subentry.unique_id == MOCK_HOST_B
    )
    issue_id = f"migration_disabled_entry_{subentry.subentry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.is_fixable is True

    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm"

    result = await process_repair_fix_flow(client, result["flow_id"], json={})
    assert result["type"] == FlowResultType.CREATE_ENTRY

    # Dismissing keeps the subentry tracked; only the warning goes.
    assert {sub.unique_id for sub in hub_entry.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_migration_hub_polls_when_any_router_polled(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the hub keeps polling when any router polled on its own entry.

    The hub's polling preference acts on every router, so selecting an
    entry which had polling disabled would stop periodic updates for a
    router which was polling, leaving its presence state stale.
    """
    _mock, ubus = mock_ubus_by_host
    off_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
        pref_disable_polling=True,
    )
    polling_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_HOST_CONFIG_B, title=MOCK_HOST_B
    )
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    off_entry.add_to_hass(hass)
    polling_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(off_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The lowest-id entry is the hub, and its off preference is
    # reconciled so the polling router keeps being polled.
    assert hass.config_entries.async_entries(DOMAIN) == [off_entry]
    assert off_entry.pref_disable_polling is False
    assert {subentry.unique_id for subentry in off_entry.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The router stops seeing the phone; periodic polling must continue,
    # or the tracker would stay home on stale stamps.
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME


async def test_migration_hub_own_router_polling_enabled_warns(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the hub's own router gets the polling-enabled warning too.

    Reconciling the hub's polling preference enables its own router
    as well, so the notice must cover the hub's subentry, not only
    the transferred ones.
    """
    _mock, _ubus = mock_ubus_by_host
    off_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
        pref_disable_polling=True,
    )
    polling_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_HOST_CONFIG_B, title=MOCK_HOST_B
    )
    off_entry.add_to_hass(hass)
    polling_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(off_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_entries(DOMAIN) == [off_entry]
    assert off_entry.pref_disable_polling is False
    subentry = next(
        subentry
        for subentry in off_entry.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    issue = issue_registry.async_get_issue(
        DOMAIN, f"migration_polling_enabled_{subentry.subentry_id}"
    )
    assert issue is not None
    assert issue.translation_key == "migration_polling_enabled"
    assert issue.translation_placeholders == {"host": MOCK_HOST}
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.is_persistent
    assert issue.config_entry_id == off_entry.entry_id
    assert issue.config_subentry_id == subentry.subentry_id


async def test_migration_polling_disabled_entry_warns(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a router which had polling disabled is warned when it polls.

    The hub's single polling preference cannot carry a per-router off
    preference, so the router starts polling and each transferred
    subentry gets its own warning, cleared by deleting it.
    """
    _mock, _ubus = mock_ubus_by_host
    off_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        pref_disable_polling=True,
    )
    off_entry.add_to_hass(hass)
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]
    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.unique_id == MOCK_HOST_B
    )
    issue = issue_registry.async_get_issue(
        DOMAIN, f"migration_polling_enabled_{subentry.subentry_id}"
    )
    assert issue is not None
    assert issue.translation_key == "migration_polling_enabled"
    assert issue.translation_placeholders == {"host": MOCK_HOST_B}
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.is_persistent
    assert issue.config_entry_id == mock_config_entry.entry_id
    assert issue.config_subentry_id == subentry.subentry_id
    # Deleting only the subentry of a YAML-imported router would let
    # the legacy scanner re-import it on the next restart, so the
    # remediation covers the YAML configuration too.
    translations = await async_get_translations(hass, "en", "issues", {DOMAIN})
    description = translations[
        "component.ubus.issues.migration_polling_enabled"
        ".fix_flow.step.confirm.description"
    ]
    assert "YAML" in description

    # Deleting the subentry clears the warning.
    hass.config_entries.async_remove_subentry(mock_config_entry, subentry.subentry_id)
    await hass.async_block_till_done()
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_polling_enabled_{subentry.subentry_id}"
        )
        is None
    )


async def test_migration_all_routers_polling_disabled_stays_off(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test no router is warned when none of them polled before the hub.

    When every entry had polling disabled, the hub keeps polling
    disabled and the behavior of every router is preserved.
    """
    _mock, _ubus = mock_ubus_by_host
    off_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
        pref_disable_polling=True,
    )
    off_entry_b = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        pref_disable_polling=True,
    )
    off_entry.add_to_hass(hass)
    off_entry_b.add_to_hass(hass)

    assert await hass.config_entries.async_setup(off_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_entries(DOMAIN) == [off_entry]
    assert off_entry.pref_disable_polling is True
    assert not [
        issue
        for issue in issue_registry.issues.values()
        if issue.translation_key == "migration_polling_enabled"
    ]


async def test_migration_disabled_entry_collision_skips_warning(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a colliding disabled entry gets no delete-the-router warning."""
    _mock, _ubus = mock_ubus_by_host
    disabled_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    disabled_entry.disabled_by = ConfigEntryDisabler.USER
    disabled_entry.add_to_hass(hass)
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The colliding disabled entry was removed; its router stays active
    # through the hub's existing subentry, so there is no subentry to
    # delete to restore the old off state, and no warning to clear.
    assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]
    assert len(mock_config_entry.subentries) == 1
    assert not [
        issue
        for issue in issue_registry.issues.values()
        if issue.translation_key == "migration_disabled_entry"
    ]
    # The collision itself is a log line, which needs no hub to link a
    # repair to.
    assert any(
        f"Host {MOCK_HOST} already exists on the hub" in record.message
        for record in caplog.records
    )


async def test_migration_idempotent_on_second_setup(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test a second setup of the hub does not re-migrate."""
    _mock, _ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_entry.add_to_hass(hass)
    hub_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert {subentry.unique_id for subentry in hub_entry.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }

    assert await hass.config_entries.async_unload(hub_entry.entry_id)
    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert {subentry.unique_id for subentry in hub_entry.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }


async def test_migration_removal_of_removed_entry_is_silent(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test removing an already-removed entry leaves a shell, no repair.

    The user may delete the merged entry while the migration removes it;
    the removal then fails with an expected UnknownEntry. The entry was
    emptied before removal, so the leftover is a shell which cannot poll
    the router again, and there is nothing left to repair.
    """
    _mock, ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_entry.add_to_hass(hass)
    hub_entry.add_to_hass(hass)
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_remove",
        side_effect=UnknownEntry("simulated concurrent removal"),
    ):
        assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hub_entry.state is ConfigEntryState.LOADED
    # The transfer completed before the removal ran, so the hub owns the
    # router; the leftover was emptied, so it is a shell which cannot
    # poll the router again.
    assert MOCK_HOST_B in {sub.unique_id for sub in hub_entry.subentries.values()}
    assert legacy_entry.state is ConfigEntryState.LOADED
    assert legacy_entry.version == 2
    assert legacy_entry.data == {}
    assert legacy_entry.subentries == {}
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1
    # The entry was already gone when the removal ran, so nothing is left
    # to repair.
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_removal_failed_{legacy_entry.entry_id}"
        )
        is None
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_failed_{legacy_entry.entry_id}"
        )
        is None
    )


async def test_migration_unexpected_error_surfaces_instead_of_repair(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a bug during migration surfaces instead of creating a repair."""
    _mock, _ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_entry.add_to_hass(hass)
    hub_entry.add_to_hass(hass)
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_remove",
        side_effect=KeyError("simulated bug"),
    ):
        assert not await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    # The migration runs during component setup, so the bug fails the
    # component and the hub is not loaded.
    assert hub_entry.state is ConfigEntryState.NOT_LOADED
    # A bug is not an expected failure: it is not turned into a repair.
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_removal_failed_{legacy_entry.entry_id}"
        )
        is None
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_failed_{legacy_entry.entry_id}"
        )
        is None
    )


async def test_migration_prefers_populated_hub_over_shell(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test the migration keeps the populated hub over an empty shell.

    A failed removal can leave an empty shell with a lower id than the
    hub; picking it would delete the real hub and lose its options.
    """
    _mock, _ubus = mock_ubus_by_host
    shell = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
    )
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000B",
        options={CONF_CONSIDER_HOME: 300},
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000C",
    )
    shell.add_to_hass(hass)
    hub.add_to_hass(hass)
    legacy.add_to_hass(hass)
    # The lowest-id entry is set up first, as in a boot; the migration
    # runs in component setup, before any entry setup, so the removed
    # shell never reaches the loaded state.
    assert not await hass.config_entries.async_setup(shell.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The populated hub kept its identity, its option, and every router;
    # the empty shell was deleted with the rest.
    assert [entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)] == [
        hub.entry_id
    ]
    assert hub.state is ConfigEntryState.LOADED
    assert hub.options == {CONF_CONSIDER_HOME: 300}
    assert {subentry.unique_id for subentry in hub.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }


async def test_late_hub_merge_removal_failure_surfaces_instead_of_repair(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a bug in the deferred removal surfaces instead of creating a repair.

    The removal of a merged entry runs in a deferred task, so a bug in
    it cannot reach the migration handler: it surfaces as the task's
    error, and the emptied shell stays behind for manual removal.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    deferred: dict[str, asyncio.Task] = {}
    original_create_task = hass.async_create_task

    def capture_task(coro: CoroutineType, *args: Any, **kwargs: Any) -> asyncio.Task:
        task = original_create_task(coro, *args, **kwargs)
        deferred[coro.__name__] = task
        return task

    with (
        patch.object(hass, "async_create_task", side_effect=capture_task),
        patch(
            "homeassistant.config_entries.ConfigEntries.async_remove",
            side_effect=RuntimeError("simulated bug"),
        ),
    ):
        assert await hass.config_entries.async_setup(legacy.entry_id)
        await hass.async_block_till_done()

    # The transfer completed and the entry was emptied before the
    # failed deferred removal, so it is a shell which cannot poll
    # again.
    assert hub.state is ConfigEntryState.LOADED
    assert MOCK_HOST_B in {sub.unique_id for sub in hub.subentries.values()}
    assert legacy.state is ConfigEntryState.LOADED
    assert legacy.version == 2
    assert legacy.data == {}
    assert legacy.subentries == {}
    # The bug is not an expected failure: no repair is created, and the
    # error is the deferred task's.
    task = deferred["_deferred_removal"]
    assert isinstance(task.exception(), RuntimeError)
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_removal_failed_{legacy.entry_id}"
        )
        is None
    )

    # Deleting the shell finishes the migration.
    assert await hass.config_entries.async_remove(legacy.entry_id)
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN) == [hub]


async def test_late_hub_merge_removal_of_removed_entry_is_silent(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a deferred removal of an already-removed entry is a no-op.

    The user may delete the merged entry before the deferred task
    runs; the removal then fails with an expected UnknownEntry, and
    there is nothing left to repair.
    """
    _mock, _ubus = mock_ubus_by_host
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_remove",
        side_effect=UnknownEntry("simulated concurrent removal"),
    ):
        assert await hass.config_entries.async_setup(legacy.entry_id)
        await hass.async_block_till_done()

    assert hub.state is ConfigEntryState.LOADED
    assert legacy.state is ConfigEntryState.LOADED
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_removal_failed_{legacy.entry_id}"
        )
        is None
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_migration_host_collision(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a duplicate host is removed, logged on collision."""
    _mock, ubus = mock_ubus_by_host
    first = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    duplicate = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    duplicate.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    first.add_to_hass(hass)
    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The duplicate entry was removed; the hub keeps a single router.
    assert hass.config_entries.async_entries(DOMAIN) == [first]
    assert len(first.subentries) == 1
    # The collision is a one-time notice, not an error: it is logged
    # instead of an issue, so nothing lingers to clear.
    assert issue_registry.issues == {}
    assert any(
        f"Host {MOCK_HOST} already exists on the hub" in record.message
        for record in caplog.records
    )
    # The tracker was re-parented to the hub before the entry was removed.
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert entity_registry.async_get(entity_id).config_entry_id == first.entry_id
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME


async def test_migration_unload_failure_merges_into_reserved_hub(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an entry which cannot be unloaded merges when it is set up anyway.

    The startup consolidation leaves an un-unloadable entry in place with
    a repair, but the component setup sets every entry up, so the entry's
    own setup merges it into the reserved hub instead of starting a second
    poller, and the repair clears with the merged entry.
    """
    _mock, ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    # A legacy entry which was set up and has not been unloaded yet when
    # the consolidation runs.
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
        state=ConfigEntryState.LOADED,
    )
    legacy_entry.add_to_hass(hass)
    hub_entry.add_to_hass(hass)
    original_unload_entry = async_unload_entry

    async def unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
        # Only the legacy entry cannot be unloaded; the hub's merge
        # reloads unload it through its own lifecycle and must succeed.
        if entry.entry_id == legacy_entry.entry_id:
            raise RuntimeError
        return await original_unload_entry(hass, entry)

    with patch("homeassistant.components.ubus.async_unload_entry", unload_entry):
        assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hub_entry.state is ConfigEntryState.LOADED
    # The entry which could not be unloaded was set up by the component
    # setup anyway and merged into the reserved hub, so the hub keeps
    # both routers and the entry, and its repair, are gone.
    assert hass.config_entries.async_entries(DOMAIN) == [hub_entry]
    assert {sub.unique_id for sub in hub_entry.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_failed_{legacy_entry.entry_id}"
        )
        is None
    )
    # Both routers are polled on the hub.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count >= 1
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count >= 1


async def test_migration_host_collision_keeps_remaining_routers(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a colliding router does not block the transfer of the rest."""
    _mock, _ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_HOST_CONFIG_B)],
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
        subentries_data=[
            router_subentry_data(MOCK_HOST_CONFIG_B),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    hub_entry.add_to_hass(hass)
    legacy_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The colliding router kept the hub's copy; the other router was
    # transferred before the entry was removed.
    assert hass.config_entries.async_entries(DOMAIN) == [hub_entry]
    assert {subentry.unique_id for subentry in hub_entry.subentries.values()} == {
        MOCK_HOST_B,
        MOCK_HOST_C,
    }
    # The colliding router's duplicate is a log line, not an issue:
    # nothing lingers to clear.
    assert issue_registry.issues == {}
    assert any(
        f"Host {MOCK_HOST_B} already exists on the hub" in record.message
        for record in caplog.records
    )


async def test_migration_kept_entrant_transfer_enables_hub_polling(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a collision-kept entrant's transfer moves the hub's polling.

    The entrant's colliding router stays on its own entry, but its
    novel router transfers to the hub, where it polls on the hub's
    preference: the entrant's own preference must move the hub's for
    the router it gained, or that router would poll off and stand
    stale.
    """
    _mock, ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_HOST_CONFIG_B)],
        pref_disable_polling=True,
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
        subentries_data=[
            router_subentry_data(MOCK_HOST_CONFIG_B),
            router_subentry_data(MOCK_HOST_CONFIG_C),
        ],
    )
    hub_entry.add_to_hass(hass)
    legacy_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The colliding router kept the hub's copy, and the entrant's
    # novel router transferred before the entry was removed: the hub
    # kept the entrant's polling for the router it gained, and its
    # own untouched router gets the warning.
    assert hub_entry.pref_disable_polling is False
    assert hass.config_entries.async_entries(DOMAIN) == [hub_entry]
    assert {sub.unique_id for sub in hub_entry.subentries.values()} == {
        MOCK_HOST_B,
        MOCK_HOST_C,
    }
    subentry = next(
        sub for sub in hub_entry.subentries.values() if sub.unique_id == MOCK_HOST_B
    )
    issue = issue_registry.async_get_issue(
        DOMAIN, f"migration_polling_enabled_{subentry.subentry_id}"
    )
    assert issue is not None
    assert issue.translation_key == "migration_polling_enabled"
    # The transferred router polls on the hub now.
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count >= 1


async def test_migration_completes_before_entry_startup(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test a consolidated entry can no longer be set up after the hub."""
    _mock, _ubus = mock_ubus_by_host
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        entry_id="00000000000000000000000000A",
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy_entry.add_to_hass(hass)
    hub_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The migration ran in component setup, before the entry startup
    # snapshot, so the consolidated entry is already gone and the hub is
    # on the new schema version.
    assert hass.config_entries.async_entries(DOMAIN) == [hub_entry]
    assert hub_entry.version == 2
    assert hub_entry.data == {}
    with pytest.raises(UnknownEntry):
        await hass.config_entries.async_setup(legacy_entry.entry_id)


async def test_version_one_entry_converted_at_entry_setup(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test a version-1 entry is converted to the hub schema when set up."""
    _mock, _ubus = mock_ubus_by_host
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
    )
    legacy_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(legacy_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert legacy_entry.version == 2
    assert legacy_entry.data == {}
    assert {subentry.unique_id for subentry in legacy_entry.subentries.values()} == {
        MOCK_HOST
    }


async def test_migration_skips_newer_schema_entries(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test an entry on a newer schema is left in place by the migration."""
    _mock, _ubus = mock_ubus_by_host
    # A hub a newer release wrote with a schema this release does not
    # know, which must not be downgraded or consolidated away.
    newer_entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        version=3,
        subentries_data=[router_subentry_data(MOCK_HOST_CONFIG_B)],
    )
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_C,
        title=MOCK_HOST_C,
        entry_id="00000000000000000000000000B",
    )
    newer_entry.add_to_hass(hass)
    legacy_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(legacy_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The newer entry is untouched, and the legacy entry became its own
    # single-router hub instead of joining it.
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2
    assert newer_entry.version == 3
    assert newer_entry.data == {}
    assert {sub.unique_id for sub in newer_entry.subentries.values()} == {MOCK_HOST_B}
    assert legacy_entry.version == 2
    assert legacy_entry.data == {}
    assert {sub.unique_id for sub in legacy_entry.subentries.values()} == {MOCK_HOST_C}
