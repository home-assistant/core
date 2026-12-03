"""Tests for the SwitchBot Cloud light platform."""

from unittest.mock import AsyncMock, call, patch

import pytest
from switchbot_api import Device, SwitchBotAPI
from switchbot_api.common import Commands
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
    ATTR_EFFECT,
    ATTR_EFFECT_LIST,
    DATA_COMPONENT,
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.switchbot_cloud.const import (
    DEVICE_SUPPORT_MAP,
    SwitchbotCloudDeviceConfig,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from . import configure_integration

DEVICE_ID = "light-id-1"
ENTITY_ID = "light.light_1"
LIGHT_STATUS = {"brightness": 38, "color": "255:70:5", "colorTemperature": 3333}

NEON_LIGHTS = [
    ("RGBIC Neon Rope Light", RGBICNeonRopeLightCommands),
    ("RGBIC Neon Wire Rope Light", RGBICNeonWireRopeLightCommands),
]
RGBWW_LIGHTS = [
    ("Strip Light 3", StripLight3Commands),
    ("Floor Lamp", FloorLampCommands),
    ("Color Bulb", ColorBulbCommands),
    ("RGBICWW Floor Lamp", RGBICWWFloorLampCommands),
    ("Permanent Outdoor Lights", PermanentOutdoorLightsCommands),
    ("RGBICWW Strip Light", RGBICWWStripLightCommands),
]
CEILING_LIGHTS = [
    ("Ceiling Light", CeilingLightCommands),
    ("Ceiling Light Pro", CeilingLightProCommands),
]
COLOR_TEMPERATURE_LIGHTS = [*CEILING_LIGHTS, *RGBWW_LIGHTS]
LIGHT_MODELS = [
    ("Candle Warmer Lamp", CandleWarmerLampCommands),
    ("Strip Light", StripLightCommands),
    *NEON_LIGHTS,
    *COLOR_TEMPERATURE_LIGHTS,
]


def _light_device(device_type: str) -> Device:
    """Create a light device for the integration tests."""
    return Device(
        deviceId=DEVICE_ID,
        deviceName="light-1",
        deviceType=device_type,
        hubDeviceId="test-hub-id",
    )


@pytest.mark.parametrize("device_type", [model for model, _ in LIGHT_MODELS])
async def test_light_without_status(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
) -> None:
    """Test that a light with no status is shown as unknown."""
    mock_list_devices.return_value = [_light_device(device_type)]
    mock_get_status.return_value = None
    entry = await configure_integration(hass)

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("device_type", "command"),
    [(model, commands.ON) for model, commands in LIGHT_MODELS],
)
@pytest.mark.parametrize("power_key", ["power", "powerState"])
async def test_light_turn_on(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    command: Commands,
    power_key: str,
) -> None:
    """Test turning on and reading the refreshed polling or webhook state."""
    mock_list_devices.return_value = [_light_device(device_type)]
    mock_get_status.return_value = {**LIGHT_STATUS, "power": "off"}
    await configure_integration(hass)

    mock_get_status.return_value = {**LIGHT_STATUS, power_key: "ON"}
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    mock_send_command.assert_awaited_once_with(DEVICE_ID, command, "command", "default")
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("device_type", "command"),
    [(model, commands.OFF) for model, commands in LIGHT_MODELS],
)
async def test_light_turn_off(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    command: Commands,
) -> None:
    """Test turning off and refreshing the entity state."""
    mock_list_devices.return_value = [_light_device(device_type)]
    mock_get_status.return_value = {**LIGHT_STATUS, "power": "on"}
    await configure_integration(hass)

    mock_get_status.return_value = {**LIGHT_STATUS, "power": "off", "brightness": 0}
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    mock_send_command.assert_awaited_once_with(DEVICE_ID, command, "command", "default")
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("device_type", "brightness_command", "color_command", "parameter", "color_mode"),
    [
        (
            "Strip Light",
            StripLightCommands.SET_BRIGHTNESS,
            StripLightCommands.SET_COLOR,
            "131:188:255",
            ColorMode.RGB,
        ),
        *(
            (
                model,
                commands.SET_BRIGHTNESS,
                commands.SET_COLOR_TEMPERATURE,
                "3333",
                ColorMode.COLOR_TEMP,
            )
            for model, commands in COLOR_TEMPERATURE_LIGHTS
        ),
    ],
)
async def test_light_set_color_temperature(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    brightness_command: Commands,
    color_command: Commands,
    parameter: str,
    color_mode: ColorMode,
) -> None:
    """Test color temperature and the order of a combined brightness change."""
    mock_list_devices.return_value = [_light_device(device_type)]
    mock_get_status.return_value = {**LIGHT_STATUS, "power": "off"}
    await configure_integration(hass)

    mock_get_status.return_value = {**LIGHT_STATUS, "power": "on"}
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                "brightness": 99,
                "color_temp_kelvin": 3333,
            },
            blocking=True,
        )

    assert mock_send_command.await_args_list == [
        call(DEVICE_ID, brightness_command, "command", "38"),
        call(DEVICE_ID, color_command, "command", parameter),
    ]
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[ATTR_COLOR_MODE] == color_mode


