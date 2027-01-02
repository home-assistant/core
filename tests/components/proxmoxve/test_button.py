"""Tests for the ProxmoxVE button platform."""

import re
from unittest.mock import MagicMock, patch

from aioproxmox.exceptions import (
    ProxmoxAPIError,
    ProxmoxAuthError,
    ProxmoxConnectionError,
    ProxmoxResponseError,
    ProxmoxSSLError,
    ProxmoxTimeoutError,
)
from aioproxmox.model import PVEPermissions
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import ButtonService
from homeassistant.components.proxmoxve.coordinator import STATUS_UPDATE_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import (
    AUDIT_PERMISSIONS,
    AUDITOR_PRIVILEGES,
    MERGED_PERMISSIONS,
    change_permissions,
    setup_integration,
)

BUTTON_DOMAIN = "button"


@pytest.fixture(autouse=True)
def enable_all_entities(entity_registry_enabled_by_default: None) -> None:
    """Enable all entities for button tests."""


async def test_all_button_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Snapshot test for all ProxmoxVE button entities."""
    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.BUTTON],
    ):
        await setup_integration(hass, mock_config_entry)
        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


@pytest.mark.parametrize(
    ("entity_id", "command"),
    [
        ("button.pve1_restart", "reboot"),
        ("button.pve1_shut_down", "shutdown"),
    ],
)
async def test_node_buttons(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    command: str,
) -> None:
    """Test pressing a ProxmoxVE node action button triggers the correct API call."""
    await setup_integration(hass, mock_config_entry)

    method_mock = getattr(mock_proxmox_client._node_mock, command)
    pre_calls = len(method_mock.mock_calls)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(method_mock.mock_calls) == pre_calls + 1
    method_mock.assert_called_with()


@pytest.mark.parametrize(
    ("entity_id", "attr"),
    [
        ("button.pve1_start_all", "startall"),
        ("button.pve1_stop_all", "stopall"),
        ("button.pve1_suspend_all", "suspendall"),
    ],
)
async def test_node_all_actions_buttons(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    attr: str,
) -> None:
    """Test ProxmoxVE node start/stop all button API call."""
    await setup_integration(hass, mock_config_entry)

    method_mock = getattr(mock_proxmox_client._node_mock, attr)
    pre_calls = len(method_mock.mock_calls)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(method_mock.mock_calls) == pre_calls + 1


@pytest.mark.parametrize(
    ("entity_id", "vmid", "action"),
    [
        ("button.vm_web_start", 100, "start"),
        ("button.vm_web_stop", 100, "stop"),
        ("button.vm_web_restart", 100, "reboot"),
        ("button.vm_web_suspend", 100, "suspend"),
        ("button.vm_web_reset", 100, "reset"),
        ("button.vm_web_shut_down", 100, "shutdown"),
    ],
)
async def test_vm_buttons(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    vmid: int,
    action: str,
) -> None:
    """Test pressing a ProxmoxVE VM action button triggers the correct API call."""
    await setup_integration(hass, mock_config_entry)

    mock_proxmox_client._node_mock.qemu(vmid)
    method_mock = getattr(mock_proxmox_client._qemu_mocks[vmid].status, action)
    pre_calls = len(method_mock.mock_calls)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(method_mock.mock_calls) == pre_calls + 1


@pytest.mark.parametrize(
    ("entity_id", "vmid", "guest_resource"),
    [
        pytest.param("button.vm_web_create_snapshot", 100, "qemu", id="vm"),
        pytest.param("button.ct_nginx_create_snapshot", 200, "lxc", id="container"),
    ],
)
async def test_snapshot_button(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    vmid: int,
    guest_resource: str,
) -> None:
    """Test a ProxmoxVE snapshot button triggers the correct API call."""
    await setup_integration(hass, mock_config_entry)

    node = mock_proxmox_client.nodes("pve1")
    method_mock = getattr(node, guest_resource)(vmid).status.snapshot
    pre_calls = len(method_mock.mock_calls)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(method_mock.mock_calls) == pre_calls + 1

    # Proxmox validates the name as a `pve-configid` of at most 40 characters:
    # two or more, starting with a letter, then only [A-Za-z0-9_-]
    snapname = method_mock.call_args.kwargs["snap_name"]
    assert len(snapname) <= 40
    assert re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]+", snapname)
    assert method_mock.call_args.kwargs.get("snap_state", False) is False


@pytest.mark.parametrize(
    ("entity_id", "vmid", "action"),
    [
        ("button.ct_nginx_start", 200, "start"),
        ("button.ct_nginx_stop", 200, "stop"),
        ("button.ct_nginx_restart", 200, "reboot"),
        ("button.ct_nginx_shut_down", 200, "shutdown"),
    ],
)
async def test_container_buttons(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    vmid: int,
    action: str,
) -> None:
    """Test ProxmoxVE container action button API call."""
    await setup_integration(hass, mock_config_entry)

    mock_proxmox_client._node_mock.lxc(vmid)
    method_mock = getattr(mock_proxmox_client._lxc_mocks[vmid].status, action)
    pre_calls = len(method_mock.mock_calls)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(method_mock.mock_calls) == pre_calls + 1


@pytest.mark.parametrize(
    ("entity_id", "command", "exception"),
    [
        ("button.pve1_restart", "reboot", ProxmoxAuthError("auth failed")),
        (
            "button.pve1_restart",
            "reboot",
            ProxmoxSSLError("ssl error"),
        ),
        ("button.pve1_restart", "reboot", ProxmoxTimeoutError("timeout")),
        (
            "button.pve1_shut_down",
            "shutdown",
            ProxmoxAPIError(500, "error", "nodes/pve1/status"),
        ),
        (
            "button.pve1_shut_down",
            "shutdown",
            ProxmoxResponseError(200, "unexpected mimetype", "nodes/pve1/status"),
        ),
        (
            "button.pve1_shut_down",
            "shutdown",
            ProxmoxConnectionError("connection refused"),
        ),
    ],
)
async def test_node_buttons_exceptions(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    command: str,
    exception: Exception,
) -> None:
    """Test that ProxmoxVE node button errors are raised as HomeAssistantError."""
    await setup_integration(hass, mock_config_entry)

    getattr(mock_proxmox_client._node_mock, command).side_effect = exception

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("entity_id", "vmid", "action", "exception"),
    [
        (
            "button.vm_web_start",
            100,
            "start",
            ProxmoxAuthError("auth failed"),
        ),
        (
            "button.vm_web_start",
            100,
            "start",
            ProxmoxSSLError("ssl error"),
        ),
        (
            "button.vm_web_suspend",
            100,
            "suspend",
            ProxmoxTimeoutError("timeout"),
        ),
        (
            "button.vm_web_reset",
            100,
            "reset",
            ProxmoxAPIError(500, "error", "nodes/pve1"),
        ),
    ],
)
async def test_vm_buttons_exceptions(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    vmid: int,
    action: str,
    exception: Exception,
) -> None:
    """Test that ProxmoxVE VM button errors are raised as HomeAssistantError."""
    await setup_integration(hass, mock_config_entry)

    mock_proxmox_client._node_mock.qemu(vmid)
    getattr(
        mock_proxmox_client._qemu_mocks[vmid].status, action
    ).side_effect = exception

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("entity_id", "vmid", "action", "exception"),
    [
        (
            "button.ct_nginx_start",
            200,
            "start",
            ProxmoxAuthError("auth failed"),
        ),
        (
            "button.ct_nginx_start",
            200,
            "start",
            ProxmoxSSLError("ssl error"),
        ),
        (
            "button.ct_nginx_restart",
            200,
            "reboot",
            ProxmoxTimeoutError("timeout"),
        ),
        (
            "button.ct_nginx_stop",
            200,
            "stop",
            ProxmoxAPIError(500, "error", "nodes/pve1"),
        ),
    ],
)
async def test_container_buttons_exceptions(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    vmid: int,
    action: str,
    exception: Exception,
) -> None:
    """Test that ProxmoxVE container button errors are raised as HomeAssistantError."""
    await setup_integration(hass, mock_config_entry)

    mock_proxmox_client._node_mock.lxc(vmid)
    getattr(mock_proxmox_client._lxc_mocks[vmid].status, action).side_effect = exception

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


async def test_buttons_only_allowed_buttons(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that ProxmoxVE button is not generated when not allowed."""
    mock_proxmox_client.access.permissions.return_value = (
        PVEPermissions.from_api_response(AUDIT_PERMISSIONS)
    )

    await setup_integration(hass, mock_config_entry)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    assert all(not entry.entity_id.startswith("button.") for entry in entries)


