"""Tests for the Proxmox VE integration initialization."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

from aioproxmox.endpoints import NodeEndpoint
from aioproxmox.exceptions import (
    ProxmoxAPIError,
    ProxmoxAuthError,
    ProxmoxConnectionError,
    ProxmoxNodeUnreachableError,
    ProxmoxResponseError,
    ProxmoxSSLError,
    ProxmoxTimeoutError,
)
from aioproxmox.model import PVEPermissions
from aioproxmox.model.pve import (
    ContainerResource,
    LXCConfig,
    NodeStorageResources,
    NodeTasks,
    OperationalStatus,
    QemuConfig,
    QemuResource,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_array_fixture,
)

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.proxmoxve.const import (
    AUTH_OTHER,
    AUTH_PAM,
    CONF_AUTH_METHOD,
    CONF_REALM,
    DOMAIN,
)
from homeassistant.components.proxmoxve.coordinator import (
    GUEST_MAC_UPDATE_INTERVAL,
    STATUS_UPDATE_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from . import (
    AUDIT_PERMISSIONS,
    MERGED_PERMISSIONS,
    change_permissions,
    setup_integration,
)

VM_PVE2_STATUS_ENTITY_ID = "binary_sensor.vm_pve2_status"


@pytest.mark.parametrize(
    ("exception", "expected_state", "target"),
    [
        (
            ProxmoxAuthError("Invalid credentials"),
            ConfigEntryState.SETUP_ERROR,
            "access.permissions",
        ),
        (
            ProxmoxSSLError("SSL handshake failed"),
            ConfigEntryState.SETUP_ERROR,
            "access.permissions",
        ),
        (
            ProxmoxTimeoutError("Connection timed out"),
            ConfigEntryState.SETUP_RETRY,
            "access.permissions",
        ),
        (
            ProxmoxAPIError(403, "Forbidden", "access/permissions"),
            ConfigEntryState.SETUP_ERROR,
            "access.permissions",
        ),
        (
            ProxmoxAPIError(500, "Internal Server Error", "access/permissions"),
            ConfigEntryState.SETUP_RETRY,
            "access.permissions",
        ),
        (
            ProxmoxAPIError(403, "Forbidden", "cluster/resources"),
            ConfigEntryState.SETUP_ERROR,
            "connect",
        ),
        (
            ProxmoxAPIError(500, "Internal Server Error", "cluster/resources"),
            ConfigEntryState.SETUP_RETRY,
            "connect",
        ),
        (
            ProxmoxResponseError(
                200,
                "Attempt to decode JSON with unexpected mimetype: text/html",
                "cluster/resources",
            ),
            ConfigEntryState.SETUP_RETRY,
            "connect",
        ),
        (
            ProxmoxConnectionError("Connection refused"),
            ConfigEntryState.SETUP_RETRY,
            "access.permissions",
        ),
    ],
    ids=[
        "auth_error",
        "ssl_error",
        "connect_timeout",
        "resource_exception_permissions_403",
        "resource_exception_permissions_500",
        "resource_exception_nodes_403",
        "resource_exception_nodes_500",
        "response_error_nodes",
        "connection_error",
    ],
)
async def test_setup_exceptions(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    expected_state: ConfigEntryState,
    target: str,
) -> None:
    """Test the _async_setup."""
    attr_to_mock = mock_proxmox_client
    for part in target.split("."):
        attr_to_mock = getattr(attr_to_mock, part)
    attr_to_mock.side_effect = exception

    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is expected_state


@pytest.mark.parametrize(
    ("mock_config_entry", "expected_auth_method", "expected_realm"),
    [
        (
            MockConfigEntry(
                domain=DOMAIN,
                version=1,
                unique_id="1",
                data={
                    CONF_HOST: "http://test_host",
                    CONF_PORT: 8006,
                    CONF_REALM: "pam",
                    CONF_USERNAME: "test_user@pam",
                    CONF_PASSWORD: "test_password",
                    CONF_VERIFY_SSL: True,
                },
            ),
            AUTH_PAM,
            "pam",
        ),
        (
            MockConfigEntry(
                domain=DOMAIN,
                version=1,
                unique_id="1",
                data={
                    CONF_HOST: "http://test_host",
                    CONF_PORT: 8006,
                    CONF_REALM: "Test_Realm",
                    CONF_USERNAME: "test_user@Test_Realm",
                    CONF_PASSWORD: "test_password",
                    CONF_VERIFY_SSL: True,
                },
            ),
            AUTH_OTHER,
            "Test_Realm",
        ),
    ],
)
async def test_migration_v1_to_v3(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    expected_auth_method: str,
    expected_realm: str,
) -> None:
    """Test migration from version 1 to 3."""
    entry = mock_config_entry

    entry.add_to_hass(hass)
    assert entry.version == 1

    vm_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_vm_100")},
        name="Test VM",
    )

    container_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_container_200")},
        name="Test Container",
    )

    vm_entity = entity_registry.async_get_or_create(
        domain="binary_sensor",
        platform=DOMAIN,
        unique_id="proxmox_pve1_100_running",
        config_entry=entry,
        device_id=vm_device.id,
        original_name="Test VM Binary Sensor",
    )

    container_entity = entity_registry.async_get_or_create(
        domain="binary_sensor",
        platform=DOMAIN,
        unique_id="proxmox_pve1_200_running",
        config_entry=entry,
        device_id=container_device.id,
        original_name="Test Container Binary Sensor",
    )

    assert vm_entity.unique_id == "proxmox_pve1_100_running"
    assert container_entity.unique_id == "proxmox_pve1_200_running"

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 3
    assert entry.data[CONF_AUTH_METHOD] == expected_auth_method
    assert entry.data[CONF_REALM] == expected_realm

    vm_entity_after = entity_registry.async_get(vm_entity.entity_id)
    container_entity_after = entity_registry.async_get(container_entity.entity_id)

    assert vm_entity_after.unique_id == f"{entry.entry_id}_100_status"
    assert container_entity_after.unique_id == f"{entry.entry_id}_200_status"


@pytest.mark.parametrize(
    ("mock_config_entry", "expected_auth_method", "expected_realm"),
    [
        (
            MockConfigEntry(
                domain=DOMAIN,
                version=2,
                unique_id="1",
                data={
                    CONF_HOST: "http://test_host",
                    CONF_PORT: 8006,
                    CONF_REALM: "pam",
                    CONF_USERNAME: "test_user@pam",
                    CONF_PASSWORD: "test_password",
                    CONF_VERIFY_SSL: True,
                },
            ),
            AUTH_PAM,
            "pam",
        ),
        (
            MockConfigEntry(
                domain=DOMAIN,
                version=2,
                unique_id="1",
                data={
                    CONF_HOST: "http://test_host",
                    CONF_PORT: 8006,
                    CONF_REALM: "Test_Realm",
                    CONF_USERNAME: "test_user@Test_Realm",
                    CONF_PASSWORD: "test_password",
                    CONF_VERIFY_SSL: True,
                },
            ),
            AUTH_OTHER,
            "Test_Realm",
        ),
        (
            MockConfigEntry(
                domain=DOMAIN,
                version=2,
                unique_id="1",
                data={
                    CONF_HOST: "http://test_host",
                    CONF_PORT: 8006,
                    CONF_USERNAME: "test_user@pam",
                    CONF_PASSWORD: "test_password",
                    CONF_VERIFY_SSL: True,
                },
            ),
            AUTH_PAM,
            "pam",
        ),
        (
            MockConfigEntry(
                domain=DOMAIN,
                version=2,
                unique_id="1",
                data={
                    CONF_HOST: "http://test_host",
                    CONF_PORT: 8006,
                    CONF_USERNAME: "test_user@Test_Realm",
                    CONF_PASSWORD: "test_password",
                    CONF_VERIFY_SSL: True,
                },
            ),
            AUTH_OTHER,
            "Test_Realm",
        ),
    ],
)
async def test_migration_v2_to_v3(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    expected_auth_method: str,
    expected_realm: str,
) -> None:
    """Test migration from version 2 to 3."""
    entry = mock_config_entry

    entry.add_to_hass(hass)
    assert entry.version == 2

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 3
    assert entry.data[CONF_AUTH_METHOD] == expected_auth_method
    assert entry.data[CONF_REALM] == expected_realm


async def test_offline_node(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that an offline or unknown state node doesn't cause the entire update to fail."""
    mock_proxmox_client.cluster_resources.resources = (
        mock_proxmox_client._all_cluster_resources.resources
    )
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get("binary_sensor.pve1_status")
    assert state.state == STATE_ON

    state = hass.states.get("binary_sensor.pve3_status")
    assert state.state == STATE_OFF

    state = hass.states.get("sensor.pve3_cpu_usage")
    assert state.state == STATE_UNAVAILABLE

    state = hass.states.get("sensor.pve4_cpu_usage")
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_failed_node_does_not_fail_other_nodes(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a node whose resources fail only makes its own guests unavailable."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(VM_PVE2_STATUS_ENTITY_ID).state == STATE_ON

    mock_pve2_node.qemu_all.side_effect = ProxmoxNodeUnreachableError(
        595, "No route to host", "nodes/pve2/qemu"
    )
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_PVE2_STATUS_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get("binary_sensor.pve2_status").state == STATE_ON
    assert hass.states.get("binary_sensor.vm_web_status").state == STATE_ON
    # Backups come from the failed fetch, the other node values from the cluster
    for entity_id in (
        "binary_sensor.pve2_backup_status",
        "sensor.pve2_last_backup",
        "sensor.pve2_backup_duration",
    ):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.pve2_cpu_usage").state != STATE_UNAVAILABLE
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_vm_300"), mock_config_entry.entry_id
    )
    assert "Failed to fetch the resources of node pve2" in caplog.text

    mock_pve2_node.qemu_all.side_effect = None
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_PVE2_STATUS_ENTITY_ID).state == STATE_ON
    assert hass.states.get("binary_sensor.pve2_backup_status").state == STATE_OFF
    assert "Fetching the resources of node pve2 works again" in caplog.text


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_failed_node_keeps_devices_on_reload(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a node failing during a reload keeps only its own devices."""
    await setup_integration(hass, mock_config_entry)
    entry_id = mock_config_entry.entry_id
    vm_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_vm_300"), entry_id
    )
    assert vm_device
    vm_entities = er.async_entries_for_device(entity_registry, vm_device.id)
    assert vm_entities

    mock_pve2_node.qemu_all.side_effect = ProxmoxNodeUnreachableError(
        595, "No route to host", "nodes/pve2/qemu"
    )
    # VM 100 is deleted from a healthy node during the outage
    mock_proxmox_client._node_mock.qemu_all.return_value = [
        QemuResource.from_dict(vm)
        for vm in await async_load_json_array_fixture(hass, "nodes/qemu.json", DOMAIN)
        if vm["vmid"] != 100
    ]
    mock_proxmox_client.cluster_resources.resources = [
        resource
        for resource in mock_proxmox_client.cluster_resources.resources
        if resource.id != "qemu/100"
    ]
    assert await hass.config_entries.async_reload(entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_vm_300"), entry_id
    )
    assert er.async_entries_for_device(entity_registry, vm_device.id) == vm_entities
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{entry_id}_vm_100"), entry_id
        )
        is None
    )

    mock_pve2_node.qemu_all.side_effect = None
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_PVE2_STATUS_ENTITY_ID).state == STATE_ON
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize(
    "nodes",
    [
        pytest.param({"pve1"}, id="single_node"),
        pytest.param({"pve1", "pve3", "pve4"}, id="with_offline_nodes"),
    ],
)
async def test_all_nodes_failed(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    nodes: set[str],
) -> None:
    """Test the update fails when the resources of every online node fail."""
    mock_proxmox_client.cluster_resources.resources = [
        resource
        for resource in mock_proxmox_client._all_cluster_resources
        if resource.node in nodes
    ]
    await setup_integration(hass, mock_config_entry)

    mock_proxmox_client._node_mock.qemu_all.side_effect = ProxmoxAPIError(
        500, "Internal Server Error", "nodes/pve1/qemu"
    )
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("binary_sensor.pve1_status").state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_guest_follows_migration(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the entities of a migrated VM follow it to its new node."""
    await setup_integration(hass, mock_config_entry)

    vm = mock_pve2_node.qemu_all.return_value[0]
    mock_pve2_node.qemu_all.return_value = []
    pve1_node = mock_proxmox_client._node_mock
    pve1_node.qemu_all.return_value = [*pve1_node.qemu_all.return_value, vm]
    mock_proxmox_client.cluster_resources.resources = [
        replace(resource, node="pve1") if resource.id == "qemu/300" else resource
        for resource in mock_proxmox_client.cluster_resources.resources
    ]
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_PVE2_STATUS_ENTITY_ID).state == STATE_ON
    assert "does not generate unique IDs" not in caplog.text
    entry_id = mock_config_entry.entry_id
    vm_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_vm_300"), entry_id
    )
    pve1_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_node_node/pve1"), entry_id
    )
    assert vm_device.via_device_id == pve1_device.id

    qemu = MagicMock()
    qemu.status.start = AsyncMock()
    mock_proxmox_client._qemu_mocks[300] = qemu
    # The old node also served the guest agent pings before the migration
    mock_pve2_node.qemu.reset_mock()
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.vm_pve2_start"},
        blocking=True,
    )

    qemu.status.start.assert_awaited_once()
    mock_pve2_node.qemu.assert_not_called()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_offline_node_keeps_guest_devices(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the guests of an offline node keep their devices and entities."""
    await setup_integration(hass, mock_config_entry)
    entry_id = mock_config_entry.entry_id
    vm_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_vm_300"), entry_id
    )
    assert vm_device
    vm_entities = er.async_entries_for_device(entity_registry, vm_device.id)
    assert vm_entities

    online_resources = mock_proxmox_client.cluster_resources.resources
    mock_proxmox_client.cluster_resources.resources = [
        replace(resource, status=OperationalStatus.OFFLINE)
        if resource.id == "node/pve2"
        else resource
        for resource in online_resources
    ]
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_PVE2_STATUS_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get("binary_sensor.pve2_backup_status").state == (
        STATE_UNAVAILABLE
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_vm_300"), entry_id
    )
    assert er.async_entries_for_device(entity_registry, vm_device.id) == vm_entities

    mock_proxmox_client.cluster_resources.resources = online_resources
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(VM_PVE2_STATUS_ENTITY_ID).state == STATE_ON
    assert "does not generate unique IDs" not in caplog.text


async def test_new_vm_creates_entity(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a VM appearing after initial load gets an entity created."""
    mock_proxmox_client._node_mock.qemu_all.return_value = []
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    initial_count = len(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )

    mock_proxmox_client._node_mock.qemu_all.return_value = [
        QemuResource.from_dict(guest)
        for guest in await async_load_json_array_fixture(
            hass, "nodes/qemu.json", DOMAIN
        )
    ]

    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        len(
            er.async_entries_for_config_entry(
                entity_registry, mock_config_entry.entry_id
            )
        )
        > initial_count
    )


