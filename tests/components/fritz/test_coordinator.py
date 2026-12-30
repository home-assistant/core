"""Tests for Fritz!Tools coordinator."""

from collections.abc import Generator
from copy import deepcopy
from typing import cast
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from freezegun.api import FrozenDateTimeFactory
from fritzconnection.core.exceptions import (
    FritzActionError,
    FritzConnectionException,
    FritzSecurityError,
)
from fritzconnection.lib.fritzhosts import FritzHosts
from fritzconnection.lib.fritzstatus import FritzStatus
from fritzconnection.lib.fritztools import ArgumentNamespace
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.fritz.const import (
    CONF_FEATURE_DEVICE_TRACKING,
    CONF_OLD_DISCOVERY,
    DEFAULT_CONF_FEATURE_DEVICE_TRACKING,
    DOMAIN,
    SCAN_INTERVAL,
)
from homeassistant.components.fritz.coordinator import (
    FRITZ_DATA_KEY,
    AvmWrapper,
    ClassSetupMissing,
    FritzBoxTools,
    FritzConnectionCached,
    FritzData,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    STATE_HOME,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import FritzConnectionMock, FritzServiceMock
from .const import (
    MOCK_FB_SERVICES,
    MOCK_HOST_FRITZBOX,
    MOCK_HOST_PRINTER,
    MOCK_HOST_REPEATER,
    MOCK_MESH_DATA,
    MOCK_MESH_MASTER_MAC,
    MOCK_MESH_SLAVE_MAC,
    MOCK_SERIAL_NUMBER,
    MOCK_STATUS_DEVICE_INFO_DATA,
    MOCK_USER_DATA,
)


@pytest.fixture(name="mock_config_entry")
def fixture_mock_config_entry() -> MockConfigEntry:
    """Return a mock config entry with host, username, password, and port."""

    return MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_USER_DATA,
        unique_id="1234",
    )


@pytest.fixture
def patch_fritzconnectioncached_globally(fc_data) -> Generator[FritzConnectionMock]:
    """Patch FritzConnectionCached globally for coordinator-only tests."""

    mock_conn = FritzConnectionMock(fc_data)
    with patch(
        "homeassistant.components.fritz.coordinator.FritzConnectionCached",
        return_value=mock_conn,
    ):
        yield mock_conn


@pytest.fixture(name="fritz_tools")
async def fixture_fritz_tools(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    patch_fritzconnectioncached_globally: FritzConnectionMock,
) -> FritzBoxTools:
    """Return FritzBoxTools instance with mocked connection."""

    mock_config_entry.add_to_hass(hass)
    coordinator = FritzBoxTools(
        hass=hass,
        config_entry=mock_config_entry,
        password=mock_config_entry.data["password"],
        port=mock_config_entry.data["port"],
    )

    hass.data.setdefault(FRITZ_DATA_KEY, FritzData())

    await coordinator.async_setup()
    return coordinator


