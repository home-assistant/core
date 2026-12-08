"""Tests for Shelly switch platform."""

from copy import deepcopy
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock

from aioshelly.const import (
    MODEL_1PM,
    MODEL_CAMERA,
    MODEL_MOTION,
    MODEL_PLUS_2PM,
    MODEL_WALL_DISPLAY,
)
from aioshelly.exceptions import DeviceConnectionError, InvalidAuthError, RpcCallError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, mock_restore_cache
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.shelly.const import (
    DOMAIN,
    ENTRY_RELOAD_COOLDOWN,
    MOTION_MODELS,
)
from homeassistant.components.switch import (
    DOMAIN as SWITCH_DOMAIN,
    SwitchDeviceClass,
    SwitchService,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.entity_registry import EntityRegistry, RegistryEntryDisabler

from . import (
    init_integration,
    inject_rpc_device_event,
    mutate_rpc_device_status,
    patch_platforms,
    register_child_device,
    register_device,
    register_entity,
)
from .conftest import MOCK_LEDSTRIP_STATUS_RAINBOW, MOCK_LEDSTRIP_STATUS_SOLID

DEVICE_BLOCK_ID = 4
LIGHT_BLOCK_ID = 2
RELAY_BLOCK_ID = 0
GAS_VALVE_BLOCK_ID = 6
MOTION_BLOCK_ID = 3
LEDSTRIP_ENTITY_ID = f"{SWITCH_DOMAIN}.test_name_reverse_effect"


@pytest.fixture(autouse=True)
def fixture_platforms():
    """Limit platforms under test."""
    with patch_platforms(
        [Platform.SWITCH, Platform.CLIMATE, Platform.VALVE, Platform.LIGHT]
    ):
        yield


async def test_block_device_services(
    hass: HomeAssistant, mock_block_device: Mock
) -> None:
    """Test block device turn on/off services."""
    await init_integration(hass, 1)
    # num_outputs is 2, device_name and channel name is used
    entity_id = "switch.test_name_channel_1"

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF


@pytest.mark.parametrize("model", MOTION_MODELS)
async def test_block_motion_switch(
    hass: HomeAssistant,
    model: str,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test Shelly motion active turn on/off services."""
    entity_id = "switch.test_name_motion_detection"
    await init_integration(hass, 1, sleep_period=1000, model=model)

    # Make device online
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    # turn off
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    monkeypatch.setattr(mock_block_device.blocks[MOTION_BLOCK_ID], "motionActive", 0)
    mock_block_device.mock_update()

    mock_block_device.set_shelly_motion_detection.assert_called_once_with(False)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    # turn on
    mock_block_device.set_shelly_motion_detection.reset_mock()
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    monkeypatch.setattr(mock_block_device.blocks[MOTION_BLOCK_ID], "motionActive", 1)
    mock_block_device.mock_update()

    mock_block_device.set_shelly_motion_detection.assert_called_once_with(True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON


@pytest.mark.parametrize("model", MOTION_MODELS)
async def test_block_restored_motion_switch(
    hass: HomeAssistant,
    model: str,
    mock_block_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block restored motion active switch."""
    entry = await init_integration(
        hass, 1, sleep_period=1000, model=model, skip_setup=True
    )
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        SWITCH_DOMAIN,
        "test_name_motion_detection",
        "sensor_0-motionActive",
        entry,
        device_id=device.id,
    )

    mock_restore_cache(hass, [State(entity_id, STATE_OFF)])
    monkeypatch.setattr(mock_block_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    # Make device online
    monkeypatch.setattr(mock_block_device, "initialized", True)
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON


@pytest.mark.parametrize("model", MOTION_MODELS)
async def test_block_restored_motion_switch_no_last_state(
    hass: HomeAssistant,
    model: str,
    mock_block_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block restored motion active switch missing last state."""
    entry = await init_integration(
        hass, 1, sleep_period=1000, model=model, skip_setup=True
    )
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        SWITCH_DOMAIN,
        "test_name_motion_detection",
        "sensor_0-motionActive",
        entry,
        device_id=device.id,
    )
    monkeypatch.setattr(mock_block_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN

    # Make device online
    monkeypatch.setattr(mock_block_device, "initialized", True)
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("model", "sleep", "entity", "unique_id"),
    [
        (MODEL_1PM, 0, "switch.test_name", "123456789ABC-relay_0"),
        (
            MODEL_MOTION,
            1000,
            "switch.test_name_motion_detection",
            "123456789ABC-sensor_0-motionActive",
        ),
    ],
)
async def test_block_device_unique_ids(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    sleep: int,
    entity: str,
    unique_id: str,
) -> None:
    """Test block device unique_ids."""
    monkeypatch.setitem(mock_block_device.shelly, "num_outputs", 1)
    # num_outputs is 1, device name is used
    await init_integration(hass, 1, model=model, sleep_period=sleep)

    if sleep:
        mock_block_device.mock_online()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (entry := entity_registry.async_get(entity))
    assert entry.unique_id == unique_id


async def test_block_set_state_connection_error(
    hass: HomeAssistant, mock_block_device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test block device set state connection error."""
    monkeypatch.setattr(
        mock_block_device.blocks[RELAY_BLOCK_ID],
        "set_state",
        AsyncMock(side_effect=DeviceConnectionError),
    )
    await init_integration(hass, 1)

    with pytest.raises(
        HomeAssistantError,
        match="Device communication error occurred while calling"
        " action for switch.test_name_channel_1 of Test name",
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: "switch.test_name_channel_1"},
            blocking=True,
        )


async def test_block_set_state_auth_error(
    hass: HomeAssistant, mock_block_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test block device set state authentication error."""
    monkeypatch.setattr(
        mock_block_device.blocks[RELAY_BLOCK_ID],
        "set_state",
        AsyncMock(side_effect=InvalidAuthError),
    )
    entry = await init_integration(hass, 1)

    assert entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: "switch.test_name_channel_1"},
        blocking=True,
    )

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_block_device_update(
    hass: HomeAssistant, mock_block_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test block device update."""
    monkeypatch.setattr(mock_block_device.blocks[RELAY_BLOCK_ID], "output", False)
    await init_integration(hass, 1)

    entity_id = "switch.test_name_channel_1"
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    monkeypatch.setattr(mock_block_device.blocks[RELAY_BLOCK_ID], "output", True)
    mock_block_device.mock_update()
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON


async def test_block_device_no_relay_blocks(
    hass: HomeAssistant, mock_block_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test block device without relay blocks."""
    monkeypatch.setattr(mock_block_device.blocks[RELAY_BLOCK_ID], "type", "roller")
    await init_integration(hass, 1)
    assert hass.states.get("switch.test_name_channel_1") is None


async def test_block_device_mode_roller(
    hass: HomeAssistant, mock_block_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test block device in roller mode."""
    monkeypatch.setitem(mock_block_device.settings, "mode", "roller")
    await init_integration(hass, 1)
    assert hass.states.get("switch.test_name_channel_1") is None


async def test_block_device_app_type_light(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block device in app type set to light mode."""
    switch_entity_id = "switch.test_name_channel_1"
    light_entity_id = "light.test_name_channel_1"

    # Remove light blocks to prevent light entity creation
    monkeypatch.setattr(mock_block_device.blocks[LIGHT_BLOCK_ID], "type", "sensor")
    monkeypatch.delattr(mock_block_device.blocks[RELAY_BLOCK_ID], "red")
    monkeypatch.delattr(mock_block_device.blocks[RELAY_BLOCK_ID], "green")
    monkeypatch.delattr(mock_block_device.blocks[RELAY_BLOCK_ID], "blue")
    monkeypatch.delattr(mock_block_device.blocks[RELAY_BLOCK_ID], "mode")
    monkeypatch.delattr(mock_block_device.blocks[RELAY_BLOCK_ID], "gain")
    monkeypatch.delattr(mock_block_device.blocks[RELAY_BLOCK_ID], "brightness")
    monkeypatch.delattr(mock_block_device.blocks[RELAY_BLOCK_ID], "effect")
    monkeypatch.delattr(mock_block_device.blocks[RELAY_BLOCK_ID], "colorTemp")

    await init_integration(hass, 1)

    # Entity is created as switch
    assert hass.states.get(switch_entity_id)
    assert hass.states.get(light_entity_id) is None

    # Generate config change from switch to light
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "cfgChanged", 1)
    mock_block_device.mock_update()

    monkeypatch.setitem(
        mock_block_device.settings["relays"][RELAY_BLOCK_ID], "appliance_type", "light"
    )
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "cfgChanged", 2)
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    # Wait for debouncer
    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Switch entity should be removed and light entity created
    assert hass.states.get(switch_entity_id) is None
    assert hass.states.get(light_entity_id)


@pytest.mark.parametrize(
    ("appliance_type", "device_class"),
    [
        pytest.param("Socket", SwitchDeviceClass.OUTLET, id="socket"),
        pytest.param("Outlet", SwitchDeviceClass.OUTLET, id="outlet"),
        pytest.param("General", None, id="general"),
    ],
)
async def test_block_relay_device_class(
    hass: HomeAssistant,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    appliance_type: str,
    device_class: SwitchDeviceClass | None,
) -> None:
    """Test block relay device class follows the appliance type."""
    monkeypatch.setitem(
        mock_block_device.settings["relays"][RELAY_BLOCK_ID],
        "appliance_type",
        appliance_type,
    )
    await init_integration(hass, 1)

    assert (state := hass.states.get("switch.test_name_channel_1"))
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class


@pytest.mark.parametrize(
    ("consumption_types", "device_class"),
    [
        pytest.param(["socket"], SwitchDeviceClass.OUTLET, id="socket"),
        pytest.param(["outlet"], SwitchDeviceClass.OUTLET, id="outlet"),
        pytest.param(["Sockets"], SwitchDeviceClass.OUTLET, id="plural_mixed_case"),
        pytest.param(["OUTLETS"], SwitchDeviceClass.OUTLET, id="plural_upper_case"),
        pytest.param([""], None, id="general"),
        pytest.param([], None, id="missing_channel"),
    ],
)
async def test_rpc_relay_device_class(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    consumption_types: list[str],
    device_class: SwitchDeviceClass | None,
) -> None:
    """Test RPC relay device class follows the consumption type."""
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    monkeypatch.setitem(
        mock_rpc_device.config["sys"]["ui_data"],
        "consumption_types",
        consumption_types,
    )
    await init_integration(hass, 2)

    assert (state := hass.states.get("switch.test_name_test_switch_0"))
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class


async def test_rpc_device_services(
    hass: HomeAssistant, mock_rpc_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test RPC device turn on/off services."""
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    await init_integration(hass, 2)

    entity_id = "switch.test_name_test_switch_0"
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    mock_rpc_device.switch_set.assert_called_once_with(0, True)

    monkeypatch.setitem(mock_rpc_device.status["switch:0"], "output", False)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.mock_update()
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    mock_rpc_device.switch_set.assert_called_with(0, False)


async def test_rpc_device_unique_ids(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    entity_registry: EntityRegistry,
) -> None:
    """Test RPC device unique_ids."""
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    await init_integration(hass, 2)

    assert (entry := entity_registry.async_get("switch.test_name_test_switch_0"))
    assert entry.unique_id == "123456789ABC-switch:0"


async def test_rpc_device_switch_type_lights_mode(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device with switch in consumption type lights mode."""
    switch_entity_id = "switch.test_name_test_switch_0"
    light_entity_id = "light.test_name_test_switch_0"

    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    await init_integration(hass, 2)

    # Entity is created as switch
    assert hass.states.get(switch_entity_id)
    assert hass.states.get(light_entity_id) is None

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

    # Wait for debouncer
    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Switch entity should be removed and light entity created
    assert hass.states.get(switch_entity_id) is None
    assert hass.states.get(light_entity_id)


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        (
            DeviceConnectionError,
            "Device communication error occurred while calling action"
            " for switch.test_name_test_switch_0 of Test name",
        ),
        (
            RpcCallError(-1, "error"),
            "RPC call error occurred while calling action"
            " for switch.test_name_test_switch_0 of Test name",
        ),
    ],
)
async def test_rpc_set_state_errors(
    hass: HomeAssistant,
    exc: Exception,
    error: str,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device set state connection/call errors."""
    mock_rpc_device.switch_set.side_effect = exc
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    await init_integration(hass, 2)

    with pytest.raises(HomeAssistantError, match=error):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: "switch.test_name_test_switch_0"},
            blocking=True,
        )


async def test_rpc_auth_error(
    hass: HomeAssistant, mock_rpc_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test RPC device set state authentication error."""
    mock_rpc_device.switch_set.side_effect = InvalidAuthError
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    entry = await init_integration(hass, 2)

    assert entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: "switch.test_name_test_switch_0"},
        blocking=True,
    )

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_wall_display_relay_mode(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test Wall Display in relay mode."""
    climate_entity_id = "climate.test_name"
    switch_entity_id = "switch.test_name_test_switch_0"
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")

    config_entry = await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    assert (state := hass.states.get(climate_entity_id))
    assert len(hass.states.async_entity_ids(CLIMATE_DOMAIN)) == 1

    new_status = deepcopy(mock_rpc_device.status)
    new_status["sys"]["relay_in_thermostat"] = False
    new_status.pop("thermostat:0")
    monkeypatch.setattr(mock_rpc_device, "status", new_status)

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    # the climate entity should be removed

    assert hass.states.get(climate_entity_id) is None
    assert len(hass.states.async_entity_ids(CLIMATE_DOMAIN)) == 0

    # the switch entity should be created
    assert (state := hass.states.get(switch_entity_id))
    assert state.state == STATE_ON
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 1

    assert (entry := entity_registry.async_get(switch_entity_id))
    assert entry.unique_id == "123456789ABC-switch:0"


@pytest.mark.parametrize(
    ("name", "entity_id"),
    [
        ("Virtual switch", "switch.test_name_virtual_switch"),
        (None, "switch.test_name_boolean_200"),
    ],
)
async def test_rpc_device_virtual_switch(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    name: str | None,
    entity_id: str,
) -> None:
    """Test a virtual switch for RPC device."""
    config = deepcopy(mock_rpc_device.config)
    config["boolean:200"] = {
        "name": name,
        "meta": {"ui": {"view": "toggle"}},
    }
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["boolean:200"] = {"value": True}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    await init_integration(hass, 3)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-boolean:200-boolean_generic"

    monkeypatch.setitem(mock_rpc_device.status["boolean:200"], "value", False)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.mock_update()
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    mock_rpc_device.boolean_set.assert_called_once_with(200, False)

    monkeypatch.setitem(mock_rpc_device.status["boolean:200"], "value", True)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.mock_update()
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    mock_rpc_device.boolean_set.assert_called_with(200, True)


@pytest.mark.usefixtures("disable_async_remove_shelly_rpc_entities")
async def test_rpc_device_virtual_binary_sensor(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that a switch entity has not been created for a virtual binary sensor."""
    config = deepcopy(mock_rpc_device.config)
    config["boolean:200"] = {"name": None, "meta": {"ui": {"view": "label"}}}
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["boolean:200"] = {"value": True}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    entity_id = "switch.test_name_boolean_200"

    await init_integration(hass, 3)

    assert hass.states.get(entity_id) is None


@pytest.mark.usefixtures("disable_async_remove_shelly_rpc_entities")
async def test_rpc_remove_virtual_switch_when_mode_label(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    device_registry: DeviceRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test virtual switch removal when mode changes to label."""
    config = deepcopy(mock_rpc_device.config)
    config["boolean:200"] = {"name": None, "meta": {"ui": {"view": "label"}}}
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["boolean:200"] = {"value": True}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    config_entry = await init_integration(hass, 3, skip_setup=True)
    device_entry = register_device(device_registry, config_entry)
    entity_id = register_entity(
        hass,
        SWITCH_DOMAIN,
        "test_name_boolean_200",
        "boolean:200-boolean_generic",
        config_entry,
        device_id=device_entry.id,
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id) is None


async def test_rpc_remove_virtual_switch_when_orphaned(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    device_registry: DeviceRegistry,
    mock_rpc_device: Mock,
) -> None:
    """Test virtual switch removal from device configuration."""
    config_entry = await init_integration(hass, 3, skip_setup=True)

    # create orphaned entity on main device
    device_entry = register_device(device_registry, config_entry)
    entity_id1 = register_entity(
        hass,
        SWITCH_DOMAIN,
        "test_name_boolean_200",
        "boolean:200-boolean_generic",
        config_entry,
        device_id=device_entry.id,
    )

    # create orphaned entity on sub device
    sub_device_entry = register_child_device(
        device_registry,
        config_entry,
        "boolean:201-boolean_generic",
    )
    entity_id2 = register_entity(
        hass,
        SWITCH_DOMAIN,
        "boolean_201",
        "boolean:201-boolean_generic",
        config_entry,
        device_id=sub_device_entry.id,
    )

    assert entity_registry.async_get(entity_id1) is not None
    assert entity_registry.async_get(entity_id2) is not None

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id1) is None
    assert entity_registry.async_get(entity_id2) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rpc_switch_input_lock(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test the input lock switch of a switch component."""
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    monkeypatch.setitem(mock_rpc_device.config["switch:0"], "in_locked", False)
    await init_integration(hass, 3)

    entity_id = "switch.test_name_test_switch_0_input_lock"

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-switch:0-switch_in_locked"
    assert entry.entity_category is EntityCategory.CONFIG

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.switch_setconfig.assert_awaited_once_with(0, {"in_locked": True})

    # the device applies the change and reports it with a config_changed event
    async def _update_component_config(_key: str) -> set[str]:
        monkeypatch.setitem(mock_rpc_device.config["switch:0"], "in_locked", True)
        return {"in_locked"}

    mock_rpc_device.update_component_config.side_effect = _update_component_config
    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "component": "switch:0",
                    "event": "config_changed",
                    "restart_required": False,
                    "ts": 1668522399.2,
                    "cfg_rev": 16,
                },
            ],
            "ts": 1668522399.2,
        },
    )
    await hass.async_block_till_done()

    mock_rpc_device.update_component_config.assert_awaited_once_with("switch:0")
    assert mock_rpc_device.initialize.call_count == 1
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rpc_cover_input_lock(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test the input lock switch of a cover component."""
    monkeypatch.setitem(mock_rpc_device.config["cover:0"], "in_locked", True)
    await init_integration(hass, 3)

    entity_id = "switch.test_name_test_cover_0_input_lock"

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-cover:0-cover_in_locked"

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.cover_setconfig.assert_awaited_once_with(0, {"in_locked": False})


async def test_rpc_input_lock_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test the input lock switch is disabled by default."""
    monkeypatch.setitem(mock_rpc_device.config["cover:0"], "in_locked", False)
    await init_integration(hass, 3)

    entity_id = "switch.test_name_test_cover_0_input_lock"

    assert hass.states.get(entity_id) is None
    assert (entry := entity_registry.async_get(entity_id))
    assert entry.disabled_by is RegistryEntryDisabler.INTEGRATION


async def test_rpc_input_lock_not_supported(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test no input lock switch is created when the device does not report it."""
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "relay_in_thermostat", False)
    assert "in_locked" not in mock_rpc_device.config["switch:0"]

    await init_integration(hass, 3)

    assert hass.states.get("switch.test_name_test_switch_0")
    assert (
        entity_registry.async_get("switch.test_name_test_switch_0_input_lock") is None
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rpc_device_script_switch(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test a script switch for RPC device."""
    config = deepcopy(mock_rpc_device.config)
    key = "script:1"
    script_name = "aioshelly_ble_integration"
    entity_id = f"switch.test_name_{script_name}"
    config[key] = {
        "id": 1,
        "name": script_name,
        "enable": False,
    }
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status[key] = {
        "running": True,
    }
    monkeypatch.setattr(mock_rpc_device, "status", status)

    await init_integration(hass, 3)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == f"123456789ABC-{key}-script"

    monkeypatch.setitem(mock_rpc_device.status[key], "running", False)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    mock_rpc_device.script_stop.assert_called_once_with(1)

    monkeypatch.setitem(mock_rpc_device.status[key], "running", True)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    mock_rpc_device.script_start.assert_called_once_with(1)


async def test_cury_switch_entity(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test switch entities for cury component."""
    status = {
        "cury:0": {
            "id": 0,
            "away_mode": False,
            "slots": {
                "left": {
                    "intensity": 70,
                    "on": True,
                    "boost": {"started_at": 1760365354, "duration": 1800},
                    "vial": {"level": 27, "name": "Forest Dream"},
                },
                "right": {
                    "intensity": 70,
                    "on": False,
                    "boost": None,
                    "vial": {"level": 84, "name": "Velvet Rose"},
                },
            },
        }
    }
    monkeypatch.setattr(mock_rpc_device, "status", status)
    await init_integration(hass, 3)

    for entity in (
        "away_mode",
        "left_slot",
        "left_slot_boost",
        "right_slot",
        "right_slot_boost",
    ):
        entity_id = f"{SWITCH_DOMAIN}.test_name_{entity}"

        state = hass.states.get(entity_id)
        assert state == snapshot(name=f"{entity_id}-state")

        entry = entity_registry.async_get(entity_id)
        assert entry == snapshot(name=f"{entity_id}-entry")

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: "switch.test_name_left_slot"},
        blocking=True,
    )
    mock_rpc_device.mock_update()
    mock_rpc_device.cury_set.assert_called_once_with(0, "left", False)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: "switch.test_name_right_slot"},
        blocking=True,
    )
    mock_rpc_device.mock_update()
    mock_rpc_device.cury_set.assert_called_with(0, "right", True)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: "switch.test_name_left_slot_boost"},
        blocking=True,
    )
    mock_rpc_device.mock_update()
    mock_rpc_device.cury_stop_boost.assert_called_with(0, "left")

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: "switch.test_name_right_slot_boost"},
        blocking=True,
    )
    mock_rpc_device.mock_update()
    mock_rpc_device.cury_boost.assert_called_with(0, "right")