async def test_new_container_creates_entity(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a container appearing after initial load gets an entity created."""
    mock_proxmox_client._node_mock.lxc_all.return_value = []
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    # Let the reload from enabling disabled-by-default entities settle
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    initial_count = len(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )

    mock_proxmox_client._node_mock.lxc_all.return_value = [
        ContainerResource.from_dict(guest)
        for guest in await async_load_json_array_fixture(hass, "nodes/lxc.json", DOMAIN)
    ]

    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        len(
            er.async_entries_for_config_entry(
                entity_registry, mock_config_entry.entry_id
            )
        )
        > initial_count
    )


@pytest.mark.parametrize(
    "child_identifier",
    ["vm_100", "vm_101", "container_200", "container_201", "storage_synology"],
)
@pytest.mark.usefixtures("mock_proxmox_client")
async def test_child_devices_link_to_node(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    child_identifier: str,
) -> None:
    """Test that VM/container/storage devices link to their node via via_device_id."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    entry_id = mock_config_entry.entry_id
    node_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_node_node/pve1"), entry_id
    )
    assert node_device is not None

    child_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_{child_identifier}"), entry_id
    )
    assert child_device is not None
    assert child_device.via_device_id == node_device.id


async def _refresh(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the status coordinator refresh."""
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _local_storage_device(
    device_registry: dr.DeviceRegistry, entry_id: str, node: str
) -> dr.ChildDeviceEntry | None:
    """Return the child device of the storage `local` of a node."""
    return device_registry.async_get_child_device_by_identifier(
        (DOMAIN, f"{entry_id}_storage_{node}/local"), entry_id
    )


async def test_migrate_local_storage_device(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device shared by the local storages of two nodes is split."""
    mock_pve2_node.storage.return_value = (
        mock_proxmox_client._node_mock.storage.return_value
    )
    mock_config_entry.add_to_hass(hass)
    entry_id = mock_config_entry.entry_id
    node_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={(DOMAIN, f"{entry_id}_node_node/pve2")},
    )
    old_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={(DOMAIN, f"{entry_id}_storage_local")},
        via_device_id=node_device.id,
    )
    entity_ids = {
        node: entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{entry_id}_{node}_local_storage_used",
            config_entry=mock_config_entry,
            device_id=old_device.id,
        ).entity_id
        for node in ("pve1", "pve2")
    }
    # The registry only converts devices that were not set up in this run
    device_registry.async_config_entry_unloaded(entry_id)

    await setup_integration(hass, mock_config_entry)

    for node, entity_id in entity_ids.items():
        device = _local_storage_device(device_registry, entry_id, node)
        assert entity_registry.async_get(entity_id).device_id == device.id
    device = _local_storage_device(device_registry, entry_id, "pve2")
    assert device.id == old_device.id


