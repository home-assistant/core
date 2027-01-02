"""Tests for the OpenWrt (ubus) device tracker."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock, patch

from aioubus import CapabilityReason, UbusConnectionError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.ubus.const import (
    CONF_DHCP_SOFTWARE,
    CONF_SCOPE,
    DOMAIN,
    Scope,
)
from homeassistant.components.ubus.coordinator import UPDATE_INTERVAL
from homeassistant.components.ubus.device_tracker import UbusScannerEntity
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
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
    area_registry as ar,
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
    capabilities,
    wifi_presence,
)


@pytest.mark.parametrize(
    ("hostnames", "expected_names"),
    [
        pytest.param(
            {MAC_PHONE: "my-phone", MAC_LAPTOP: "my-laptop"},
            {MAC_PHONE: "my-phone", MAC_LAPTOP: "my-laptop"},
            id="hostnames",
        ),
        pytest.param(
            {MAC_PHONE: None, MAC_LAPTOP: None},
            {MAC_PHONE: MAC_PHONE, MAC_LAPTOP: MAC_LAPTOP},
            id="no_hostnames",
        ),
    ],
)
async def test_wifi_clients_are_tracked(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hostnames: dict[str, str | None],
    expected_names: dict[str, str],
) -> None:
    """Test Wi-Fi clients become entities on devices named after their hostname."""
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(hostnames)
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    assert {e.unique_id for e in entries} == {MAC_PHONE, MAC_LAPTOP}
    assert {e.original_name for e in entries} == {None}
    devices = {e.unique_id: device_registry.async_get(e.device_id) for e in entries}
    assert {mac: device.name for mac, device in devices.items()} == expected_names
    assert {mac: device.connections for mac, device in devices.items()} == {
        mac: {(dr.CONNECTION_NETWORK_MAC, dr.format_mac(mac))} for mac in expected_names
    }


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_client_present(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a connected client is "home"."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME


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
        pytest.param({CONF_DHCP_SOFTWARE: "odhcpd"}, {}, id="dhcp_software_ignored"),
    ],
)
async def test_setup_scanner_imports_yaml(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    yaml_ssl: dict[str, bool],
    expected: dict[str, bool],
) -> None:
    """Test the legacy YAML platform imports itself into a config entry."""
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
    assert entries[0].version == 2
    assert entries[0].data == {**MOCK_CONFIG, **expected}


async def test_setup_scanner_creates_issue_on_cannot_connect(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a repair issue is raised when the YAML import cannot connect."""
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


