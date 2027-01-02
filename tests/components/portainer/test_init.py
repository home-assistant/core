"""Test the Portainer initial specific behavior."""

import dataclasses
import logging
from types import MappingProxyType
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock

from aiohttp import ClientResponseError
from freezegun.api import FrozenDateTimeFactory
from pyportainer.exceptions import (
    PortainerAuthenticationError,
    PortainerConnectionError,
    PortainerError,
    PortainerNotFoundError,
    PortainerTimeoutError,
)
from pyportainer.models.docker import (
    DockerContainer,
    DockerContainerStats,
    EndpointStatus,
)
from pyportainer.models.docker_inspect import DockerInspect
from pyportainer.models.portainer import Endpoint
from pyportainer.models.stacks import Stack
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_array_fixture,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.portainer.const import DOMAIN, SUBENTRY_TYPE_ENVIRONMENT
from homeassistant.components.portainer.coordinator import DEFAULT_SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import (
    CONF_API_KEY,
    CONF_API_TOKEN,
    CONF_HOST,
    CONF_URL,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import setup_integration
from .conftest import MOCK_TEST_CONFIG, TEST_CONTAINER_ID, TEST_INSTANCE_ID


@pytest.mark.parametrize(
    ("exception", "expected_state"),
    [
        (PortainerAuthenticationError("bad creds"), ConfigEntryState.SETUP_ERROR),
        (PortainerConnectionError("cannot connect"), ConfigEntryState.SETUP_RETRY),
        (PortainerTimeoutError("timeout"), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_exceptions(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test the _async_setup."""
    mock_portainer_client.portainer_system_status.side_effect = exception
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is expected_state


async def test_migrations(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
) -> None:
    """Test migration from v1 config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "http://test_host",
            CONF_API_KEY: "test_key",
        },
        unique_id="1",
        version=1,
    )
    entry.add_to_hass(hass)
    assert entry.version == 1
    assert CONF_VERIFY_SSL not in entry.data
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert CONF_HOST not in entry.data
    assert CONF_API_KEY not in entry.data
    assert entry.data[CONF_URL] == "http://test_host"
    assert entry.data[CONF_API_TOKEN] == "test_key"
    assert entry.data[CONF_VERIFY_SSL] is True
    # Confirm we went through all current migrations
    assert entry.version == 5
    assert entry.unique_id == TEST_INSTANCE_ID


@pytest.mark.parametrize(
    ("identifier_suffix", "expected_result"),
    [
        ("", False),
        ("_1", False),
        ("_1_focused_einstein", False),
        ("_focused_einstein", False),
        ("_1_stack_1", False),
        ("_1_volume_myvolume", False),
        ("_1_unknown", True),
    ],
    ids=(
        "Server",
        "Endpoint",
        "Container",
        "Legacy container",
        "Stack",
        "Volume",
        "Stale device",
    ),
)
async def test_remove_config_entry_device(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    identifier_suffix: str,
    expected_result: bool,
) -> None:
    """Test manually removing a stale device."""
    assert await async_setup_component(hass, "config", {})
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    device_entry = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{mock_config_entry.entry_id}{identifier_suffix}")},
    )

    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device_entry.id)
    assert response["success"] == expected_result


async def test_migration_v3_to_v5(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test migration from v3 config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_URL: "http://test_host",
            CONF_API_TOKEN: "test_key",
            CONF_VERIFY_SSL: True,
        },
        unique_id="1",
        version=3,
    )
    entry.add_to_hass(hass)
    assert entry.version == 3

    endpoint_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_endpoint_1")},
        name="Test Endpoint",
    )

    original_container_identifier = f"{entry.entry_id}_adguard"
    container_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, original_container_identifier)},
        via_device_id=endpoint_device.id,
        model="Container",
        name="Test Container",
    )

    container_entity = entity_registry.async_get_or_create(
        domain="switch",
        platform=DOMAIN,
        unique_id=f"{entry.entry_id}_adguard_container",
        config_entry=entry,
        device_id=container_device.id,
        original_name="Test Container Switch",
    )

    assert container_device.via_device_id == endpoint_device.id
    assert container_device.identifiers == {(DOMAIN, original_container_identifier)}
    assert container_entity.unique_id == f"{entry.entry_id}_adguard_container"

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 5

    # Fetch again, to assert the new identifiers
    container_after = device_registry.async_get(container_device.id)
    entity_after = entity_registry.async_get(container_entity.entity_id)

    assert container_after.identifiers == {
        (DOMAIN, original_container_identifier),
        (DOMAIN, f"{entry.entry_id}_1_adguard"),
    }
    assert entity_after.unique_id == f"{entry.entry_id}_1_adguard_container"