@pytest.mark.parametrize(
    "attr",
    [
        "unique_id",
        "model",
        "current_firmware",
        "mac",
    ],
)
async def test_fritzboxtools_class_no_setup(
    hass: HomeAssistant,
    attr: str,
) -> None:
    """Test accessing FritzBoxTools class properties before setup."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    coordinator = AvmWrapper(
        hass=hass,
        config_entry=entry,
        host=MOCK_USER_DATA[CONF_HOST],
        port=MOCK_USER_DATA[CONF_PORT],
        username=MOCK_USER_DATA[CONF_USERNAME],
        password=MOCK_USER_DATA[CONF_PASSWORD],
        use_tls=MOCK_USER_DATA[CONF_SSL],
        device_discovery_enabled=MOCK_USER_DATA.get(
            CONF_FEATURE_DEVICE_TRACKING, DEFAULT_CONF_FEATURE_DEVICE_TRACKING
        ),
    )

    with pytest.raises(ClassSetupMissing):
        getattr(coordinator, attr)


async def test_clear_connection_cache(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test clearing the connection cache."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    caplog.clear()
    fc_class_mock.return_value.clear_cache()

    assert "Cleared FritzConnection call action cache" in caplog.text


async def test_no_software_version(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test software version non normalized."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    device_info = deepcopy(MOCK_STATUS_DEVICE_INFO_DATA)
    device_info["NewSoftwareVersion"] = "string_version_not_number"
    services = deepcopy(MOCK_FB_SERVICES)
    services["DeviceInfo1"]["GetInfo"]["NewSoftwareVersion"] = (
        "string_version_not_number"
    )
    fc_class_mock.return_value.override_services(services)
    with patch.object(
        fs_class_mock,
        "get_device_info",
        MagicMock(return_value=ArgumentNamespace(device_info)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device
    assert device.sw_version == "string_version_not_number"


@pytest.mark.parametrize(
    ("get_action", "set_action"),
    [
        pytest.param("GetInfo", "SetEnable", id="standard"),
        pytest.param("X_AVM-DE_GetInfo", "X_AVM-DE_SetConfig", id="avm_vendor"),
    ],
)
async def test_connection_cached_call_action(get_action: str, set_action: str) -> None:
    """Test call_action cache behavior for get and non-get actions."""

    conn = object.__new__(FritzConnectionCached)

    with patch(
        "homeassistant.components.fritz.coordinator.FritzConnection.call_action",
        autospec=True,
        return_value={"ok": True},
    ) as parent_call:
        first = conn.call_action("Svc", get_action, arguments={"a": 1})
        second = conn.call_action("Svc", get_action, arguments={"a": 1})
        assert first == {"ok": True}
        assert second == first
        assert parent_call.call_count == 1

        conn.clear_cache()
        third = conn.call_action("Svc", get_action, arguments={"a": 1})
        assert third == first
        assert parent_call.call_count == 2

        conn.call_action("Svc", set_action, NewEnable="1")
        assert parent_call.call_count == 3


async def test_async_get_wan_access_error_returns_none(
    fritz_tools,
) -> None:
    """Test WAN access query error handling returns None."""

    cast(FritzConnectionMock, fritz_tools.connection).call_action_side_effect(
        FritzActionError("boom")
    )
    assert await fritz_tools._async_get_wan_access("192.168.1.2") is None


async def test_async_get_wan_access_success(
    fritz_tools,
) -> None:
    """Test WAN access query success path."""

    fritz_tools.connection.call_action = MagicMock(return_value={"NewDisallow": False})
    assert await fritz_tools._async_get_wan_access("192.168.1.2") is True


async def test_setup_ignores_wan_enabled_action_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    patch_fritzconnectioncached_globally: FritzConnectionMock,
) -> None:
    """Test WAN capability check falls back when the router reports a call error."""

    mock_config_entry.add_to_hass(hass)
    coordinator = FritzBoxTools(
        hass=hass,
        config_entry=mock_config_entry,
        password=mock_config_entry.data["password"],
        port=mock_config_entry.data["port"],
    )
    hass.data.setdefault(FRITZ_DATA_KEY, FritzData())

    with (
        patch.object(
            FritzStatus,
            "has_wan_enabled",
            new_callable=PropertyMock,
            side_effect=FritzActionError("401 Invalid Action."),
        ),
        patch.object(
            FritzStatus,
            "has_wan_support",
            new_callable=PropertyMock,
            return_value=True,
        ),
    ):
        await coordinator.async_setup()

    assert coordinator.device_is_router is False
    assert "assume that device has no wan enabled" in caplog.text


async def test_async_update_hosts_info_attributes_branches(
    fritz_tools,
) -> None:
    """Test host-attributes branch."""

    fritz_tools.fritz_hosts.get_hosts_attributes = MagicMock(
        return_value=[
            {
                "HostName": "printer",
                "Active": True,
                "IPAddress": "192.168.178.2",
                "MACAddress": "AA:BB:CC:DD:EE:01",
                "X_AVM-DE_WANAccess": "granted",
            },
            {
                "HostName": "server",
                "Active": False,
                "IPAddress": "192.168.178.3",
                "MACAddress": "AA:BB:CC:DD:EE:02",
            },
            {
                "HostName": "ignored",
                "Active": False,
                "IPAddress": "192.168.178.4",
                "MACAddress": "",
            },
        ]
    )

    hosts = await fritz_tools._async_update_hosts_info()
    assert set(hosts) == {"AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"}
    assert hosts["AA:BB:CC:DD:EE:01"].wan_access is True
    assert hosts["AA:BB:CC:DD:EE:02"].wan_access is None


async def test_async_update_hosts_info_hosts_info_fallback(
    fritz_tools,
) -> None:
    """Test hosts-info fallback branch after attribute action error."""

    fritz_tools.fritz_hosts.get_hosts_attributes = MagicMock(
        side_effect=FritzActionError("not supported")
    )
    fritz_tools.fritz_hosts.get_hosts_info = MagicMock(
        return_value=[
            {"name": "printer", "status": True, "ip": "192.168.178.2", "mac": "AA:BB"},
            {"name": "server", "status": False, "ip": "", "mac": "AA:CC"},
            {"name": "ignore", "status": False, "ip": "192.168.178.10", "mac": ""},
        ]
    )
    with patch.object(
        fritz_tools,
        "_async_get_wan_access",
        new=AsyncMock(return_value=False),
    ) as wan_access:
        hosts = await fritz_tools._async_update_hosts_info()

    assert set(hosts) == {"AA:BB", "AA:CC"}
    assert hosts["AA:BB"].wan_access is False
    assert hosts["AA:CC"].wan_access is None
    wan_access.assert_awaited_once_with("192.168.178.2")


async def test_async_update_hosts_info_raises_homeassistant_error(
    fritz_tools,
) -> None:
    """Test host update raises HomeAssistantError when API calls fail."""

    fritz_tools.fritz_hosts.get_hosts_attributes = MagicMock(
        side_effect=FritzActionError("not supported")
    )
    fritz_tools.fritz_hosts.get_hosts_info = MagicMock(
        side_effect=RuntimeError("broken")
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await fritz_tools._async_update_hosts_info()

    assert exc_info.value.translation_key == "error_refresh_hosts_info"


async def test_async_update_call_deflections_empty_paths(
    fritz_tools,
) -> None:
    """Test call deflections empty responses."""

    fritz_tools.connection.call_action = MagicMock(return_value={})
    assert await fritz_tools.async_update_call_deflections() == {}

    fritz_tools.connection.call_action = MagicMock(
        return_value={"NewDeflectionList": "<List><Foo>Bar</Foo></List>"}
    )
    assert await fritz_tools.async_update_call_deflections() == {}


async def test_async_scan_devices_old_discovery_branch(
    fritz_tools,
) -> None:
    """Test old discovery path when mesh support is unavailable."""

    hosts = {"AA:BB": MagicMock()}
    with (
        patch.object(
            type(fritz_tools.fritz_status),
            "device_has_mesh_support",
            new_callable=PropertyMock,
            return_value=False,
        ),
        patch.object(
            fritz_tools, "_async_update_hosts_info", AsyncMock(return_value=hosts)
        ),
        patch.object(fritz_tools, "manage_device_info", return_value=True),
        patch.object(
            fritz_tools, "async_send_signal_device_update", AsyncMock()
        ) as update,
    ):
        await fritz_tools.async_scan_devices()

    update.assert_awaited_once_with(True)


async def test_async_scan_devices_empty_mesh_topology_raises(
    fritz_tools,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test empty mesh topology raises as expected."""

    with (
        patch.object(
            type(fritz_tools.fritz_status),
            "device_has_mesh_support",
            new_callable=PropertyMock,
            return_value=True,
        ),
        patch.object(
            fritz_tools, "_async_update_hosts_info", AsyncMock(return_value={})
        ),
        patch.object(
            fritz_tools.fritz_hosts, "get_mesh_topology", MagicMock(return_value={})
        ),
        pytest.raises(Exception, match="Mesh supported but empty topology reported"),
    ):
        await fritz_tools.async_scan_devices()

    assert "ERROR" not in caplog.text


