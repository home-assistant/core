"""Tests for FRITZ!Box profile select platform."""

from copy import deepcopy
from typing import Any
from unittest.mock import MagicMock, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from fritzconnection.core.exceptions import FritzActionError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from requests.exceptions import Timeout as RequestsTimeout
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fritz.const import DOMAIN, SCAN_INTERVAL
from homeassistant.components.fritz.profile import (
    FritzProfileBlockedError,
    FritzProfileUnsupportedError,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_SSL,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.entity_registry import EntityRegistry, RegistryEntryDisabler

from .const import (
    MOCK_HOST_FRITZBOX,
    MOCK_HOST_PRINTER,
    MOCK_HOST_SERVER,
    MOCK_MESH_DATA,
    MOCK_NEW_DEVICE_NODE,
    MOCK_PROFILE_DATA,
    MOCK_USER_DATA,
)

PRINTER_SELECT_ENTITY_ID = "select.printer_internet_profile"


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_select_setup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test setup and snapshot of profile select entities."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    printer_device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:00:11:22"), entry.entry_id
    )
    assert printer_device is not None


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_select_option_updates_profile_optimistically(
    hass: HomeAssistant,
    profile_client_mock: MagicMock,
) -> None:
    """Test selecting a profile calls the API and updates state optimistically."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: PRINTER_SELECT_ENTITY_ID,
            SelectServiceArgument.OPTION: "standard",
        },
        blocking=True,
    )

    profile_client_mock.return_value.async_set_device_profile.assert_awaited_once_with(
        "landevice1", "filtprof1"
    )
    # Optimistic update reflects new state immediately without a full refresh
    assert profile_client_mock.return_value.async_load_device_profiles.await_count == 1
    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "standard"


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_select_unknown_option(
    hass: HomeAssistant,
    profile_client_mock: MagicMock,
) -> None:
    """Test selecting an unknown option raises ServiceValidationError."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: PRINTER_SELECT_ENTITY_ID,
                SelectServiceArgument.OPTION: "NonExistentProfile",
            },
            blocking=True,
        )

    profile_client_mock.return_value.async_set_device_profile.assert_not_awaited()