async def test_missing_hostnames_keep_existing_device_name(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test clients without a hostname name only new devices after their MAC."""
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_PHONE: None, MAC_LAPTOP: None}
    )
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


@pytest.mark.parametrize(
    "enabled", [pytest.param(False, id="disabled"), pytest.param(True, id="enabled")]
)
async def test_device_renamed_when_hostname_appears(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    """Test a client without a known hostname is renamed once it has one."""
    monkeypatch.setattr(
        UbusScannerEntity, "_attr_entity_registry_enabled_default", enabled
    )
    get_presence = mock_ubus_client.return_value.get_presence
    named = get_presence.return_value
    get_presence.return_value = wifi_presence({MAC_PHONE: None, MAC_LAPTOP: None})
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

    get_presence.return_value = named
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    phone = device_registry.async_get(phone.id)
    assert phone is not None
    assert phone.name == "my-phone"


async def test_disabled_trackers_not_recreated(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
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
    mock_ubus_client: MagicMock,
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


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_known_hostname_kept_without_lease(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client keeps its hostname once its lease is gone."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_PHONE: None, MAC_LAPTOP: "my-laptop"}
    )
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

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


async def _async_poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let every loaded entry poll its router once."""
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _async_setup_entries(hass: HomeAssistant, *entries: MockConfigEntry) -> None:
    """Set up the config entries one after another."""
    for entry in entries:
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_roaming_client_keeps_one_tracker(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client roaming between entries is home while any entry sees it."""
    await _async_setup_entries(hass, mock_config_entry, mock_ap_entry)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    router_clients = mock_ubus_client.return_value.get_presence
    ap_clients = mock_ap_client.get_presence

    # Seen by both while it roams, then only by the access point.
    ap_clients.return_value = wifi_presence({MAC_PHONE: None})
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_HOME

    router_clients.return_value = wifi_presence({MAC_LAPTOP: "my-laptop"})
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_HOME
    # The access point has no hostname, which must not rename the device.
    device = device_registry.async_get(entity_registry.async_get(entity_id).device_id)
    assert device.name == "my-phone"
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_ap_entry.entry_id
    )
    assert entity_registry.async_get(entity_id).config_entry_id == (
        mock_config_entry.entry_id
    )

    ap_clients.return_value = wifi_presence({})
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_lan_and_wifi_entries_share_tracker(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a dozing client of an access point is home while the router misses it."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**MOCK_CONFIG, CONF_SCOPE: Scope.LAN}
    )
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await _async_setup_entries(hass, mock_ap_entry)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_ap_entry.entry_id
    )

    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_LAPTOP: "my-laptop"}
    )
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_lan_entry_loses_neighbor_table(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client is unavailable, not away, once the network can't be read."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**MOCK_CONFIG, CONF_SCOPE: Scope.LAN}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME

    get_presence = mock_ubus_client.return_value.get_presence
    get_presence.return_value = replace(
        wifi_presence({MAC_LAPTOP: "my-laptop"}),
        status=capabilities(neighbor=CapabilityReason.ACL_DENIED),
    )
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    get_presence.return_value = wifi_presence({MAC_LAPTOP: "my-laptop"})
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_client_first_seen_by_other_entry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entry which sees a client first owns its tracker."""
    await _async_setup_entries(hass, mock_config_entry, mock_ap_entry)

    mock_ap_client.get_presence.return_value = wifi_presence({MAC_GUEST: None})
    await _async_poll(hass, freezer)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_GUEST
    )
    assert entity_id is not None
    assert entity_registry.async_get(entity_id).config_entry_id == (
        mock_ap_entry.entry_id
    )

    # Roaming to the router keeps the tracker with the access point.
    mock_ap_client.get_presence.return_value = wifi_presence({})
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_GUEST: None}
    )
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_HOME
    assert entity_registry.async_get(entity_id).config_entry_id == (
        mock_ap_entry.entry_id
    )
    assert {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    } == {MAC_PHONE, MAC_LAPTOP}