async def test_migrate_local_storage_device_of_departed_node(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test another node gets the old device if its node left, without its entities."""
    mock_proxmox_client.cluster_resources.resources = [
        resource
        for resource in mock_proxmox_client.cluster_resources.resources
        if resource.node != "pve2"
    ]
    mock_config_entry.add_to_hass(hass)
    entry_id = mock_config_entry.entry_id
    old_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={(DOMAIN, f"{entry_id}_storage_local")},
    )
    entity_ids = {
        node: entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{entry_id}_{node}_local_storage_used",
            config_entry=mock_config_entry,
            device_id=old_device.id,
        ).entity_id
        for node in ("pve1", "pve2")
    }
    helper = entity_registry.async_get_or_create(
        "sensor", "template", "helper", device_id=old_device.id
    )
    # The registry only converts devices that were not set up in this run
    device_registry.async_config_entry_unloaded(entry_id)

    await setup_integration(hass, mock_config_entry)

    device = _local_storage_device(device_registry, entry_id, "pve1")
    assert device.id == old_device.id
    assert entity_registry.async_get(entity_ids["pve1"]).device_id == device.id
    assert entity_registry.async_get(entity_ids["pve2"]) is None
    assert entity_registry.async_get(helper.entity_id).device_id == device.id


async def test_migrate_local_storage_device_of_offline_node(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a node that is offline during the upgrade still gets its old device."""
    mock_pve2_node.storage.return_value = (
        mock_proxmox_client._node_mock.storage.return_value
    )
    mock_config_entry.add_to_hass(hass)
    entry_id = mock_config_entry.entry_id
    node_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={(DOMAIN, f"{entry_id}_node_node/pve2")},
    )
    old_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={(DOMAIN, f"{entry_id}_storage_local")},
        via_device_id=node_device.id,
    )
    # The registry only converts devices that were not set up in this run
    device_registry.async_config_entry_unloaded(entry_id)
    _set_node_status(mock_proxmox_client, "pve2", OperationalStatus.OFFLINE)

    await setup_integration(hass, mock_config_entry)
    # Enabling the entities schedules a reload, which would hide a wrong update
    await _refresh(hass, freezer)
    device = _local_storage_device(device_registry, entry_id, "pve1")
    assert device.id != old_device.id
    assert device_registry.async_get(old_device.id) == old_device

    _set_node_status(mock_proxmox_client, "pve2", OperationalStatus.ONLINE)
    await _refresh(hass, freezer)
    assert _local_storage_device(device_registry, entry_id, "pve1") == device
    device = _local_storage_device(device_registry, entry_id, "pve2")
    assert device.id == old_device.id


