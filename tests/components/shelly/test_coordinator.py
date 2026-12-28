"""Tests for Shelly coordinator."""

from datetime import timedelta
import logging
from typing import Any
from unittest.mock import AsyncMock, Mock, call, patch

from aioshelly.const import MODEL_2PM_G3, MODEL_BULB, MODEL_BUTTON1
from aioshelly.exceptions import DeviceConnectionError, InvalidAuthError, RpcCallError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    async_load_json_object_fixture,
    mock_restore_cache,
)

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.shelly import MacAddressMismatchError
from homeassistant.components.shelly.const import (
    ATTR_CHANNEL,
    ATTR_CLICK_TYPE,
    ATTR_DEVICE,
    ATTR_GENERATION,
    CONF_BLE_SCANNER_MODE,
    CONF_SLEEP_PERIOD,
    DOMAIN,
    ENTRY_RELOAD_COOLDOWN,
    OTA_BEGIN,
    OTA_ERROR,
    OTA_PROGRESS,
    OTA_REBOOT_TIMEOUT,
    OTA_SUCCESS,
    RPC_RECONNECT_INTERVAL,
    UPDATE_PERIOD_MULTIPLIER,
    BLEScannerMode,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_ID,
    EVENT_HOMEASSISTANT_STOP,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import Event, HomeAssistant, State
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceRegistry
from homeassistant.helpers.entity_registry import EntityRegistry

from . import (
    MOCK_MAC,
    init_integration,
    inject_rpc_device_event,
    mock_block_device_push_update_failure,
    mock_polling_rpc_update,
    mock_rest_update,
    register_device,
    register_entity,
)

RECONNECT_ERROR = "The device could not be reconnected"
SHELLY_LOGGER = "homeassistant.components.shelly"
RELAY_BLOCK_ID = 0
LIGHT_BLOCK_ID = 2
SENSOR_BLOCK_ID = 3
DEVICE_BLOCK_ID = 4


async def test_block_reload_on_cfg_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block reload on config change."""
    await init_integration(hass, 1)
    # num_outputs is 2, devicename and channel name is used
    entity_id = "switch.test_name_channel_1"

    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "cfgChanged", 1)
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    # Make sure cfgChanged with None is ignored
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "cfgChanged", None)
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    # Wait for debouncer
    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id)

    # Generate config change from switch to light
    monkeypatch.setitem(
        mock_block_device.settings["relays"][RELAY_BLOCK_ID], "appliance_type", "light"
    )
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "cfgChanged", 2)
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    assert hass.states.get(entity_id)

    # Wait for debouncer
    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id) is None


async def test_block_no_reload_on_bulb_changes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block no reload on bulb mode/effect change."""
    monkeypatch.setitem(mock_block_device.shelly, "num_outputs", 1)
    # num_outputs is 1, device name is used
    entity_id = "switch.test_name"
    await init_integration(hass, 1, model=MODEL_BULB)

    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "cfgChanged", 1)
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    # Test no reload  on mode change
    monkeypatch.setitem(
        mock_block_device.settings["relays"][RELAY_BLOCK_ID], "appliance_type", "light"
    )
    monkeypatch.setattr(mock_block_device.blocks[LIGHT_BLOCK_ID], "mode", "white")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "cfgChanged", 2)
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    assert hass.states.get(entity_id)

    # Wait for debouncer
    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id)

    # Test no reload  on effect change
    monkeypatch.setattr(mock_block_device.blocks[LIGHT_BLOCK_ID], "effect", 1)
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "cfgChanged", 3)
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    assert hass.states.get(entity_id)

    # Wait for debouncer
    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id)