async def test_migration_v5_1_to_v5_2(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test migration of pre-subentry devices/entities into an environment subentry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_URL: "http://test_host",
            CONF_API_TOKEN: "test_key",
            CONF_VERIFY_SSL: True,
        },
        unique_id="1",
        version=5,
        minor_version=1,
    )
    entry.add_to_hass(hass)

    endpoint_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_1")},
        name="Test Endpoint",
    )
    # A device can carry identifiers from another domain if it was merged with
    # a device from a different integration; the migration must ignore those.
    device_registry.async_update_device(
        endpoint_device.id,
        new_identifiers=endpoint_device.identifiers | {("other_domain", "some_id")},
    )
    container_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_1_adguard")},
        via_device_id=endpoint_device.id,
        model="Container",
        name="Test Container",
    )

    container_entity = entity_registry.async_get_or_create(
        domain="switch",
        platform=DOMAIN,
        unique_id=f"{entry.entry_id}_adguard_container",
        config_entry=entry,
        device_id=container_device.id,
        original_name="Test Container Switch",
    )

    endpoint_entity = entity_registry.async_get_or_create(
        domain="sensor",
        platform=DOMAIN,
        unique_id=f"{entry.entry_id}_1_api_version",
        config_entry=entry,
        device_id=endpoint_device.id,
        original_name="Test Endpoint API Version",
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.minor_version == 3
    assert len(entry.subentries) == 1
    subentry = next(iter(entry.subentries.values()))
    assert subentry.subentry_type == SUBENTRY_TYPE_ENVIRONMENT
    assert subentry.unique_id == "1"

    endpoint_after = device_registry.async_get(endpoint_device.id)
    container_after = device_registry.async_get(container_device.id)
    entity_after = entity_registry.async_get(container_entity.entity_id)
    endpoint_entity_after = entity_registry.async_get(endpoint_entity.entity_id)
    assert endpoint_after.config_subentry_id == subentry.subentry_id
    assert container_after.config_subentry_id == subentry.subentry_id
    assert entity_after.config_subentry_id == subentry.subentry_id
    assert entity_after.unique_id == f"{entry.entry_id}_1_adguard_container"
    assert endpoint_entity_after.config_subentry_id == subentry.subentry_id
    assert endpoint_entity_after.unique_id == f"{entry.entry_id}_1_api_version"


@pytest.mark.parametrize(
    ("unique_id_suffix", "translation_key", "disabled_by", "expected_disabled_by"),
    [
        pytest.param(
            "1_image_disk_usage_total_size",
            "image_disk_usage_total_size",
            None,
            er.RegistryEntryDisabler.INTEGRATION,
            id="endpoint_disk_space",
        ),
        pytest.param(
            "1_volume_myvolume_volume_size",
            "volume_size",
            None,
            er.RegistryEntryDisabler.INTEGRATION,
            id="volume_size",
        ),
        pytest.param(
            "1_api_version",
            "api_version",
            None,
            None,
            id="not_disk_space",
        ),
        pytest.param(
            "1_image_disk_usage_total_size",
            "image_disk_usage_total_size",
            er.RegistryEntryDisabler.USER,
            er.RegistryEntryDisabler.USER,
            id="user_disabled",
        ),
    ],
)
async def test_migration_v5_2_to_v5_3(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    unique_id_suffix: str,
    translation_key: str,
    disabled_by: er.RegistryEntryDisabler | None,
    expected_disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test migration disables the disk space sensors."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_TEST_CONFIG,
        unique_id=TEST_INSTANCE_ID,
        version=5,
        minor_version=2,
    )
    entry.add_to_hass(hass)
    entity = entity_registry.async_get_or_create(
        domain="sensor",
        platform=DOMAIN,
        unique_id=f"{entry.entry_id}_{unique_id_suffix}",
        config_entry=entry,
        translation_key=translation_key,
        disabled_by=disabled_by,
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.minor_version == 3
    assert (entity_after := entity_registry.async_get(entity.entity_id))
    assert entity_after.disabled_by is expected_disabled_by


async def test_unload_entry(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_portainer_watcher: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test async_unload_entry."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state == ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state == ConfigEntryState.NOT_LOADED
    mock_portainer_watcher.stop.assert_called_once()


async def test_watcher_start_stop(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_portainer_watcher: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that watcher starts and stops on HA events."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    mock_portainer_watcher.start.assert_called_once()

    mock_portainer_watcher.stop.reset_mock()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    mock_portainer_watcher.stop.assert_called_once()


async def test_migration_v4_to_v5(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
) -> None:
    """Test v4 config entry migration updates unique_id."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_TEST_CONFIG,
        unique_id=MOCK_TEST_CONFIG[CONF_API_TOKEN],
        version=4,
    )
    entry.add_to_hass(hass)
    assert entry.version == 4
    assert entry.unique_id == MOCK_TEST_CONFIG[CONF_API_TOKEN]

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 5
    assert entry.unique_id == TEST_INSTANCE_ID


@pytest.mark.parametrize(
    ("exception", "state", "reason"),
    [
        pytest.param(
            PortainerAuthenticationError,
            ConfigEntryState.MIGRATION_ERROR,
            "An error occurred while trying to authenticate",
            id="authentication_error",
        ),
        pytest.param(
            PortainerConnectionError,
            ConfigEntryState.SETUP_RETRY,
            "An error occurred while trying to connect to the Portainer instance",
            id="connection_error",
        ),
        pytest.param(
            PortainerTimeoutError,
            ConfigEntryState.SETUP_RETRY,
            "A timeout occurred while trying to connect to the Portainer instance",
            id="timeout_error",
        ),
        pytest.param(
            PortainerError,
            ConfigEntryState.MIGRATION_ERROR,
            "Failed to fetch the Portainer instance ID",
            id="portainer_error",
        ),
        pytest.param(
            Exception("Some other error"),
            ConfigEntryState.MIGRATION_ERROR,
            None,
            id="unexpected_error",
        ),
    ],
)
async def test_migration_v4_to_v5_exceptions(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    exception: type[Exception],
    state: ConfigEntryState,
    reason: str | None,
) -> None:
    """Test v4 config entry migration updates unique_id."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_TEST_CONFIG,
        unique_id=MOCK_TEST_CONFIG[CONF_API_TOKEN],
        version=4,
    )
    entry.add_to_hass(hass)
    assert entry.version == 4
    assert entry.unique_id == MOCK_TEST_CONFIG[CONF_API_TOKEN]

    mock_portainer_client.portainer_system_status.side_effect = exception

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is state
    assert entry.reason == reason
    assert entry.version == 4


async def test_device_registry(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test devices are correctly registered."""
    await setup_integration(hass, mock_config_entry)

    device_entries = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    # Sort by identifier to ensure consistent order in snapshot
    assert sorted(device_entries, key=lambda x: list(x.identifiers)[0][1]) == snapshot


async def test_container_stack_device_links(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that stack-linked containers are nested under the correct stack device."""
    await setup_integration(hass, mock_config_entry)

    endpoint_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1"), mock_config_entry.entry_id
    )
    assert endpoint_device is not None

    dashy_stack_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1_stack_2"), mock_config_entry.entry_id
    )
    assert dashy_stack_device is not None
    assert dashy_stack_device.via_device_id == endpoint_device.id

    webstack_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1_stack_1"), mock_config_entry.entry_id
    )
    assert webstack_device is not None
    assert webstack_device.via_device_id == endpoint_device.id

    swarm_container_device = device_registry.async_get_device_by_identifier(
        (
            DOMAIN,
            f"{mock_config_entry.entry_id}_1_dashy_dashy.1.qgza68hnz4n1qvyz3iohynx05",
        ),
        mock_config_entry.entry_id,
    )
    assert swarm_container_device is not None
    assert swarm_container_device.via_device_id == dashy_stack_device.id

    compose_container_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1_serene_banach"),
        mock_config_entry.entry_id,
    )
    assert compose_container_device is not None
    assert compose_container_device.via_device_id == webstack_device.id

    standalone_container_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1_focused_einstein"),
        mock_config_entry.entry_id,
    )

    assert standalone_container_device is not None
    assert standalone_container_device.via_device_id == endpoint_device.id