async def test_old_storage_device_after_downgrade(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test an old device next to the new one, left by a downgrade, is removed."""
    await setup_integration(hass, mock_config_entry)
    entry_id = mock_config_entry.entry_id
    device = _local_storage_device(device_registry, entry_id, "pve1")
    old_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={(DOMAIN, f"{entry_id}_storage_local")},
        via_device_id=device.parent_device_id,
    )

    assert await hass.config_entries.async_reload(entry_id)
    await hass.async_block_till_done()

    assert _local_storage_device(device_registry, entry_id, "pve1") == device
    assert device_registry.async_get(old_device.id) is None


async def test_node_with_local_storage_leaves(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a node leaving the cluster takes its local storage along."""
    mock_pve2_node.storage.return_value = (
        mock_proxmox_client._node_mock.storage.return_value
    )
    await setup_integration(hass, mock_config_entry)
    # Enabling the entities schedules a reload, which would hide a wrong update
    await _refresh(hass, freezer)
    entry_id = mock_config_entry.entry_id
    assert _local_storage_device(device_registry, entry_id, "pve2")

    mock_proxmox_client.cluster_resources.resources = [
        resource
        for resource in mock_proxmox_client.cluster_resources.resources
        if resource.node != "pve2"
    ]
    await _refresh(hass, freezer)

    assert mock_config_entry.runtime_data.status.last_update_success
    assert _local_storage_device(device_registry, entry_id, "pve2") is None
    assert _local_storage_device(device_registry, entry_id, "pve1")


async def test_offline_node_keeps_storages(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the storages of an offline node are kept, also over a reload."""
    node = mock_proxmox_client._node_mock
    mock_pve2_node.storage.return_value = node.storage.return_value
    node.storage.return_value = NodeStorageResources(storages=[])
    await setup_integration(hass, mock_config_entry)
    # Enabling the entities schedules a reload, which would hide a wrong update
    await _refresh(hass, freezer)
    entry_id = mock_config_entry.entry_id
    device = _local_storage_device(device_registry, entry_id, "pve2")
    shared_identifier = (DOMAIN, f"{entry_id}_storage_synology")
    shared_device = device_registry.async_get_device_by_identifier(
        shared_identifier, entry_id
    )
    assert shared_device
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}_pve2_local_storage_used"
    )
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE

    online_resources = mock_proxmox_client.cluster_resources.resources
    offline_resources = [
        replace(resource, status=OperationalStatus.OFFLINE)
        if resource.id == "node/pve2"
        else resource
        for resource in online_resources
    ]
    mock_proxmox_client.cluster_resources.resources = offline_resources
    await _refresh(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert _local_storage_device(device_registry, entry_id, "pve2") == device

    # While the node starts, it is online before its API answers
    mock_proxmox_client.cluster_resources.resources = online_resources
    mock_pve2_node.qemu_all.side_effect = ProxmoxNodeUnreachableError(
        595, "No route to host", "nodes/pve2/qemu"
    )
    await _refresh(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert _local_storage_device(device_registry, entry_id, "pve2") == device

    mock_pve2_node.qemu_all.side_effect = None
    await _refresh(hass, freezer)
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE

    assert "does not generate unique IDs" not in caplog.text

    mock_proxmox_client.cluster_resources.resources = offline_resources
    assert await hass.config_entries.async_reload(entry_id)
    await hass.async_block_till_done()
    assert _local_storage_device(device_registry, entry_id, "pve2") == device
    assert (
        device_registry.async_get_device_by_identifier(shared_identifier, entry_id)
        == shared_device
    )


@pytest.mark.parametrize("shared", [True, False])
async def test_storage_changes_shared(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    shared: bool,
) -> None:
    """Test a storage marked as shared or local changes its device on a reload."""
    node = mock_proxmox_client._node_mock
    local = node.storage.return_value.storages[0]
    node.storage.return_value = NodeStorageResources(
        storages=[replace(local, shared=not shared)]
    )
    await setup_integration(hass, mock_config_entry)
    # Enabling the entities schedules a reload, which would hide a wrong update
    await _refresh(hass, freezer)
    entry_id = mock_config_entry.entry_id
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}_pve1_local_storage_used"
    )

    device_id = entity_registry.async_get(entity_id).device_id
    device = device_registry.async_get(device_id)

    node.storage.return_value = NodeStorageResources(
        storages=[replace(local, shared=shared)]
    )
    await _refresh(hass, freezer)
    assert entity_registry.async_get(entity_id).device_id == device_id
    assert device_registry.async_get(device_id) == device

    assert await hass.config_entries.async_reload(entry_id)
    await hass.async_block_till_done()
    device = device_registry.async_get(entity_registry.async_get(entity_id).device_id)
    assert isinstance(device, dr.DeviceEntry) is shared
    assert device.identifiers == {
        (DOMAIN, f"{entry_id}_storage_{'local' if shared else 'pve1/local'}")
    }
    assert (_local_storage_device(device_registry, entry_id, "pve1") is None) is shared


async def test_shared_storage_becomes_local_on_other_node(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a shared storage that is now local to another node gets a new device."""
    node = mock_proxmox_client._node_mock
    local = node.storage.return_value.storages[0]
    node.storage.return_value = NodeStorageResources(
        storages=[replace(local, shared=True)]
    )
    mock_pve2_node.storage.return_value = NodeStorageResources(storages=[])
    await setup_integration(hass, mock_config_entry)
    # Enabling the entities schedules a reload, which would hide a wrong update
    await _refresh(hass, freezer)
    entry_id = mock_config_entry.entry_id

    node.storage.return_value = NodeStorageResources(storages=[])
    mock_pve2_node.storage.return_value = NodeStorageResources(
        storages=[replace(local, shared=False)]
    )
    await _refresh(hass, freezer)

    device = _local_storage_device(device_registry, entry_id, "pve2")
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}_pve2_local_storage_used"
    )
    assert entity_registry.async_get(entity_id).device_id == device.id