async def test_cury_switch_availability(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test availability of switch entities for cury component."""
    slots = {
        "left": {
            "intensity": 70,
            "on": True,
            "boost": None,
            "vial": {"level": 27, "name": "Forest Dream"},
        },
        "right": {
            "intensity": 70,
            "on": False,
            "boost": None,
            "vial": {"level": 84, "name": "Velvet Rose"},
        },
    }
    status = {"cury:0": {"id": 0, "slots": slots}}
    monkeypatch.setattr(mock_rpc_device, "status", status)
    await init_integration(hass, 3)

    entity_id = f"{SWITCH_DOMAIN}.test_name_left_slot"

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    slots["left"]["vial"]["level"] = -1
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cury:0", "slots", slots)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE

    slots["left"].pop("vial")
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cury:0", "slots", slots)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE

    slots["left"] = None
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cury:0", "slots", slots)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE

    slots["left"] = {
        "intensity": 70,
        "on": True,
        "boost": None,
        "vial": {"level": 27, "name": "Forest Dream"},
    }
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cury:0", "slots", slots)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON


async def test_rpc_fan_boost_switch(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC fan boost switch."""
    monkeypatch.setattr(mock_rpc_device, "config", {"fan:0": {"id": 0}})
    monkeypatch.setattr(
        mock_rpc_device,
        "status",
        {"fan:0": {"id": 0, "mode": "auto", "boost": {"active": False}}},
    )
    entity_id = f"{SWITCH_DOMAIN}.test_name_boost"
    await init_integration(hass, 4)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-fan:0-fan_boost"

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.fan_boost.assert_called_once_with(0)

    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "fan:0", "boost", {"active": True}
    )
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.fan_stop_boost.assert_called_once_with(0)

    # Boost is only possible in auto mode
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "fan:0", "mode", "manual")
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE


async def test_rpc_ev_charging_switch(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    entity_registry: EntityRegistry,
) -> None:
    """Test the charging switch for EV charger."""
    config = deepcopy(mock_rpc_device.config)
    config["boolean:200"] = {
        "name": "Start Charging",
        "meta": {"ui": {"view": "toggle"}},
        "role": "start_charging",
    }
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["boolean:200"] = {"value": False}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    entity_id = "switch.test_name_charging"

    await init_integration(hass, 3)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-boolean:200-boolean_start_charging"


async def test_rpc_circuit_breaker_switch(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    entity_registry: EntityRegistry,
) -> None:
    """Test RPC circuit breaker switch entity."""
    config = deepcopy(mock_rpc_device.config)
    config["cb:0"] = {"id": 0, "name": None}
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["cb:0"] = {"id": 0, "output": False, "safety": False}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    await init_integration(hass, 2)

    entity_id = "switch.test_name"

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-cb:0-cb"

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.cb_set.assert_called_once_with(0, True)

    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cb:0", "output", True)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.cb_set.assert_called_with(0, False)


async def test_rpc_cb_switch_unavailable_when_safety_switch_locked(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC circuit breaker switch is unavailable when safety switch is locked."""
    config = deepcopy(mock_rpc_device.config)
    config["cb:0"] = {"id": 0, "name": None}
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["cb:0"] = {"id": 0, "output": False, "safety": False}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    await init_integration(hass, 2)

    entity_id = "switch.test_name"

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cb:0", "safety", True)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        (
            RpcCallError(-110, "Remote disabled"),
            "Circuit breaker for switch.test_name of Test name is tripped and cannot be turned on remotely",
        ),
        (
            RpcCallError(-1, "error"),
            "RPC call error occurred while calling action"
            " for switch.test_name of Test name",
        ),
    ],
)
async def test_rpc_circuit_breaker_turn_on_errors(
    hass: HomeAssistant,
    exc: Exception,
    error: str,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC circuit breaker turn on raises correct errors."""
    config = deepcopy(mock_rpc_device.config)
    config["cb:0"] = {"id": 0, "name": None}
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["cb:0"] = {"id": 0, "output": False, "safety": False}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    mock_rpc_device.cb_set.side_effect = exc
    await init_integration(hass, 2)

    with pytest.raises(HomeAssistantError, match=error):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.test_name"},
            blocking=True,
        )