async def test_docker_system_df_refresh_runs_on_ha_start(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test docker system df coordinator refreshes DF data on HA start."""
    await setup_integration(hass, mock_config_entry)

    assert (
        state := hass.states.get("sensor.my_environment_image_disk_usage_total_size")
    )
    assert state.state != STATE_UNAVAILABLE


async def test_new_endpoint_callback(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test new endpoint creates entities after refresh."""
    mock_portainer_client.get_endpoints.return_value = []
    await setup_integration(hass, mock_config_entry)
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    # Only the Portainer server entities exist without endpoints. The platforms
    # set up in parallel, so the order of the entities is not fixed.
    assert {entity.unique_id for entity in entities} == {
        f"{mock_config_entry.entry_id}_check_image_updates",
        f"{mock_config_entry.entry_id}_server_update",
    }

    mock_portainer_client.get_endpoints.return_value = [
        Endpoint.from_dict(endpoint)
        for endpoint in cast(
            list[dict[str, Any]],
            await async_load_json_array_fixture(hass, "endpoints.json", DOMAIN),
        )
        if endpoint["Status"] == EndpointStatus.UP
    ]

    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert len(entities) > 0

    # The endpoint and its stacks are discovered together on this refresh, so
    # the stack device must resolve the freshly-created endpoint device as its
    # via device instead of racing its creation.
    endpoint_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1"), mock_config_entry.entry_id
    )
    assert endpoint_device is not None

    stack_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1_stack_2"),
        mock_config_entry.entry_id,
    )
    assert stack_device is not None
    assert stack_device.via_device_id == endpoint_device.id