@pytest.mark.parametrize(
    "setup_order",
    [pytest.param((0, 1), id="owner_first"), pytest.param((1, 0), id="owner_last")],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_owner_tracks_client_seen_by_other_entry_after_restart(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    setup_order: tuple[int, int],
) -> None:
    """Test the owner creates its tracker for a client only another entry sees."""
    await _async_setup_entries(hass, mock_config_entry)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_LAPTOP: "my-laptop"}
    )
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    mock_ap_entry.add_to_hass(hass)
    # No poll in between: the entry set up last must not wait for one.
    entries = [mock_config_entry, mock_ap_entry]
    for index in setup_order:
        assert await hass.config_entries.async_setup(entries[index].entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_HOME
    assert entity_registry.async_get(entity_id).config_entry_id == (
        mock_config_entry.entry_id
    )
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_ap_entry.entry_id
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unload_and_remove_owner(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test another entry takes over a client only once its owner is removed."""
    await _async_setup_entries(hass, mock_config_entry, mock_ap_entry)
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    await _async_poll(hass, freezer)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    device_id = entity_registry.async_get(entity_id).device_id
    area = area_registry.async_create("Living room")
    device_registry.async_update_device(device_id, area_id=area.id)

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_ap_entry.entry_id
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_HOME

    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entries = er.async_entries_for_config_entry(entity_registry, mock_ap_entry.entry_id)
    assert [entry.entity_id for entry in entries] == [entity_id]
    assert hass.states.get(entity_id).state == STATE_HOME
    # The device registry restores the removed owner's device.
    assert entity_registry.async_get(entity_id).device_id == device_id
    assert device_registry.async_get(device_id).area_id == area.id


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unreachable_entry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test only clients another entry sees are home while an entry fails."""
    await _async_setup_entries(hass, mock_config_entry, mock_ap_entry)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert phone is not None
    assert laptop is not None

    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    mock_ubus_client.return_value.get_presence.side_effect = UbusConnectionError("boom")
    await _async_poll(hass, freezer)
    assert hass.states.get(phone).state == STATE_HOME
    assert hass.states.get(laptop).state == STATE_UNAVAILABLE

    mock_ap_client.get_presence.return_value = wifi_presence({})
    await _async_poll(hass, freezer)
    assert hass.states.get(phone).state == STATE_UNAVAILABLE

    mock_ubus_client.return_value.get_presence.side_effect = None
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_LAPTOP: "my-laptop"}
    )
    await _async_poll(hass, freezer)
    assert hass.states.get(phone).state == STATE_NOT_HOME
    assert hass.states.get(laptop).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entry_retrying_setup(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test clients no entry sees are unavailable while an entry retries setup."""
    await _async_setup_entries(hass, mock_config_entry)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    laptop = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_LAPTOP
    )
    assert phone is not None
    assert laptop is not None

    mock_ap_client.get_presence.side_effect = UbusConnectionError("boom")
    mock_ap_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_ap_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_ap_entry.state is ConfigEntryState.SETUP_RETRY

    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_LAPTOP: "my-laptop"}
    )
    await _async_poll(hass, freezer)
    assert hass.states.get(phone).state == STATE_UNAVAILABLE
    assert hass.states.get(laptop).state == STATE_HOME

    mock_ap_client.get_presence.side_effect = None
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    assert await hass.config_entries.async_reload(mock_ap_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(phone).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_entity_refreshes_all_entries(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test updating a tracker queries every loaded router."""
    await _async_setup_entries(hass, mock_config_entry, mock_ap_entry)
    await async_setup_component(hass, "homeassistant", {})
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None

    # The phone roamed to the access point and left the router.
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_LAPTOP: "my-laptop"}
    )
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    router_calls = mock_ubus_client.return_value.get_presence.call_count
    ap_calls = mock_ap_client.get_presence.call_count

    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {ATTR_ENTITY_ID: phone},
        blocking=True,
    )

    assert mock_ubus_client.return_value.get_presence.call_count > router_calls
    assert mock_ap_client.get_presence.call_count > ap_calls
    assert hass.states.get(phone).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_trackers_do_not_poll(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test enabled trackers don't query the router between coordinator updates."""
    await _async_setup_entries(hass, mock_config_entry)
    get_presence = mock_ubus_client.return_value.get_presence
    get_presence.reset_mock()

    freezer.tick(UPDATE_INTERVAL - timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    get_presence.assert_not_called()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cancelled_setup_drops_clients(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test clients of an entry whose setup is cancelled are dropped at once."""
    await _async_setup_entries(hass, mock_config_entry)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence({})
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME

    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    mock_ap_entry.add_to_hass(hass)
    platform_started = asyncio.Event()
    release_platform = asyncio.Event()

    async def _async_block_platform(*args: object) -> None:
        platform_started.set()
        await release_platform.wait()

    with patch(
        "homeassistant.components.ubus.device_tracker.async_setup_entry",
        side_effect=_async_block_platform,
    ):
        setup_task = hass.async_create_task(
            hass.config_entries.async_setup(mock_ap_entry.entry_id)
        )
        try:
            await platform_started.wait()
            assert hass.states.get(entity_id).state == STATE_HOME
            setup_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await setup_task

            assert mock_ap_entry.state is ConfigEntryState.SETUP_ERROR
            assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
        finally:
            # The platform setup is shielded from the cancellation.
            release_platform.set()
            await hass.async_block_till_done()


async def _async_remove_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_remove(entry.entry_id)


async def _async_disable_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )


@pytest.mark.parametrize(
    "leave",
    [
        pytest.param(_async_remove_entry, id="removed"),
        pytest.param(_async_disable_entry, id="disabled"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_retrying_entry_leaves(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    leave: Callable[[HomeAssistant, MockConfigEntry], Awaitable[None]],
) -> None:
    """Test trackers don't wait for a poll once a retrying entry is gone."""
    await _async_setup_entries(hass, mock_config_entry)
    phone = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert phone is not None
    mock_ap_client.get_presence.side_effect = UbusConnectionError("boom")
    mock_ap_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_ap_entry.entry_id)
    await hass.async_block_till_done()
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_LAPTOP: "my-laptop"}
    )
    await _async_poll(hass, freezer)
    assert hass.states.get(phone).state == STATE_UNAVAILABLE

    await leave(hass, mock_ap_entry)
    await hass.async_block_till_done()

    assert hass.states.get(phone).state == STATE_NOT_HOME