async def test_new_node_registers_device_before_children(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a node discovered after setup registers its device before its children.

    Regression test for a race where a newly discovered node's VM/container/
    storage entities were built before the node's own device was registered,
    causing via_device_id resolution to raise ValueError.

    Without audit permissions the node surfaces no entities of its own, so the
    node device is only registered by the coordinator: without that explicit
    registration its child (the configured VM, whose entities are always
    created) cannot resolve its via_device_id.
    """
    mock_proxmox_client.access.permissions.return_value = PVEPermissions()

    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    # setup_integration enables disabled-by-default entities, which schedules a
    # debounced config entry reload; let it settle so it doesn't coincide with
    # (and mask, via a fresh setup) the refresh that discovers the new node.
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # A second node, bringing its own VM, appears on the next refresh.
    pve2_vm = {
        **(await async_load_json_array_fixture(hass, "nodes/qemu.json", DOMAIN))[0],
        "vmid": 300,
        "name": "vm-pve2",
    }
    pve2_node_mock = create_autospec(NodeEndpoint, instance=True)
    pve2_node_mock.qemu_all.return_value = [QemuResource.from_dict(pve2_vm)]
    pve2_node_mock.lxc_all.return_value = []
    pve2_node_mock.storage.return_value = NodeStorageResources(storages=[])
    pve2_node_mock.tasks.return_value = NodeTasks(tasks=[])
    pve2_node_mock.qemu.return_value.config = AsyncMock(return_value=QemuConfig())

    default_node_mock = mock_proxmox_client._node_mock
    mock_proxmox_client.nodes.side_effect = lambda node: (
        pve2_node_mock if node == "pve2" else default_node_mock
    )
    mock_proxmox_client.cluster_resources.resources = [
        node
        for node in mock_proxmox_client._all_cluster_resources
        if node.node in ("pve1", "pve2")
    ]

    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entry_id = mock_config_entry.entry_id
    node_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_node_node/pve2"), entry_id
    )
    assert node_device is not None

    vm_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_vm_300"), entry_id
    )
    assert vm_device is not None
    assert vm_device.via_device_id == node_device.id

    # The new node's VM entity was built and populated from the refresh.
    state = hass.states.get(VM_PVE2_STATUS_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON


async def test_reused_vmid_replaces_device(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a container reusing the vmid of a deleted VM replaces its device."""
    await setup_integration(hass, mock_config_entry)

    entry_id = mock_config_entry.entry_id
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_vm_100"), entry_id
    )

    # VM 100 is deleted and a new container gets vmid 100 before the next refresh
    node = mock_proxmox_client._node_mock
    node.qemu_all.return_value = [
        vm for vm in node.qemu_all.return_value if vm.vmid != 100
    ]
    container = node.lxc_all.return_value[0]
    node.lxc_all.return_value = [
        *node.lxc_all.return_value,
        replace(container, vmid=100),
    ]
    mock_proxmox_client._lxc_mocks[100] = mock_proxmox_client._lxc_mocks[container.vmid]
    cluster_container = next(
        resource
        for resource in mock_proxmox_client.cluster_resources.resources
        if resource.id == f"lxc/{container.vmid}"
    )
    mock_proxmox_client.cluster_resources.resources = [
        *(
            resource
            for resource in mock_proxmox_client.cluster_resources.resources
            if resource.id != "qemu/100"
        ),
        replace(cluster_container, id="lxc/100", vmid=100),
    ]

    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{entry_id}_vm_100"), entry_id
        )
        is None
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_container_100"), entry_id
    )