async def test_non_docker_endpoint_skipped(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a configured Kubernetes environment is skipped without failing setup."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType({}),
            subentry_type=SUBENTRY_TYPE_ENVIRONMENT,
            title="my-kubernetes",
            unique_id="7",
        ),
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert 7 not in mock_config_entry.runtime_data.data
    assert 1 in mock_config_entry.runtime_data.data
    assert 7 not in {
        call.args[0] for call in mock_portainer_client.get_containers.call_args_list
    }
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{mock_config_entry.entry_id}_7"), mock_config_entry.entry_id
        )
        is None
    )


async def test_removed_endpoint_stops_event_listener(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_portainer_event_listeners: dict[int, MagicMock],
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removed endpoint's Docker event listener is stopped and dropped."""
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    assert 1 in coordinator._event_listeners

    mock_portainer_client.get_endpoints.return_value = []
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_portainer_event_listeners[1].stop.assert_called_once()
    assert 1 not in coordinator._event_listeners


async def test_new_container_callback(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test new container creates entities after refresh."""
    mock_portainer_client.get_containers.return_value = []
    await setup_integration(hass, mock_config_entry)
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    mock_portainer_client.get_containers.return_value = [
        DockerContainer.from_dict(container)
        for container in cast(
            list[dict[str, Any]],
            await async_load_json_array_fixture(hass, "containers.json", DOMAIN),
        )
        if "/focused_einstein" in container["Names"]
    ]

    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    ) > len(entities)


async def test_swarm_stacks_fetched_by_swarm_id(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test Swarm manager calls get_stacks with both IDs."""
    await setup_integration(hass, mock_config_entry)

    calls = mock_portainer_client.get_stacks.call_args_list
    # Expect exactly two calls: one by endpoint_id, one by swarm_id
    assert len(calls) == 2
    assert calls[0].kwargs == {"endpoint_id": 1}
    assert calls[1].kwargs == {"endpoint_id": 1, "swarm_id": "swarm-cluster-id"}


async def test_new_stack_callback(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test new stack creates entities after refresh."""
    mock_portainer_client.get_stacks.return_value = []
    await setup_integration(hass, mock_config_entry)
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    mock_portainer_client.get_stacks.return_value = [
        Stack.from_dict(stack)
        for stack in cast(
            list[dict[str, Any]],
            await async_load_json_array_fixture(hass, "stacks.json", DOMAIN),
        )
        if stack["Name"] == "webstack"
    ]

    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    ) > len(entities)


async def test_stack_recreated_with_new_id(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a stack recreated with the same name but a new ID re-registers its device.

    The stack device identifier and a container's via device are keyed by the stack
    ID, so a stack recreated with a new ID must be detected as new and its device
    registered before a container in it resolves the stack as its via device. Tracking
    only the name would skip registration and the via device lookup would then raise,
    aborting the refresh.
    """
    await setup_integration(hass, mock_config_entry)

    endpoint_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1"), mock_config_entry.entry_id
    )
    assert endpoint_device is not None
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{mock_config_entry.entry_id}_1_stack_1"),
            mock_config_entry.entry_id,
        )
        is not None
    )

    stacks = cast(
        list[dict[str, Any]],
        await async_load_json_array_fixture(hass, "stacks.json", DOMAIN),
    )
    for stack in stacks:
        if stack["Name"] == "webstack":
            stack["Id"] = 99
    mock_portainer_client.get_stacks.return_value = [
        Stack.from_dict(stack) for stack in stacks
    ]

    containers = cast(
        list[dict[str, Any]],
        await async_load_json_array_fixture(hass, "containers.json", DOMAIN),
    )
    new_container = {
        **next(c for c in containers if c["Names"] == ["/serene_banach"]),
        "Names": ["/brave_newton"],
        "Id": "cc97facfb3b3ed4cd362c1e88fc89a53908ad05fb3a4103bca3f9b28292d14bf",
    }
    mock_portainer_client.get_containers.return_value = [
        DockerContainer.from_dict(container)
        for container in (*containers, new_container)
    ]

    coordinator = mock_config_entry.runtime_data
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert coordinator.last_update_success

    new_stack_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1_stack_99"),
        mock_config_entry.entry_id,
    )
    assert new_stack_device is not None
    assert new_stack_device.via_device_id == endpoint_device.id

    new_container_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1_brave_newton"),
        mock_config_entry.entry_id,
    )
    assert new_container_device is not None
    assert new_container_device.via_device_id == new_stack_device.id