async def test_async_scan_devices_mesh_guest_and_missing_host(
    fritz_tools,
) -> None:
    """Test mesh client processing for AP guest and unknown hosts."""

    hosts = {"AA:BB:CC:DD:EE:01": MagicMock(wan_access=True)}
    topology = {
        "nodes": [
            {
                "is_meshed": True,
                "mesh_role": "master",
                "device_name": "fritz.box",
                "node_interfaces": [
                    {
                        "uid": "ap-guest",
                        "mac_address": fritz_tools.unique_id,
                        "op_mode": "AP_GUEST",
                        "ssid": "guest",
                        "type": "WLAN",
                        "name": "uplink0",
                        "node_links": [],
                    }
                ],
            },
            {
                "is_meshed": False,
                "node_interfaces": [
                    {
                        "mac_address": "AA:BB:CC:DD:EE:02",
                        "node_links": [
                            {"state": "CONNECTED", "node_interface_1_uid": "ap-guest"}
                        ],
                    },
                    {
                        "mac_address": "AA:BB:CC:DD:EE:01",
                        "node_links": [
                            {"state": "CONNECTED", "node_interface_1_uid": "ap-guest"}
                        ],
                    },
                ],
            },
        ]
    }

    with (
        patch.object(
            fritz_tools, "_async_update_hosts_info", AsyncMock(return_value=hosts)
        ),
        patch.object(
            fritz_tools.fritz_hosts,
            "get_mesh_topology",
            MagicMock(return_value=topology),
        ),
        patch.object(fritz_tools, "manage_device_info", return_value=False) as manage,
        patch.object(fritz_tools, "async_send_signal_device_update", AsyncMock()),
    ):
        await fritz_tools.async_scan_devices()

    dev_info = manage.call_args.args[0]
    assert dev_info.wan_access is None


async def test_trigger_methods(
    fritz_tools,
) -> None:
    """Test trigger methods delegate to correct underlying calls."""

    # test async_trigger_firmware_update
    fritz_tools.connection.call_action = MagicMock(
        return_value={"NewX_AVM-DE_UpdateState": True}
    )
    assert await fritz_tools.async_trigger_firmware_update() is True

    # test async_trigger_reboot
    fritz_tools.connection.reboot = MagicMock()
    await fritz_tools.async_trigger_reboot()
    fritz_tools.connection.reboot.assert_called_once()

    # test async_trigger_set_guest_password
    fritz_tools.fritz_guest_wifi.set_password = MagicMock()
    await fritz_tools.async_trigger_set_guest_password("new-password", 20)
    fritz_tools.fritz_guest_wifi.set_password.assert_called_once_with(
        "new-password", 20
    )

    # test async_trigger_reconnect
    fritz_tools.connection.call_action = MagicMock(
        side_effect=FritzConnectionException(
            "UPnPError:\nerrorCode: 707\nerrorDescription: DisconnectInProgress"
        )
    )
    await fritz_tools.async_trigger_reconnect()
    fritz_tools.connection.call_action.assert_called_with(
        "WANPPPConnection1", "ForceTermination"
    )

    # test async_trigger_dial
    fritz_tools.fritz_call.dial = MagicMock()
    fritz_tools.fritz_call.hangup = MagicMock()
    with patch(
        "homeassistant.components.fritz.coordinator.asyncio.sleep",
        new=AsyncMock(),
    ) as sleep_mock:
        await fritz_tools.async_trigger_dial("012345", 1)

    fritz_tools.fritz_call.dial.assert_called_once_with("012345")
    sleep_mock.assert_awaited_once_with(1)
    fritz_tools.fritz_call.hangup.assert_called_once()


