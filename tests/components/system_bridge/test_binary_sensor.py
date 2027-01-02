"""Tests for the System Bridge binary sensor platform."""

from collections.abc import Generator
from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from systembridgeconnector.exceptions import ConnectionClosedException
from systembridgeconnector.models.fixtures.modules.services import FIXTURE_SERVICES
from systembridgeconnector.models.fixtures.modules.system import FIXTURE_SYSTEM
from systembridgeconnector.models.modules import Module
from systembridgeconnector.models.modules.services import ServiceProvider, Services

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.system_bridge.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration

SERVICES_BUSY_ENTITY_ID = "binary_sensor.hostname_busy"
IDLE_SERVICES = Services(
    providers=[ServiceProvider(id="dot")],
    items=[replace(FIXTURE_SERVICES.items[0], busy=False)],
)


@pytest.fixture(autouse=True)
def binary_sensor_only() -> Generator[None]:
    """Enable only the binary sensor platform."""
    with patch(
        "homeassistant.components.system_bridge.PLATFORMS",
        [Platform.BINARY_SENSOR],
    ):
        yield


@pytest.mark.usefixtures(
    "mock_version", "mock_websocket_client", "entity_registry_enabled_by_default"
)
async def test_binary_sensor_platform(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setup of the binary sensor platform."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_version")
async def test_binary_sensor_platform_no_battery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test setup of the binary sensor platform without battery data."""
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value, battery=None
    )
    mock_websocket_client.listen.side_effect = None
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("binary_sensor.hostname_session_lock")
    assert not hass.states.get("binary_sensor.hostname_ac_power")
    assert not hass.states.get("binary_sensor.hostname_charging")


@pytest.mark.parametrize(
    "entity_id",
    ["binary_sensor.hostname_ac_power", "binary_sensor.hostname_charging"],
)
@pytest.mark.usefixtures("init_integration")
async def test_binary_sensor_battery_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
) -> None:
    """Test battery binary sensors are unknown when the battery data goes missing."""
    await mock_config_entry.runtime_data.async_handle_module(Module.BATTERY, None)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("locked", "expected_state"),
    [
        pytest.param(True, STATE_OFF, id="locked"),
        pytest.param(False, STATE_ON, id="unlocked"),
        pytest.param(None, STATE_UNKNOWN, id="unknown"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_session_lock(
    hass: HomeAssistant,
    mock_websocket_client: MagicMock,
    locked: bool | None,
    expected_state: str,
) -> None:
    """Test the session lock is on when unlocked, as the lock device class expects."""
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]

    await callback(Module.SYSTEM, replace(FIXTURE_SYSTEM, locked=locked))
    await hass.async_block_till_done()

    assert (state := hass.states.get("binary_sensor.hostname_session_lock"))
    assert state.state == expected_state


@pytest.mark.parametrize(
    "entity_id",
    [
        "binary_sensor.hostname_camera_in_use",
        "binary_sensor.hostname_pending_reboot",
        "binary_sensor.hostname_session_lock",
        "binary_sensor.hostname_update",
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_system_data_missing(
    hass: HomeAssistant,
    mock_websocket_client: MagicMock,
    entity_id: str,
) -> None:
    """Test system binary sensors are unavailable while system data is missing."""
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    assert (state := hass.states.get(entity_id))
    expected_state = state.state
    assert expected_state != STATE_UNAVAILABLE

    await callback(Module.SYSTEM, None)
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE

    await callback(Module.SYSTEM, FIXTURE_SYSTEM)
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id))
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("services", "expected_state"),
    [
        pytest.param(
            replace(IDLE_SERVICES, busy=FIXTURE_SERVICES.busy),
            STATE_ON,
            id="busy_list",
        ),
        pytest.param(
            replace(IDLE_SERVICES, items=FIXTURE_SERVICES.items[:1]),
            STATE_ON,
            id="busy_item",
        ),
        pytest.param(IDLE_SERVICES, STATE_OFF, id="idle"),
        pytest.param(
            replace(IDLE_SERVICES, errors=FIXTURE_SERVICES.errors),
            STATE_UNAVAILABLE,
            id="idle_partial_error",
        ),
        pytest.param(
            replace(
                IDLE_SERVICES,
                busy=FIXTURE_SERVICES.busy,
                errors=FIXTURE_SERVICES.errors,
            ),
            STATE_ON,
            id="busy_partial_error",
        ),
        pytest.param(FIXTURE_SERVICES, STATE_UNAVAILABLE, id="busy_provider_error"),
        pytest.param(
            replace(IDLE_SERVICES, providers=FIXTURE_SERVICES.providers),
            STATE_UNAVAILABLE,
            id="idle_provider_error",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_services_busy(
    hass: HomeAssistant,
    mock_websocket_client: MagicMock,
    services: Services,
    expected_state: str,
) -> None:
    """Test Busy is on while a service is busy and every provider can be read."""
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]

    await callback(Module.SERVICES, services)
    await hass.async_block_till_done()

    assert (state := hass.states.get(SERVICES_BUSY_ENTITY_ID))
    assert state.state == expected_state


@pytest.mark.usefixtures("mock_version")
async def test_services_busy_follows_providers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Busy is added with the first provider and removed with the last."""
    mock_websocket_client.listen.side_effect = None
    await setup_integration(hass, mock_config_entry)
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    assert not hass.states.get(SERVICES_BUSY_ENTITY_ID)

    await callback(Module.SERVICES, Services())
    await hass.async_block_till_done()
    assert not hass.states.get(SERVICES_BUSY_ENTITY_ID)

    for services in (IDLE_SERVICES, Services(), IDLE_SERVICES):
        await callback(Module.SERVICES, services)
        await hass.async_block_till_done()
        assert bool(hass.states.get(SERVICES_BUSY_ENTITY_ID)) is bool(
            services.providers
        )
        assert bool(entity_registry.async_get(SERVICES_BUSY_ENTITY_ID)) is bool(
            services.providers
        )