@pytest.mark.parametrize(
    ("privileges_on_root", "privileges_on_vms", "expected"),
    [
        # Power management on the guests only is not enough without a list
        ({}, {"VM.PowerMgmt": 1, "VM.Config.Disk": 1}, set()),
        ({"VM.PowerMgmt": 1}, {}, {"start_all", "stop_all"}),
        (
            {"VM.PowerMgmt": 1, "VM.Config.Disk": 1},
            {},
            {"start_all", "stop_all", "suspend_all"},
        ),
    ],
)
async def test_node_all_guests_buttons_need_privileges_on_root(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    privileges_on_root: dict[str, int],
    privileges_on_vms: dict[str, int],
    expected: set[str],
) -> None:
    """Test the buttons for all guests of a node follow the check on /."""
    mock_proxmox_client.access.permissions.return_value = (
        PVEPermissions.from_api_response(
            {
                **AUDIT_PERMISSIONS,
                "/": {**AUDITOR_PRIVILEGES, **privileges_on_root},
                "/vms": {**AUDITOR_PRIVILEGES, **privileges_on_vms},
            }
        )
    )

    await setup_integration(hass, mock_config_entry)

    assert {
        key
        for key in ("start_all", "stop_all", "suspend_all")
        if entity_registry.async_get(f"button.pve1_{key}")
    } == expected