async def test_trigger_reconnect_reraises_unexpected_error(
    fritz_tools,
) -> None:
    """Test async_trigger_reconnect re-raises errors other than DisconnectInProgress."""
    fritz_tools.connection.call_action = MagicMock(
        side_effect=FritzConnectionException("some other error")
    )
    with pytest.raises(FritzConnectionException):
        await fritz_tools.async_trigger_reconnect()


async def test_avmwrapper_service_call_branches(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test AvmWrapper service call return and exception branches."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    wrapper = entry.runtime_data

    wrapper.connection.services.pop("Hosts1", None)
    assert await wrapper._async_service_call("Hosts", "1", "GetInfo") == {}
    wrapper.connection.services["Hosts1"] = FritzServiceMock(["GetInfo"])

    wrapper.connection.call_action = MagicMock(side_effect=FritzSecurityError("boom"))
    assert await wrapper._async_service_call("Hosts", "1", "GetInfo") == {}

    wrapper.connection.call_action = MagicMock(side_effect=FritzActionError("boom"))
    assert await wrapper._async_service_call("Hosts", "1", "GetInfo") == {}

    with patch.object(
        hass,
        "async_add_executor_job",
        new=AsyncMock(side_effect=FritzConnectionException("boom")),
    ):
        assert await wrapper._async_service_call("Hosts", "1", "GetInfo") == {}

    assert "cannot execute service Hosts with action GetInfo" in caplog.text


async def test_avmwrapper_passthrough_methods(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test AvmWrapper helper methods and service wrappers."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    wrapper = entry.runtime_data

    wrapper.device_is_router = False
    assert await wrapper.async_ipv6_active() is False
    assert await wrapper.async_addon_infos_supported() is False

    assert await wrapper.async_set_wlan_configuration(1, True) == {}
    assert await wrapper.async_set_deflection_enable(1, False) == {}
    assert (
        await wrapper.async_add_port_mapping(
            "WANPPPConnection", {"NewExternalPort": 8080}
        )
        == {}
    )
    assert await wrapper.async_set_allow_wan_access("192.168.178.2", True) == {}
    assert await wrapper.async_wake_on_lan("AA:BB:CC:DD:EE:FF") == {}


async def test_async_trigger_cleanup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test the cleanup of orphan devices."""

    fh_class_mock.get_hosts_attributes.return_value = [
        MOCK_HOST_PRINTER,
        MOCK_HOST_FRITZBOX,
    ]

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    # Verify the printer is registered as tracked device
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:00:11:22"), entry.entry_id
    )
    assert entity_registry.async_get("device_tracker.printer")
    assert entity_registry.async_get("switch.printer_internet_access")

    # remove printer from host list
    fh_class_mock.get_hosts_attributes.return_value = [MOCK_HOST_FRITZBOX]
    fh_class_mock.get_hosts_attributes.reset_mock()

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Cleanup reuses the hosts from the scan instead of fetching them again
    fh_class_mock.get_hosts_attributes.assert_called_once()

    # Verify the printer was removed from tracked devices
    assert (
        device_registry.async_get_device_by_connection(
            (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:00:11:22"), entry.entry_id
        )
        is None
    )
    assert entity_registry.async_get("device_tracker.printer") is None
    assert entity_registry.async_get("switch.printer_internet_access") is None

    # add printer again
    fh_class_mock.get_hosts_attributes.return_value = [
        MOCK_HOST_PRINTER,
        MOCK_HOST_FRITZBOX,
    ]

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Verify the printer is registered again as tracked device
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:00:11:22"), entry.entry_id
    )
    assert entity_registry.async_get("device_tracker.printer")
    assert entity_registry.async_get("switch.printer_internet_access")


async def test_async_trigger_cleanup_removes_tracked_device_entities(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test cleanup removes all entities of a dropped host and keeps box entities."""
    fh_class_mock.get_hosts_attributes.return_value = [
        MOCK_HOST_PRINTER,
        MOCK_HOST_FRITZBOX,
    ]

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    printer_device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:00:11:22"), entry.entry_id
    )
    assert printer_device
    printer_entries = er.async_entries_for_device(
        entity_registry, printer_device.id, include_disabled_entities=True
    )
    assert sorted(e.unique_id for e in printer_entries) == snapshot

    box_entity_ids = {
        e.entity_id
        for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    } - {e.entity_id for e in printer_entries}

    # The box never tracks itself, so a tracker for its own MAC is stale
    entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        f"{MOCK_MESH_MASTER_MAC}_tracker",
        config_entry=entry,
    )

    fh_class_mock.get_hosts_attributes.return_value = [MOCK_HOST_FRITZBOX]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get(printer_device.id) is None
    assert {
        e.entity_id
        for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    } == box_entity_ids