async def test_rpc_camera_privacy_switch(
    hass: HomeAssistant,
    mock_camera_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test the camera privacy switch."""
    entity_id = "switch.test_name_privacy"

    await init_integration(hass, 3, model=MODEL_CAMERA)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-camera:0-camera_privacy"

    mutate_rpc_device_status(
        monkeypatch, mock_camera_rpc_device, "camera:0", "privacy", True
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_camera_rpc_device.mock_update()
    mock_camera_rpc_device.set_camera_privacy.assert_called_with(0, True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON


async def test_rpc_ledstrip_reverse_switch(
    hass: HomeAssistant,
    mock_ledstrip_rpc_device: Mock,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC LED strip reverse effect switch."""
    await init_integration(hass, 4)

    state = hass.states.get(LEDSTRIP_ENTITY_ID)
    assert state == snapshot(name=f"{LEDSTRIP_ENTITY_ID}-state")

    entry = entity_registry.async_get(LEDSTRIP_ENTITY_ID)
    assert entry == snapshot(name=f"{LEDSTRIP_ENTITY_ID}-entry")

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: LEDSTRIP_ENTITY_ID},
        blocking=True,
    )
    mock_ledstrip_rpc_device.ledstrip_set.assert_called_once_with(0, {"reverse": False})

    mock_ledstrip_rpc_device.ledstrip_set.reset_mock()
    mutate_rpc_device_status(
        monkeypatch, mock_ledstrip_rpc_device, "ledstrip:0", "reverse", False
    )
    mock_ledstrip_rpc_device.mock_update()

    assert (state := hass.states.get(LEDSTRIP_ENTITY_ID))
    assert state.state == STATE_OFF

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: LEDSTRIP_ENTITY_ID},
        blocking=True,
    )
    mock_ledstrip_rpc_device.ledstrip_set.assert_called_once_with(0, {"reverse": True})


