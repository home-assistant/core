"""Tests for Shelly button platform."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

from aioshelly.const import (
    MODEL_BLU_GATEWAY_G3,
    MODEL_PLUS_2PM,
    MODEL_PLUS_SMOKE,
    MODEL_WALL_DISPLAY,
)
from aioshelly.exceptions import DeviceConnectionError, InvalidAuthError, RpcCallError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.shelly.const import DOMAIN, ENTRY_RELOAD_COOLDOWN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.entity_registry import EntityRegistry

from . import (
    init_integration,
    mutate_rpc_device_status,
    patch_platforms,
    register_device,
    register_entity,
)

IRCODE_CONFIG = {
    "ircode:200": {"id": 200, "name": "Speed 1", "device_id": 200},
    "ircode:201": {"id": 201, "name": "Turn On", "device_id": 201},
    "ircode:202": {"id": 202, "name": "Turn Off", "device_id": 201},
    "ircode:203": {"id": 203, "name": "Turn Off", "device_id": 200},
    "irdevice:200": {"id": 200, "name": "Fan"},
    "irdevice:201": {"id": 201, "name": "Light"},
}
IRCODE_200_UID = "9985fb6e-d805-4ebe-a4fa-12af2541aee5"
IRCODE_STATUS = {
    "ircode:200": {"id": 200, "uid": IRCODE_200_UID},
    "ircode:201": {"id": 201, "uid": "3f1c2a7e-5b4d-4c8a-9e60-1d2b7a9c4f01"},
    "ircode:202": {"id": 202, "uid": "b7d04e12-8a3f-4f65-a1c9-6e5d2c8b3a02"},
    "ircode:203": {"id": 203, "uid": "c21a9f48-e6b7-4d03-8f15-9a4e7b6d5c03"},
    "irdevice:200": {"id": 200},
    "irdevice:201": {"id": 201},
}


@pytest.fixture(autouse=True)
def fixture_platforms():
    """Limit platforms under test."""
    with patch_platforms([Platform.BUTTON]):
        yield


async def test_block_button(
    hass: HomeAssistant, mock_block_device: Mock, entity_registry: EntityRegistry
) -> None:
    """Test block device reboot button."""
    await init_integration(hass, 1)

    entity_id = "button.test_name_restart"

    # reboot button
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-reboot"

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert mock_block_device.trigger_reboot.call_count == 1


async def test_rpc_button(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test rpc device OTA button."""
    await init_integration(hass, 2)

    entity_id = "button.test_name_restart"

    # reboot button
    assert (state := hass.states.get(entity_id))
    assert state == snapshot(name=f"{entity_id}-state")

    assert (entry := entity_registry.async_get(entity_id))
    assert entry == snapshot(name=f"{entity_id}-entry")

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert mock_rpc_device.trigger_reboot.call_count == 1


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (
            DeviceConnectionError,
            "Device communication error occurred while calling action"
            " for button.test_name_restart of Test name",
        ),
        (
            RpcCallError(999),
            "RPC call error occurred while calling action"
            " for button.test_name_restart of Test name",
        ),
    ],
)
async def test_rpc_button_exc(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    exception: Exception,
    error: str,
) -> None:
    """Test RPC button with exception."""
    await init_integration(hass, 2)

    mock_rpc_device.trigger_reboot.side_effect = exception

    with pytest.raises(HomeAssistantError, match=error):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.test_name_restart"},
            blocking=True,
        )


async def test_rpc_button_reauth_error(
    hass: HomeAssistant, mock_rpc_device: Mock
) -> None:
    """Test rpc device OTA button with authentication error."""
    entry = await init_integration(hass, 2)

    mock_rpc_device.trigger_reboot.side_effect = InvalidAuthError

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.test_name_restart"},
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