async def test_stale_devices_removed(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that devices are removed when their resource disappears."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    entry_id = mock_config_entry.entry_id
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_vm_100"), entry_id
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_vm_101"), entry_id
    )

    # Enabling the entities schedules a reload, which would hide a wrong update
    await _refresh(hass, freezer)
    assert _local_storage_device(device_registry, entry_id, "pve1")

    # VM 100 and the local storage are gone, VM 101 remains
    node = mock_proxmox_client._node_mock
    storages = node.storage.return_value
    node.storage.return_value = NodeStorageResources(storages=[])
    mock_proxmox_client.cluster_resources.resources = [
        resource
        for resource in mock_proxmox_client.cluster_resources.resources
        if resource.id != "qemu/100"
    ]
    node.qemu_all.return_value = [
        QemuResource.from_dict(vm)
        for vm in await async_load_json_array_fixture(hass, "nodes/qemu.json", DOMAIN)
        if vm["vmid"] != 100
    ]

    await _refresh(hass, freezer)

    assert _local_storage_device(device_registry, entry_id, "pve1") is None
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{entry_id}_vm_100"), entry_id
        )
        is None
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_vm_101"), entry_id
    )

    # The local storage is added again
    node.storage.return_value = storages
    await _refresh(hass, freezer)
    assert _local_storage_device(device_registry, entry_id, "pve1")


async def test_unchanged_permissions_do_not_reload(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test permissions read again without a change keep the entry as it is."""
    # Without enabling entities: that schedules a reload of its own
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # A new object, as aioproxmox hands out after every read
    mock_proxmox_client.permissions = PVEPermissions.from_api_response(
        MERGED_PERMISSIONS
    )
    freezer.tick(STATUS_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_proxmox_client.connect.await_count == 1


async def test_changed_permissions_reload_once(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a refresh before the reload starts doesn't schedule another."""
    # Without enabling entities: that schedules a reload of its own
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    change_permissions(mock_proxmox_client, AUDIT_PERMISSIONS)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        for _ in range(2):
            freezer.tick(STATUS_UPDATE_INTERVAL)
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    mock_reload.assert_called_once_with(mock_config_entry.entry_id)


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up, including the first read of the guest configs.

    Entities are not enabled: that would reload the entry, and read the configs
    again.
    """
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _reload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Reload, including the first read of the guest configs."""
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, interval: timedelta
) -> None:
    """Move the time on, and run what is due."""
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _set_node_status(
    mock_proxmox_client: MagicMock, node: str, status: OperationalStatus
) -> None:
    """Set the status the cluster reports for a node."""
    mock_proxmox_client.cluster_resources.resources = [
        replace(resource, status=status) if resource.id == f"node/{node}" else resource
        for resource in mock_proxmox_client.cluster_resources.resources
    ]


