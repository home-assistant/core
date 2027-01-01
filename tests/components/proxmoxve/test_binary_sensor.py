"""Test the Proxmox VE binary sensor platform."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

from aioproxmox.exceptions import (
    ProxmoxAPIError,
    ProxmoxAuthError,
    ProxmoxConnectionError,
    ProxmoxResponseError,
    ProxmoxSSLError,
    ProxmoxTimeoutError,
)
from aioproxmox.model import PVEPermissions
from aioproxmox.model.pve import QemuAgentStatus, QemuConfig
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.proxmoxve.coordinator import (
    AGENT_PINGS_PER_NODE,
    AGENT_UPDATE_INTERVAL,
    STATUS_UPDATE_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
import homeassistant.helpers.entity_registry as er

from . import MERGED_PERMISSIONS, PVEVMUSER_PERMISSIONS, setup_integration


@pytest.fixture(autouse=True)
def enable_all_entities(entity_registry_enabled_by_default: None) -> None:
    """Make sure all entities are enabled."""


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.BINARY_SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)
        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


@pytest.mark.parametrize(
    ("exception"),
    [
        (ProxmoxAuthError("Invalid credentials")),
        (ProxmoxSSLError("SSL handshake failed")),
        (ProxmoxTimeoutError("Connection timed out")),
        (ProxmoxAPIError(404, "status_message", "cluster/resources")),
        (
            ProxmoxResponseError(
                200,
                "Attempt to decode JSON with unexpected mimetype: text/html",
                "cluster/resources",
            )
        ),
        (ProxmoxConnectionError("Connection error")),
    ],
    ids=[
        "auth_error",
        "ssl_error",
        "connect_timeout",
        "resource_exception",
        "response_error",
        "connection_error",
    ],
)
async def test_refresh_exceptions(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    exception: Exception,
) -> None:
    """Test entities go unavailable after coordinator refresh failures."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    mock_proxmox_client.cluster.resources.side_effect = exception

    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("binary_sensor.ct_nginx_status")
    assert state.state == STATE_UNAVAILABLE