async def test_async_trigger_cleanup_preserves_fritz_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test that cleanup does not remove the fritz box device itself."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    wrapper: AvmWrapper = entry.runtime_data

    # Verify the fritz box device was registered
    fritz_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert fritz_device is not None

    # Simulate a host scan that does NOT include the fritz box itself
    wrapper.hosts = {
        "AA:BB:CC:DD:EE:01": MagicMock(connected=True),
    }
    await wrapper.async_trigger_cleanup()

    # The fritz box device must still be present in the registry
    fritz_device_after = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert fritz_device_after is not None
    assert fritz_device_after.id == fritz_device.id


@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_hosts_not_fetched_without_mesh_topology_access(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fh_class_mock: type[FritzHosts],
) -> None:
    """Test hosts are never fetched when the device has no access to the mesh topology."""
    fh_class_mock.get_mesh_topology.side_effect = FritzActionError(
        "Error 404: Device has no access to topology information."
    )

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.async_entity_ids("device_tracker") == []

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The topology is retried on every update, but hosts are never fetched
    fh_class_mock.get_hosts_attributes.assert_not_called()
    assert fh_class_mock.get_mesh_topology.call_count == 2
    assert hass.states.async_entity_ids("device_tracker") == []


@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_cleanup_keeps_clients_on_mesh_topology_error(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    fh_class_mock: type[FritzHosts],
) -> None:
    """Test a failing mesh topology fetch does not remove tracked clients."""
    fh_class_mock.get_hosts_attributes.return_value = [
        MOCK_HOST_PRINTER,
        MOCK_HOST_FRITZBOX,
    ]

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get("device_tracker.printer")
    assert hass.states.get("switch.printer_internet_access")

    fh_class_mock.get_mesh_topology.side_effect = FritzActionError(
        "Error 500: Device has no access to topology information."
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:00:11:22"), entry.entry_id
    )
    assert entity_registry.async_get("device_tracker.printer")
    assert entity_registry.async_get("switch.printer_internet_access")
    assert hass.states.get("switch.printer_internet_access")