@pytest.mark.parametrize(
    ("privileges", "expected"),
    [
        ({"VM.PowerMgmt": 1}, {"pause"}),
        # The hibernate button is named Suspend
        ({"VM.PowerMgmt": 1, "VM.Config.Disk": 1}, {"pause", "suspend"}),
    ],
)
async def test_hibernate_button_needs_disk_privilege(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    privileges: dict[str, int],
    expected: set[str],
) -> None:
    """Test suspending a VM to disk also needs VM.Config.Disk."""
    mock_proxmox_client.access.permissions.return_value = (
        PVEPermissions.from_api_response(
            {**AUDIT_PERMISSIONS, "/vms": {**AUDITOR_PRIVILEGES, **privileges}}
        )
    )

    await setup_integration(hass, mock_config_entry)

    assert {
        key
        for key in ("pause", "suspend")
        if entity_registry.async_get(f"button.vm_web_{key}")
    } == expected


async def test_buttons_added_when_permissions_grow(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test granted permissions reload the entry, adding what they allow."""
    mock_proxmox_client.access.permissions.return_value = (
        PVEPermissions.from_api_response(AUDIT_PERMISSIONS)
    )
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("button.vm_web_start") is None

    change_permissions(mock_proxmox_client, MERGED_PERMISSIONS)
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    # The timed coordinator refresh runs as a background task.
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_proxmox_client.connect.await_count == 2
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("button.vm_web_start").state == STATE_UNKNOWN


async def test_buttons_unavailable_when_permissions_shrink(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a revoked permission leaves its button unavailable, not removed."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("button.vm_web_start").state == STATE_UNKNOWN

    change_permissions(mock_proxmox_client, AUDIT_PERMISSIONS)
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_proxmox_client.connect.await_count == 2
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("button.vm_web_start").state == STATE_UNAVAILABLE
    assert entity_registry.async_get("button.vm_web_start") is not None


async def test_button_customisation_survives_revoke_and_grant(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a button granted again comes back under the entity ID the user gave it."""
    await setup_integration(hass, mock_config_entry)
    entity_registry.async_update_entity(
        "button.vm_web_start", new_entity_id="button.web_server_power_on"
    )
    await hass.async_block_till_done()

    for permissions in (AUDIT_PERMISSIONS, MERGED_PERMISSIONS):
        change_permissions(mock_proxmox_client, permissions)
        freezer.tick(STATUS_UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_proxmox_client.connect.await_count == 3
    assert hass.states.get("button.web_server_power_on").state == STATE_UNKNOWN
    assert hass.states.get("button.vm_web_start") is None
