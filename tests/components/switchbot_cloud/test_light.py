"""Tests for the SwitchBot Cloud light platform."""

from unittest.mock import AsyncMock, call, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.typing import ClientSessionGenerator
from switchbot_api import Device, SwitchBotAPI
from switchbot_api.common import Commands
from switchbot_api.exceptions import (
    SwitchBotConnectionError,
    SwitchBotDeviceOfflineError,
    SwitchBotError,
)
from switchbot_api.light import (
    CandleWarmerLampCommands,
    CeilingLightCommands,
    CeilingLightProCommands,
    ColorBulbCommands,
    FloorLampCommands,
    PermanentOutdoorLightsCommands,
    RGBICNeonRopeLightCommands,
    RGBICNeonWireRopeLightCommands,
    RGBICWWCeilingLightCommands,
    RGBICWWFloorLampCommands,
    RGBICWWStripLightCommands,
    StripLight3Commands,
    StripLightCommands,
)

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    EFFECT_OFF,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_WEBHOOK_ID,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import REQUEST_REFRESH_DEFAULT_COOLDOWN

from . import configure_integration

DEVICE_ID = "light-id-1"
ENTITY_ID = "light.light_1"
MAIN_LIGHT_ENTITY_ID = "light.light_1_main_light"
COLOR_LIGHT_ENTITY_ID = "light.light_1_color_light"
LIGHT_STATUS = {"brightness": 38, "color": "255:70:5", "colorTemperature": 3333}

RGBICWW_CEILING_STATUS = {
    "mainLightPower": "off",
    "mainLightBrightness": 40,
    "mainLightColorTemp": 3000,
    "colorLightPower": "off",
    "colorLightBrightness": 60,
    "colorLightRGB": "255:70:5",
}
RGBICWW_CEILING_ON_STATUS = {
    **RGBICWW_CEILING_STATUS,
    "mainLightPower": "on",
    "colorLightPower": "on",
}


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
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == color_mode


@pytest.mark.parametrize(
    ("device_type", "service_commands"),
    [
        (
            "Strip Light",
            (
                (StripLightCommands.SET_BRIGHTNESS, "38"),
                (StripLightCommands.SET_COLOR, "5:70:255"),
            ),
        ),
        *(
            (
                model,
                (
                    (commands.SET_BRIGHTNESS, "38"),
                    (commands.SET_COLOR, "255:70:5"),
                ),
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
            )
            for model, commands in CEILING_LIGHTS
        ),
        (
            "Candle Warmer Lamp",
            ((CandleWarmerLampCommands.SET_BRIGHTNESS, "38"),),
        ),
    ],
)
async def test_light_set_rgb(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    service_commands: tuple[tuple[Commands, str], ...],
) -> None:
    """Test the commands sent for an RGB color with a brightness change."""
    mock_list_devices.return_value = [_light_device(device_type)]
    mock_get_status.return_value = {**LIGHT_STATUS, "power": "off"}
    await configure_integration(hass)

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                "brightness": 99,
                "rgb_color": (255, 70, 5),
            },
            blocking=True,
        )

    assert mock_send_command.await_args_list == [
        call(DEVICE_ID, command, "command", parameter)
        for command, parameter in service_commands
    ]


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
    """Test setting a preset effect."""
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
    assert state.attributes[LightEntityStateAttribute.EFFECT] == expected_effect
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.BRIGHTNESS
    )
    assert len(state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST]) == 26
    assert (
        expected_effect in state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST]
    )


@pytest.mark.parametrize(
    ("device_type", "status", "entity_id"),
    [
        ("RGBICWW Strip Light", {**LIGHT_STATUS, "power": "off"}, ENTITY_ID),
        ("RGBICWW Ceiling Light", RGBICWW_CEILING_STATUS, COLOR_LIGHT_ENTITY_ID),
    ],
)
async def test_light_rejects_unknown_effect(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device_type: str,
    status: dict[str, str | int],
    entity_id: str,
) -> None:
    """Test that an unknown effect is rejected before sending commands."""
    mock_list_devices.return_value = [_light_device(device_type)]
    mock_get_status.return_value = status
    await configure_integration(hass)

    with (
        patch.object(SwitchBotAPI, "send_command") as mock_send_command,
        pytest.raises(ServiceValidationError) as error,
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.EFFECT: "Unknown"},
            blocking=True,
        )

    assert error.value.translation_key == "invalid_effect"
    mock_send_command.assert_not_called()


