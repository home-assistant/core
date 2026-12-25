"""Test for the switchbot_cloud relay switch & bot."""

from unittest.mock import AsyncMock, patch

import pytest
from switchbot_api import Device
from switchbot_api.exceptions import (
    SwitchBotConnectionError,
    SwitchBotDeviceOfflineError,
    SwitchBotError,
)

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.switchbot_cloud import SwitchBotAPI
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import configure_integration


@pytest.mark.parametrize(
    "device_model",
    ["Relay Switch 1", "Plug Mini (EU)", "Plug Mini (IT)"],
)
async def test_relay_switch(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_model: str,
) -> None:
    """Test turn on and turn off."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="relay-switch-id-1",
            deviceName="relay-switch-1",
            deviceType=device_model,
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.return_value = {"switchStatus": 0}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "switch.relay_switch_1"
    assert hass.states.get(entity_id).state == STATE_OFF

    with patch.object(SwitchBotAPI, "send_command"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    assert hass.states.get(entity_id).state == STATE_ON

    with patch.object(SwitchBotAPI, "send_command"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_switchmode_bot(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_setup_webhook,
    mock_get_webook_configuration,
) -> None:
    """Test turn on and turn off."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="bot-id-1",
            deviceName="bot-1",
            deviceType="Bot",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.return_value = {"deviceMode": "switchMode", "power": "off"}

    mock_setup_webhook.return_value = {
        "statusCode": 100,
        "body": {},
        "message": "success",
    }
    mock_get_webook_configuration.return_value = {
        "statusCode": 100,
        "body": {},
        "message": "success",
    }
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "switch.bot_1"
    assert hass.states.get(entity_id).state == STATE_OFF

    with patch.object(SwitchBotAPI, "send_command"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    assert hass.states.get(entity_id).state == STATE_ON

    with patch.object(SwitchBotAPI, "send_command"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_pressmode_bot_no_switch_entity(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_setup_webhook,
    mock_get_webook_configuration,
) -> None:
    """Test a pressMode bot isn't added as a switch."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="bot-id-1",
            deviceName="bot-1",
            deviceType="Bot",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.return_value = {"deviceMode": "pressMode"}
    mock_setup_webhook.return_value = {
        "statusCode": 100,
        "body": {},
        "message": "success",
    }
    mock_get_webook_configuration.return_value = {
        "statusCode": 100,
        "body": {},
        "message": "success",
    }

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert not hass.states.async_entity_ids(SWITCH_DOMAIN)


async def test_switch_relay_2pm_turn_on(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test switch relay 2pm turn on."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="relay-switch-id-1",
            deviceName="relay-switch-1",
            deviceType="Relay Switch 2PM",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.return_value = {"switchStatus": 0}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "switch.relay_switch_1_channel_1"
    assert hass.states.get(entity_id).state == STATE_OFF

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    mock_send_command.assert_called_once()


async def test_switch_relay_2pm_turn_off(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test switch relay 2pm turn off."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="relay-switch-id-1",
            deviceName="relay-switch-1",
            deviceType="Relay Switch 2PM",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.return_value = {"switchStatus": 0}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "switch.relay_switch_1_channel_1"
    assert hass.states.get(entity_id).state == STATE_OFF

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    mock_send_command.assert_called_once()


async def test_switch_relay_2pm_coordination_is_none(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test switch relay 2pm coordination is none."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="relay-switch-id-1",
            deviceName="relay-switch-1",
            deviceType="Relay Switch 2PM",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.return_value = None

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "switch.relay_switch_1_channel_1"
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("api_error", "translation_key"),
    [
        (SwitchBotDeviceOfflineError("offline"), "device_offline"),
        (SwitchBotConnectionError("conn"), "connection_error"),
        (SwitchBotError("boom"), "command_failed"),
    ],
)
async def test_switch_api_error_is_translated(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    api_error: Exception,
    translation_key: str,
) -> None:
    """Library exceptions are translated to HomeAssistantError so script flags work."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="relay-switch-id-1",
            deviceName="relay-switch-1",
            deviceType="Relay Switch 1",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.return_value = {"switchStatus": 0}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    with (
        patch.object(SwitchBotAPI, "send_command", side_effect=api_error),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.relay_switch_1"},
            blocking=True,
        )
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.__cause__ is api_error