@pytest.mark.parametrize(
    ("device_type", "service_commands", "direct_command", "direct_parameter"),
    [
        (
            "Strip Light",
            (
                (StripLightCommands.SET_BRIGHTNESS, "38"),
                (StripLightCommands.SET_COLOR, "5:70:255"),
            ),
            StripLightCommands.SET_COLOR,
            "5:70:255",
        ),
        *(
            (
                model,
                (
                    (commands.SET_BRIGHTNESS, "38"),
                    (commands.SET_COLOR, "255:70:5"),
                ),
                commands.SET_COLOR,
                "255:70:5",
            )
            for model, commands in (*NEON_LIGHTS, *RGBWW_LIGHTS)
        ),
        *(
            (
                model,
                (
                    (commands.SET_BRIGHTNESS, "38"),
                    (commands.SET_COLOR_TEMPERATURE, "3956"),
                ),
                StripLightCommands.SET_COLOR,
                "5:70:255",
            )
            for model, commands in CEILING_LIGHTS
        ),
        (
            "Candle Warmer Lamp",
            ((CandleWarmerLampCommands.SET_BRIGHTNESS, "38"),),
            StripLightCommands.SET_COLOR,
            "5:70:255",
        ),
    ],
)
async def test_light_set_rgb(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    service_commands: tuple[tuple[Commands, str], ...],
    direct_command: Commands,
    direct_parameter: str,
) -> None:
    """Test RGB service behavior and the channel order of direct RGB commands."""
    mock_list_devices.return_value = [_light_device(device_type)]
    mock_get_status.return_value = {**LIGHT_STATUS, "power": "off"}
    await configure_integration(hass)
    rgb_color = (255, 70, 5)

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                "brightness": 99,
                "rgb_color": rgb_color,
            },
            blocking=True,
        )

    assert mock_send_command.await_args_list == [
        call(DEVICE_ID, command, "command", parameter)
        for command, parameter in service_commands
    ]

    entity = hass.data[DATA_COMPONENT].get_entity(ENTITY_ID)
    assert entity is not None
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await entity.async_turn_on(rgb_color=rgb_color)

    mock_send_command.assert_awaited_once_with(
        DEVICE_ID, direct_command, "command", direct_parameter
    )


@pytest.mark.parametrize(
    ("device_type", "command"),
    [(model, commands.SET_BRIGHTNESS) for model, commands in LIGHT_MODELS],
)
async def test_light_set_brightness(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    command: Commands,
) -> None:
    """Test the brightness command and the refreshed brightness scale."""
    mock_list_devices.return_value = [_light_device(device_type)]
    mock_get_status.return_value = {**LIGHT_STATUS, "power": "off", "brightness": 1}
    await configure_integration(hass)

    mock_get_status.return_value = {**LIGHT_STATUS, "power": "on"}
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID, "brightness": 99},
            blocking=True,
        )

    mock_send_command.assert_awaited_once_with(DEVICE_ID, command, "command", "38")
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["brightness"] == 96


@pytest.mark.parametrize(
    ("device_type", "turn_on_command", "effect_command"),
    [
        (model, commands.ON, commands.SET_LIGHT_EFFECT)
        for model, commands in (
            *NEON_LIGHTS,
            ("RGBICWW Floor Lamp", RGBICWWFloorLampCommands),
            ("Permanent Outdoor Lights", PermanentOutdoorLightsCommands),
            ("RGBICWW Strip Light", RGBICWWStripLightCommands),
        )
    ],
)
@pytest.mark.parametrize(
    ("effect", "expected_effect", "effect_id"),
    [
        pytest.param("romance", "romance", 0, id="effect-key"),
        pytest.param("Romance", "romance", 0, id="legacy-name"),
        pytest.param("valentine_day", "valentine_day", 9, id="valentine-key"),
        pytest.param("Valentine's Day", "valentine_day", 9, id="valentine-name"),
        pytest.param("valentines_day", "valentine_day", 9, id="valentine-alias"),
    ],
)
async def test_light_set_effect(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    turn_on_command: Commands,
    effect_command: Commands,
    effect: str,
    expected_effect: str,
    effect_id: int,
) -> None:
    """Test setting a preset and reporting its translation key."""
    mock_list_devices.return_value = [_light_device(device_type)]
    mock_get_status.return_value = {**LIGHT_STATUS, "power": "off"}
    await configure_integration(hass)

    mock_get_status.return_value = {**LIGHT_STATUS, "power": "on"}
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.EFFECT: effect},
            blocking=True,
        )

    assert mock_send_command.await_args_list == [
        call(DEVICE_ID, turn_on_command, "command", "default"),
        call(DEVICE_ID, effect_command, "command", {"effectId": effect_id}),
    ]
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[ATTR_EFFECT] == expected_effect
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.BRIGHTNESS
    assert len(state.attributes[ATTR_EFFECT_LIST]) == 26
    assert expected_effect in state.attributes[ATTR_EFFECT_LIST]
    entity = hass.data[DATA_COMPONENT].get_entity(ENTITY_ID)
    assert entity is not None
    assert entity.translation_key == "light"


async def test_light_rejects_unknown_effect(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
) -> None:
    """Test that an unknown effect is rejected before sending commands."""
    mock_list_devices.return_value = [_light_device("RGBICWW Strip Light")]
    mock_get_status.return_value = {**LIGHT_STATUS, "power": "off"}
    await configure_integration(hass)

    with (
        patch.object(SwitchBotAPI, "send_command") as mock_send_command,
        pytest.raises(ServiceValidationError) as error,
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.EFFECT: "Unknown"},
            blocking=True,
        )

    assert error.value.translation_key == "invalid_effect"
    mock_send_command.assert_not_called()


async def test_unsupported_light_device_type(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that an unsupported device type fails the light platform setup."""
    mock_list_devices.return_value = [_light_device("Unsupported Light")]
    mock_get_status.return_value = {**LIGHT_STATUS, "power": "off"}

    with patch.dict(
        DEVICE_SUPPORT_MAP,
        {
            "Unsupported Light": SwitchbotCloudDeviceConfig(
                True, entity_config=(Platform.LIGHT,)
            )
        },
    ):
        await configure_integration(hass)

    assert "Unsupported device type: Unsupported Light" in caplog.text
    assert hass.states.get(ENTITY_ID) is None