async def test_binary_sensors_according_to_permissions(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that binary_sensors are created when allowed."""

    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.BINARY_SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    assert "binary_sensor.pve1_status" in {e.entity_id for e in entries}
    assert "binary_sensor.pve1_backup_status" in {e.entity_id for e in entries}


async def test_binary_sensors_absent_according_to_permissions(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that binary_sensors are not created when not allowed."""
    mock_proxmox_client.access.permissions.return_value = (
        PVEPermissions.from_api_response(PVEVMUSER_PERMISSIONS)
    )

    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.BINARY_SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    assert "binary_sensor.pve1_status" in {e.entity_id for e in entries}
    assert "binary_sensor.pve1_backup_status" not in {e.entity_id for e in entries}


VM_WEB_AGENT_ENTITY_ID = "binary_sensor.vm_web_guest_agent"
VM_DB_AGENT_ENTITY_ID = "binary_sensor.vm_db_guest_agent"


async def test_guest_agent_not_responding(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a running VM whose agent stops answering, as a hung guest does."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(VM_WEB_AGENT_ENTITY_ID).state == STATE_ON
    # A stopped VM with an agent has the sensor, without a state
    assert hass.states.get(VM_DB_AGENT_ENTITY_ID).state == STATE_UNAVAILABLE

    ping = mock_proxmox_client._qemu_mocks[100].agent.ping
    ping.return_value = QemuAgentStatus.NOT_RUNNING
    freezer.tick(AGENT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_WEB_AGENT_ENTITY_ID).state == STATE_OFF


async def test_guest_agent_configured_later(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensor is added once the agent of a VM gets configured."""
    # No agents at all, so no entity listens for the pings
    for vm in mock_proxmox_client._qemu_mocks.values():
        vm.agent.ping.return_value = QemuAgentStatus.NOT_CONFIGURED
    ping = mock_proxmox_client._qemu_mocks[100].agent.ping
    await setup_integration(hass, mock_config_entry)
    assert entity_registry.async_get(VM_WEB_AGENT_ENTITY_ID) is None
    assert entity_registry.async_get(VM_DB_AGENT_ENTITY_ID) is None

    ping.return_value = QemuAgentStatus.RESPONDING
    freezer.tick(AGENT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_WEB_AGENT_ENTITY_ID).state == STATE_ON


async def test_guest_agent_deconfigured(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensor is removed when the agent is deconfigured, and comes back."""
    await setup_integration(hass, mock_config_entry)
    assert entity_registry.async_get(VM_WEB_AGENT_ENTITY_ID)

    ping = mock_proxmox_client._qemu_mocks[100].agent.ping
    ping.return_value = QemuAgentStatus.NOT_CONFIGURED
    freezer.tick(AGENT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get(VM_WEB_AGENT_ENTITY_ID) is None
    assert hass.states.get(VM_WEB_AGENT_ENTITY_ID) is None

    ping.return_value = QemuAgentStatus.RESPONDING
    freezer.tick(AGENT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_WEB_AGENT_ENTITY_ID).state == STATE_ON


async def test_guest_agent_deconfigured_while_unloaded(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the sensor is removed when the agent was deconfigured before a reload."""
    await setup_integration(hass, mock_config_entry)
    assert entity_registry.async_get(VM_WEB_AGENT_ENTITY_ID)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    ping = mock_proxmox_client._qemu_mocks[100].agent.ping
    ping.return_value = QemuAgentStatus.NOT_CONFIGURED
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(VM_WEB_AGENT_ENTITY_ID) is None


@pytest.mark.parametrize(
    ("exception", "failed_log", "recovered_log"),
    [
        (
            ProxmoxAPIError(500, "Internal error", "nodes/pve1/qemu/100/agent/ping"),
            "Failed to ping the guest agent of VM 100",
            "Pinging the guest agent of VM 100 works again",
        ),
        (
            ProxmoxConnectionError("Connection error"),
            "proxmoxve_agent is unavailable",
            "Fetching proxmoxve_agent data recovered",
        ),
    ],
    ids=["api_error", "connection_error"],
)
async def test_guest_agent_ping_fails(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    exception: Exception,
    failed_log: str,
    recovered_log: str,
) -> None:
    """Test a failing ping makes the sensor unavailable, not off, until it works.

    The failure and the recovery are logged once.
    """
    await setup_integration(hass, mock_config_entry)

    ping = mock_proxmox_client._qemu_mocks[100].agent.ping
    ping.side_effect = exception
    freezer.tick(AGENT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(AGENT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_WEB_AGENT_ENTITY_ID).state == STATE_UNAVAILABLE
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert caplog.text.count(failed_log) == 1

    ping.side_effect = None
    freezer.tick(AGENT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(AGENT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_WEB_AGENT_ENTITY_ID).state == STATE_ON
    assert caplog.text.count(recovered_log) == 1


async def test_guest_agent_ping_fails_on_setup(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test failing pings do not fail the setup, and the sensor follows later."""
    ping = mock_proxmox_client._qemu_mocks[100].agent.ping
    ping.side_effect = ProxmoxConnectionError("Connection error")
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(VM_WEB_AGENT_ENTITY_ID) is None

    ping.side_effect = None
    freezer.tick(AGENT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_WEB_AGENT_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize(
    "privilege",
    ["VM.GuestAgent.Audit", "VM.GuestAgent.Unrestricted"],
)
async def test_guest_agent_permission(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    privilege: str,
) -> None:
    """Test each privilege that grants the ping."""
    without_agent = {
        path: {
            priv: value
            for priv, value in privs.items()
            if not priv.startswith("VM.GuestAgent.")
        }
        for path, privs in MERGED_PERMISSIONS.items()
    }
    without_agent["/vms/100"] = {**without_agent["/vms"], privilege: 1}
    mock_proxmox_client.access.permissions.return_value = (
        PVEPermissions.from_api_response(without_agent)
    )
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(VM_WEB_AGENT_ENTITY_ID).state == STATE_ON
    # Without the privilege the agent is not pinged
    mock_proxmox_client._qemu_mocks[101].agent.ping.assert_not_called()
    assert hass.states.get(VM_DB_AGENT_ENTITY_ID) is None


async def test_guest_agent_vm_gone_during_ping(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a VM that disappears while its agent is pinged gets no sensor yet."""
    ping = mock_proxmox_client._qemu_mocks[100].agent.ping
    ping.return_value = QemuAgentStatus.NOT_CONFIGURED
    await setup_integration(hass, mock_config_entry)
    agent_coordinator = mock_config_entry.runtime_data.agent

    async def _vm_deleted_meanwhile() -> QemuAgentStatus:
        mock_config_entry.runtime_data.status.guest_nodes.pop(100)
        return QemuAgentStatus.RESPONDING

    ping.side_effect = _vm_deleted_meanwhile
    # A status refresh at the same time would find the VM again
    mock_proxmox_client.cluster.resources.side_effect = ProxmoxConnectionError("down")
    freezer.tick(AGENT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get(VM_WEB_AGENT_ENTITY_ID) is None
    assert 100 not in agent_coordinator.known_agents


async def test_guest_agent_pings_limited_per_node(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test silent agents do not take every API worker of a node at once."""
    node = mock_proxmox_client._node_mock
    vm = node.qemu_all.return_value[0]
    cluster_vm = mock_proxmox_client.cluster_resources.qemu[0]
    vmids = range(500, 505)
    node.qemu_all.return_value = [replace(vm, vmid=vmid) for vmid in vmids]
    mock_proxmox_client.cluster_resources.resources = [
        *mock_proxmox_client.cluster_resources.resources,
        *(replace(cluster_vm, id=f"qemu/{vmid}", vmid=vmid) for vmid in vmids),
    ]
    in_flight = 0
    most_in_flight = 0

    async def _silent_agent() -> QemuAgentStatus:
        nonlocal in_flight, most_in_flight
        in_flight += 1
        most_in_flight = max(most_in_flight, in_flight)
        for _ in range(5):
            await asyncio.sleep(0)
        in_flight -= 1
        return QemuAgentStatus.NOT_RUNNING

    for vmid in vmids:
        guest = mock_proxmox_client._qemu_mocks[vmid] = MagicMock()
        guest.agent.ping = _silent_agent
        guest.config = AsyncMock(return_value=QemuConfig())
    await setup_integration(hass, mock_config_entry)

    assert most_in_flight == AGENT_PINGS_PER_NODE