@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_select_guest_wlan_device_switching(
    hass: HomeAssistant,
    fh_class_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
    profile_client_mock: MagicMock,
) -> None:
    """Test guest devices offer Gast + Unrestricted + customs and can switch profiles."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "unrestricted"
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "standard",
        "unrestricted",
    ]

    # Before REST refresh catches up, TR-064 guest status reconciles filtprof1 -> guest
    stale_default_guest = deepcopy(MOCK_PROFILE_DATA)
    stale_default_guest["mac_to_profile"]["aa:bb:cc:00:11:22"] = "filtprof1"
    profile_client_mock.return_value.async_load_device_profiles.side_effect = None
    profile_client_mock.return_value.async_load_device_profiles.return_value = (
        stale_default_guest
    )
    guest_printer = {**MOCK_HOST_PRINTER, "X_AVM-DE_Guest": True}
    fh_class_mock.get_hosts_attributes.return_value = [
        guest_printer,
        MOCK_HOST_FRITZBOX,
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "guest"

    # Move printer onto guest WLAN with no per-device profile override
    guest_data = deepcopy(MOCK_PROFILE_DATA)
    guest_data["mac_to_profile"].pop("aa:bb:cc:00:11:22")
    guest_data["guest_macs"] = {"aa:bb:cc:00:11:22"}
    profile_client_mock.return_value.async_load_device_profiles.side_effect = None
    profile_client_mock.return_value.async_load_device_profiles.return_value = (
        guest_data
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "guest"
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "guest",
        "unrestricted",
    ]

    # Guest device can switch to unrestricted (standard is excluded)
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: PRINTER_SELECT_ENTITY_ID,
            SelectServiceArgument.OPTION: "unrestricted",
        },
        blocking=True,
    )
    profile_client_mock.return_value.async_set_device_profile.assert_awaited_once_with(
        "landevice1", "filtprof3"
    )
    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "unrestricted"


@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_select_offline_device_without_ip_still_created(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    fh_class_mock: MagicMock,
) -> None:
    """Test offline devices without an IPv4 address still get a profile select."""
    offline_printer = {**MOCK_HOST_PRINTER, "Active": False, "IPAddress": ""}
    fh_class_mock.get_hosts_attributes.return_value = [
        offline_printer,
        MOCK_HOST_FRITZBOX,
    ]

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get(PRINTER_SELECT_ENTITY_ID) is not None
    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "unrestricted"


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_select_missing_landevice_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    profile_client_mock: MagicMock,
) -> None:
    """Test device without landevice UID is unavailable until mapped."""
    data = deepcopy(MOCK_PROFILE_DATA)
    data["mac_to_landevice"] = {}
    profile_client_mock.return_value.async_load_device_profiles.side_effect = None
    profile_client_mock.return_value.async_load_device_profiles.return_value = data

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    profile_client_mock.return_value.async_load_device_profiles.return_value = deepcopy(
        MOCK_PROFILE_DATA
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "unrestricted"


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_select_missing_profile_assignment_unknown(
    hass: HomeAssistant,
    profile_client_mock: MagicMock,
) -> None:
    """Test available device without a profile assignment reports unknown."""
    data = deepcopy(MOCK_PROFILE_DATA)
    data["mac_to_profile"].pop("aa:bb:cc:00:11:22")
    profile_client_mock.return_value.async_load_device_profiles.side_effect = None
    profile_client_mock.return_value.async_load_device_profiles.return_value = data

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "standard",
        "unrestricted",
    ]


@pytest.mark.parametrize(
    ("error", "expected_key"),
    [
        pytest.param(
            aiohttp.ClientError("Connection lost"),
            "error_set_device_profile",
            id="connection_error",
        ),
        pytest.param(
            PermissionError("2FA required"),
            "error_set_device_profile_auth",
            id="write_only_2fa",
        ),
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_select_write_error_raises_and_keeps_reads_active(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    profile_client_mock: MagicMock,
    error: Exception,
    expected_key: str,
) -> None:
    """Test write errors raise translated HomeAssistantError without disabling reads."""
    profile_client_mock.return_value.async_set_device_profile.side_effect = error

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: PRINTER_SELECT_ENTITY_ID,
                SelectServiceArgument.OPTION: "standard",
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == expected_key

    # Cached state remains available and reads continue polling
    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "unrestricted"
    assert (
        issue_registry.async_get_issue(DOMAIN, f"profile_auth_failed_{entry.entry_id}")
        is None
    )

    initial_calls = (
        profile_client_mock.return_value.async_load_device_profiles.await_count
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        profile_client_mock.return_value.async_load_device_profiles.await_count
        == initial_calls + 1
    )


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(aiohttp.ClientError("Connection error"), id="connection_error"),
        pytest.param(
            FritzProfileBlockedError(15, "https://fritz.box"), id="initial_block_time"
        ),
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_select_profile_fetch_failure_logs_once_and_recovers(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    profile_client_mock: MagicMock,
    error: Exception,
) -> None:
    """Test transient profile fetch failures log once, degrade gracefully, and recover."""
    profile_client_mock.return_value.async_load_device_profiles.side_effect = error

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == []
    assert (
        issue_registry.async_get_issue(DOMAIN, f"profile_auth_failed_{entry.entry_id}")
        is None
    )
    assert (
        sum(
            1
            for rec in caplog.records
            if rec.levelname == "ERROR"
            and "Error while updating access profiles from the FRITZ!Box" in rec.message
        )
        == 1
    )

    # Second failed refresh should not emit another ERROR
    caplog.clear()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not any(
        rec.levelname == "ERROR"
        and "Error while updating access profiles from the FRITZ!Box" in rec.message
        for rec in caplog.records
    )

    # Recovery populates options and logs recovery
    profile_client_mock.return_value.async_load_device_profiles.side_effect = None
    profile_client_mock.return_value.async_load_device_profiles.return_value = deepcopy(
        MOCK_PROFILE_DATA
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "unrestricted"
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "standard",
        "unrestricted",
    ]
    assert "recovered" in caplog.text


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_select_unsupported_rest_api_skipped(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    entity_registry: EntityRegistry,
    freezer: FrozenDateTimeFactory,
    profile_client_mock: MagicMock,
) -> None:
    """Test unsupported FRITZ!OS stops polling and creates no select entities."""
    profile_client_mock.return_value.async_load_device_profiles.side_effect = (
        FritzProfileUnsupportedError("HTTP 404")
    )

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert (
        entity_registry.entities.get_entries_for_config_entry_id(entry.entry_id) == []
    )
    assert not any(
        rec.levelname == "WARNING" and "access profiles" in rec.message
        for rec in caplog.records
    )
    assert profile_client_mock.return_value.async_load_device_profiles.await_count == 1

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert profile_client_mock.return_value.async_load_device_profiles.await_count == 1


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_select_auth_error_creates_repair_issue_and_stops_polling(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    profile_client_mock: MagicMock,
) -> None:
    """Test REST auth failure creates repair issue, stops polling, and clears on unload."""
    profile_client_mock.return_value.async_load_device_profiles.side_effect = (
        PermissionError("Authentication failed")
    )

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    issue = issue_registry.async_get_issue(
        DOMAIN, f"profile_auth_failed_{entry.entry_id}"
    )
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.ERROR
    assert profile_client_mock.return_value.async_load_device_profiles.await_count == 1

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert profile_client_mock.return_value.async_load_device_profiles.await_count == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (
        issue_registry.async_get_issue(DOMAIN, f"profile_auth_failed_{entry.entry_id}")
        is None
    )
    profile_client_mock.return_value.async_close.assert_awaited_once()


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_select_skips_rest_polling_when_no_select_entities_active(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    freezer: FrozenDateTimeFactory,
    profile_client_mock: MagicMock,
) -> None:
    """Test non-select setups do not poll REST and disabled selects stop polling."""
    other_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    other_entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.DEVICE_TRACKER]):
        assert await hass.config_entries.async_setup(other_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    profile_client_mock.return_value.async_load_device_profiles.assert_not_awaited()
    assert await hass.config_entries.async_unload(other_entry.entry_id)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert profile_client_mock.return_value.async_load_device_profiles.await_count == 1

    # Disabling the select entity unregisters it so subsequent polls skip REST calls
    entity_registry.async_update_entity(
        PRINTER_SELECT_ENTITY_ID, disabled_by=RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert profile_client_mock.return_value.async_load_device_profiles.await_count == 1


@pytest.mark.parametrize("use_ssl", [False, True])
@pytest.mark.usefixtures("fh_class_mock", "fs_class_mock")
async def test_select_resolves_custom_https_port_via_tr064(
    hass: HomeAssistant,
    fc_data: dict[str, dict[str, Any]],
    fc_class_mock: MagicMock,
    profile_client_mock: MagicMock,
    use_ssl: bool,
) -> None:
    """Test HTTPS web UI port is always resolved via TR-064 regardless of CONF_SSL."""
    fc_data["X_AVM-DE_RemoteAccess1"] = {"GetInfo": {"NewPort": "43118"}}
    fc_class_mock.return_value.override_services(fc_data)

    entry = MockConfigEntry(domain=DOMAIN, data={**MOCK_USER_DATA, CONF_SSL: use_ssl})
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert profile_client_mock.call_args.kwargs["port"] == 43118


@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_select_mesh_slave_skipped(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    fh_class_mock: MagicMock,
    profile_client_mock: MagicMock,
) -> None:
    """Test no select entities or profile polls run on a Mesh Slave."""
    fh_class_mock.get_mesh_topology.side_effect = FritzActionError("slave")

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        entity_registry.entities.get_entries_for_config_entry_id(entry.entry_id) == []
    )
    profile_client_mock.return_value.async_load_device_profiles.assert_not_awaited()


@pytest.mark.usefixtures("fh_class_mock", "fs_class_mock")
async def test_select_without_host_filter_service_skipped(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    fc_data: dict[str, dict[str, Any]],
    fc_class_mock: MagicMock,
    profile_client_mock: MagicMock,
) -> None:
    """Test no select entities or profile polls run without X_AVM-DE_HostFilter1."""
    fc_data.pop("X_AVM-DE_HostFilter1")
    fc_class_mock.return_value.override_services(fc_data)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        entity_registry.entities.get_entries_for_config_entry_id(entry.entry_id) == []
    )
    profile_client_mock.return_value.async_load_device_profiles.assert_not_awaited()


@pytest.mark.usefixtures("fh_class_mock", "fs_class_mock")
async def test_select_https_port_lookup_timeout_falls_back_to_443(
    hass: HomeAssistant,
    fc_data: dict[str, dict[str, Any]],
    fc_class_mock: MagicMock,
    profile_client_mock: MagicMock,
) -> None:
    """Test a requests Timeout during RemoteAccess GetInfo falls back to port 443."""
    fc_data["X_AVM-DE_RemoteAccess1"] = {"GetInfo": RequestsTimeout("TR-064 timed out")}
    fc_class_mock.return_value.override_services(fc_data)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert profile_client_mock.call_args.kwargs["port"] == 443


@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_select_recovers_after_transient_topology_error(
    hass: HomeAssistant,
    fh_class_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
    profile_client_mock: MagicMock,
) -> None:
    """Test transient topology error setting SLAVE role does not stop profile polling."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "unrestricted"

    # Transient topology failure temporarily marks mesh_role as SLAVE
    fh_class_mock.get_mesh_topology.side_effect = FritzActionError("transient")
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Topology recovers -> main coordinator restores MASTER role, then profile poll resumes
    fh_class_mock.get_mesh_topology.side_effect = None
    fh_class_mock.get_mesh_topology.return_value = deepcopy(MOCK_MESH_DATA)
    calls_before = (
        profile_client_mock.return_value.async_load_device_profiles.await_count
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        profile_client_mock.return_value.async_load_device_profiles.await_count
        >= calls_before + 1
    )
    state = hass.states.get(PRINTER_SELECT_ENTITY_ID)
    assert state is not None
    assert state.state == "unrestricted"