@pytest.mark.parametrize(
    ("ledstrip_status", "expected_state"),
    [
        (MOCK_LEDSTRIP_STATUS_RAINBOW, STATE_ON),
        (MOCK_LEDSTRIP_STATUS_SOLID, STATE_UNAVAILABLE),
        (
            MOCK_LEDSTRIP_STATUS_SOLID | {"speed": 33, "reverse": True},
            STATE_UNAVAILABLE,
        ),
        (
            {
                "id": 0,
                "on": True,
                "brightness": 36,
                "effect": "ddp",
                "speed": 33,
                "reverse": True,
            },
            STATE_UNAVAILABLE,
        ),
        (
            {"id": 0, "on": True, "brightness": 36, "effect": "rainbow", "speed": 33},
            STATE_UNAVAILABLE,
        ),
    ],
)
async def test_rpc_ledstrip_reverse_switch_availability(
    hass: HomeAssistant,
    mock_ledstrip_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    ledstrip_status: dict[str, Any],
    expected_state: str,
) -> None:
    """Test RPC LED strip reverse switch availability depends on the effect."""
    monkeypatch.setitem(
        mock_ledstrip_rpc_device.status,
        "ledstrip:0",
        deepcopy(MOCK_LEDSTRIP_STATUS_SOLID),
    )

    await init_integration(hass, 4)

    assert (state := hass.states.get(LEDSTRIP_ENTITY_ID))
    assert state.state == STATE_UNAVAILABLE

    monkeypatch.setitem(
        mock_ledstrip_rpc_device.status, "ledstrip:0", deepcopy(ledstrip_status)
    )
    mock_ledstrip_rpc_device.mock_update()

    assert (state := hass.states.get(LEDSTRIP_ENTITY_ID))
    assert state.state == expected_state