def _guest_connections(
    device_registry: dr.DeviceRegistry, entry_id: str, identifier: str
) -> set[tuple[str, str]]:
    """Return the connections of a guest device."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_{identifier}"), entry_id
    )
    assert device is not None
    return device.connections


def _macs(*macs: str) -> set[tuple[str, str]]:
    """Return the connections for these MACs."""
    return {(dr.CONNECTION_NETWORK_MAC, mac) for mac in macs}


def _qemu_config(vmid: int, *macs: str) -> QemuConfig:
    """Return a VM config with a NIC per MAC."""
    return QemuConfig.from_api(
        {f"net{i}": f"virtio={mac},bridge=vmbr0" for i, mac in enumerate(macs)},
        vmid,
    )


async def test_guest_macs_as_device_connections(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the MACs of every NIC of a guest are set at setup."""
    await _setup(hass, mock_config_entry)

    entry_id = mock_config_entry.entry_id
    assert _guest_connections(device_registry, entry_id, "vm_100") == _macs(
        "bc:24:11:00:01:00", "bc:24:11:00:01:01"
    )
    assert _guest_connections(device_registry, entry_id, "container_200") == _macs(
        "bc:24:11:00:02:00"
    )
    assert _guest_connections(device_registry, entry_id, "vm_101") == set()