@pytest.mark.usefixtures("mock_version")
async def test_services_busy_after_reconnect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Busy waits for new services data after reconnecting."""
    mock_websocket_client.listen.side_effect = None
    await setup_integration(hass, mock_config_entry)
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(Module.SERVICES, IDLE_SERVICES)
    await hass.async_block_till_done()

    assert (state := hass.states.get(SERVICES_BUSY_ENTITY_ID))
    assert state.state == STATE_OFF

    mock_websocket_client.listen.side_effect = ConnectionClosedException
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_websocket_client.listen.side_effect = None
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get("binary_sensor.hostname_session_lock"))
    assert state.state != STATE_UNAVAILABLE
    assert (state := hass.states.get(SERVICES_BUSY_ENTITY_ID))
    assert state.state == STATE_UNAVAILABLE
    assert entity_registry.async_get(SERVICES_BUSY_ENTITY_ID)

    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(Module.SERVICES, replace(IDLE_SERVICES, busy=FIXTURE_SERVICES.busy))
    await hass.async_block_till_done()

    assert (state := hass.states.get(SERVICES_BUSY_ENTITY_ID))
    assert state.state == STATE_ON


@pytest.mark.usefixtures("mock_version")
async def test_services_busy_registry_after_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Busy is only removed once services data shows there are no providers."""
    mock_config_entry.add_to_hass(hass)
    entry = entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        f"{FIXTURE_SYSTEM.uuid}_services_busy",
        config_entry=mock_config_entry,
        translation_key="services_busy",
        suggested_object_id="hostname_busy",
    )
    mock_websocket_client.listen.side_effect = None

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get(entry.entity_id)

    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(Module.SERVICES, Services())
    await hass.async_block_till_done()
    assert not entity_registry.async_get(entry.entity_id)


@pytest.mark.usefixtures("mock_version")
async def test_services_busy_waits_for_system_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test Busy is added once there is system data to name it after."""
    mock_websocket_client.listen.side_effect = None
    await setup_integration(hass, mock_config_entry)
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]

    await callback(Module.SYSTEM, None)
    await callback(Module.SERVICES, IDLE_SERVICES)
    await hass.async_block_till_done()
    assert not hass.states.get(SERVICES_BUSY_ENTITY_ID)

    await callback(Module.SYSTEM, FIXTURE_SYSTEM)
    await hass.async_block_till_done()
    assert (state := hass.states.get(SERVICES_BUSY_ENTITY_ID))
    assert state.state == STATE_OFF