async def test_block_polling_auth_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block device polling authentication error."""
    monkeypatch.setattr(
        mock_block_device,
        "update",
        AsyncMock(side_effect=InvalidAuthError),
    )
    entry = await init_integration(hass, 1)

    assert entry.state is ConfigEntryState.LOADED

    # Move time to generate polling
    freezer.tick(timedelta(seconds=UPDATE_PERIOD_MULTIPLIER * 15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_block_rest_update_auth_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block REST update authentication error."""
    register_entity(hass, BINARY_SENSOR_DOMAIN, "test_name_cloud", "cloud")
    monkeypatch.setitem(mock_block_device.status, "cloud", {"connected": False})
    monkeypatch.setitem(mock_block_device.status, "uptime", 1)
    entry = await init_integration(hass, 1)

    monkeypatch.setattr(
        mock_block_device,
        "update_shelly",
        AsyncMock(side_effect=InvalidAuthError),
    )

    assert entry.state is ConfigEntryState.LOADED

    await mock_rest_update(hass, freezer)

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_block_sleeping_device_firmware_unsupported(
    hass: HomeAssistant,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test block sleeping device firmware not supported."""
    monkeypatch.setattr(mock_block_device, "firmware_supported", False)
    entry = await init_integration(hass, 1, sleep_period=3600)

    # Make device online
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert (
        DOMAIN,
        "firmware_unsupported_123456789ABC",
    ) in issue_registry.issues


async def test_block_polling_connection_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test block device polling connection error."""
    monkeypatch.setattr(
        mock_block_device,
        "update",
        AsyncMock(side_effect=DeviceConnectionError),
    )
    # num_outputs is 2, device name and channel name is used
    entity_id = "switch.test_name_channel_1"
    await init_integration(hass, 1)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    # Move time to generate polling
    freezer.tick(timedelta(seconds=UPDATE_PERIOD_MULTIPLIER * 15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE
    assert (
        SHELLY_LOGGER,
        logging.INFO,
        "Test name is unavailable: The device cannot be reached",
    ) in caplog.record_tuples


@pytest.mark.parametrize(
    ("exc", "message"),
    [
        pytest.param(
            DeviceConnectionError,
            "Test name is unavailable: The device cannot be reached",
            id="unreachable",
        ),
        pytest.param(
            MacAddressMismatchError,
            "Test name is unavailable: A different device responded at 10.10.10.11",
            id="mac_mismatch",
        ),
    ],
)
async def test_block_rest_update_connection_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    exc: Exception,
    message: str,
) -> None:
    """Test block REST update connection error."""
    entity_id = register_entity(hass, BINARY_SENSOR_DOMAIN, "test_name_cloud", "cloud")
    monkeypatch.setitem(mock_block_device.status, "cloud", {"connected": True})
    monkeypatch.setitem(mock_block_device.status, "uptime", 1)
    await init_integration(hass, 1)

    await mock_rest_update(hass, freezer)
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    monkeypatch.setattr(mock_block_device, "update_shelly", AsyncMock(side_effect=exc))
    await mock_rest_update(hass, freezer)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE
    assert (SHELLY_LOGGER, logging.INFO, message) in caplog.record_tuples


async def test_block_sleeping_device_no_periodic_updates(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block sleeping device no periodic updates."""
    entity_id = f"{SENSOR_DOMAIN}.test_name_temperature"
    monkeypatch.setitem(
        mock_block_device.settings,
        "sleep_mode",
        {"period": 60, "unit": "m"},
    )
    await init_integration(hass, 1, sleep_period=3600)

    # Make device online
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == "22.1"

    # Move time to generate polling
    freezer.tick(timedelta(seconds=UPDATE_PERIOD_MULTIPLIER * 3600))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE


async def test_block_device_push_updates_failure(
    hass: HomeAssistant,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test block device with push updates failure."""
    await init_integration(hass, 1)
    await mock_block_device_push_update_failure(hass, mock_block_device)

    # An update with COAP_PERIODIC type should clear the issue
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        domain=DOMAIN, issue_id=f"push_update_{MOCK_MAC}"
    )


async def test_block_button_click_event(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_block_device: Mock,
    events: list[Event],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block click event for Shelly button."""
    monkeypatch.setattr(mock_block_device.blocks[RELAY_BLOCK_ID], "sensor_ids", {})
    monkeypatch.setattr(
        mock_block_device.blocks[DEVICE_BLOCK_ID],
        "sensor_ids",
        {"inputEvent": "S", "inputEventCnt": 0},
    )
    entry = await init_integration(hass, 1, model=MODEL_BUTTON1, sleep_period=1000)

    # Make device online
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    device = dr.async_entries_for_config_entry(device_registry, entry.entry_id)[0]

    # Generate button click event
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data == {
        ATTR_DEVICE_ID: device.id,
        ATTR_DEVICE: "test-host",
        ATTR_CHANNEL: 1,
        ATTR_CLICK_TYPE: "single",
        ATTR_GENERATION: 1,
    }

    # Test ignore empty event
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "inputEvent", "")
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    mock_block_device.mock_update()
    await hass.async_block_till_done()

    assert len(events) == 1


async def test_rpc_reload_on_cfg_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC reload on config change."""
    entity_id = "switch.test_name_test_switch_0"
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    await init_integration(hass, 2)

    # Generate config change from switch to light
    monkeypatch.setitem(
        mock_rpc_device.config["sys"]["ui_data"], "consumption_types", ["lights"]
    )
    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "data": [],
                    "event": "config_changed",
                    "id": 1,
                    "ts": 1668522399.2,
                },
                {
                    "data": [],
                    "id": 2,
                    "ts": 1668522399.2,
                },
            ],
            "ts": 1668522399.2,
        },
    )
    await hass.async_block_till_done()

    assert hass.states.get(entity_id)

    # Wait for debouncer
    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id) is None