async def test_guest_macs_read_every_hour(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test changed MACs and new guests are read every hour, not every refresh."""
    node = mock_proxmox_client._node_mock
    vms = node.qemu_all.return_value
    node.qemu_all.return_value = vms[:1]
    await _setup(hass, mock_config_entry)
    vm_web_config = mock_proxmox_client._qemu_mocks[100].config
    vm_web_config.return_value = _qemu_config(100, "BC:24:11:00:01:02")
    mock_proxmox_client._qemu_mocks[101].config.return_value = _qemu_config(
        101, "BC:24:11:00:01:03"
    )
    node.qemu_all.return_value = vms

    await _tick(hass, freezer, STATUS_UPDATE_INTERVAL)
    entry_id = mock_config_entry.entry_id
    assert vm_web_config.await_count == 1
    assert _guest_connections(device_registry, entry_id, "vm_101") == set()

    await _tick(hass, freezer, GUEST_MAC_UPDATE_INTERVAL)
    assert _guest_connections(device_registry, entry_id, "vm_100") == _macs(
        "bc:24:11:00:01:02"
    )
    assert _guest_connections(device_registry, entry_id, "vm_101") == _macs(
        "bc:24:11:00:01:03"
    )


async def test_guest_mac_moved_on_reload(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a reload replaces the MACs, also when one moved to another guest."""
    await _setup(hass, mock_config_entry)

    # VM 100 comes first, and takes the MAC container 200 still has
    mock_proxmox_client._qemu_mocks[100].config.return_value = _qemu_config(
        100, "BC:24:11:00:01:01", "BC:24:11:00:02:00"
    )
    mock_proxmox_client._lxc_mocks[200].config.return_value = LXCConfig.from_api(
        {"net0": "name=eth0,bridge=vmbr0,hwaddr=BC:24:11:00:02:01"}, 200
    )
    await _reload(hass, mock_config_entry)

    entry_id = mock_config_entry.entry_id
    assert _guest_connections(device_registry, entry_id, "vm_100") == _macs(
        "bc:24:11:00:01:01", "bc:24:11:00:02:00"
    )
    assert _guest_connections(device_registry, entry_id, "container_200") == _macs(
        "bc:24:11:00:02:01"
    )


async def test_guest_mac_of_several_guests_left_out(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a MAC more than one guest has is a connection of neither."""
    mock_proxmox_client._qemu_mocks[101].config.return_value = _qemu_config(
        101, "BC:24:11:00:01:00"
    )

    await _setup(hass, mock_config_entry)

    entry_id = mock_config_entry.entry_id
    assert _guest_connections(device_registry, entry_id, "vm_100") == _macs(
        "bc:24:11:00:01:01"
    )
    assert _guest_connections(device_registry, entry_id, "vm_101") == set()


@pytest.mark.parametrize(
    "error",
    [
        ProxmoxAPIError(500, "Internal Server Error", "nodes/pve1/qemu/100/config"),
        ProxmoxConnectionError("Connection lost"),
    ],
)
async def test_guest_config_read_failing(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """Test a failing config read keeps the MACs read before, but not a reload's."""
    await _setup(hass, mock_config_entry)
    entry_id = mock_config_entry.entry_id
    vm_macs = _macs("bc:24:11:00:01:00", "bc:24:11:00:01:01")
    config = mock_proxmox_client._qemu_mocks[100].config
    config.side_effect = error

    await _tick(hass, freezer, GUEST_MAC_UPDATE_INTERVAL)
    assert _guest_connections(device_registry, entry_id, "vm_100") == vm_macs

    # The MACs before the reload may be stale, so they are cleared
    await _reload(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("binary_sensor.vm_web_status").state == STATE_ON
    assert _guest_connections(device_registry, entry_id, "vm_100") == set()
    assert _guest_connections(device_registry, entry_id, "container_200") == _macs(
        "bc:24:11:00:02:00"
    )

    config.side_effect = None
    await _tick(hass, freezer, GUEST_MAC_UPDATE_INTERVAL)
    assert _guest_connections(device_registry, entry_id, "vm_100") == vm_macs


async def test_guest_macs_kept_when_node_fails_during_read(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the MACs stay when the node fails while the configs are read."""
    await _setup(hass, mock_config_entry)
    entry_id = mock_config_entry.entry_id
    vm_macs = _macs("bc:24:11:00:01:00", "bc:24:11:00:01:01")

    async def _fail_node() -> QemuConfig:
        mock_config_entry.runtime_data.status.failed_nodes.add("pve1")
        raise ProxmoxConnectionError("pve1 is down")

    mock_proxmox_client._qemu_mocks[100].config.side_effect = _fail_node
    await _reload(hass, mock_config_entry)

    assert _guest_connections(device_registry, entry_id, "vm_100") == vm_macs


async def test_guest_macs_kept_when_cluster_fails_during_read(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the MACs stay when a status refresh fails while the configs are read."""
    await _setup(hass, mock_config_entry)
    entry_id = mock_config_entry.entry_id
    vm_macs = _macs("bc:24:11:00:01:00", "bc:24:11:00:01:01")
    refreshed = asyncio.Event()

    async def _fail_cluster() -> QemuConfig:
        """Hold the read until the next status refresh has failed."""
        unsub = mock_config_entry.runtime_data.status.async_add_listener(refreshed.set)
        mock_proxmox_client.cluster.resources.side_effect = ProxmoxConnectionError(
            "cluster is down"
        )
        async_fire_time_changed(hass, dt_util.utcnow() + STATUS_UPDATE_INTERVAL)
        async with asyncio.timeout(5):
            await refreshed.wait()
        unsub()
        raise ProxmoxConnectionError("cluster is down")

    mock_proxmox_client._qemu_mocks[100].config.side_effect = _fail_cluster
    await _reload(hass, mock_config_entry)

    # The coordinator catches a timeout of the wait, so check it did not time out
    assert refreshed.is_set()
    assert _guest_connections(device_registry, entry_id, "vm_100") == vm_macs


async def test_guest_mac_kept_by_guest_on_offline_node(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a MAC of a guest on an offline node is not taken by another guest."""
    mock_pve2_node.qemu.return_value.config.return_value = _qemu_config(
        300, "BC:24:11:00:03:00"
    )
    await _setup(hass, mock_config_entry)

    # After a reload with pve2 offline, VM 300 is not read and keeps its MAC
    _set_node_status(mock_proxmox_client, "pve2", OperationalStatus.OFFLINE)
    mock_proxmox_client._qemu_mocks[101].config.return_value = _qemu_config(
        101, "BC:24:11:00:03:00"
    )
    await _reload(hass, mock_config_entry)

    entry_id = mock_config_entry.entry_id
    assert _guest_connections(device_registry, entry_id, "vm_300") == _macs(
        "bc:24:11:00:03:00"
    )
    assert _guest_connections(device_registry, entry_id, "vm_101") == set()
    assert "DeviceConnectionCollisionError" not in caplog.text


async def test_guest_macs_kept_while_node_offline(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_pve2_node: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a guest keeps its MACs while its node is offline, and after it."""
    config = mock_pve2_node.qemu.return_value.config
    config.return_value = _qemu_config(300, "BC:24:11:00:03:00")
    await _setup(hass, mock_config_entry)
    entry_id = mock_config_entry.entry_id

    # While pve2 is offline, VM 101 reports the MAC of VM 300, and waits for it
    _set_node_status(mock_proxmox_client, "pve2", OperationalStatus.OFFLINE)
    mock_proxmox_client._qemu_mocks[101].config.return_value = _qemu_config(
        101, "BC:24:11:00:03:00"
    )
    await _tick(hass, freezer, STATUS_UPDATE_INTERVAL)
    await _tick(hass, freezer, GUEST_MAC_UPDATE_INTERVAL)
    assert _guest_connections(device_registry, entry_id, "vm_300") == _macs(
        "bc:24:11:00:03:00"
    )
    assert _guest_connections(device_registry, entry_id, "vm_101") == set()

    # A failed read after pve2 is back keeps the MACs read before
    _set_node_status(mock_proxmox_client, "pve2", OperationalStatus.ONLINE)
    mock_proxmox_client._qemu_mocks[101].config.return_value = QemuConfig()
    config.side_effect = ProxmoxConnectionError("Connection lost")
    await _tick(hass, freezer, STATUS_UPDATE_INTERVAL)
    await _tick(hass, freezer, GUEST_MAC_UPDATE_INTERVAL)
    assert _guest_connections(device_registry, entry_id, "vm_300") == _macs(
        "bc:24:11:00:03:00"
    )


async def test_deleted_guest_forgotten(
    hass: HomeAssistant,
    mock_proxmox_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new guest with the vmid of a deleted one doesn't get its MACs."""
    config = mock_proxmox_client._qemu_mocks[101].config
    config.return_value = _qemu_config(101, "BC:24:11:00:01:02")
    await _setup(hass, mock_config_entry)

    node = mock_proxmox_client._node_mock
    vms = node.qemu_all.return_value
    resources = mock_proxmox_client.cluster_resources.resources
    node.qemu_all.return_value = vms[:1]
    mock_proxmox_client.cluster_resources.resources = [
        resource for resource in resources if resource.id != "qemu/101"
    ]
    await _tick(hass, freezer, STATUS_UPDATE_INTERVAL)
    await _tick(hass, freezer, GUEST_MAC_UPDATE_INTERVAL)

    # The first read of the new VM 101 fails
    node.qemu_all.return_value = vms
    mock_proxmox_client.cluster_resources.resources = resources
    config.side_effect = ProxmoxConnectionError("Connection lost")
    await _tick(hass, freezer, STATUS_UPDATE_INTERVAL)
    await _tick(hass, freezer, GUEST_MAC_UPDATE_INTERVAL)

    assert (
        _guest_connections(device_registry, mock_config_entry.entry_id, "vm_101")
        == set()
    )