@pytest.mark.parametrize(
    ("status", "expected_main", "expected_color"),
    [
        pytest.param(
            None,
            (STATE_UNKNOWN, None, None),
            (STATE_UNKNOWN, None, None),
            id="unknown",
        ),
        pytest.param(
            RGBICWW_CEILING_STATUS,
            (STATE_OFF, None, None),
            (STATE_OFF, None, None),
            id="both-off",
        ),
        pytest.param(
            {**RGBICWW_CEILING_STATUS, "power": "partial", "mainLightPower": "on"},
            (STATE_ON, 102, 3000),
            (STATE_OFF, None, None),
            id="main-only",
        ),
        pytest.param(
            {**RGBICWW_CEILING_STATUS, "power": "partial", "colorLightPower": "on"},
            (STATE_OFF, None, None),
            (STATE_ON, 153, (255, 70, 5)),
            id="color-only",
        ),
        pytest.param(
            RGBICWW_CEILING_ON_STATUS,
            (STATE_ON, 102, 3000),
            (STATE_ON, 153, (255, 70, 5)),
            id="both-on",
        ),
    ],
)
async def test_rgbicww_ceiling_light_status(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    status: dict[str, str | int] | None,
    expected_main: tuple[str, int | None, int | None],
    expected_color: tuple[str, int | None, tuple[int, int, int] | None],
) -> None:
    """Test both light entities and their independent state."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = status
    entry = await configure_integration(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert set(hass.states.async_entity_ids(LIGHT_DOMAIN)) == {
        MAIN_LIGHT_ENTITY_ID,
        COLOR_LIGHT_ENTITY_ID,
    }
    main_entry = entity_registry.async_get(MAIN_LIGHT_ENTITY_ID)
    color_entry = entity_registry.async_get(COLOR_LIGHT_ENTITY_ID)
    assert main_entry is not None
    assert color_entry is not None
    assert main_entry.translation_key == "main_light"
    assert color_entry.translation_key == "color_light"
    assert main_entry.unique_id == DEVICE_ID
    assert color_entry.unique_id == f"{DEVICE_ID}-color"
    assert main_entry.device_id is not None
    assert main_entry.device_id == color_entry.device_id

    main = hass.states.get(MAIN_LIGHT_ENTITY_ID)
    color = hass.states.get(COLOR_LIGHT_ENTITY_ID)
    assert main is not None
    assert color is not None
    assert (
        main.state,
        main.attributes.get(LightEntityStateAttribute.BRIGHTNESS),
        main.attributes.get(LightEntityStateAttribute.COLOR_TEMP_KELVIN),
    ) == expected_main
    assert (
        color.state,
        color.attributes.get(LightEntityStateAttribute.BRIGHTNESS),
        color.attributes.get(LightEntityStateAttribute.RGB_COLOR),
    ) == expected_color
    assert main.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP
    ]
    assert color.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.RGB
    ]
    assert LightEntityCapabilityAttribute.EFFECT_LIST not in main.attributes
    assert len(color.attributes[LightEntityCapabilityAttribute.EFFECT_LIST]) == 27
    assert EFFECT_OFF in color.attributes[LightEntityCapabilityAttribute.EFFECT_LIST]


@pytest.mark.usefixtures("mock_delete_webhook", "mock_setup_webhook")
async def test_rgbicww_ceiling_light_webhook(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test updating both light entities via a SwitchBot webhook."""
    await async_process_ha_core_config(hass, {"external_url": "https://example.com"})
    mock_get_webook_configuration.return_value = {"urls": []}
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = {**RGBICWW_CEILING_STATUS, "deviceId": DEVICE_ID}
    entry = await configure_integration(hass)

    assert hass.states.get(MAIN_LIGHT_ENTITY_ID).state == STATE_OFF
    assert hass.states.get(COLOR_LIGHT_ENTITY_ID).state == STATE_OFF

    client = await hass_client_no_auth()
    response = await client.post(
        f"/api/webhook/{entry.data[CONF_WEBHOOK_ID]}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "deviceMac": DEVICE_ID,
                "deviceType": "RGBICWW Ceiling Light",
                "powerState": "ON",
                "brightness": 40,
                "colorTemperature": 3000,
                "colorLightPowerState": "ON",
                "colorLightBrightness": 60,
                "colorLightColor": "255:70:5",
            },
        },
    )
    assert response.status == 200
    await hass.async_block_till_done()

    main = hass.states.get(MAIN_LIGHT_ENTITY_ID)
    color = hass.states.get(COLOR_LIGHT_ENTITY_ID)
    assert main.state == STATE_ON
    assert main.attributes[LightEntityStateAttribute.BRIGHTNESS] == 102
    assert main.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 3000
    assert color.state == STATE_ON
    assert color.attributes[LightEntityStateAttribute.BRIGHTNESS] == 153
    assert color.attributes[LightEntityStateAttribute.RGB_COLOR] == (255, 70, 5)