@pytest.mark.parametrize("model", [MODEL_BLU_GATEWAY_G3, MODEL_PLUS_2PM])
async def test_rpc_blu_trv_button(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    snapshot: SnapshotAssertion,
    model: str,
) -> None:
    """Test RPC BLU TRV button."""
    monkeypatch.delitem(mock_blu_trv.status, "script:1")
    monkeypatch.delitem(mock_blu_trv.status, "script:2")
    monkeypatch.delitem(mock_blu_trv.status, "script:3")

    await init_integration(hass, 3, model=model)

    entity_id = "button.trv_name_calibrate"

    state = hass.states.get(entity_id)
    assert state == snapshot(name=f"{entity_id}-state")

    entry = entity_registry.async_get(entity_id)
    assert entry == snapshot(name=f"{entity_id}-entry")

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_blu_trv.trigger_blu_trv_calibration.assert_called_once_with(200)


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (
            DeviceConnectionError,
            "Device communication error occurred while calling action"
            " for button.trv_name_calibrate of Test name",
        ),
        (
            RpcCallError(999),
            "RPC call error occurred while calling action"
            " for button.trv_name_calibrate of Test name",
        ),
    ],
)
async def test_rpc_blu_trv_button_exc(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
    error: str,
) -> None:
    """Test RPC BLU TRV button with exception."""
    monkeypatch.delitem(mock_blu_trv.status, "script:1")
    monkeypatch.delitem(mock_blu_trv.status, "script:2")
    monkeypatch.delitem(mock_blu_trv.status, "script:3")

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    mock_blu_trv.trigger_blu_trv_calibration.side_effect = exception

    with pytest.raises(HomeAssistantError, match=error):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.trv_name_calibrate"},
            blocking=True,
        )