def _http_error(status: int) -> PortainerConnectionError:
    """Return the error the library raises for an HTTP error status."""
    error = PortainerConnectionError(str(status))
    error.__cause__ = ClientResponseError(Mock(), (), status=status)
    return error


async def test_container_inspect_error_keeps_other_containers(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a container that can't be inspected doesn't affect the others."""
    caplog.set_level(logging.INFO)
    inspect = mock_portainer_client.inspect_container.return_value

    def _inspect(endpoint_id: int, container_id: str) -> DockerInspect:
        if container_id == TEST_CONTAINER_ID:
            raise _http_error(500)
        return inspect

    mock_portainer_client.inspect_container.side_effect = _inspect

    await setup_integration(hass, mock_config_entry)
    assert (
        caplog.text.count("Unable to inspect container practical_morse on endpoint 1:")
        == 1
    )

    # Both fixture endpoints share stack IDs, which logs duplicates at setup
    caplog.clear()
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Unable to inspect container" not in caplog.text
    # Only counted in its stack until it can be inspected
    assert hass.states.get("sensor.practical_morse_state") is None
    assert (state := hass.states.get("sensor.focused_einstein_state"))
    assert state.state == "running"

    mock_portainer_client.inspect_container.side_effect = None
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        caplog.text.count("Container practical_morse on endpoint 1 can be inspected")
        == 1
    )
    # Including the entities that need the inspect data to be added
    for entity_id in (
        "sensor.practical_morse_state",
        "sensor.practical_morse_health",
        "sensor.practical_morse_restart_count",
        "binary_sensor.practical_morse_out_of_memory",
    ):
        assert (state := hass.states.get(entity_id)), entity_id
        assert state.state != STATE_UNAVAILABLE
    assert "does not generate unique IDs" not in caplog.text


async def test_known_container_with_inspect_error(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test only entities with inspect data are unavailable when it fails."""
    inspect_entity_ids = (
        "sensor.practical_morse_health",
        "sensor.practical_morse_started",
        "sensor.practical_morse_restart_count",
        "sensor.practical_morse_last_exit_code",
        "binary_sensor.practical_morse_out_of_memory",
    )
    await setup_integration(hass, mock_config_entry)
    before = {
        state.entity_id: state.state
        for entity_id in inspect_entity_ids
        if (state := hass.states.get(entity_id))
    }
    assert set(before) == set(inspect_entity_ids)
    assert STATE_UNAVAILABLE not in before.values()
    # Both fixture endpoints share stack IDs, which logs duplicates at setup
    caplog.clear()

    containers = mock_portainer_client.get_containers.return_value
    for side_effect, container_state, expected in (
        (_http_error(500), "paused", dict.fromkeys(before, STATE_UNAVAILABLE)),
        (None, "running", before),
    ):
        mock_portainer_client.inspect_container.side_effect = side_effect
        mock_portainer_client.get_containers.return_value = [
            dataclasses.replace(container, state=container_state)
            for container in containers
        ]
        freezer.tick(DEFAULT_SCAN_INTERVAL)
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)

        for entity_id, expected_state in expected.items():
            assert (state := hass.states.get(entity_id))
            assert state.state == expected_state, entity_id
        assert (state := hass.states.get("sensor.practical_morse_state"))
        assert state.state == container_state
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize(
    "remove_device",
    [
        pytest.param(False, id="keep_device"),
        pytest.param(True, id="remove_device"),
    ],
)
async def test_container_removed_before_inspect(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    remove_device: bool,
) -> None:
    """Test a known container removed after it was listed doesn't affect others."""
    await setup_integration(hass, mock_config_entry)

    inspect = mock_portainer_client.inspect_container.return_value
    stats = mock_portainer_client.container_stats.return_value

    def _inspect(endpoint_id: int, container_id: str) -> DockerInspect:
        if container_id == TEST_CONTAINER_ID:
            raise PortainerNotFoundError("404")
        return inspect

    def _stats(endpoint_id: int, container_id: str) -> DockerContainerStats:
        if container_id == TEST_CONTAINER_ID:
            raise PortainerNotFoundError("404")
        return stats

    mock_portainer_client.inspect_container.side_effect = _inspect
    mock_portainer_client.container_stats.side_effect = _stats
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get("sensor.practical_morse_state"))
    assert state.state == STATE_UNAVAILABLE
    assert (state := hass.states.get("sensor.focused_einstein_state"))
    assert state.state == "running"

    if remove_device:
        assert await async_setup_component(hass, "config", {})
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{mock_config_entry.entry_id}_1_practical_morse"),
            config_entry_id=mock_config_entry.entry_id,
        )
        assert device
        ws_client = await hass_ws_client(hass)
        response = await ws_client.remove_device(device.id)
        assert response["success"]
        await hass.async_block_till_done()
        assert hass.states.get("sensor.practical_morse_state") is None

    # A replacement with the same name uses the entities that were already added,
    # or adds them again if the user removed the device
    # Both fixture endpoints share stack IDs, which logs duplicates at setup
    caplog.clear()
    mock_portainer_client.get_containers.return_value = [
        dataclasses.replace(container, id="replacement")
        if container.id == TEST_CONTAINER_ID
        else container
        for container in mock_portainer_client.get_containers.return_value
    ]
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get("sensor.practical_morse_state"))
    assert state.state == "running"
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize(
    ("exception", "expected_count"),
    [
        pytest.param(_http_error(500), "2", id="server_error"),
        pytest.param(PortainerNotFoundError("404"), "1", id="removed"),
    ],
)
async def test_stack_count_with_inspect_error(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: PortainerError,
    expected_count: str,
) -> None:
    """Test a removed container isn't counted in its stack, a broken one is."""
    container_id = next(
        container.id
        for container in mock_portainer_client.get_containers.return_value
        if container.names == ["/serene_banach"]
    )
    inspect = mock_portainer_client.inspect_container.return_value

    def _inspect(endpoint_id: int, inspected_id: str) -> DockerInspect:
        if inspected_id == container_id:
            raise exception
        return inspect

    mock_portainer_client.inspect_container.side_effect = _inspect

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get("sensor.webstack_containers"))
    assert state.state == expected_count


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(_http_error(403), id="forbidden"),
        pytest.param(PortainerConnectionError("unreachable"), id="unreachable"),
        pytest.param(PortainerTimeoutError("timeout"), id="timeout"),
    ],
)
async def test_inspect_error_not_specific_to_container(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    exception: PortainerError,
) -> None:
    """Test other inspect errors still make the endpoint unavailable."""
    await setup_integration(hass, mock_config_entry)

    mock_portainer_client.inspect_container.side_effect = exception
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get("sensor.focused_einstein_state"))
    assert state.state == STATE_UNAVAILABLE