def _inject_config_changed(
    monkeypatch: pytest.MonkeyPatch, mock_rpc_device: Mock, component: str
) -> None:
    """Inject a config_changed event for a component."""
    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "component": component,
                    "event": "config_changed",
                    "restart_required": False,
                    "ts": 1668522399.2,
                    "cfg_rev": 16,
                },
            ],
            "ts": 1668522399.2,
        },
    )


@pytest.mark.parametrize(
    ("component", "changed", "reload_count"),
    [
        pytest.param("plugs_ui", {"leds"}, 0, id="plugs_ui"),
        pytest.param("plugpm_ui", {"leds"}, 0, id="plugpm_ui"),
        pytest.param("powerstrip_ui", {"leds"}, 0, id="powerstrip_ui"),
        pytest.param("ui", {"brightness"}, 0, id="wall_display_ui"),
        pytest.param("switch:0", {"in_locked"}, 0, id="switch_state_key"),
        pytest.param("switch:0", set(), 0, id="switch_no_change"),
        pytest.param("switch:0", {"name"}, 1, id="switch_other_key"),
        pytest.param("switch:0", {"in_locked", "name"}, 1, id="switch_mixed_keys"),
        pytest.param("cover:0", {"in_locked"}, 0, id="cover_state_key"),
        pytest.param("cover:0", {"name"}, 1, id="cover_other_key"),
        pytest.param(
            "thermostat:0",
            {"enable", "target_C", "target_F"},
            0,
            id="thermostat_state_keys",
        ),
        pytest.param("thermostat:0", {"type"}, 1, id="thermostat_other_key"),
    ],
)
async def test_rpc_cfg_change_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    component: str,
    changed: set[str],
    reload_count: int,
) -> None:
    """Test RPC config change refreshes the component config, reloads if needed."""
    mock_rpc_device.update_component_config.return_value = changed
    await init_integration(hass, 2)
    assert mock_rpc_device.initialize.call_count == 1

    _inject_config_changed(monkeypatch, mock_rpc_device, component)
    await hass.async_block_till_done()

    mock_rpc_device.update_component_config.assert_awaited_once_with(component)

    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_rpc_device.initialize.call_count == 1 + reload_count


@pytest.mark.parametrize(
    "event",
    [
        pytest.param(
            {"event": "config_changed", "ts": 1668522399.2}, id="no_component"
        ),
        pytest.param(
            {"component": "sys", "event": "config_changed", "ts": 1668522399.2},
            id="unsupported_component",
        ),
        pytest.param(
            {"component": "switch:1", "event": "component_added", "ts": 1668522399.2},
            id="component_added",
        ),
        pytest.param(
            {
                "component": "switch:0",
                "event": "component_removed",
                "ts": 1668522399.2,
            },
            id="component_removed",
        ),
    ],
)
async def test_rpc_reload_without_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    event: dict[str, Any],
) -> None:
    """Test RPC config or component change reloads the entry without a refresh."""
    await init_integration(hass, 2)

    inject_rpc_device_event(
        monkeypatch, mock_rpc_device, {"events": [event], "ts": 1668522399.2}
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_rpc_device.update_component_config.assert_not_awaited()
    assert mock_rpc_device.initialize.call_count == 2


@pytest.mark.parametrize(
    ("exception", "reauth_flows"),
    [
        (DeviceConnectionError, 0),
        (RpcCallError(999), 0),
        (InvalidAuthError, 1),
    ],
)
async def test_rpc_cfg_change_refresh_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
    reauth_flows: int,
) -> None:
    """Test RPC config change when refreshing the component config fails."""
    mock_rpc_device.update_component_config.side_effect = exception
    await init_integration(hass, 2)

    _inject_config_changed(monkeypatch, mock_rpc_device, "powerstrip_ui")
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # No reload, a reconnect fetches the full config
    assert mock_rpc_device.initialize.call_count == 1
    assert len(hass.config_entries.flow.async_progress()) == reauth_flows


async def test_rpc_reload_with_invalid_auth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC when InvalidAuthError is raising during config entry reload."""
    with patch(
        "homeassistant.components.shelly.coordinator.async_stop_scanner",
        side_effect=[None, InvalidAuthError, None],
    ):
        entry = await init_integration(hass, 2)

        inject_rpc_device_event(
            monkeypatch,
            mock_rpc_device,
            {
                "events": [
                    {
                        "data": [],
                        "event": "config_changed",
                        "id": 1,
                        "ts": 1668522399.2,
                    },
                    {
                        "data": [],
                        "id": 2,
                        "ts": 1668522399.2,
                    },
                ],
                "ts": 1668522399.2,
            },
        )

        await hass.async_block_till_done()

        # Move time to generate reconnect
        freezer.tick(timedelta(seconds=RPC_RECONNECT_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_rpc_connection_error_during_unload(
    hass: HomeAssistant, mock_rpc_device: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test RPC DeviceConnectionError suppressed during config entry unload."""
    entry = await init_integration(hass, 2)

    assert entry.state is ConfigEntryState.LOADED

    with patch(
        "homeassistant.components.shelly.coordinator.async_stop_scanner",
        side_effect=DeviceConnectionError,
    ):
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    assert "Error during shutdown for device" in caplog.text
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_rpc_call_error_stopping_scanner_during_unload(
    hass: HomeAssistant, mock_rpc_device: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test RPC call error stopping the BLE scanner does not fail the unload."""
    entry = await init_integration(hass, 2)

    assert entry.state is ConfigEntryState.LOADED

    with patch(
        "homeassistant.components.shelly.coordinator.async_stop_scanner",
        side_effect=RpcCallError(-109, "shutting down in 935 ms"),
    ):
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    assert "Error stopping BLE scanner for device" in caplog.text
    assert entry.state is ConfigEntryState.NOT_LOADED
    mock_rpc_device.shutdown.assert_called_once()


async def test_block_shutdown_on_ha_stop(
    hass: HomeAssistant,
    mock_block_device: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the device is shut down when Home Assistant stops."""
    await init_integration(hass, 1)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert "Stopping RPC device coordinator for Test name" in caplog.text
    mock_block_device.shutdown.assert_called()


async def test_rpc_click_event(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_rpc_device: Mock,
    events: list[Event],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC click event."""
    entry = await init_integration(hass, 2)

    device = dr.async_entries_for_config_entry(device_registry, entry.entry_id)[0]

    # Generate config change from switch to light
    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "data": [],
                    "event": "single_push",
                    "id": 0,
                    "ts": 1668522399.2,
                }
            ],
            "ts": 1668522399.2,
        },
    )
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data == {
        ATTR_DEVICE_ID: device.id,
        ATTR_DEVICE: "test-host",
        ATTR_CHANNEL: 1,
        ATTR_CLICK_TYPE: "single_push",
        ATTR_GENERATION: 2,
    }


async def test_rpc_ignore_virtual_click_event(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_rpc_device: Mock,
    events: list[Event],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC virtual click events triggered by integration."""
    await init_integration(hass, 2)

    # Generate a virtual button event
    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "component": "button:200",
                    "id": 200,
                    "event": "single_push",
                    "ts": 1757358109.89,
                }
            ],
            "ts": 757358109.89,
        },
    )
    await hass.async_block_till_done()

    assert len(events) == 0

    # Generate valid event
    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "data": [],
                    "event": "single_push",
                    "id": 0,
                    "ts": 1668522399.2,
                }
            ],
            "ts": 1668522399.2,
        },
    )
    await hass.async_block_till_done()

    assert len(events) == 1


async def test_rpc_update_entry_sleep_period(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC update entry sleep period."""
    monkeypatch.setattr(mock_rpc_device, "connected", False)
    monkeypatch.setitem(mock_rpc_device.status["sys"], "wakeup_period", 600)
    entry = await init_integration(hass, 2, sleep_period=600)
    register_entity(
        hass,
        SENSOR_DOMAIN,
        "test_name_temperature",
        "temperature:0-temperature_tc",
        entry,
    )

    # Make device online
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.data[CONF_SLEEP_PERIOD] == 600

    # Move time to generate sleep period update
    monkeypatch.setitem(mock_rpc_device.status["sys"], "wakeup_period", 3600)
    freezer.tick(timedelta(seconds=600 * UPDATE_PERIOD_MULTIPLIER))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.data[CONF_SLEEP_PERIOD] == 3600


async def test_rpc_sleeping_device_no_periodic_updates(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC sleeping device no periodic updates."""
    entity_id = f"{SENSOR_DOMAIN}.test_name_temperature"
    monkeypatch.setattr(mock_rpc_device, "connected", False)
    monkeypatch.setitem(mock_rpc_device.status["sys"], "wakeup_period", 1000)
    entry = await init_integration(hass, 2, sleep_period=1000)
    register_entity(
        hass,
        SENSOR_DOMAIN,
        "test_name_temperature",
        "temperature:0-temperature_tc",
        entry,
    )

    # Make device online
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == "22.9"

    # Move time to generate polling
    freezer.tick(timedelta(seconds=UPDATE_PERIOD_MULTIPLIER * 1000))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE


async def test_rpc_sleeping_device_firmware_unsupported(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test RPC sleeping device firmware not supported."""
    monkeypatch.setattr(mock_rpc_device, "connected", False)
    monkeypatch.setattr(mock_rpc_device, "firmware_supported", False)
    entry = await init_integration(hass, 2, sleep_period=3600)

    # Make device online
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert (
        DOMAIN,
        "firmware_unsupported_123456789ABC",
    ) in issue_registry.issues


async def test_rpc_reconnect_auth_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC reconnect authentication error."""
    entry = await init_integration(hass, 2)

    monkeypatch.setattr(mock_rpc_device, "connected", False)
    monkeypatch.setattr(
        mock_rpc_device,
        "initialize",
        AsyncMock(
            side_effect=InvalidAuthError,
        ),
    )

    assert entry.state is ConfigEntryState.LOADED

    # Move time to generate reconnect
    freezer.tick(timedelta(seconds=RPC_RECONNECT_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_rpc_polling_auth_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC polling authentication error."""
    register_entity(hass, SENSOR_DOMAIN, "test_name_rssi", "wifi-rssi")
    entry = await init_integration(hass, 2)

    monkeypatch.setattr(
        mock_rpc_device,
        "poll",
        AsyncMock(
            side_effect=InvalidAuthError,
        ),
    )

    assert entry.state is ConfigEntryState.LOADED

    await mock_polling_rpc_update(hass, freezer)

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


@pytest.mark.parametrize("exc", [DeviceConnectionError, MacAddressMismatchError])
async def test_rpc_reconnect_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    exc: Exception,
) -> None:
    """Test RPC reconnect error."""
    entity_id = "switch.test_name_test_switch_0"
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    await init_integration(hass, 2)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    monkeypatch.setattr(mock_rpc_device, "connected", False)
    monkeypatch.setattr(mock_rpc_device, "initialize", AsyncMock(side_effect=exc))

    # Move time to generate reconnect
    freezer.tick(timedelta(seconds=RPC_RECONNECT_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE
    assert (
        SHELLY_LOGGER,
        logging.INFO,
        f"Test name is unavailable: {RECONNECT_ERROR}",
    ) in caplog.record_tuples


def _inject_ota_event(
    monkeypatch: pytest.MonkeyPatch, mock_rpc_device: Mock, event_type: str
) -> None:
    """Inject an OTA event for rpc device."""
    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [{"event": event_type, "id": 1, "ts": 1668522399.2}],
            "ts": 1668522399.2,
        },
    )


async def _mock_rpc_device_rebooting(
    hass: HomeAssistant, mock_rpc_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Disconnect the rpc device and fail to reconnect while it reboots."""
    monkeypatch.setattr(mock_rpc_device, "connected", False)
    monkeypatch.setattr(mock_rpc_device, "initialized", False)
    monkeypatch.setattr(
        mock_rpc_device, "initialize", AsyncMock(side_effect=DeviceConnectionError)
    )
    mock_rpc_device.mock_disconnected()
    await hass.async_block_till_done()


@pytest.mark.parametrize("event_type", [OTA_BEGIN, OTA_PROGRESS, OTA_SUCCESS])
async def test_rpc_reconnect_error_during_ota_reboot(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    event_type: str,
) -> None:
    """Test RPC reconnect error is not logged while the device reboots after OTA."""
    entity_id = "switch.test_name_test_switch_0"
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    await init_integration(hass, 2)

    _inject_ota_event(monkeypatch, mock_rpc_device, event_type)
    await _mock_rpc_device_rebooting(hass, mock_rpc_device, monkeypatch)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE
    assert RECONNECT_ERROR not in caplog.text

    # Device did not come back after the firmware update
    freezer.tick(timedelta(seconds=OTA_REBOOT_TIMEOUT))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE
    assert RECONNECT_ERROR in caplog.text


async def test_rpc_reconnect_error_after_ota_error(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test RPC reconnect error is logged when the OTA update failed."""
    await init_integration(hass, 2)

    _inject_ota_event(monkeypatch, mock_rpc_device, OTA_BEGIN)
    _inject_ota_event(monkeypatch, mock_rpc_device, OTA_ERROR)
    await _mock_rpc_device_rebooting(hass, mock_rpc_device, monkeypatch)

    assert RECONNECT_ERROR in caplog.text


async def test_rpc_reconnect_error_after_ota_reboot_completed(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test RPC reconnect error is logged once the device is back after OTA."""
    await init_integration(hass, 2)

    _inject_ota_event(monkeypatch, mock_rpc_device, OTA_SUCCESS)
    mock_rpc_device.mock_initialized()
    await hass.async_block_till_done()
    await _mock_rpc_device_rebooting(hass, mock_rpc_device, monkeypatch)

    assert RECONNECT_ERROR in caplog.text


@pytest.mark.parametrize(
    "exc",
    [
        pytest.param(DeviceConnectionError, id="device_connection_error"),
        pytest.param(RpcCallError(-109, "shutting down"), id="rpc_call_error"),
    ],
)
async def test_rpc_error_running_connected_events(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    exc: Exception,
) -> None:
    """Test RPC error while running connected events."""
    entity_id = "switch.test_name_test_switch_0"
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    with patch(
        "homeassistant.components.shelly.coordinator.async_ensure_ble_enabled",
        side_effect=exc,
    ):
        await init_integration(
            hass, 2, options={CONF_BLE_SCANNER_MODE: BLEScannerMode.ACTIVE}
        )

    assert "Error running connected events for device" in caplog.text

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE

    # Move time to generate reconnect without error
    freezer.tick(timedelta(seconds=RPC_RECONNECT_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("exc", "level", "message"),
    [
        pytest.param(
            DeviceConnectionError,
            logging.INFO,
            "Test name is unavailable: The device cannot be reached",
            id="unreachable",
        ),
        pytest.param(
            RpcCallError(999),
            logging.ERROR,
            "Error fetching Test name data: An error occurred while retrieving "
            "data from Test name",
            id="rpc_call_error",
        ),
    ],
)
async def test_rpc_polling_connection_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    exc: Exception,
    level: int,
    message: str,
) -> None:
    """Test RPC polling connection error."""
    entity_id = register_entity(hass, SENSOR_DOMAIN, "test_name_rssi", "wifi-rssi")
    await init_integration(hass, 2)

    monkeypatch.setattr(
        mock_rpc_device,
        "poll",
        AsyncMock(side_effect=exc),
    )

    assert (state := hass.states.get(entity_id))
    assert state.state == "-63"

    await mock_polling_rpc_update(hass, freezer)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE
    assert (SHELLY_LOGGER, level, message) in caplog.record_tuples


async def test_rpc_polling_disconnected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test RPC polling device disconnected."""
    entity_id = register_entity(hass, SENSOR_DOMAIN, "test_name_rssi", "wifi-rssi")
    await init_integration(hass, 2)

    monkeypatch.setattr(mock_rpc_device, "connected", False)

    assert (state := hass.states.get(entity_id))
    assert state.state == "-63"

    await mock_polling_rpc_update(hass, freezer)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE
    assert (
        SHELLY_LOGGER,
        logging.INFO,
        "Test name is unavailable: The device is disconnected",
    ) in caplog.record_tuples


async def test_rpc_polling_not_initialized(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC polling is skipped while the device is re-initializing."""
    entity_id = register_entity(hass, SENSOR_DOMAIN, "test_name_rssi", "wifi-rssi")
    await init_integration(hass, 2)

    # The websocket is connected but initialization has not completed yet
    monkeypatch.setattr(mock_rpc_device, "initialized", False)

    assert (state := hass.states.get(entity_id))
    assert state.state == "-63"

    await mock_polling_rpc_update(hass, freezer)

    mock_rpc_device.poll.assert_not_called()
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE


async def test_rpc_update_entry_fw_ver(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC update entry firmware version."""
    monkeypatch.setitem(mock_rpc_device.status["sys"], "wakeup_period", 600)
    entry = await init_integration(hass, 2, sleep_period=600)

    # Make device online
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.unique_id
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(entry.unique_id)), entry.entry_id
    )
    assert device
    assert device.sw_version == "some fw string"

    monkeypatch.setattr(mock_rpc_device, "firmware_version", "99.0.0")

    mock_rpc_device.mock_update()
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(entry.unique_id)), entry.entry_id
    )
    assert device
    assert device.sw_version == "99.0.0"


@pytest.mark.parametrize(
    ("supports_scripts", "zigbee_firmware", "result"),
    [
        (True, False, True),
        (True, True, False),
        (False, True, False),
        (False, False, False),
    ],
)
async def test_rpc_runs_connected_events_when_initialized(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    supports_scripts: bool,
    zigbee_firmware: bool,
    result: bool,
) -> None:
    """Test RPC runs connected events when initialized."""
    monkeypatch.setattr(
        mock_rpc_device, "supports_scripts", AsyncMock(return_value=supports_scripts)
    )
    monkeypatch.setattr(mock_rpc_device, "zigbee_firmware", zigbee_firmware)
    monkeypatch.setattr(mock_rpc_device, "initialized", False)
    await init_integration(hass, 2)

    assert call.script_list() not in mock_rpc_device.mock_calls

    # Mock initialized event
    monkeypatch.setattr(mock_rpc_device, "initialized", True)
    mock_rpc_device.mock_initialized()
    await hass.async_block_till_done()

    assert call.supports_scripts() in mock_rpc_device.mock_calls
    # BLE script list is called during connected events if device supports scripts
    # and Zigbee is disabled
    assert bool(call.script_list() in mock_rpc_device.mock_calls) == result
    assert "Device Test name already connected" not in caplog.text

    # Mock initialized event after already initialized
    caplog.clear()
    mock_rpc_device.mock_initialized()
    await hass.async_block_till_done()
    assert "Device Test name already connected" in caplog.text


async def test_rpc_sleeping_device_unload_ignore_ble_scanner(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC sleeping device does not stop ble scanner on unload."""
    monkeypatch.setattr(mock_rpc_device, "connected", True)
    entry = await init_integration(hass, 2, sleep_period=1000)

    # Make device online
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    # Unload
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # BLE script list is called during stop ble scanner
    assert call.script_list() not in mock_rpc_device.mock_calls


async def test_block_sleeping_device_connection_error(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test block sleeping device connection error during initialize."""
    sleep_period = 1000
    entry = await init_integration(hass, 1, sleep_period=sleep_period, skip_setup=True)
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        BINARY_SENSOR_DOMAIN,
        "test_name_motion",
        "sensor_0-motion",
        entry,
        device_id=device.id,
    )
    mock_restore_cache(hass, [State(entity_id, STATE_ON)])
    monkeypatch.setattr(mock_block_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    # Make device online event with connection error
    monkeypatch.setattr(
        mock_block_device,
        "initialize",
        AsyncMock(
            side_effect=DeviceConnectionError,
        ),
    )
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Error connecting to Shelly device" in caplog.text
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    # Move time to generate sleep period update
    freezer.tick(timedelta(seconds=sleep_period * UPDATE_PERIOD_MULTIPLIER))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        SHELLY_LOGGER,
        logging.INFO,
        "Test name is unavailable: Sleeping device Test name did not update "
        f"within {sleep_period} seconds interval",
    ) in caplog.record_tuples
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE


async def test_rpc_sleeping_device_connection_error(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test RPC sleeping device connection error during initialize."""
    sleep_period = 1000
    entry = await init_integration(hass, 2, sleep_period=1000, skip_setup=True)
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        BINARY_SENSOR_DOMAIN,
        "test_name_cloud",
        "cloud-cloud",
        entry,
        device_id=device.id,
    )
    mock_restore_cache(hass, [State(entity_id, STATE_ON)])
    monkeypatch.setattr(mock_rpc_device, "connected", False)
    monkeypatch.setattr(mock_rpc_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    # Make device online event with connection error
    monkeypatch.setattr(
        mock_rpc_device,
        "initialize",
        AsyncMock(
            side_effect=DeviceConnectionError,
        ),
    )
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Error connecting to Shelly device" in caplog.text
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    # Move time to generate sleep period update
    freezer.tick(timedelta(seconds=sleep_period * UPDATE_PERIOD_MULTIPLIER))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        SHELLY_LOGGER,
        logging.INFO,
        "Test name is unavailable: Sleeping device Test name did not update "
        f"within {sleep_period} seconds interval",
    ) in caplog.record_tuples
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE


async def test_rpc_sleeping_device_late_setup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC sleeping device creates entities if they do not exist yet."""
    entry = await init_integration(hass, 2, sleep_period=1000, skip_setup=True)
    monkeypatch.setitem(mock_rpc_device.status["sys"], "wakeup_period", 1000)
    assert entry.data[CONF_SLEEP_PERIOD] == 1000
    register_device(device_registry, entry)
    monkeypatch.setattr(mock_rpc_device, "connected", False)
    monkeypatch.setattr(mock_rpc_device, "initialized", False)
    with patch.object(
        mock_rpc_device,
        "initialize",
        new_callable=AsyncMock,
        side_effect=DeviceConnectionError,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    monkeypatch.setattr(mock_rpc_device, "initialized", True)
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)
    monkeypatch.setattr(mock_rpc_device, "connected", True)
    mock_rpc_device.mock_initialized()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("sensor.test_name_temperature")


async def test_rpc_already_connected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test RPC ignore connect event if already connected."""
    await init_integration(hass, 2)

    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "already connected" in caplog.text
    mock_rpc_device.initialize.assert_called_once()


async def test_xmod_model_lookup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test XMOD model look-up."""
    xmod_model = "Test XMOD model name"
    monkeypatch.setattr(mock_rpc_device, "xmod_info", {"n": xmod_model})
    entry = await init_integration(hass, 2)

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(entry.unique_id)), entry.entry_id
    )
    assert device
    assert device.model == xmod_model


@pytest.mark.parametrize(
    ("xmod_info", "manufacturer"),
    [
        pytest.param(
            {"m": "Test XMOD manufacturer"}, "Test XMOD manufacturer", id="xmod"
        ),
        pytest.param(
            {"n": "Test XMOD model name"}, "Shelly", id="xmod_no_manufacturer"
        ),
        pytest.param({}, "Shelly", id="no_xmod"),
    ],
)
async def test_xmod_manufacturer_lookup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    xmod_info: dict[str, str],
    manufacturer: str,
) -> None:
    """Test XMOD manufacturer look-up."""
    monkeypatch.setattr(mock_rpc_device, "xmod_info", xmod_info)
    entry = await init_integration(hass, 2)

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(entry.unique_id)), entry.entry_id
    )
    assert device
    assert device.manufacturer == manufacturer


@pytest.mark.usefixtures("mock_sleepy_rpc_device")
async def test_sleeping_device_manufacturer(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test not initialized sleeping device manufacturer falls back to Shelly."""
    entry = await init_integration(hass, 2, sleep_period=1000)
    await hass.async_block_till_done(wait_background_tasks=True)

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(entry.unique_id)), entry.entry_id
    )
    assert device
    assert device.manufacturer == "Shelly"


async def test_sub_device_area_from_main_device(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test Shelly sub-devices inherit the main device area."""
    device_fixture = await async_load_json_object_fixture(hass, "2pm_gen3.json", DOMAIN)
    monkeypatch.setattr(mock_rpc_device, "shelly", device_fixture["shelly"])
    monkeypatch.setattr(mock_rpc_device, "status", device_fixture["status"])
    monkeypatch.setattr(mock_rpc_device, "config", device_fixture["config"])

    config_entry = await init_integration(
        hass, gen=3, model=MODEL_2PM_G3, skip_setup=True
    )

    # create main device and set area
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        name="Test name",
        connections={(CONNECTION_NETWORK_MAC, MOCK_MAC)},
        identifiers={(DOMAIN, MOCK_MAC)},
        suggested_area="living_room",
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    for relay_index in range(2):
        entity_id = f"switch.living_room_test_name_output_{relay_index}"
        assert hass.states.get(entity_id) is not None
        entry = entity_registry.async_get(entity_id)
        assert entry

        device_entry = device_registry.async_get(entry.device_id)
        assert isinstance(device_entry, dr.ChildDeviceEntry)
        assert device_entry.area_id is None
        assert dr.async_get_effective_area_id(hass, device_entry) == "living_room"


@pytest.mark.parametrize("restart_required", [True, False])
async def test_rpc_ble_scanner_enable_reboot(
    hass: HomeAssistant,
    mock_rpc_device,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    restart_required: bool,
) -> None:
    """Test RPC BLE scanner enabling requires reboot."""
    monkeypatch.setattr(
        mock_rpc_device,
        "ble_getconfig",
        AsyncMock(return_value={"enable": False}),
    )
    monkeypatch.setattr(
        mock_rpc_device,
        "ble_setconfig",
        AsyncMock(return_value={"restart_required": restart_required}),
    )
    await init_integration(
        hass, 2, options={CONF_BLE_SCANNER_MODE: BLEScannerMode.ACTIVE}
    )
    assert bool("BLE enable required a reboot" in caplog.text) == restart_required
    assert mock_rpc_device.trigger_reboot.call_count == int(restart_required)