@pytest.mark.parametrize(
    ("entity_id", "power_key", "command"),
    [
        (
            MAIN_LIGHT_ENTITY_ID,
            "mainLightPower",
            RGBICWWCeilingLightCommands.TURN_ON_MAIN_LIGHT,
        ),
        (
            COLOR_LIGHT_ENTITY_ID,
            "colorLightPower",
            RGBICWWCeilingLightCommands.TURN_ON_COLOR_LIGHT,
        ),
    ],
)
async def test_rgbicww_ceiling_light_turn_on(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    entity_id: str,
    power_key: str,
    command: Commands,
) -> None:
    """Test turning on either light while the other light is on."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = {**RGBICWW_CEILING_ON_STATUS, power_key: "off"}
    await configure_integration(hass)

    mock_get_status.reset_mock()
    mock_get_status.return_value = RGBICWW_CEILING_ON_STATUS
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    mock_send_command.assert_awaited_once_with(DEVICE_ID, command, "command", "default")
    mock_get_status.assert_awaited_once_with(DEVICE_ID)
    assert hass.states.get(MAIN_LIGHT_ENTITY_ID).state == STATE_ON
    assert hass.states.get(COLOR_LIGHT_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize(
    ("entity_id", "other_entity_id", "power_key", "command"),
    [
        (
            MAIN_LIGHT_ENTITY_ID,
            COLOR_LIGHT_ENTITY_ID,
            "mainLightPower",
            RGBICWWCeilingLightCommands.TURN_OFF_MAIN_LIGHT,
        ),
        (
            COLOR_LIGHT_ENTITY_ID,
            MAIN_LIGHT_ENTITY_ID,
            "colorLightPower",
            RGBICWWCeilingLightCommands.TURN_OFF_COLOR_LIGHT,
        ),
    ],
)
async def test_rgbicww_ceiling_light_turn_off(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    entity_id: str,
    other_entity_id: str,
    power_key: str,
    command: Commands,
) -> None:
    """Test turning off either light while the other stays on."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = RGBICWW_CEILING_ON_STATUS
    await configure_integration(hass)

    mock_get_status.reset_mock()
    mock_get_status.return_value = {**RGBICWW_CEILING_ON_STATUS, power_key: "off"}
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    mock_send_command.assert_awaited_once_with(DEVICE_ID, command, "command", "default")
    mock_get_status.assert_awaited_once_with(DEVICE_ID)
    assert hass.states.get(entity_id).state == STATE_OFF
    assert hass.states.get(other_entity_id).state == STATE_ON


