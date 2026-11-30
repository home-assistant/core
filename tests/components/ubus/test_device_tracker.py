"""Tests for the OpenWrt (ubus) device tracker."""

import asyncio
from datetime import timedelta
import threading
from types import CoroutineType, MappingProxyType
from typing import Any
from unittest.mock import MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.device_tracker.const import (
    CONF_CONSIDER_HOME,
    DEFAULT_CONSIDER_HOME,
)
from homeassistant.components.person import DOMAIN as PERSON_DOMAIN
from homeassistant.components.ubus import async_unload_entry
from homeassistant.components.ubus.const import (
    DATA_UBUS,
    DOMAIN,
    HUB_TITLE,
    SIGNAL_CLIENTS_UPDATED,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.components.ubus.coordinator import (
    LEASE_REREAD_INTERVAL,
    MAX_CONCURRENT_POLLS,
    REQUEST_TIMEOUT,
    UbusDataUpdateCoordinator,
    _UbusHost,
    _UbusHostLame,
)
from homeassistant.components.ubus.device_tracker import UbusScannerEntity
from homeassistant.components.ubus.hub import HubLifecycleManager, _async_reparent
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
    STATE_UNKNOWN,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
async def test_duplicate_tracker_removal_does_not_repoint_persons(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a referenced duplicate tracker is removed without re-pointing.

    The storage person is stripped of the removed tracker by the
    person integration, and the YAML person and the device automation
    keep pointing at the removed duplicate, as the breaking change
    discloses.
    """
    _mock, _ = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    entry.add_to_hass(hass)

    # The established tracker exists in the raw case, as created before
    # MAC normalization, on its own device; the duplicate's device is
    # identified without the MAC connection, so it does not collapse
    # into the survivor's.
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_PHONE)},
    )
    established = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE.upper(),
        config_entry=entry,
        device_id=device.id,
    )
    duplicate_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, MAC_PHONE)},
    )
    duplicate = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        MAC_PHONE,
        config_entry=entry,
        device_id=duplicate_device.id,
    )
    await async_setup_component(
        hass,
        PERSON_DOMAIN,
        {
            PERSON_DOMAIN: [
                {
                    "id": "yaml_person",
                    "name": "Yaml person",
                    "device_trackers": [duplicate.entity_id],
                }
            ]
        },
    )
    person = await hass.data[PERSON_DOMAIN].storage_collection.async_create_item(
        {"name": "Storage person", "device_trackers": [duplicate.entity_id]}
    )
    await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: [
                {
                    "alias": "Duplicate device automation",
                    "trigger": [
                        {
                            "platform": "device",
                            "device_id": duplicate_device.id,
                            "domain": DEVICE_TRACKER_DOMAIN,
                            "entity_id": duplicate.entity_id,
                            "type": "enters",
                            "zone": "zone.home",
                        }
                    ],
                    "action": [{"stop": "done"}],
                }
            ]
        },
    )

    router = _mock(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
    router.get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # The duplicate and its device are removed despite the references;
    # no repair is raised, as the breaking change covers them.
    assert entity_registry.async_get(duplicate.entity_id) is None
    assert device_registry.async_get(duplicate_device.id) is None
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"dedup_referenced_{duplicate.unique_id}"
        )
        is None
    )
    # The survivor keeps tracking the client.
    assert hass.states.get(established.entity_id).state == STATE_HOME
    # Persons are not re-pointed: the person integration strips the
    # removed tracker from the storage person, and the YAML person
    # keeps pointing at the removed duplicate, as the breaking change
    # discloses.
    assert hass.data[PERSON_DOMAIN].yaml_collection.async_items()[0][
        "device_trackers"
    ] == [duplicate.entity_id]
    storage_person = next(
        item
        for item in hass.data[PERSON_DOMAIN].storage_collection.async_items()
        if item["id"] == person["id"]
    )
    assert storage_person["device_trackers"] == []
    assert hass.states.get("person.storage_person").state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_migration_device_merge_removes_duplicate_tracker(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a merged legacy device and its referenced tracker are removed.

    The legacy entry is removed either way, so its device automations
    cannot be re-pointed with their device; the duplicate tracker is
    removed with the merge, and the person is stripped of the removed
    tracker by the person integration, as the breaking change
    discloses.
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
    await async_setup_component(hass, PERSON_DOMAIN, {})
    person = await hass.data[PERSON_DOMAIN].storage_collection.async_create_item(
        {"name": "Phone", "device_trackers": [legacy_tracker.entity_id]}
    )
    await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: [
                {
                    "alias": "Legacy device automation",
                    "trigger": [
                        {
                            "platform": "device",
                            "device_id": legacy_device.id,
                            "domain": DEVICE_TRACKER_DOMAIN,
                            "entity_id": legacy_tracker.entity_id,
                            "type": "enters",
                            "zone": "zone.home",
                        }
                    ],
                    "action": [{"stop": "done"}],
                }
            ]
        },
    )

    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done()

    # The legacy device was merged into the established one and the
    # duplicate tracker was removed with it; no repair is raised for
    # the broken device automation.
    assert hub.state is ConfigEntryState.LOADED
    assert device_registry.async_get(legacy_device.id) is None
    assert entity_registry.async_get(legacy_tracker.entity_id) is None
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"migration_device_references_{legacy_device.id}"
        )
        is None
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"dedup_referenced_{legacy_tracker.unique_id}"
        )
        is None
    )
    # The survivor keeps tracking the client, and the person is not
    # re-pointed: the person integration strips the removed tracker.
    assert hass.states.get(established.entity_id).state == STATE_HOME
    storage_person = next(
        item
        for item in hass.data[PERSON_DOMAIN].storage_collection.async_items()
        if item["id"] == person["id"]
    )
    assert storage_person["device_trackers"] == []
    assert hass.states.get("person.phone").state == STATE_UNKNOWN
    trackers = [
        registry_entry
        for registry_entry in entity_registry.entities.values()
        if registry_entry.domain == DEVICE_TRACKER_DOMAIN
        and registry_entry.platform == DOMAIN
    ]
    assert len(trackers) == 1
    assert {tracker.config_entry_id for tracker in trackers} == {hub.entry_id}


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_ungrounded_clients_use_normalized_mac(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the ungrounded check normalizes a raw-case tracker's MAC.

    While MAC normalization is deferred, the tracker keeps its raw-case
    unique id; its absence is established once its last router stops
    monitoring, so it must stay unavailable rather than away.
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
    await hass.async_block_till_done()
    assert hass.states.get(raw_entry.entity_id).state == STATE_HOME

    # Removing the only router leaves no monitor for the client.
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(raw_entry.entity_id).state == STATE_UNAVAILABLE

    # A healthy replacement router sees no clients; the phone was last
    # seen on a router which is no longer monitored.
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
    assert hass.states.get(raw_entry.entity_id).state == STATE_UNAVAILABLE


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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    """Test the tracker goes unavailable when the reporting subentry is removed.

    The removal's refresh prunes the stamp before its poll yields, so a
    state write in between sees no grounded sighting; the client's last
    router is unmonitored, so it is unavailable rather than home.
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
    await hass.async_block_till_done()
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
    # The refresh the removal starts prunes the stamp before its poll
    # yields, so the stamp is already gone when a state write happens.
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    coordinator.async_signal_clients_updated()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes

    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
async def test_hostname_retained_when_lease_cache_resets(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the hostname survives a same-host reconfigure resetting leases.

    The reconfigure starts the lease state clean, so a fresh read which
    knows no lease stamps the client without a hostname over its only
    named stamp: the host_name attribute must fall back to the name the
    client was seen with before.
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
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["host_name"] == "my-phone"

    # The reconfigure of the same host drops the lease cache, and the
    # fresh read knows no lease for the phone.
    ubus[MOCK_HOST].file_read.return_value = {"data": ""}
    subentry = next(iter(entry.subentries.values()))
    data = dict(subentry.data)
    data[CONF_PASSWORD] = "new-password"
    hass.config_entries.async_update_subentry(entry, subentry, data=data)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["host_name"] == "my-phone"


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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

    slow_release = threading.Event()
    fast_release = threading.Event()
    fast_observed = threading.Event()

    def slow_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        # Hold the response for twenty seconds, as a slow router.
        slow_release.wait()
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    def fast_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        # Hold the response until the test releases it.
        fast_release.wait()
        fast_observed.set()
        return {
            "clients": {
                MAC_PHONE: {"authorized": True},
                MAC_LAPTOP: {"authorized": True},
            }
        }

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = slow_read
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = fast_read

    # Start the next tick and hold both routers in flight.
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    # The fast router settles first; wait for its sighting before the
    # clock advances again, so its observation time is fixed.
    freezer.tick(timedelta(seconds=10))
    fast_release.set()
    assert await hass.async_add_executor_job(fast_observed.wait, 10)
    # The slow router's late answer settles with the tick completing; it
    # must not stretch the sighting times the fast router recorded.
    freezer.tick(timedelta(seconds=10))
    slow_release.set()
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
    # late answer must not stretch its consider_home window.
    laptop_entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop_entity_id is not None
    state = hass.states.get(laptop_entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME

    # The next tick polls both routers fresh.  Their reads are held on
    # separate releases, so the settlements are sequenced by the clock and
    # the fast router's sighting is unambiguously newer than the slow
    # router's; the observation time must decide the source.
    slow_release_2 = threading.Event()
    fast_release_2 = threading.Event()

    def slow_read_2(*args: Any, **kwargs: Any) -> dict[str, Any]:
        slow_release_2.wait()
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    def fast_read_2(*args: Any, **kwargs: Any) -> dict[str, Any]:
        fast_release_2.wait()
        return {
            "clients": {
                MAC_PHONE: {"authorized": True},
                MAC_LAPTOP: {"authorized": True},
            }
        }

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = slow_read_2
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = fast_read_2

    coordinator: UbusDataUpdateCoordinator = two_router_hub.runtime_data
    subentry_a = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )
    stale = coordinator.data[MAC_PHONE][subentry_a.subentry_id].last_seen
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    slow_release_2.set()
    # Wait for the slow router's settlement to publish, so the clock can
    # advance only before the fast router stamps its newer sighting.
    for _ in range(1000):
        if coordinator.data[MAC_PHONE][subentry_a.subentry_id].last_seen != stale:
            break
        await asyncio.sleep(0)
    assert coordinator.data[MAC_PHONE][subentry_a.subentry_id].last_seen != stale
    freezer.tick(timedelta(seconds=1))
    fast_release_2.set()
    await hass.async_block_till_done(wait_background_tasks=True)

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
async def test_options_update_signals_pruned_presence_mid_tick(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an options update mid-tick signals the pruned presence.

    The replacement tick prunes the removed router's stamps before it
    yields on its polls, so a signal fired in between must not report a
    client home under a stamp the prune already dropped.
    """
    _mock, ubus = mock_ubus_by_host
    entry = two_router_hub
    entry.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # Gate router A's read so the replacement tick stays in flight while
    # the options update signals.
    poll_started = threading.Event()
    release = threading.Event()

    def gate_clients(interface: str) -> dict[str, Any]:
        poll_started.set()
        release.wait(10)
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = gate_clients
    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    # Removing B starts the replacement tick, which prunes the stamp
    # before it polls.
    hass.config_entries.async_remove_subentry(entry, subentry_b.subentry_id)
    assert await hass.async_add_executor_job(poll_started.wait, 10)

    # The options update signals while the tick is in flight: the pruned
    # presence stands, so the laptop is unavailable rather than home
    # under the removed router's stale stamp.
    hass.config_entries.async_update_entry(entry, options={CONF_CONSIDER_HOME: 3600})
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_options_update_signals_shortened_window_mid_tick(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a shortened keep-home window applies while a refresh is pending.

    A reconfigured router keeps subentries_changed true until its
    replacement tick polls, so the options update which lands in between
    must signal on its own: the refresh it schedules is queued behind
    the in-flight tick, which may hang.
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
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # Start the next tick and hold the router in flight.
    release = threading.Event()

    def gate_clients(interface: str) -> dict[str, Any]:
        release.wait(10)
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = gate_clients
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    # The sighting still stands within the old window.
    assert hass.states.get(entity_id).state == STATE_HOME

    # The reconfigure keeps subentries_changed true, so the options
    # update must signal without waiting on the queued refresh; under
    # the shortened window the sighting is already expired.
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(entry, subentry, title="reconfigured")
    hass.config_entries.async_update_entry(entry, options={CONF_CONSIDER_HOME: 5})
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)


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
    await hass.async_block_till_done()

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

    # Once the stamp ages out, the device is ungrounded: its newest
    # sighting stood on the removed router, so its absence cannot be
    # verified and the tracker is unavailable, not not home.
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_ungrounded_client_unavailable_after_newest_reporter_removed(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client whose newest sighting stood on a removed router.

    The older stamp on the remaining router cannot ground the client
    once it ages out: the client's absence cannot be verified while its
    newest sighting's router is unmonitored, so it is unavailable rather
    than not home.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The phone roams to router B, so B holds its newest sighting.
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

    # Removing B leaves only router A's older stamp; the phone is seen
    # nowhere again, so once the stamp ages out its absence is
    # unverifiable.
    subentry_b = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    hass.config_entries.async_remove_subentry(two_router_hub, subentry_b.subentry_id)
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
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
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B

    # Router B's next poll is blocked in flight.
    poll_started = threading.Event()
    release = threading.Event()

    def _blocked_clients(interface: str) -> dict:
        poll_started.set()
        release.wait()
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _blocked_clients
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    # Wait for router B's poll to be in flight, then remove its subentry.
    try:
        assert await hass.async_add_executor_job(poll_started.wait, 10)
        subentry_b = next(
            subentry
            for subentry in two_router_hub.subentries.values()
            if subentry.data[CONF_HOST] == MOCK_HOST_B
        )
        hass.config_entries.async_remove_subentry(
            two_router_hub, subentry_b.subentry_id
        )
    finally:
        # The removal's refresh waits for the in-flight tick.
        release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    # The in-flight refresh finishes after the removal; its results are
    # ignored, so without a fresh stamp the tracker is unavailable.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_subentry_removal_prunes_stamps_before_inflight_poll(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removed router's stamps go while its poll is still in flight.

    The removal prunes the stamps and signals the clients right away,
    instead of letting them wait for the in-flight tick the refresh
    lock hands out; a client whose only sighting stood on the removed
    router is reported before the poll finishes.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_HOME
    assert state.attributes["source"] == MOCK_HOST_B

    # Router B's next poll is blocked in flight.
    poll_started = threading.Event()
    release = threading.Event()

    def _blocked_clients(interface: str) -> dict:
        poll_started.set()
        release.wait()
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _blocked_clients
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    try:
        assert await hass.async_add_executor_job(poll_started.wait, 10)
        subentry_b = next(
            subentry
            for subentry in two_router_hub.subentries.values()
            if subentry.data[CONF_HOST] == MOCK_HOST_B
        )
        hass.config_entries.async_remove_subentry(
            two_router_hub, subentry_b.subentry_id
        )
        # The removal's refresh waits for the in-flight tick, so only
        # the state writes settle here.
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE
        assert "source" not in state.attributes
    finally:
        release.set()
    await hass.async_block_till_done(wait_background_tasks=True)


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

    A failed tick keeps the routers' old stamps, but the removed router's
    stamps must go with it: its health entry is removed, and a missing
    health defaults to healthy, which would keep its clients home.
    """
    _mock, ubus = mock_ubus_by_host
    for host in seen_on:
        ubus[host].get_hostapd_clients.return_value = {
            "clients": {MAC_PHONE: {"authorized": True}}
        }
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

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
async def test_in_flight_poll_ignored_for_reconfigured_subentry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an in-flight poll is ignored when the subentry is reconfigured.

    Reconfiguration retains the subentry id, so the in-flight response from
    the old host must not stamp its clients as being on the new host.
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

    # The next poll is blocked in flight, and the subentry is reconfigured
    # to a different host while the poll is running.
    poll_started = threading.Event()
    release = threading.Event()

    def _blocked_clients(interface: str) -> dict:
        poll_started.set()
        release.wait()
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _blocked_clients
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    # Wait for the poll to be in flight, then reconfigure the subentry.
    try:
        assert await hass.async_add_executor_job(poll_started.wait, 10)
        subentry = next(iter(mock_config_entry.subentries.values()))
        hass.config_entries.async_update_subentry(
            mock_config_entry, subentry, data=MOCK_HOST_CONFIG_C, title=MOCK_HOST_C
        )
    finally:
        # The reconfiguration's refresh waits for the in-flight tick.
        release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    # The in-flight result from the old host is ignored, so without a fresh
    # stamp from the new host the tracker is unavailable.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "source" not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_timed_out_tick_repolls_fresh_after_lame_poll_settles(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a timed-out tick leaves its poll running and repolls fresh.

    The poll keeps running in the executor past the tick's deadline, so
    the tick ends with the router marked unreachable instead of racing
    the stale poll; its late result is discarded, and the next tick
    issues a fresh poll for the same router.

    Each tick is observed through the tracker's state, which only changes
    once the tick has finished. The ticks are 31 s apart, as the refresh
    timers are staggered up to half a second past the 30 s interval and
    must always be due.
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
    assert hass.states.get(entity_id).state == STATE_HOME
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 1

    # The next poll blocks in the executor until it is released.
    release = threading.Event()
    settled = threading.Event()

    def _blocked_clients(interface: str) -> dict:
        release.wait()
        settled.set()
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _blocked_clients

    try:
        with patch(
            "homeassistant.components.ubus.coordinator.REQUEST_TIMEOUT",
            timedelta(seconds=5),
        ):
            # The tick times out while the poll keeps running in the
            # executor; the failed tick marks the router unhealthy.
            freezer.tick(timedelta(seconds=31))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            # The deadline passes, the poll goes lame, and the tick ends
            # with the router unreachable.
            freezer.tick(timedelta(seconds=5))
            async_fire_time_changed(hass)
            await _wait_for_tracker_change(hass, entity_id)
            assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
            assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
            # The lame poll settles late in the executor; its result is
            # discarded, so the client stays unavailable until the next
            # tick's fresh poll.
            release.set()
            await hass.async_add_executor_job(settled.wait, 10)
            await hass.async_block_till_done()
            assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
            freezer.tick(timedelta(seconds=31))
            async_fire_time_changed(hass)
            await _wait_for_tracker_change(hass, entity_id)
    finally:
        release.set()

    # One poll ran at setup, one went lame with the timed-out tick, and
    # the next tick polled fresh; re-awaiting the stale poll would have
    # kept the count at two.
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_late_result_of_lame_poll_is_not_stamped(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a lame poll's late result is never stamped.

    After the tick's deadline the poll keeps running in the executor; when
    it settles late, its result must not feed the merge, or the client
    would report home under a router the last tick marked unreachable.
    The client stays unavailable until the next tick's fresh poll, which
    is the only one to ground it again.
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
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The next poll blocks in the executor until it is released.
    release = threading.Event()
    settled = threading.Event()

    def _blocked_clients(interface: str) -> dict:
        release.wait()
        settled.set()
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _blocked_clients

    try:
        with patch(
            "homeassistant.components.ubus.coordinator.REQUEST_TIMEOUT",
            timedelta(seconds=5),
        ):
            # The tick times out while the poll keeps running in the
            # executor; the failed tick marks the router unhealthy.
            freezer.tick(timedelta(seconds=31))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            freezer.tick(timedelta(seconds=5))
            async_fire_time_changed(hass)
            await _wait_for_tracker_change(hass, entity_id)
            assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
            # The poll settles after the tick ended; the client must stay
            # unavailable, as the late result is discarded.
            release.set()
            await hass.async_add_executor_job(settled.wait, 10)
            await hass.async_block_till_done()
            assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
            # The next tick's fresh poll grounds the client again.
            freezer.tick(timedelta(seconds=31))
            async_fire_time_changed(hass)
            await _wait_for_tracker_change(hass, entity_id)
    finally:
        release.set()

    assert hass.states.get(entity_id).state == STATE_HOME
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_healthy_router_publishes_without_waiting_for_slow_router(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a healthy router's sightings publish while another router hangs.

    The tick must not hold every router's sightings until the slowest one
    settles: a client seen by a responsive router is tracked as soon as
    that router's poll settles, while the other router keeps settling.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    # One router's next poll blocks in the executor until it is released;
    # the other sees a new client immediately.
    release = threading.Event()
    settled = threading.Event()

    def _blocked_clients(interface: str) -> dict:
        release.wait()
        return {"clients": {}}

    def _settled_clients(interface: str) -> dict:
        settled.set()
        return {"clients": {MAC_LAPTOP: {"authorized": True}}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _blocked_clients
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _settled_clients

    try:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await hass.async_add_executor_job(settled.wait, 10)
        # The tick is a background task, so poll the registry while the
        # blocking router is still settling; the loop clock is frozen, so
        # yield without a deadline and let the poll's real completion
        # events drive the loop.
        entity_id: str | None = None
        for _ in range(1000):
            entity_id = entity_registry.async_get_entity_id(
                DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
            )
            if entity_id is not None and hass.states.get(entity_id) is not None:
                break
            await asyncio.sleep(0)
        assert entity_id is not None
        assert hass.states.get(entity_id).state == STATE_HOME
    finally:
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_router_waiting_for_slot_fails_at_the_tick_deadline(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a router queued behind the poll cap fails at the tick's deadline.

    The cap holds two routers' polls in the shared executor, so the third
    router waits its turn in the tick's queue instead of queueing a poll
    that occupies a shared worker; every poll in the tick is awaited
    against the shared deadline, so when it passes the queued router is
    marked unreachable without its poll ever reaching the executor.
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
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    # Cap the polls at two, so the third router waits in the tick's queue.
    monkeypatch.setattr(
        "homeassistant.components.ubus.coordinator.MAX_CONCURRENT_POLLS", 2
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    subentry_a = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )
    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    subentry_c = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_C
    )
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop is not None
    assert hass.states.get(laptop).state == STATE_HOME

    release_a = threading.Event()
    release_b = threading.Event()

    def _stalled_a(interface: str) -> dict:
        release_a.wait()
        return {"clients": {}}

    def _stalled_b(interface: str) -> dict:
        release_b.wait()
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _stalled_a
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _stalled_b

    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    # A and B hold both poll slots past the tick's shared deadline; the
    # tick ends at the deadline, C never gets a slot, and its poll never
    # reaches the shared executor.
    freezer.tick(REQUEST_TIMEOUT)
    async_fire_time_changed(hass)
    # The deadline ends the tick with A and B lame and C unpolled; the
    # laptop losing its grounding is the observable end of the merge.
    await _wait_for_tracker_change(hass, laptop)
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 1
    assert coordinator.host_health[subentry_a.subentry_id] is False
    assert coordinator.host_health[subentry_b.subentry_id] is False
    assert coordinator.host_health[subentry_c.subentry_id] is False
    # The queued router failed without polling, so its client loses its
    # grounding on the tick-end signal.
    assert hass.states.get(laptop).state == STATE_UNAVAILABLE
    # The lames' polls still run in the executor as tracked background
    # work, so release them before waiting on the background tasks.
    release_a.set()
    release_b.set()
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_host_is_not_repollled_until_its_running_poll_settles(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a router with a running poll is not polled again across ticks.

    A poll which outlives its tick's deadline keeps running in the
    executor, so the next tick must not start a second poll for the
    same router: the two would race on the host's session and lease
    state. The router stays unreachable until the stale poll settles,
    and the first tick after it polls fresh.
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
    assert hass.states.get(entity_id).state == STATE_HOME
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 1

    # The next poll blocks in the executor until it is released.
    release = threading.Event()
    settled = threading.Event()

    def _blocked_clients(interface: str) -> dict:
        release.wait()
        settled.set()
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _blocked_clients

    try:
        with patch(
            "homeassistant.components.ubus.coordinator.REQUEST_TIMEOUT",
            timedelta(seconds=5),
        ):
            # The tick times out while the poll keeps running in the
            # executor; the failed tick marks the router unreachable.
            freezer.tick(timedelta(seconds=31))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            freezer.tick(timedelta(seconds=5))
            async_fire_time_changed(hass)
            await _wait_for_tracker_change(hass, entity_id)
            assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
            assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
            # The next tick sees the poll still running in the executor,
            # so it starts no second poll and the router stays
            # unreachable.
            freezer.tick(timedelta(seconds=31))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
            assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
            # Once the stale poll settles, the next tick polls fresh.
            release.set()
            await hass.async_add_executor_job(settled.wait, 10)
            await hass.async_block_till_done()
            freezer.tick(timedelta(seconds=31))
            async_fire_time_changed(hass)
            await _wait_for_tracker_change(hass, entity_id)
    finally:
        release.set()

    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_lame_polls_count_against_the_poll_cap(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test still-running lame polls consume the whole poll cap.

    With the cap at two and two routers' polls still running in the
    executor, the next tick starts no new poll at all: the stale
    workers hold the whole cap, so the router the previous tick left
    unpolled waits as well, and no router is polled again until the
    stale polls settle.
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
    ubus[MOCK_HOST_C].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    # Cap the polls at two, so the third router waits in the tick's queue.
    monkeypatch.setattr(
        "homeassistant.components.ubus.coordinator.MAX_CONCURRENT_POLLS", 2
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    subentry_a = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )
    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    subentry_c = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_C
    )
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop is not None
    assert hass.states.get(laptop).state == STATE_HOME

    release_a = threading.Event()
    release_b = threading.Event()

    def _stalled_a(interface: str) -> dict:
        release_a.wait()
        return {"clients": {}}

    def _stalled_b(interface: str) -> dict:
        release_b.wait()
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _stalled_a
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _stalled_b

    try:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        # A and B hold both poll slots past the tick's shared deadline,
        # so both go lame and C is left unpolled.
        freezer.tick(REQUEST_TIMEOUT)
        async_fire_time_changed(hass)
        await _wait_for_tracker_change(hass, laptop)
        assert hass.states.get(laptop).state == STATE_UNAVAILABLE
        assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
        assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
        assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 1
        # The lamed routers' workers hold the whole cap, so this tick
        # starts no new poll at all, not even for C.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(laptop).state == STATE_UNAVAILABLE
        assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2
        assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
        assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 1
        assert coordinator.host_health[subentry_a.subentry_id] is False
        assert coordinator.host_health[subentry_b.subentry_id] is False
        assert coordinator.host_health[subentry_c.subentry_id] is False
        # Once the stale polls settle, the next tick polls every router
        # fresh.
        release_a.set()
        release_b.set()
        # The frozen clock leaves the released executor threads parked
        # until the loop yields; wait for the stale polls to settle, or
        # the next tick would see their futures as still running and
        # start no poll at all.
        await asyncio.wait(
            [
                outcome.future
                for outcome in coordinator._outcomes
                if isinstance(outcome, _UbusHostLame) and not outcome.future.done()
            ]
        )
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(laptop).state == STATE_HOME
    finally:
        release_a.set()
        release_b.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 3
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3
    assert ubus[MOCK_HOST_C].get_hostapd_clients.call_count == 2
    assert coordinator.host_health[subentry_a.subentry_id] is True
    assert coordinator.host_health[subentry_b.subentry_id] is True
    assert coordinator.host_health[subentry_c.subentry_id] is True


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cancelled_tick_preserves_outstanding_polls(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing the hub mid-tick keeps the outstanding polls as outcomes.

    The tick's polls run in the shared executor past the tick's
    cancellation, so the cancelled tick must hand them back to the
    outcome state as lame holding their running futures, or the
    coordinator would lose track of the workers and start a second
    poll for the same host in parallel with its own stale one.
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
    await hass.async_block_till_done()
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data

    started = threading.Event()
    release_a = threading.Event()
    release_b = threading.Event()

    def _stalled_a(interface: str) -> dict:
        started.set()
        release_a.wait()
        return {"clients": {}}

    def _stalled_b(interface: str) -> dict:
        release_b.wait()
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _stalled_a
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _stalled_b

    try:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        # Both polls are still running in the executor when the hub
        # goes away mid-tick.
        await asyncio.to_thread(started.wait)
        await hass.config_entries.async_remove(entry.entry_id)
    finally:
        release_a.set()
        release_b.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.async_get_entry(entry.entry_id) is None
    # The cancelled tick hands both outstanding polls back as lame
    # holding their running futures, so they keep their workers
    # counted against the poll cap.
    assert all(
        isinstance(outcome, _UbusHostLame) and not outcome.future.done()
        for outcome in coordinator._outcomes
    )
    assert {outcome.host.host for outcome in coordinator._outcomes} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    assert coordinator._poll_concurrency() == MAX_CONCURRENT_POLLS - 2


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_subentry_changes_coalesce_into_one_followup_refresh(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test router changes during one burst poll the routers once.

    A router change polls right away through an entry-owned follow-up
    refresh, which waits for the refresh lock an in-flight tick holds:
    a further change in the same burst rides that same follow-up, as
    the tick reads the subentries live and one refresh per change
    would poll every router once per change.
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
    await hass.async_block_till_done()
    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )

    release = threading.Event()

    def _stalled_a(interface: str) -> dict:
        release.wait()
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _stalled_a

    try:
        # The tick holds the refresh lock while A's poll is stalled.
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        data = dict(subentry_b.data)
        data[CONF_USERNAME] = "changed-once"
        hass.config_entries.async_update_subentry(entry, subentry_b, data=data)
        data[CONF_USERNAME] = "changed-twice"
        hass.config_entries.async_update_subentry(entry, subentry_b, data=data)
        await hass.async_block_till_done()
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
    finally:
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    # The first refresh polled B once, and the two changes rode one
    # follow-up, which polled it a second time.
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 3
    assert subentry_b.data[CONF_USERNAME] == "changed-twice"


async def test_unpolled_router_is_polled_first_the_next_tick(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a router a tick left unpolled is polled first the next tick.

    A stalled router holds the single poll slot until the tick's
    deadline, leaving the other router unpolled; the next tick must
    query the unpolled router before repolling the answered one, or a
    fixed host order could starve the routers a stalled queue keeps
    behind the cap.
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
    # One poll slot, so the second router waits behind the first.
    monkeypatch.setattr(
        "homeassistant.components.ubus.coordinator.MAX_CONCURRENT_POLLS", 1
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    poll_order: list[str] = []

    def _recorded_b(interface: str) -> dict:
        poll_order.append(MOCK_HOST_B)
        return {"clients": {}}

    release = threading.Event()

    def _stalled_a(interface: str) -> dict:
        poll_order.append(MOCK_HOST)
        release.wait()
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _stalled_a
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _recorded_b

    try:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        # A holds the single poll slot past the tick's deadline, so B
        # is left unpolled while A goes lame.
        freezer.tick(REQUEST_TIMEOUT)
        async_fire_time_changed(hass)
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert poll_order == [MOCK_HOST]
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    finally:
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    # The second tick polled the unpolled B before repolling A, whose
    # stale poll had settled by then.
    assert poll_order == [MOCK_HOST, MOCK_HOST_B, MOCK_HOST]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_removed_router_with_running_poll_keeps_its_clients_ungrounded(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing a router mid-tick keeps its clients ungrounded.

    The router's poll is still running in the executor when its
    subentry is removed: the tick must prune the router's stamps when
    it skips the stale result, and the poll's late sighting must not
    feed the merge, or the client would briefly report home under a
    router which no longer exists.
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
    await hass.async_block_till_done()
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME

    release = threading.Event()
    settled = threading.Event()

    def _stalled_b(interface: str) -> dict:
        release.wait()
        settled.set()
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _stalled_b

    seen: list[str] = []

    @callback
    def _record_state(event: Event[EventStateChangedData]) -> None:
        if (new_state := event.data["new_state"]) is not None:
            seen.append(new_state.state)

    unsub = event.async_track_state_change_event(hass, phone, _record_state)
    try:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        # B's poll is blocked in the executor; the tick waits on it, so
        # remove B's subentry mid-tick. The removal ungrounds the
        # client right away.
        subentry_b = next(
            subentry
            for subentry in entry.subentries.values()
            if subentry.data[CONF_HOST] == MOCK_HOST_B
        )
        hass.config_entries.async_remove_subentry(entry, subentry_b.subentry_id)
        await hass.async_block_till_done()
        assert hass.states.get(phone).state == STATE_UNAVAILABLE
        # At the deadline the tick skips the removed router's outcome;
        # its tick-local stamps are pruned before the skip, so the
        # tick's return cannot restore them. The blocked poll settles
        # late with the client still present, but its result must not
        # feed the merge.
        freezer.tick(REQUEST_TIMEOUT)
        async_fire_time_changed(hass)
        release.set()
        await hass.async_add_executor_job(settled.wait, 10)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(phone).state == STATE_UNAVAILABLE
    finally:
        unsub()
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    # The removed router is never polled again, and the client was
    # never reported home again under it.
    freezer.tick(timedelta(seconds=32))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 2
    assert hass.states.get(phone).state == STATE_UNAVAILABLE
    assert MOCK_HOST_B not in {
        host.host for host in coordinator.outcome_by_subentry.values()
    }
    assert STATE_HOME not in seen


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
        # Trackers for both clients exist before the tick, so the merge
        # keeps their stamps whatever the window says.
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
    await hass.async_block_till_done()

    gate = threading.Event()

    def _clients(interface: str) -> dict:
        if interface == "hostapd.wlan0":
            return {"clients": {MAC_PHONE: {"authorized": True}}}
        gate.wait()
        return {"clients": {MAC_LAPTOP: {"authorized": True}}}

    router.get_hostapd_clients.side_effect = _clients

    freezer.tick(timedelta(seconds=31))
    tick_started = dt_util.utcnow()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    # The first interface read at the tick; the second is held back.
    freezer.tick(timedelta(seconds=20))
    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    coordinator: UbusDataUpdateCoordinator = mock_config_entry.runtime_data
    subentry = next(iter(mock_config_entry.subentries.values()))
    # The phone was sighted at the first interface's read, not stretched
    # by the slow second read; the laptop was sighted at the second read.
    assert coordinator.data[MAC_PHONE][subentry.subentry_id].last_seen == tick_started
    assert coordinator.data[MAC_LAPTOP][
        subentry.subentry_id
    ].last_seen == tick_started + timedelta(seconds=20)
    # The phone's sighting is past the keep-home window; the laptop's is
    # not. A shared timestamp at the slow read would report the phone
    # home still.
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

    A poll which fails after its subentry is removed mid-tick is discarded
    without being awaited; its exception must still be retrieved, or
    asyncio logs it as never retrieved once the task is collected.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    subentry_b = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )

    release = threading.Event()
    failed = threading.Event()

    def _failing_clients(interface: str) -> dict:
        failed.set()
        raise ConnectionError("unreachable")

    def _stalled_failing_clients(interface: str) -> dict:
        release.wait()
        raise ConnectionError("unreachable")

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _failing_clients
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _stalled_failing_clients

    observed: list[asyncio.Task] = []
    real_create_task = asyncio.create_task

    def _capture_observed(coro: Any, *args: Any, **kwargs: Any) -> Any:
        task = real_create_task(coro, *args, **kwargs)
        if getattr(coro, "cr_code", None) is not None and (
            coro.cr_code.co_name == "_awaited"
        ):
            observed.append(task)
        return task

    try:
        with patch("asyncio.create_task", side_effect=_capture_observed):
            freezer.tick(timedelta(seconds=31))
            async_fire_time_changed(hass)
            # A has failed and the tick now waits for B, which is stalled.
            await hass.async_add_executor_job(failed.wait, 10)
            # Remove B while its poll is in flight, so the failure settles
            # into the discard branch after the removal.
            hass.config_entries.async_remove_subentry(
                two_router_hub, subentry_b.subentry_id
            )
            release.set()
            await hass.async_block_till_done(wait_background_tasks=True)
    finally:
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
    finished = [task for task in observed if task.done() and not task.cancelled()]
    assert finished
    # The exceptions of all settled polls were retrieved; an unretrieved
    # one marks the task for a "never retrieved" log once collected.
    assert all(not task._log_traceback for task in finished)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_router_health_applies_while_other_router_stalls(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failing router's health update does not wait for the tick end.

    A router which settles while another is stalled must have its health
    applied at its own settlement, or its sightings wait up to the full
    timeout for the transition.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    coordinator: UbusDataUpdateCoordinator = two_router_hub.runtime_data
    subentry_a = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )

    release = threading.Event()
    failed = threading.Event()

    def _blocked_clients(interface: str) -> dict:
        release.wait()
        return {"clients": {}}

    def _failing_clients(interface: str) -> dict:
        failed.set()
        raise ConnectionError("unreachable")

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _failing_clients
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _blocked_clients

    try:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await hass.async_add_executor_job(failed.wait, 10)
        # A has failed while B is still settling; A's health transition
        # must have been applied at A's settlement.
        for _ in range(1000):
            if not coordinator.host_health.get(subentry_a.subentry_id, True):
                break
            await asyncio.sleep(0)
        assert coordinator.host_health[subentry_a.subentry_id] is False
    finally:
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)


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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()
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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()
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
async def test_last_router_removal_keeps_clients_ungrounded(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing the only router keeps its clients unavailable."""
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
    assert hass.states.get(entity_id).state == STATE_HOME

    # Removing the only router leaves no monitor; the state is
    # unverifiable.
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_remove_subentry(mock_config_entry, subentry.subentry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    # A healthy replacement router sees no clients; the phone was last
    # seen on a router which is no longer monitored, so it stays
    # unavailable.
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
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
async def test_tracker_rediscovered_after_entity_removal(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker whose entity was removed is recreated when the client returns."""
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)

    # The device is on router A.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The device leaves router A and its tracker is removed, leaving
    # the device in the registry.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), two_router_hub.entry_id
    )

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
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), two_router_hub.entry_id
    )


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
    await hass.async_block_till_done()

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
async def test_removed_tracker_not_recreated_from_expired_sighting(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a deleted tracker is not recreated from an expired sighting.

    With polling disabled the last view keeps the client after its
    keep-home window expired, so a deleted tracker must not be
    resurrected from a sighting the window no longer counts.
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
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The sighting ages past the keep-home window; without polling there
    # is no tick to drop it, so the last view still holds the client.
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_NOT_HOME

    # Deleting the tracker must not recreate it from the stale view.
    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()
    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE)
        is None
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_presence_signal_only_writes_changed_trackers(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the tick's signal leaves the unchanged clients' trackers quiet.

    The presence signal names the clients whose sighting changed, so a
    client which keeps its standing stamp is left alone by the tick's
    signal; its tracker does not rewrite the state it already reports.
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
        "clients": {
            MAC_PHONE: {"authorized": True},
            MAC_LAPTOP: {"authorized": True},
        }
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    laptop_entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert hass.states.get(laptop_entity_id).state == STATE_HOME

    phone_writes = 0
    laptop_writes = 0

    real_write = UbusScannerEntity.async_write_ha_state

    def counting_write(self: UbusScannerEntity) -> None:
        nonlocal phone_writes, laptop_writes
        if self._mac == MAC_PHONE:
            phone_writes += 1
        elif self._mac == MAC_LAPTOP:
            laptop_writes += 1
        real_write(self)

    # The laptop leaves the router: the tick's signal names only the
    # clients whose sighting changed, so the phone's tracker rewrites
    # its state and the laptop's keeps the one it already reports.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    with patch.object(UbusScannerEntity, "async_write_ha_state", counting_write):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert phone_writes == 1
    assert laptop_writes == 0
    assert hass.states.get(laptop_entity_id).state == STATE_HOME


async def test_presence_signal_carries_changed_clients(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    two_router_hub: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the presence signal carries the changed clients.

    A tick whose only change is a fresh sighting names just the sighted
    client, so the handlers of the unchanged clients stay quiet; a
    router health change affects every client and signals without a
    scope.
    """
    _mock, ubus = mock_ubus_by_host
    two_router_hub.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(two_router_hub.entry_id)
    await hass.async_block_till_done()

    signals: list[tuple[Any, ...]] = []

    @callback
    def record(*args: Any) -> None:
        signals.append(args)

    async_dispatcher_connect(hass, SIGNAL_CLIENTS_UPDATED, record)

    # A tick which re-sights only the phone names only the phone.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert signals and signals[-1] == ({MAC_PHONE},)

    # A router going unreachable affects every client: no scope. The
    # tick's two settlements signal in either order, the health change
    # unscoped and the phone's fresh sighting scoped.
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert signals[-2:] in (
        [({MAC_PHONE},), (None,)],
        [(None,), ({MAC_PHONE},)],
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_restored_tracker_adopted_on_entity_add(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a restored tracker is adopted without a new sighting.

    The presence signals only reach clients whose sighting changed, so
    a restored tracker for an unseen client is adopted from the
    registry event instead of waiting for the client's next sighting.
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
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # Age the sighting past the keep-home window and delete the tracker;
    # the expired sighting does not recreate it.
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_NOT_HOME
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
async def test_last_router_removal_reports_restored_tracker_away_mid_tick(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the last router's removal leaves a restored tracker unverified.

    The router never saw the client, so its removal drops no stamp: the
    prune still signals the router-set change while its replacement
    refresh is queued behind the in-flight tick, and the absence is
    evaluated against the live subentries, which are now empty, so the
    tracker is unavailable rather than away.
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
    await hass.async_block_till_done()

    # A restored tracker for a client the router never saw is away: its
    # absence is established by the one configured router.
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
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME

    # Start the next tick and hold the router in flight, so the removal
    # lands between ticks.
    release = threading.Event()

    def gate_clients(interface: str) -> dict[str, Any]:
        release.wait(10)
        return {"clients": {}}

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = gate_clients
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Removing the last router drops no stamp: the prune still signals,
    # and with no live router the client's absence is unverified.
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_ungrounded_not_cleared_by_older_sighting(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an older fresh sighting cannot clear a client's ungrounded state.

    A and then B saw the client in the same tick, and B was removed while
    C was still polling: the client's newest sighting stands on the
    removed router, so A's older sighting must not clear its ungrounded
    state when C settles without seeing the client; once A's stamp
    leaves the keep-home window the client is unverified, not home on
    the older sighting.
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
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The next tick settles the routers one at a time, B after A, and
    # B is removed while C is still polling, which sees nothing.
    release_a = threading.Event()
    release_b = threading.Event()
    release_c = threading.Event()
    release_a2 = threading.Event()
    release_c2 = threading.Event()

    def gate_a(interface: str) -> dict[str, Any]:
        release_a.wait(10)
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    def gate_b(interface: str) -> dict[str, Any]:
        release_b.wait(10)
        return {"clients": {MAC_PHONE: {"authorized": True}}}

    def gate_c(interface: str) -> dict[str, Any]:
        release_c.wait(10)
        return {"clients": {}}

    def gate_a2(interface: str) -> dict[str, Any]:
        release_a2.wait(10)
        return {"clients": {}}

    def gate_c2(interface: str) -> dict[str, Any]:
        release_c2.wait(10)
        return {"clients": {}}

    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    subentry_a = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )
    subentry_b = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_B
    )
    subentry_c = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST_C
    )
    stamp_a = coordinator.data[MAC_PHONE][subentry_a.subentry_id].last_seen
    stamp_b = coordinator.data[MAC_PHONE][subentry_b.subentry_id].last_seen
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = gate_a
    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = gate_b
    ubus[MOCK_HOST_C].get_hostapd_clients.side_effect = gate_c
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    release_a.set()
    # Wait for A's settlement to publish, so the clock can advance only
    # before B stamps its newer sighting.
    for _ in range(1000):
        if coordinator.data[MAC_PHONE][subentry_a.subentry_id].last_seen != stamp_a:
            break
        await asyncio.sleep(0)
    assert coordinator.data[MAC_PHONE][subentry_a.subentry_id].last_seen != stamp_a
    freezer.tick(timedelta(seconds=1))
    release_b.set()
    for _ in range(1000):
        if coordinator.data[MAC_PHONE][subentry_b.subentry_id].last_seen != stamp_b:
            break
        await asyncio.sleep(0)
    assert coordinator.data[MAC_PHONE][subentry_b.subentry_id].last_seen != stamp_b
    # The refresh which the removal schedules polls after B's answer, so
    # gate A and C again to keep the window open; shortening the window
    # moves A's deadline in front of the next tick.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = gate_a2
    ubus[MOCK_HOST_C].get_hostapd_clients.side_effect = gate_c2
    hass.config_entries.async_remove_subentry(entry, subentry_b.subentry_id)
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(entry, options={CONF_CONSIDER_HOME: 31})
    await hass.async_block_till_done()
    release_c.set()
    # Wait for C's settlement to finish the tick, as the removal of B's
    # stamp from the published data only happens in the tick-end merge.
    for _ in range(1000):
        if coordinator.latest_views[subentry_c.subentry_id] == {}:
            break
        await asyncio.sleep(0)
    assert coordinator.latest_views[subentry_c.subentry_id] == {}
    await hass.async_block_till_done()

    # The tracker is home on A's fresh sighting, but the client's newest
    # one stood on the removed B.
    assert hass.states.get(entity_id).state == STATE_HOME

    # Once A's sighting leaves the keep-home window, the client is
    # unverified, not home on the older sighting.
    freezer.tick(timedelta(seconds=32))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    release_a2.set()
    release_c2.set()
    await hass.async_block_till_done(wait_background_tasks=True)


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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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

    # Router B misses a poll; the device stays home on router A's recent
    # stamp while it is still recent.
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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

    laptop_entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop_entity_id is not None
    assert hass.states.get(laptop_entity_id).state == STATE_HOME

    # Manual refreshes are debounced: a request for another tracker does
    # not poll the routers again within the debounce window.
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {"entity_id": laptop_entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 2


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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()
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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    # tracker for the client.
    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done()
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


async def test_late_hub_merge_reload_failure_still_merges(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a hub whose reload fails during a late merge still gets it.

    The merge drives the hub through a reload, and a failed setup
    returns False rather than raising: the hub still exists, so the
    entrant merges into it anyway, and no repair is left behind — the
    hub's own retry, or the next reload, picks the merged router up.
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
    await hass.async_block_till_done()

    legacy = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
        entry_id="00000000000000000000000000B",
    )
    legacy.add_to_hass(hass)
    real_setup = ConfigEntries.async_setup

    async def fail_hub_setup(entry_id: str, _lock: bool = True) -> bool:
        # The hub's reload fails; other entries set up as usual.
        if entry_id == hub.entry_id and not _lock:
            return False
        return await real_setup(hass.config_entries, entry_id, _lock=_lock)

    with patch.object(
        ConfigEntries, "async_setup", side_effect=fail_hub_setup
    ) as mock_setup:
        assert await hass.config_entries.async_setup(legacy.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The hub's reload was attempted and failed, and the merge went
    # ahead of it: the hub holds the moved router, the merged entry is
    # removed, and nothing is left to repair.
    assert any(
        call.args[0] == hub.entry_id and call.kwargs.get("_lock") is False
        for call in mock_setup.call_args_list
    )
    assert MOCK_HOST_B in {sub.unique_id for sub in hub.subentries.values()}
    assert not hass.config_entries.async_get_entry(legacy.entry_id)
    assert issue_registry.issues == {}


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
    await hass.async_block_till_done()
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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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

    reload_started = threading.Event()
    reload_release = threading.Event()
    real_setup = ConfigEntries.async_setup

    async def gated_setup(entry_id: str, _lock: bool = True) -> bool:
        # Hold the hub in its unloaded state, so the second setup
        # races the in-flight hub reload.
        if entry_id == hub.entry_id:
            reload_started.set()
            await hass.async_add_executor_job(reload_release.wait, 10)
        return await real_setup(hass.config_entries, entry_id, _lock=_lock)

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_setup",
        side_effect=gated_setup,
    ):
        setup_a = hass.async_create_task(
            hass.config_entries.async_setup(legacy_a.entry_id)
        )
        assert await hass.async_add_executor_job(reload_started.wait, 10)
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
    await hass.async_block_till_done()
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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # The router becomes unreachable; its sightings no longer count.
    ubus[MOCK_HOST].get_hostapd_clients.side_effect = ConnectionError
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    # Reconfigure the same host while it is unreachable; the reconfigure's
    # refresh polls it again.
    poll_started = threading.Event()
    release = threading.Event()

    def _gated_clients(interface: str) -> dict:
        poll_started.set()
        release.wait()
        raise ConnectionError("unreachable")

    ubus[MOCK_HOST].get_hostapd_clients.side_effect = _gated_clients
    subentry = next(iter(mock_config_entry.subentries.values()))
    data = dict(subentry.data)
    data[CONF_PASSWORD] = "new-password"
    hass.config_entries.async_update_subentry(mock_config_entry, subentry, data=data)
    assert await hass.async_add_executor_job(poll_started.wait, 10)

    # An unrelated entry update signals the trackers while the router's
    # poll is still in flight.
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_CONSIDER_HOME: 300}
    )
    await hass.async_block_till_done()

    # The router never answered on the new configuration, so its stale
    # sighting must not publish the client home.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_keep_home_expiry_with_polling_disabled(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a no-poll tracker leaves home when its keep-home window expires.

    With polling disabled no later tick re-signals, so the coordinator
    signals when the freshest stamp leaves the window itself, or the
    tracker would stay home in the state machine.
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
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # Once the sighting ages past the window, the tracker leaves home
    # without any poll to re-evaluate it.
    freezer.tick(DEFAULT_CONSIDER_HOME + timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_NOT_HOME
    assert "source" not in state.attributes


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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_expired_untracked_client_stamps_are_pruned(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client without a tracker loses its stamps past the window.

    Without a tracker to read them, the stamps of a client which left
    every router are only memory and per-tick work, so they are dropped
    once past the keep-home window; a tracked client's stamps stand.
    """
    _mock, ubus = mock_ubus_by_host
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
        options={CONF_CONSIDER_HOME: 30},
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {
            MAC_PHONE: {"authorized": True},
            MAC_GUEST: {"authorized": True},
        }
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    assert MAC_GUEST in coordinator.data
    assert MAC_PHONE in coordinator.data

    # The guest leaves the router, then its tracker is deleted, so its
    # stamps have no reader; the phone keeps its tracker.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    guest_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_GUEST
    )
    assert guest_id is not None
    entity_registry.async_remove(guest_id)
    await hass.async_block_till_done()

    # Past the keep-home window the next tick prunes the guest's stamps;
    # the phone's stand, as its tracker reads them.
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert MAC_GUEST not in coordinator.data
    assert MAC_PHONE in coordinator.data


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_keep_home_expiry_rearms_for_next_deadline(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the expiry signal re-arms for the next keep-home deadline.

    With polling disabled no later tick re-signals, so each client's
    deadline must signal on its own: the first deadline's signal must
    re-arm the timer for the later one, or the later client stays home
    in the state machine.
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
    await hass.async_block_till_done()
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    assert hass.states.get(phone).state == STATE_HOME

    # A router added later sees the laptop, so its deadline comes after
    # the phone's; the addition's refresh polls without any periodic
    # tick following.
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    ubus[MOCK_HOST_B].get_hostapd_clients.return_value = {
        "clients": {MAC_LAPTOP: {"authorized": True}}
    }
    freezer.tick(timedelta(seconds=60))
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(MOCK_HOST_CONFIG_B),
            subentry_type=SUBENTRY_TYPE_ROUTER,
            title=MOCK_HOST_B,
            unique_id=MOCK_HOST_B,
        ),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert laptop is not None
    assert hass.states.get(phone).state == STATE_HOME
    assert hass.states.get(laptop).state == STATE_HOME

    # The phone's deadline comes first: only it leaves home, and the
    # signal re-arms for the laptop's later deadline. The tick reaches
    # the phone's deadline but not the laptop's (60s later).
    freezer.tick(DEFAULT_CONSIDER_HOME - timedelta(seconds=55))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(phone).state == STATE_NOT_HOME
    assert hass.states.get(laptop).state == STATE_HOME

    # The re-armed signal leaves the laptop home for its own window.
    freezer.tick(timedelta(seconds=65))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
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
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    # Shrink the window to the minimum, so the deadline moves earlier
    # than the signal armed on the default window.
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(entry, options={CONF_CONSIDER_HOME: 60})
    await hass.async_block_till_done()

    # Past the shrunk deadline, well before the original one: the
    # rescheduled signal has expired the client.
    freezer.tick(timedelta(seconds=100))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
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
    await hass.async_block_till_done()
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
    await hass.async_block_till_done()

    subentry = next(iter(mock_config_entry.subentries.values()))

    poll_started = threading.Event()
    release = threading.Event()

    def gated_connect() -> str:
        poll_started.set()
        release.wait()
        raise PermissionError("denied")

    # Expire the session so the refresh's poll must log back in.
    ubus[MOCK_HOST].session_id = None
    ubus[MOCK_HOST].connect.side_effect = gated_connect

    # Reconfigure the credentials; the update listener refreshes right
    # away, and the new login is held in the worker.
    data = dict(subentry.data)
    data[CONF_PASSWORD] = "new-password"
    hass.config_entries.async_update_subentry(mock_config_entry, subentry, data=data)
    assert await hass.async_add_executor_job(poll_started.wait, 10)

    # Unload the hub while the refresh polls; the owned refresh cancels.
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    release.set()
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
    await hass.async_block_till_done()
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
async def test_cancelled_poll_counts_as_failure(
    hass: HomeAssistant,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll cancelled while it runs counts as an unreachable router.

    The tick keeps settling the other routers; the cancelled router is
    marked unhealthy, so the clients it last reported become unavailable
    instead of staying home on their stale stamps.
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
    await hass.async_block_till_done()
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert hass.states.get(phone).state == STATE_HOME
    assert hass.states.get(laptop).state == STATE_HOME

    # Hold the second router's poll, then cancel it while the tick runs.
    gate = threading.Event()

    def _hold(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        gate.wait(10)
        return {"clients": {MAC_LAPTOP: {"authorized": True}}}

    ubus[MOCK_HOST_B].get_hostapd_clients.side_effect = _hold
    polls: dict[str, asyncio.Future] = {}
    original = hass.loop.run_in_executor

    def _capture(*args: Any, **kwargs: Any) -> asyncio.Future:
        poll = original(*args, **kwargs)
        if (
            len(args) >= 3
            and isinstance(args[2], _UbusHost)
            and args[2].host == MOCK_HOST_B
        ):
            polls[args[2].host] = poll
        return poll

    with patch.object(hass.loop, "run_in_executor", side_effect=_capture):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        b_poll = None
        for _ in range(100):
            if (b_poll := polls.get(MOCK_HOST_B)) is not None:
                break
            await asyncio.sleep(0)
        assert b_poll is not None
        b_poll.cancel()
        gate.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    # The cancelled router is unhealthy, so its client loses its grounding.
    assert hass.states.get(laptop).state == STATE_UNAVAILABLE
    assert hass.states.get(phone).state == STATE_HOME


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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
        f"component.{DOMAIN}.issues.migration_polling_enabled.description"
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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()
    assert {subentry.unique_id for subentry in hub_entry.subentries.values()} == {
        MOCK_HOST,
        MOCK_HOST_B,
    }

    assert await hass.config_entries.async_unload(hub_entry.entry_id)
    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    await hass.async_block_till_done()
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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()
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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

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
    await hass.async_block_till_done()

    # The newer entry is untouched, and the legacy entry became its own
    # single-router hub instead of joining it.
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2
    assert newer_entry.version == 3
    assert newer_entry.data == {}
    assert {sub.unique_id for sub in newer_entry.subentries.values()} == {MOCK_HOST_B}
    assert legacy_entry.version == 2
    assert legacy_entry.data == {}
    assert {sub.unique_id for sub in legacy_entry.subentries.values()} == {MOCK_HOST_C}