@pytest.mark.usefixtures("fs_class_mock")
async def test_select_multi_router_independent_entities(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    fc_data: dict[str, dict[str, Any]],
    fc_class_mock: MagicMock,
    fh_class_mock: MagicMock,
) -> None:
    """Test two independent FRITZ!Boxes tracking the same MAC both get selects."""
    entry1 = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry1.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry1.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    fc_data2 = deepcopy(fc_data)
    fc_data2["DeviceInfo1"]["GetInfo"]["NewSerialNumber"] = "1CED6F123499"
    fc_class_mock.return_value.override_services(fc_data2)

    mesh_data2: dict[str, Any] = deepcopy(MOCK_MESH_DATA)
    mesh_data2["nodes"][0]["device_mac_address"] = "1C:ED:6F:12:34:99"
    for interface in mesh_data2["nodes"][0]["node_interfaces"]:
        if interface["mac_address"] == "1C:ED:6F:12:34:11":
            interface["mac_address"] = "1C:ED:6F:12:34:99"
    fh_class_mock.get_mesh_topology.return_value = mesh_data2
    fh_class_mock.get_hosts_attributes.return_value = [
        MOCK_HOST_PRINTER,
        {**MOCK_HOST_FRITZBOX, "MACAddress": "1C:ED:6F:12:34:99"},
    ]

    entry2 = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_USER_DATA, CONF_HOST: "192.168.179.1"},
    )
    entry2.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry2.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    entries1 = entity_registry.entities.get_entries_for_config_entry_id(entry1.entry_id)
    entries2 = entity_registry.entities.get_entries_for_config_entry_id(entry2.entry_id)
    assert len(entries1) == 1
    assert len(entries2) == 1
    assert entries1[0].unique_id == "AA:BB:CC:00:11:22_1CED6F123411_internet_profile"
    assert entries2[0].unique_id == "AA:BB:CC:00:11:22_1CED6F123499_internet_profile"


@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_select_dynamic_device_addition_and_cleanup(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    fh_class_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test select entities keep main coordinator polling for additions and cleanup."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get(PRINTER_SELECT_ENTITY_ID) is not None
    assert entity_registry.async_get("select.server_internet_profile") is None

    mesh_with_server: dict[str, Any] = deepcopy(MOCK_MESH_DATA)
    mesh_with_server["nodes"].append(MOCK_NEW_DEVICE_NODE)
    fh_class_mock.get_mesh_topology.return_value = mesh_with_server
    fh_class_mock.get_hosts_attributes.return_value = [
        MOCK_HOST_PRINTER,
        MOCK_HOST_FRITZBOX,
        MOCK_HOST_SERVER,
    ]

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    server_state = hass.states.get("select.server_internet_profile")
    assert server_state is not None
    assert server_state.state == "standard"

    fh_class_mock.get_hosts_attributes.return_value = [
        MOCK_HOST_FRITZBOX,
        MOCK_HOST_SERVER,
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get(PRINTER_SELECT_ENTITY_ID) is None
    assert entity_registry.async_get("select.server_internet_profile") is not None