@pytest.mark.parametrize(
    ("entity_id", "command"),
    [
        (MAIN_LIGHT_ENTITY_ID, RGBICWWCeilingLightCommands.SET_MAIN_LIGHT_BRIGHTNESS),
        (COLOR_LIGHT_ENTITY_ID, RGBICWWCeilingLightCommands.SET_COLOR_LIGHT_BRIGHTNESS),
    ],
)
@pytest.mark.parametrize(("brightness", "parameter"), [(99, "38"), (1, "1")])
async def test_rgbicww_ceiling_light_set_brightness(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    entity_id: str,
    command: Commands,
    brightness: int,
    parameter: str,
) -> None:
    """Test setting brightness independently for either light."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = RGBICWW_CEILING_ON_STATUS
    await configure_integration(hass)

    mock_get_status.reset_mock()
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: entity_id,
                LightServiceArgument.BRIGHTNESS: brightness,
            },
            blocking=True,
        )

    mock_send_command.assert_awaited_once_with(DEVICE_ID, command, "command", parameter)
    mock_get_status.assert_awaited_once_with(DEVICE_ID)
    assert hass.states.get(MAIN_LIGHT_ENTITY_ID).state == STATE_ON
    assert hass.states.get(COLOR_LIGHT_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize(
    ("entity_id", "power_key", "args", "commands"),
    [
        pytest.param(
            MAIN_LIGHT_ENTITY_ID,
            "mainLightPower",
            {LightServiceArgument.COLOR_TEMP_KELVIN: 3000},
            (
                (RGBICWWCeilingLightCommands.TURN_ON_MAIN_LIGHT, "default"),
                (RGBICWWCeilingLightCommands.SET_MAIN_LIGHT_COLOR_TEMP, "3000"),
            ),
            id="color-temperature",
        ),
        pytest.param(
            COLOR_LIGHT_ENTITY_ID,
            "colorLightPower",
            {LightServiceArgument.RGB_COLOR: (255, 70, 5)},
            (
                (RGBICWWCeilingLightCommands.TURN_ON_COLOR_LIGHT, "default"),
                (RGBICWWCeilingLightCommands.SET_COLOR_LIGHT_RGB, "255:70:5"),
            ),
            id="rgb",
        ),
    ],
)
async def test_rgbicww_ceiling_light_set_color(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    entity_id: str,
    power_key: str,
    args: dict[str, int | tuple[int, int, int]],
    commands: tuple[tuple[Commands, str], ...],
) -> None:
    """Test setting color temperature or RGB with the other light on."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = {**RGBICWW_CEILING_ON_STATUS, power_key: "off"}
    await configure_integration(hass)

    mock_get_status.reset_mock()
    mock_get_status.return_value = RGBICWW_CEILING_ON_STATUS
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, **args},
            blocking=True,
        )

    assert mock_send_command.await_args_list == [
        call(DEVICE_ID, command, "command", parameter)
        for command, parameter in commands
    ]
    mock_get_status.assert_awaited_once_with(DEVICE_ID)
    assert hass.states.get(MAIN_LIGHT_ENTITY_ID).state == STATE_ON
    assert hass.states.get(COLOR_LIGHT_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize(
    ("effect", "effect_id"), [("romance", 0), ("valentine_day", 9)]
)
async def test_rgbicww_ceiling_light_set_effect(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    effect: str,
    effect_id: int,
) -> None:
    """Test setting a color light effect while the main light is on."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = {**RGBICWW_CEILING_STATUS, "mainLightPower": "on"}
    await configure_integration(hass)

    mock_get_status.reset_mock()
    mock_get_status.return_value = RGBICWW_CEILING_ON_STATUS
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: COLOR_LIGHT_ENTITY_ID,
                LightServiceArgument.EFFECT: effect,
            },
            blocking=True,
        )

    assert mock_send_command.await_args_list == [
        call(
            DEVICE_ID,
            RGBICWWCeilingLightCommands.TURN_ON_COLOR_LIGHT,
            "command",
            "default",
        ),
        call(
            DEVICE_ID,
            RGBICWWCeilingLightCommands.SET_LIGHT_EFFECT,
            "command",
            {"effectId": effect_id},
        ),
    ]
    mock_get_status.assert_awaited_once_with(DEVICE_ID)
    color = hass.states.get(COLOR_LIGHT_ENTITY_ID)
    assert color.state == STATE_ON
    assert color.attributes[LightEntityStateAttribute.EFFECT] == effect
    assert (
        color.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.BRIGHTNESS
    )
    assert hass.states.get(MAIN_LIGHT_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize("effect", ["romance", "valentine_day"])
async def test_rgbicww_ceiling_light_cancel_effect(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    freezer: FrozenDateTimeFactory,
    effect: str,
) -> None:
    """Test returning the color light to static RGB without changing the main light."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = {**RGBICWW_CEILING_STATUS, "colorLightPower": "on"}
    await configure_integration(hass)

    with patch.object(SwitchBotAPI, "send_command"):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: COLOR_LIGHT_ENTITY_ID,
                LightServiceArgument.EFFECT: effect,
            },
            blocking=True,
        )
    assert (
        hass.states.get(COLOR_LIGHT_ENTITY_ID).attributes[
            LightEntityStateAttribute.EFFECT
        ]
        == effect
    )

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: COLOR_LIGHT_ENTITY_ID,
                LightServiceArgument.EFFECT: EFFECT_OFF,
            },
            blocking=True,
        )

    mock_send_command.assert_awaited_once_with(
        DEVICE_ID,
        RGBICWWCeilingLightCommands.SET_COLOR_LIGHT_RGB,
        "command",
        "255:70:5",
    )
    freezer.tick(REQUEST_REFRESH_DEFAULT_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    color = hass.states.get(COLOR_LIGHT_ENTITY_ID)
    assert color is not None
    assert color.state == STATE_ON
    assert color.attributes[LightEntityStateAttribute.EFFECT] == EFFECT_OFF
    assert color.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.RGB
    assert hass.states.get(MAIN_LIGHT_ENTITY_ID).state == STATE_OFF


async def test_rgbicww_ceiling_light_cancel_effect_without_color(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
) -> None:
    """Test that canceling an active effect requires a static color."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = {
        **RGBICWW_CEILING_STATUS,
        "colorLightPower": "on",
        "colorLightRGB": None,
    }
    await configure_integration(hass)

    with patch.object(SwitchBotAPI, "send_command"):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: COLOR_LIGHT_ENTITY_ID,
                LightServiceArgument.EFFECT: "romance",
            },
            blocking=True,
        )

    with (
        patch.object(SwitchBotAPI, "send_command") as mock_send_command,
        pytest.raises(ServiceValidationError) as exc_info,
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: COLOR_LIGHT_ENTITY_ID,
                LightServiceArgument.EFFECT: EFFECT_OFF,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "missing_static_color"
    mock_send_command.assert_not_called()


@pytest.mark.parametrize(
    ("api_error", "translation_key"),
    [
        (SwitchBotDeviceOfflineError("offline"), "device_offline"),
        (SwitchBotConnectionError("conn"), "connection_error"),
        (SwitchBotError("boom"), "command_failed"),
    ],
)
async def test_rgbicww_ceiling_color_light_api_error(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    api_error: Exception,
    translation_key: str,
) -> None:
    """Test that color light command errors are translated."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = RGBICWW_CEILING_STATUS
    await configure_integration(hass)

    with (
        patch.object(
            SwitchBotAPI, "send_command", side_effect=api_error
        ) as mock_send_command,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: COLOR_LIGHT_ENTITY_ID},
            blocking=True,
        )

    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.__cause__ is api_error
    mock_send_command.assert_awaited_once_with(
        DEVICE_ID, RGBICWWCeilingLightCommands.TURN_ON_COLOR_LIGHT, "command", "default"
    )