async def test_old_discovery_does_not_self_reference_box(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test old discovery does not link the box as its own via device.

    The Hosts table lists the box's own LAN MAC (MOCK_HOST_FRITZBOX). Its MAC
    connection matches the router device, so tracking it would merge it into the
    router and resolve via_device_id to itself, which the device registry rejects.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_USER_DATA,
        options={CONF_OLD_DISCOVERY: True},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED

    router = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert router is not None
    assert router.via_device_id is None

    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert devices
    for device in devices:
        assert device.via_device_id != device.id


@pytest.mark.parametrize(
    (
        "is_meshed",
        "node_info",
        "expected_manufacturer",
        "expected_model",
        "expected_sw_version",
    ),
    [
        pytest.param(
            True,
            {
                "device_manufacturer": "AVM",
                "device_model": "FRITZ!Box 7490",
                "device_firmware_version": "113.07.29",
            },
            "AVM",
            "FRITZ!Box 7490",
            "7.29",
            id="meshed",
        ),
        pytest.param(
            True,
            {
                "device_manufacturer": "",
                "device_model": "",
                "device_firmware_version": "",
            },
            "FRITZ!",
            "FRITZ!Box Tracked device",
            None,
            id="meshed_without_infos",
        ),
        pytest.param(
            False,
            {
                "device_manufacturer": "AVM",
                "device_model": "FRITZ!Box 7490",
                "device_firmware_version": "113.07.29",
            },
            "FRITZ!",
            "FRITZ!Box Tracked device",
            None,
            id="not_meshed",
        ),
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_connected_device_registry_infos(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    fh_class_mock: type[FritzHosts],
    is_meshed: bool,
    node_info: dict[str, str],
    expected_manufacturer: str,
    expected_model: str,
    expected_sw_version: str | None,
) -> None:
    """Test only active mesh components provide their own device infos."""
    mesh_data = deepcopy(MOCK_MESH_DATA)
    mesh_data["nodes"][2].update({"is_meshed": is_meshed, **node_info})
    fh_class_mock.get_mesh_topology.return_value = mesh_data
    fh_class_mock.get_hosts_attributes.return_value = [
        MOCK_HOST_FRITZBOX,
        MOCK_HOST_REPEATER,
    ]

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    router = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert router
    repeater = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(MOCK_MESH_SLAVE_MAC)), entry.entry_id
    )
    assert repeater
    assert repeater.name == "fritz-repeater"
    assert repeater.manufacturer == expected_manufacturer
    assert repeater.model == expected_model
    assert repeater.sw_version == expected_sw_version
    assert repeater.via_device_id == router.id


@pytest.mark.usefixtures(
    "fc_class_mock", "fs_class_mock", "entity_registry_enabled_by_default"
)
async def test_meshed_device_added_at_runtime(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    fh_class_mock: type[FritzHosts],
) -> None:
    """Test a mesh component is added once it is listed in the hosts."""
    fh_class_mock.get_hosts_attributes.return_value = [MOCK_HOST_FRITZBOX]

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    repeater_connection = (
        dr.CONNECTION_NETWORK_MAC,
        dr.format_mac(MOCK_MESH_SLAVE_MAC),
    )
    assert (
        device_registry.async_get_device_by_connection(
            repeater_connection, entry.entry_id
        )
        is None
    )
    assert hass.states.get("device_tracker.fritz_repeater") is None

    fh_class_mock.get_hosts_attributes.return_value = [
        MOCK_HOST_FRITZBOX,
        MOCK_HOST_REPEATER,
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    repeater = device_registry.async_get_device_by_connection(
        repeater_connection, entry.entry_id
    )
    assert repeater
    assert repeater.manufacturer == "AVM"
    assert repeater.model == "FRITZ!Box 7490"
    assert repeater.sw_version == "7.29"
    assert (state := hass.states.get("device_tracker.fritz_repeater"))
    assert state.state == STATE_HOME


@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_meshed_device_firmware_update(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    fh_class_mock: type[FritzHosts],
) -> None:
    """Test the device registry is only updated when the firmware changed."""
    mesh_data = deepcopy(MOCK_MESH_DATA)
    fh_class_mock.get_mesh_topology.return_value = mesh_data
    fh_class_mock.get_hosts_attributes.return_value = [
        MOCK_HOST_FRITZBOX,
        MOCK_HOST_REPEATER,
    ]

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    repeater = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(MOCK_MESH_SLAVE_MAC)), entry.entry_id
    )
    assert repeater
    assert repeater.sw_version == "7.29"

    async def scan_with_firmware(firmware: str) -> None:
        """Run a scan with the repeater reporting the given firmware."""
        mesh_data["nodes"][2]["device_firmware_version"] = firmware
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    with patch.object(
        device_registry,
        "async_update_device",
        wraps=device_registry.async_update_device,
    ) as update_device:
        await scan_with_firmware("113.07.29")
        update_device.assert_not_called()

        await scan_with_firmware("113.07.60")
        update_device.assert_called_once_with(repeater.id, sw_version="7.60")

        # An unchanged version doesn't trigger another update
        await scan_with_firmware("113.07.60")
        # await scan_with_firmware("113.07.60")
        update_device.assert_called_once()

    updated_repeater = device_registry.async_get(repeater.id)
    assert updated_repeater
    assert updated_repeater.sw_version == "7.60"