async def test_no_trackers_added_while_unloading(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entry which is unloading doesn't add trackers."""
    await _async_setup_entries(hass, mock_config_entry)
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_GUEST: None}
    )

    mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
    await _async_poll(hass, freezer)
    assert not entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_GUEST
    )

    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)
    await hass.async_block_till_done()
    assert entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_GUEST)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_deleted_tracker_recreated_on_its_device(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a deleted tracker comes back on its device while another entry sees it."""
    await _async_setup_entries(hass, mock_config_entry, mock_ap_entry)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    device_id = entity_registry.async_get(entity_id).device_id
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_LAPTOP: "my-laptop"}
    )
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    await _async_poll(hass, freezer)

    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()

    entry = entity_registry.async_get(entity_id)
    assert entry.config_entry_id == mock_config_entry.entry_id
    assert entry.device_id == device_id
    assert hass.states.get(entity_id).state == STATE_HOME
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_ap_entry.entry_id
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_trackers_deleted_together_come_back(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test trackers deleted together all come back while another entry sees them."""
    await _async_setup_entries(hass, mock_config_entry, mock_ap_entry)
    entity_ids = [
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, mac)
        for mac in (MAC_PHONE, MAC_LAPTOP)
    ]
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence({})
    mock_ap_client.get_presence.return_value = wifi_presence(
        {MAC_PHONE: None, MAC_LAPTOP: None}
    )
    await _async_poll(hass, freezer)

    for entity_id in entity_ids:
        entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_deleted_tracker_waits_for_retrying_owner(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a deleted tracker comes back on its device once its entry loads."""
    await _async_setup_entries(hass, mock_config_entry, mock_ap_entry)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    device_id = entity_registry.async_get(entity_id).device_id
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    router = mock_ubus_client.return_value
    router.get_presence.side_effect = UbusConnectionError("boom")
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert await hass.config_entries.async_reload(mock_ap_entry.entry_id)
    await hass.async_block_till_done()

    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()
    assert not entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )

    router.get_presence.side_effect = None
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.config_entry_id == mock_config_entry.entry_id
    assert entry.device_id == device_id
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_away_client_not_home_after_reload(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client which is away during setup is not home until it is seen."""
    await _async_setup_entries(hass, mock_config_entry)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    device_id = entity_registry.async_get(entity_id).device_id
    get_presence = mock_ubus_client.return_value.get_presence
    get_presence.return_value = wifi_presence({MAC_LAPTOP: "my-laptop"})

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_NOT_HOME
    assert entity_registry.async_get(entity_id).device_id == device_id
    assert device_registry.async_get(device_id).name == "my-phone"

    get_presence.side_effect = UbusConnectionError("boom")
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    get_presence.side_effect = None
    get_presence.return_value = wifi_presence({MAC_PHONE: None})
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_HOME
    assert device_registry.async_get(device_id).name == "my-phone"
    assert {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    } == {MAC_PHONE, MAC_LAPTOP}


async def test_away_client_tracker_stays_disabled_after_reload(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the disabled tracker of a client which is away stays disabled."""
    await _async_setup_entries(hass, mock_config_entry)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence({})

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id).disabled_by is (
        er.RegistryEntryDisabler.INTEGRATION
    )
    assert hass.states.get(entity_id) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_away_client_waits_for_all_entries_after_restart(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an away client is not home once every entry is loaded, on one tracker."""
    await _async_setup_entries(hass, mock_config_entry, mock_ap_entry)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert entity_id is not None
    for entry in (mock_config_entry, mock_ap_entry):
        assert await hass.config_entries.async_unload(entry.entry_id)
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence({})

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    assert await hass.config_entries.async_setup(mock_ap_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_NOT_HOME

    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    await _async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_HOME
    assert entity_registry.async_get(entity_id).config_entry_id == (
        mock_config_entry.entry_id
    )
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_ap_entry.entry_id
    )