@pytest.mark.parametrize(
    ("rgb", "args"),
    [
        pytest.param("255:70:5", {}, id="reported-color"),
        pytest.param(
            None,
            {LightServiceArgument.RGB_COLOR: (255, 70, 5)},
            id="requested-color",
        ),
    ],
)
async def test_rgbicww_ceiling_light_cancel_unknown_effect(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    rgb: str | None,
    args: dict[str, tuple[int, int, int]],
) -> None:
    """Test canceling an effect started outside Home Assistant."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    status = {
        **RGBICWW_CEILING_STATUS,
        "mainLightPower": "on",
        "colorLightPower": "on",
    }
    mock_get_status.return_value = {**status, "colorLightRGB": rgb}
    await configure_integration(hass)

    color = hass.states.get(COLOR_LIGHT_ENTITY_ID)
    assert color.attributes.get(LightEntityStateAttribute.EFFECT) is None
    mock_get_status.return_value = status

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: COLOR_LIGHT_ENTITY_ID,
                LightServiceArgument.EFFECT: EFFECT_OFF,
                **args,
            },
            blocking=True,
        )

    mock_send_command.assert_awaited_once_with(
        DEVICE_ID,
        RGBICWWCeilingLightCommands.SET_COLOR_LIGHT_RGB,
        "command",
        "255:70:5",
    )
    color = hass.states.get(COLOR_LIGHT_ENTITY_ID)
    assert color.state == STATE_ON
    assert color.attributes[LightEntityStateAttribute.EFFECT] == EFFECT_OFF
    assert color.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.RGB
    assert hass.states.get(MAIN_LIGHT_ENTITY_ID).state == STATE_ON


async def test_rgbicww_ceiling_light_cancel_unknown_effect_without_color(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
) -> None:
    """Test that canceling an unknown effect requires a static color."""
    mock_list_devices.return_value = [_light_device("RGBICWW Ceiling Light")]
    mock_get_status.return_value = {
        **RGBICWW_CEILING_STATUS,
        "colorLightPower": "on",
        "colorLightRGB": None,
    }
    await configure_integration(hass)

    with (
        patch.object(SwitchBotAPI, "send_command") as mock_send_command,
        pytest.raises(ServiceValidationError) as exc_info,
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: COLOR_LIGHT_ENTITY_ID,
                LightServiceArgument.EFFECT: EFFECT_OFF,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "missing_static_color"
    mock_send_command.assert_not_called()