async def test_rpc_blu_trv_button_auth_error(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC BLU TRV button with authentication error."""
    monkeypatch.delitem(mock_blu_trv.status, "script:1")
    monkeypatch.delitem(mock_blu_trv.status, "script:2")
    monkeypatch.delitem(mock_blu_trv.status, "script:3")

    entry = await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    mock_blu_trv.trigger_blu_trv_calibration.side_effect = InvalidAuthError

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.trv_name_calibrate"},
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


async def test_rpc_device_virtual_button(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a virtual button for RPC device."""
    config = deepcopy(mock_rpc_device.config)
    config["button:200"] = {
        "name": "Button",
        "meta": {"ui": {"view": "button"}},
    }
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["button:200"] = {"value": None}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    await init_integration(hass, 3)
    entity_id = "button.test_name_button"

    assert (state := hass.states.get(entity_id))
    assert state == snapshot(name=f"{entity_id}-state")

    assert (entry := entity_registry.async_get(entity_id))
    assert entry == snapshot(name=f"{entity_id}-entry")

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.button_trigger.assert_called_once_with(200, "single_push")


@pytest.mark.parametrize(
    ("object_id", "unique_id"),
    [
        pytest.param("test_name_button_200", "button:200", id="virtual_button"),
        pytest.param("test_name_ir_code_99", "ircode:99-ircode", id="ir_code"),
    ],
)
async def test_rpc_remove_virtual_button_when_orphaned(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    device_registry: DeviceRegistry,
    mock_rpc_device: Mock,
    object_id: str,
    unique_id: str,
) -> None:
    """Test orphaned button removal from device configuration."""
    config_entry = await init_integration(hass, 3, skip_setup=True)
    device_entry = register_device(device_registry, config_entry)
    entity_id = register_entity(
        hass,
        BUTTON_DOMAIN,
        object_id,
        unique_id,
        config_entry,
        device_id=device_entry.id,
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entry = entity_registry.async_get(entity_id)
    assert not entry


@pytest.mark.parametrize(
    ("uid", "expected_unique_id"),
    [
        (IRCODE_200_UID, f"123456789ABC-ircode:200-ircode-{IRCODE_200_UID}"),
        (None, "123456789ABC-ircode:200-ircode"),
    ],
)
async def test_rpc_ircode_button_unique_id_migration(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    device_registry: DeviceRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    uid: str | None,
    expected_unique_id: str,
) -> None:
    """Test IR code button unique_id migration to include the uid."""
    monkeypatch.setattr(mock_rpc_device, "config", IRCODE_CONFIG)
    monkeypatch.setattr(
        mock_rpc_device,
        "status",
        {**IRCODE_STATUS, "ircode:200": {"id": 200, "uid": uid}},
    )

    config_entry = await init_integration(hass, 4, skip_setup=True)
    device_entry = register_device(device_registry, config_entry)
    entity_id = register_entity(
        hass,
        BUTTON_DOMAIN,
        "test_name_fan_speed_1",
        "ircode:200-ircode",
        config_entry,
        device_id=device_entry.id,
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == expected_unique_id
    ircode_entries = [
        e for e in entity_registry.entities.values() if "-ircode:" in e.unique_id
    ]
    assert len(ircode_entries) == 4


async def test_rpc_ircode_button_stale_uid_removed(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    device_registry: DeviceRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test IR code button with an outdated uid is removed."""
    monkeypatch.setattr(mock_rpc_device, "config", IRCODE_CONFIG)
    monkeypatch.setattr(mock_rpc_device, "status", IRCODE_STATUS)

    config_entry = await init_integration(hass, 4, skip_setup=True)
    device_entry = register_device(device_registry, config_entry)
    stale_entity_id = register_entity(
        hass,
        BUTTON_DOMAIN,
        "test_name_fan_speed_1",
        "ircode:200-ircode-5a8e3c91-2f7b-4d16-b0a4-7c9e1d3f8b04",
        config_entry,
        device_id=device_entry.id,
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            BUTTON_DOMAIN,
            DOMAIN,
            "123456789ABC-ircode:200-ircode-5a8e3c91-2f7b-4d16-b0a4-7c9e1d3f8b04",
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            BUTTON_DOMAIN, DOMAIN, f"123456789ABC-ircode:200-ircode-{IRCODE_200_UID}"
        )
        == stale_entity_id
    )
    ircode_entries = [
        e for e in entity_registry.entities.values() if "-ircode:" in e.unique_id
    ]
    assert len(ircode_entries) == 4


async def test_rpc_ircode_button_replaced_while_disconnected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test IR code replaced with the same id while disconnected is reconciled."""
    new_uid = "5a8e3c91-2f7b-4d16-b0a4-7c9e1d3f8b04"
    entity_id = "button.test_name_fan_speed_1"
    monkeypatch.setattr(mock_rpc_device, "config", IRCODE_CONFIG)
    monkeypatch.setattr(
        mock_rpc_device, "status", {**mock_rpc_device.status, **IRCODE_STATUS}
    )
    await init_integration(hass, 4)

    mock_rpc_device.mock_disconnected()
    await hass.async_block_till_done()
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "ircode:200", "uid", new_uid)
    mock_rpc_device.mock_initialized()
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE
    mock_rpc_device.ircode_emit.reset_mock()
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.ircode_emit.assert_not_called()

    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            BUTTON_DOMAIN, DOMAIN, f"123456789ABC-ircode:200-ircode-{IRCODE_200_UID}"
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            BUTTON_DOMAIN, DOMAIN, f"123456789ABC-ircode:200-ircode-{new_uid}"
        )
        is not None
    )
    assert (state := hass.states.get(entity_id))
    assert state.state != STATE_UNAVAILABLE


async def test_rpc_ircode_reconnect_unsupported_firmware(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test reconnect with unsupported firmware that does not report the uid."""
    monkeypatch.setattr(mock_rpc_device, "firmware_supported", False)
    monkeypatch.setattr(mock_rpc_device, "config", IRCODE_CONFIG)
    monkeypatch.setattr(
        mock_rpc_device,
        "status",
        {**mock_rpc_device.status, "ircode:200": {"id": 200}},
    )
    config_entry = await init_integration(hass, 4)

    mock_rpc_device.mock_disconnected()
    await hass.async_block_till_done()
    mock_rpc_device.mock_initialized()
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert "KeyError" not in caplog.text


async def test_wall_display_virtual_button(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a Wall Display virtual button.

    Wall display does not have "meta" key in the config and defaults to "button" view.
    """
    config = deepcopy(mock_rpc_device.config)
    config["button:200"] = {"name": "Button"}
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["button:200"] = {"value": None}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    await init_integration(hass, 3)
    entity_id = "button.test_name_button"

    assert (state := hass.states.get(entity_id))
    assert state == snapshot(name=f"{entity_id}-state")

    assert (entry := entity_registry.async_get(entity_id))
    assert entry == snapshot(name=f"{entity_id}-entry")

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.button_trigger.assert_called_once_with(200, "single_push")


async def test_rpc_smoke_mute_alarm_button(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC smoke mute alarm button."""
    entity_id = f"{BUTTON_DOMAIN}.test_name_mute_alarm"
    monkeypatch.setitem(mock_rpc_device.status["sys"], "wakeup_period", 1000)
    monkeypatch.setattr(mock_rpc_device, "config", {"smoke:0": {"id": 0, "name": None}})
    monkeypatch.setattr(mock_rpc_device, "connected", False)
    with patch.object(
        mock_rpc_device,
        "initialize",
        new_callable=AsyncMock,
        side_effect=DeviceConnectionError,
    ):
        await init_integration(hass, 2, sleep_period=1000, model=MODEL_PLUS_SMOKE)

    # Sensor should be created when device is online
    assert hass.states.get(entity_id) is None

    # Make device online
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE

    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "smoke:0", "alarm", True)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.mock_update()
    mock_rpc_device.smoke_mute_alarm.assert_called_once_with(0)

    monkeypatch.setattr(mock_rpc_device, "initialized", False)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(("action", "value"), [("turn_on", True), ("turn_off", False)])
async def test_wall_display_screen_buttons(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    snapshot: SnapshotAssertion,
    action: str,
    value: bool,
) -> None:
    """Test a Wall Display screen buttons."""
    await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)
    entity_id = f"button.test_name_{action}_the_screen"

    assert (state := hass.states.get(entity_id))
    assert state == snapshot(name=f"{entity_id}-state")

    assert (entry := entity_registry.async_get(entity_id))
    assert entry == snapshot(name=f"{entity_id}-entry")

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.wall_display_set_screen.assert_called_once_with(value=value)


async def test_rpc_remove_restart_button_for_sleeping_devices(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    device_registry: DeviceRegistry,
    entity_registry: EntityRegistry,
) -> None:
    """Test RPC remove restart button for sleeping devices."""
    config_entry = await init_integration(hass, 2, sleep_period=1000, skip_setup=True)
    device_entry = register_device(device_registry, config_entry)
    entity_id = register_entity(
        hass,
        BUTTON_DOMAIN,
        "test_name_restart",
        "reboot",
        config_entry,
        device_id=device_entry.id,
    )

    assert entity_registry.async_get(entity_id) is not None

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id) is None


async def test_rpc_ircode_buttons(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    snapshot: SnapshotAssertion,
) -> None:
    """Test RPC IR code buttons."""
    monkeypatch.setattr(mock_rpc_device, "config", IRCODE_CONFIG)
    monkeypatch.setattr(mock_rpc_device, "status", IRCODE_STATUS)

    await init_integration(hass, 4)

    for entity_id in (
        "button.test_name_fan_speed_1",
        "button.test_name_light_turn_on",
        "button.test_name_light_turn_off",
        "button.test_name_fan_turn_off",
    ):
        assert (state := hass.states.get(entity_id))
        assert state == snapshot(name=f"{entity_id}-state")

        assert (entry := entity_registry.async_get(entity_id))
        assert entry == snapshot(name=f"{entity_id}-entry")

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        assert (state := hass.states.get(entity_id))
        assert state.state != STATE_UNKNOWN

    assert mock_rpc_device.ircode_emit.call_count == 4


async def test_rpc_ircode_button_no_custom_name(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC IR code button with no custom name in config."""
    monkeypatch.setattr(
        mock_rpc_device,
        "config",
        {
            "ircode:20": {"id": 20, "device_id": 30},
            "irdevice:30": {"id": 30},
        },
    )
    monkeypatch.setattr(
        mock_rpc_device,
        "status",
        {
            "ircode:20": {"id": 20, "uid": "e4f6a0b2-7c1d-4e93-a5b8-3d2f9c6e1a05"},
            "irdevice:30": {"id": 30},
        },
    )

    config_entry = await init_integration(hass, 4)

    # With no custom name:
    # translated name -> IR code 20
    # device fallback name -> IR Device 30
    entity_id = "button.test_name_ir_device_30_ir_code_20"

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN

    assert (entry := entity_registry.async_get(entity_id))
    assert (
        entry.unique_id
        == "123456789ABC-ircode:20-ircode-e4f6a0b2-7c1d-4e93-a5b8-3d2f9c6e1a05"
    )

    # Verify IR device with fallback name
    ir_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "123456789ABC-irdevice:30"), config_entry.entry_id
    )
    assert ir_device is not None
    assert ir_device.name == "IR Device 30"

    # Verify entity belongs to the IR device
    assert entry.device_id == ir_device.id

    # Verify the IR device is a child of the main device
    main_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "123456789ABC"), config_entry.entry_id
    )
    assert main_device is not None
    assert ir_device.parent_device_id == main_device.id


@pytest.mark.usefixtures("mock_ledstrip_rpc_device")
async def test_rpc_ledstrip_next_effect_button(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test RPC LED strip next effect button."""
    entity_id = "button.test_name_next_effect"

    await init_integration(hass, 4)

    assert (state := hass.states.get(entity_id))
    assert state == snapshot(name=f"{entity_id}-state")

    assert (entry := entity_registry.async_get(entity_id))
    assert entry == snapshot(name=f"{entity_id}-entry")

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_rpc_device.ledstrip_next_effect.assert_called_once_with(0)


@pytest.mark.usefixtures("mock_ledstrip_rpc_device")
async def test_rpc_ledstrip_next_effect_button_kept_on_reload(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
) -> None:
    """Test the LED strip next effect button is not removed as orphaned on reload."""
    entity_id = "button.test_name_next_effect"

    config_entry = await init_integration(hass, 4)
    assert entity_registry.async_get(entity_id)

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id)
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN
