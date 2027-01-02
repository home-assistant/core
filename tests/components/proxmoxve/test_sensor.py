"""Tests for the Proxmox VE sensor platform."""

from dataclasses import replace
from unittest.mock import MagicMock, patch

from aioproxmox.exceptions import (
    ProxmoxAPIError,
    ProxmoxAuthError,
    ProxmoxConnectionError,
    ProxmoxError,
)
from aioproxmox.model import PVEPermissions
from aioproxmox.model.pve import (
    NodeRRDData,
    NodeRRDRow,
    NodeStorageResource,
    NodeStorageResources,
    OperationalStatus,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_array_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.proxmoxve.coordinator import STATUS_UPDATE_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import PVEVMUSER_PERMISSIONS, setup_integration


@pytest.fixture(autouse=True)
def enable_all_entities(entity_registry_enabled_by_default: None) -> None:
    """Make sure all entities are enabled."""


async def _setup_with_network_rate(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Set up and run the first refresh after the rate sensors are added."""
    await setup_integration(hass, config_entry)
    async_fire_time_changed(hass, dt_util.utcnow() + STATUS_UPDATE_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.freeze_time("2026-05-03T12:00:00+00:00")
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
        [Platform.SENSOR],
    ):
        await _setup_with_network_rate(hass, mock_config_entry)
        await snapshot_platform(
            hass,
            entity_registry,
            snapshot,
            mock_config_entry.entry_id,
        )


async def test_storage_missing_used_fraction(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test storage usage percentage sensor when used_fraction is missing."""
    storage_data = await async_load_json_array_fixture(
        hass, "nodes/storage.json", "proxmoxve"
    )
    # Remove used_fraction from all storage entries
    storage_without_fraction = [
        {key: value for key, value in storage.items() if key != "used_fraction"}
        for storage in storage_data
    ]
    mock_proxmox_client._node_mock.storage.return_value = NodeStorageResources(
        storages=NodeStorageResource.list_from_api(storage_without_fraction)
    )

    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.pve1_storage_local_storage_usage_percentage")
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("excluded_resource_ids", "expected_percentage"),
    [
        pytest.param(set(), "25.0", id="guest_memory"),
        pytest.param({"qemu/100"}, "50.0", id="not_in_cluster_resources"),
    ],
)
async def test_vm_memory_source(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    excluded_resource_ids: set[str],
    expected_percentage: str,
) -> None:
    """Test VM memory comes from cluster resources, falling back to the node list."""
    mock_proxmox_client.cluster_resources.resources = [
        resource
        for resource in mock_proxmox_client.cluster_resources
        if resource.id not in excluded_resource_ids
    ]

    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.vm_web_memory_usage_percentage")
    assert state.state == expected_percentage


async def test_sensors_according_to_permissions(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that sensors are not created when not allowed."""
    mock_proxmox_client.access.permissions.return_value = (
        PVEPermissions.from_api_response(PVEVMUSER_PERMISSIONS)
    )

    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    assert "sensor.pve1_status" in {e.entity_id for e in entries}
    assert "sensor.pve1_cpu" not in {e.entity_id for e in entries}
    assert "sensor.pve1_network_input_rate" not in {e.entity_id for e in entries}
    # Without Sys.Audit there is no rate sensor, so its rrddata is not read
    mock_proxmox_client._node_mock.rrddata.assert_not_awaited()


async def test_node_network_rate_not_read_while_disabled(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test rrddata is not read while both network rate sensors are disabled."""
    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.SENSOR],
    ):
        await _setup_with_network_rate(hass, mock_config_entry)
        rrddata = mock_proxmox_client._node_mock.rrddata
        assert rrddata.await_count == 1

        for entity_id in (
            "sensor.pve1_network_input_rate",
            "sensor.pve1_network_output_rate",
        ):
            entity_registry.async_update_entity(
                entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )
        rrddata.reset_mock()
        # Disabling removes the entities; the next regular refresh follows
        freezer.tick(STATUS_UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_proxmox_client.cluster.resources.await_count > 2
    rrddata.assert_not_awaited()


async def test_node_network_rate_without_rrd_rows(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the node network rate is unknown when Proxmox has no rate yet."""
    mock_proxmox_client._node_mock.rrddata.return_value = NodeRRDData(
        rows=[NodeRRDRow(time=1798484400, cpu=0.09)]
    )

    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.SENSOR],
    ):
        await _setup_with_network_rate(hass, mock_config_entry)

    assert hass.states.get("sensor.pve1_network_input_rate").state == STATE_UNKNOWN
    assert hass.states.get("sensor.pve1_network_output_rate").state == STATE_UNKNOWN


async def test_node_network_rate_only_from_recent_rows(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a rate older than the row before the newest one is not shown."""
    mock_proxmox_client._node_mock.rrddata.return_value = NodeRRDData(
        rows=[
            NodeRRDRow(time=1798484100, netin=1000.0, netout=500.0),
            NodeRRDRow(time=1798484220, netout=250.0),
            NodeRRDRow(time=1798484280),
            NodeRRDRow(time=1798484340),
        ]
    )

    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.SENSOR],
    ):
        await _setup_with_network_rate(hass, mock_config_entry)

    # Each direction on its own: only netout has a value in the last 2 minutes
    assert hass.states.get("sensor.pve1_network_input_rate").state == STATE_UNKNOWN
    assert hass.states.get("sensor.pve1_network_output_rate").state == "0.002"


async def test_node_network_rate_fetch_failure(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failing rrddata read only affects the network rate sensors."""
    mock_proxmox_client._node_mock.rrddata.side_effect = ProxmoxAPIError(
        500, "Internal Server Error", "nodes/pve1/rrddata"
    )

    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.SENSOR],
    ):
        await _setup_with_network_rate(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.pve1_network_input_rate").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.pve1_network_output_rate").state == STATE_UNAVAILABLE
    # The other resources of the node still came through
    assert hass.states.get("sensor.pve1_backup_duration").state not in (
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
    )
    assert hass.states.get("sensor.ct_nginx_memory_usage").state != STATE_UNAVAILABLE

    # Logged once while it keeps failing, and once when it works again
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert caplog.text.count("Failed to fetch the network rate of node pve1") == 1

    # Offline for a refresh, so its RRD is not read, then back with a working read
    online = mock_proxmox_client.cluster_resources.resources
    mock_proxmox_client.cluster_resources.resources = [
        replace(resource, status=OperationalStatus.OFFLINE)
        if resource.id == "node/pve1"
        else resource
        for resource in online
    ]
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "works again" not in caplog.text

    mock_proxmox_client.cluster_resources.resources = online
    mock_proxmox_client._node_mock.rrddata.side_effect = None
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "Fetching the network rate of node pve1 works again" in caplog.text
    assert hass.states.get("sensor.pve1_network_input_rate").state == "6.1569766"


@pytest.mark.parametrize(
    ("exception", "flow_sources"),
    [
        pytest.param(
            ProxmoxAuthError("Invalid credentials"), [SOURCE_REAUTH], id="auth"
        ),
        pytest.param(ProxmoxConnectionError("Host is down"), [], id="connection"),
    ],
)
async def test_node_network_rate_connection_lost(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    exception: ProxmoxError,
    flow_sources: list[str],
) -> None:
    """Test losing the login or connection in the rrddata read fails the refresh."""
    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.SENSOR],
    ):
        await _setup_with_network_rate(hass, mock_config_entry)
    assert hass.states.get("sensor.ct_nginx_memory_usage").state != STATE_UNAVAILABLE

    mock_proxmox_client._node_mock.rrddata.side_effect = exception
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("sensor.ct_nginx_memory_usage").state == STATE_UNAVAILABLE
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == flow_sources


async def test_sensors_for_offline_node(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that node sensors except status are unavailable."""
    mock_proxmox_client.cluster_resources.resources = (
        mock_proxmox_client._all_cluster_resources.resources
    )

    with patch(
        "homeassistant.components.proxmoxve.PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.pve3_status")
    assert state.state == "offline"

    state = hass.states.get("sensor.pve3_disk_usage")
    assert state.state == STATE_UNAVAILABLE

    state = hass.states.get("sensor.pve4_status")
    assert state.state == "unknown"

    state = hass.states.get("sensor.pve4_disk_usage")
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("endpoint", "vmid", "entity_id"),
    [
        pytest.param("qemu_all", 100, "sensor.vm_web_uptime", id="vm"),
        pytest.param("lxc_all", 200, "sensor.ct_nginx_uptime", id="container"),
    ],
)
@pytest.mark.parametrize(
    ("status", "uptime"),
    [
        pytest.param(OperationalStatus.STOPPED, 0, id="stopped"),
        pytest.param(OperationalStatus.STOPPED, 3600, id="stopped_with_uptime"),
        pytest.param(OperationalStatus.RUNNING, 0, id="running_without_uptime"),
    ],
)
async def test_guest_uptime_unknown(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    endpoint: str,
    vmid: int,
    entity_id: str,
    status: OperationalStatus,
    uptime: int,
) -> None:
    """Test the uptime is unknown and stays unchanged for a guest that is not up."""
    guests = getattr(mock_proxmox_client._node_mock, endpoint).return_value
    guest = next(guest for guest in guests if guest.vmid == vmid)
    guest.status = status
    guest.uptime = uptime

    with patch("homeassistant.components.proxmoxve.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN
    last_changed = state.last_changed

    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN
    assert state.last_changed == last_changed
