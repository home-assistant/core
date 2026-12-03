"""Test for the Switchbot Light Entity."""

from unittest.mock import AsyncMock, call, patch

import pytest
from switchbot_api import Device, SwitchBotAPI
from switchbot_api.light import (
    CandleWarmerLampCommands,
    CeilingLightCommands,
    CeilingLightProCommands,
    ColorBulbCommands,
    FloorLampCommands,
    PermanentOutdoorLightsCommands,
    RGBICNeonRopeLightCommands,
    RGBICNeonWireRopeLightCommands,
    RGBICWWFloorLampCommands,
    RGBICWWStripLightCommands,
    StripLight3Commands,
    StripLightCommands,
)

from homeassistant.components.light import (
    ATTR_COLOR_MODE,
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightService,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, TargetKey
from homeassistant.core import HomeAssistant

from . import configure_integration

CEILING_LIGHT_MODELS = [
    ("Ceiling Light", CeilingLightCommands),
    ("Ceiling Light Pro", CeilingLightProCommands),
]


async def test_coordinator_data_is_none(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test coordinator data is none."""

    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType="Strip Light",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [None]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"
    state = hass.states.get(entity_id)
    assert state.state is STATE_UNKNOWN


async def test_strip_light_turn_off(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test strip light turn off."""

    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType="Strip Light",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"power": "off", "brightness": 1, "color": "0:0:0", "colorTemperature": 4567},
        {"power": "off", "brightness": 10, "color": "0:0:0", "colorTemperature": 5555},
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"
    # state = hass.states.get(entity_id)

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_once()
    state = hass.states.get(entity_id)
    assert state.state is STATE_OFF


async def test_rgbww_light_turn_off(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test rgbww light turn_off."""

    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType="Strip Light 3",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"power": "off", "brightness": 1, "color": "0:0:0", "colorTemperature": 4567},
        {"power": "off", "brightness": 10, "color": "0:0:0", "colorTemperature": 5555},
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"

    with (
        patch.object(SwitchBotAPI, "send_command") as mock_send_command,
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_once()
    state = hass.states.get(entity_id)
    assert state.state is STATE_OFF


async def test_strip_light_turn_on(
    hass: HomeAssistant, mock_list_devices: AsyncMock, mock_get_status: AsyncMock
) -> None:
    """Test strip light turn on."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType="Strip Light",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"power": "off", "brightness": 1, "color": "0:0:0", "colorTemperature": 4567},
        {"power": "on", "brightness": 10, "color": "0:0:0", "colorTemperature": 5555},
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
            "colorTemperature": 5555,
        },
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
            "colorTemperature": 5555,
        },
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
            "colorTemperature": 5555,
        },
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
            "colorTemperature": 5555,
        },
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"
    state = hass.states.get(entity_id)
    assert state.state is STATE_OFF
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "brightness": 99},
            blocking=True,
        )
        mock_send_command.assert_called()
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "rgb_color": (255, 246, 158)},
            blocking=True,
        )
        mock_send_command.assert_awaited_once_with(
            "light-id-1", StripLightCommands.SET_COLOR, "command", "158:246:255"
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "color_temp_kelvin": 3333},
            blocking=True,
        )
        mock_send_command.assert_called()
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called()
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON


async def test_rgbww_light_turn_on(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test rgbww light turn on."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType="Strip Light 3",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"power": "off", "brightness": 1, "color": "0:0:0", "colorTemperature": 4567},
        {"power": "on", "brightness": 10, "color": "0:0:0", "colorTemperature": 5555},
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
            "colorTemperature": 5555,
        },
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
            "colorTemperature": 5555,
        },
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
            "colorTemperature": 5555,
        },
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
            "colorTemperature": 5555,
        },
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
            "colorTemperature": 5555,
        },
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
            "colorTemperature": 5555,
        },
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"
    state = hass.states.get(entity_id)
    assert state.state is STATE_OFF
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "color_temp_kelvin": 2800},
            blocking=True,
        )
        mock_send_command.assert_called()
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "brightness": 99},
            blocking=True,
        )
        mock_send_command.assert_called()
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called()
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "rgb_color": (255, 246, 158)},
            blocking=True,
        )
        mock_send_command.assert_called()
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON


@pytest.mark.parametrize(("device_type", "commands"), CEILING_LIGHT_MODELS)
async def test_ceiling_light_turn_on(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    commands: type[CeilingLightCommands | CeilingLightProCommands],
) -> None:
    """Test ceiling light turn on."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType=device_type,
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"power": "off", "brightness": 1, "colorTemperature": 4567},
        {"power": "on", "brightness": 10, "colorTemperature": 5555},
        {"power": "on", "brightness": 10, "colorTemperature": 5555},
        {"power": "on", "brightness": 10, "colorTemperature": 5555},
        {"power": "on", "brightness": 10, "colorTemperature": 5555},
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"
    state = hass.states.get(entity_id)
    assert state.state is STATE_OFF

    # Test turn on with brightness
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "brightness": 99},
            blocking=True,
        )
        mock_send_command.assert_called_with(
            "light-id-1",
            commands.SET_BRIGHTNESS,
            "command",
            "38",
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.COLOR_TEMP

    # Test turn on with color temp
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "color_temp_kelvin": 3333},
            blocking=True,
        )
        mock_send_command.assert_called_with(
            "light-id-1",
            commands.SET_COLOR_TEMPERATURE,
            "command",
            "3333",
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    # Test turn on without arguments
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_with(
            "light-id-1",
            commands.ON,
            "command",
            "default",
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.COLOR_TEMP


@pytest.mark.parametrize(("device_type", "commands"), CEILING_LIGHT_MODELS)
async def test_ceiling_light_turn_off(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    commands: type[CeilingLightCommands | CeilingLightProCommands],
) -> None:
    """Test ceiling light turn off."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType=device_type,
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"power": "on", "brightness": 1, "colorTemperature": 4567},
        {"power": "off", "brightness": 1, "colorTemperature": 4567},
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_with(
            "light-id-1",
            commands.OFF,
            "command",
            "default",
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_OFF


@pytest.mark.parametrize(
    ("device_type", "commands"),
    [
        ("RGBIC Neon Rope Light", RGBICNeonRopeLightCommands),
        ("RGBIC Neon Wire Rope Light", RGBICNeonWireRopeLightCommands),
    ],
)
async def test_rgbic_neon_rope_light(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    commands: type[RGBICNeonRopeLightCommands | RGBICNeonWireRopeLightCommands],
) -> None:
    """Test rgbic neon rope light."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType=device_type,
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"power": "off", "brightness": 1, "color": "0:0:0"},
        {"power": "on", "brightness": 10, "color": "0:0:0"},
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
        },
        {
            "power": "on",
            "brightness": 10,
            "color": "255:255:255",
        },
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"
    state = hass.states.get(entity_id)
    assert state.state is STATE_OFF

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "brightness": 99},
            blocking=True,
        )
        mock_send_command.assert_called()
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called()
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "rgb_color": (255, 246, 158)},
            blocking=True,
        )
        mock_send_command.assert_awaited_once_with(
            "light-id-1", commands.SET_COLOR, "command", "255:246:158"
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON


async def test_candle_warmer_lamp(
    hass: HomeAssistant, mock_list_devices: AsyncMock, mock_get_status: AsyncMock
) -> None:
    """Test candle warmer lamp."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType="Candle Warmer Lamp",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {
            "power": "off",
            "brightness": 1,
        },
        {
            "power": "on",
            "brightness": 10,
        },
        {
            "power": "on",
            "brightness": 10,
        },
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"
    state = hass.states.get(entity_id)
    assert state.state is STATE_OFF

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, "brightness": 99},
            blocking=True,
        )
        mock_send_command.assert_awaited_once_with(
            "light-id-1", CandleWarmerLampCommands.SET_BRIGHTNESS, "command", "38"
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_awaited_once_with(
            "light-id-1", CandleWarmerLampCommands.ON, "command", "default"
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON


async def test_rgbww_light_brightness_and_color_temp(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test RGBWW light turn on with both brightness and color temperature."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType="Strip Light 3",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"power": "off", "brightness": 1, "color": "0:0:0", "colorTemperature": 4567},
        {"power": "on", "brightness": 38, "color": "0:0:0", "colorTemperature": 3000},
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: entity_id,
                "brightness": 99,
                "color_temp_kelvin": 3000,
            },
            blocking=True,
        )
        assert mock_send_command.call_count == 2
        mock_send_command.assert_has_calls(
            [
                call("light-id-1", StripLight3Commands.SET_BRIGHTNESS, "command", "38"),
                call(
                    "light-id-1",
                    StripLight3Commands.SET_COLOR_TEMPERATURE,
                    "command",
                    "3000",
                ),
            ]
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.COLOR_TEMP


@pytest.mark.parametrize(
    ("device_type", "commands"),
    [
        ("Strip Light 3", StripLight3Commands),
        ("Floor Lamp", FloorLampCommands),
        ("Color Bulb", ColorBulbCommands),
        ("RGBICWW Floor Lamp", RGBICWWFloorLampCommands),
        ("Permanent Outdoor Lights", PermanentOutdoorLightsCommands),
        ("RGBICWW Strip Light", RGBICWWStripLightCommands),
    ],
)
async def test_rgbww_light_brightness_and_rgb_color(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    commands: type[
        StripLight3Commands
        | FloorLampCommands
        | ColorBulbCommands
        | RGBICWWFloorLampCommands
        | PermanentOutdoorLightsCommands
        | RGBICWWStripLightCommands
    ],
) -> None:
    """Test RGBWW light turn on with both brightness and RGB color."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType=device_type,
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"power": "off", "brightness": 1, "color": "0:0:0", "colorTemperature": 4567},
        {
            "power": "on",
            "brightness": 38,
            "color": "255:246:158",
            "colorTemperature": 4567,
        },
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: entity_id,
                "brightness": 99,
                "rgb_color": (255, 246, 158),
            },
            blocking=True,
        )
        assert mock_send_command.call_count == 2
        mock_send_command.assert_has_calls(
            [
                call("light-id-1", commands.SET_BRIGHTNESS, "command", "38"),
                call(
                    "light-id-1",
                    commands.SET_COLOR,
                    "command",
                    "255:246:158",
                ),
            ]
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.RGB


@pytest.mark.parametrize(("device_type", "commands"), CEILING_LIGHT_MODELS)
async def test_ceiling_light_brightness_and_color_temp(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    commands: type[CeilingLightCommands | CeilingLightProCommands],
) -> None:
    """Test ceiling light turn on with both brightness and color temperature."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="light-id-1",
            deviceName="light-1",
            deviceType=device_type,
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        {"power": "off", "brightness": 1, "colorTemperature": 4567},
        {"power": "on", "brightness": 38, "colorTemperature": 3000},
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "light.light_1"

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: entity_id,
                "brightness": 99,
                "color_temp_kelvin": 3000,
            },
            blocking=True,
        )
        assert mock_send_command.call_count == 2
        mock_send_command.assert_has_calls(
            [
                call("light-id-1", commands.SET_BRIGHTNESS, "command", "38"),
                call(
                    "light-id-1",
                    commands.SET_COLOR_TEMPERATURE,
                    "command",
                    "3000",
                ),
            ]
        )
    state = hass.states.get(entity_id)
    assert state.state is STATE_ON
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.COLOR_TEMP