async def test_rpc_wall_display_auto_brightness_switch(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC Wall Display auto brightness switch."""
    entity_id = f"{SWITCH_DOMAIN}.test_name_auto_display_brightness"
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "2.8.5")
    monkeypatch.setitem(
        mock_rpc_device.config,
        "ui",
        {"brightness": {"auto": True, "level": 40, "min_level": 3}},
    )
    await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    assert (state := hass.states.get(entity_id))
    assert state == snapshot(name=f"{entity_id}-state")

    assert (entry := entity_registry.async_get(entity_id))
    assert entry == snapshot(name=f"{entity_id}-entry")

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.wall_display_ui_setconfig.assert_called_once_with(
        {"brightness": {"auto": False}}
    )

    mock_rpc_device.wall_display_ui_setconfig.reset_mock()
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.wall_display_ui_setconfig.assert_called_once_with(
        {"brightness": {"auto": True}}
    )

    # The device reports the change with an event, the new config is then fetched
    def _update_component_config(key: str) -> set[str]:
        mock_rpc_device.config[key]["brightness"].update(auto=False)
        return {"brightness"}

    mock_rpc_device.update_component_config.side_effect = _update_component_config
    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "component": "ui",
                    "event": "config_changed",
                    "restart_required": False,
                    "ts": 1668522399.2,
                    "cfg_rev": 16,
                },
            ],
            "ts": 1668522399.2,
        },
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("model", "firmware", "ui_config"),
    [
        pytest.param(
            MODEL_WALL_DISPLAY,
            "2.6.1",
            {"brightness": {"auto": True, "level": 40}},
            id="old_firmware",
        ),
        pytest.param(MODEL_WALL_DISPLAY, "2.8.5", {}, id="no_brightness_config"),
        pytest.param(
            MODEL_PLUS_2PM,
            "2.8.5",
            {"brightness": {"auto": True, "level": 40}},
            id="not_wall_display",
        ),
    ],
)
async def test_rpc_wall_display_auto_brightness_switch_not_supported(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    firmware: str,
    ui_config: dict[str, Any],
) -> None:
    """Test RPC Wall Display auto brightness switch needs model, firmware and config."""
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", firmware)
    monkeypatch.setitem(mock_rpc_device.config, "ui", ui_config)
    await init_integration(hass, 2, model=model)

    assert hass.states.get(f"{SWITCH_DOMAIN}.test_name_auto_display_brightness") is None
