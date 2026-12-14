"""Velbus light platform tests."""

from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    FLASH_LONG,
    FLASH_SHORT,
    ColorMode,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.velbus.light import (
    VelbusButtonLight,
    VelbusEdgeLitLight,
    VelbusLedPwmLight,
    VelbusLight,
    _led_pwm_is_rgbw,
    _led_pwm_read_brightness,
    _led_pwm_read_rgbw,
    _scale_rgb_components,
    _scale_rgbw_components,
)
from homeassistant.const import EntityCategory, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import get_entity_id, init_integration


class _RgbOnlyLedPwmLight(VelbusLedPwmLight):
    """LED PWM light that stays in RGB mode instead of serving RGB as RGBW."""

    _serve_rgb_as_rgbw = False


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_dimmer_actions(
    hass: HomeAssistant,
    mock_dimmer: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test every supported dimmer action."""
    await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-10")
    # turn off
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_dimmer.set_dimmer_state.assert_called_once_with(0, 0)
    # turn on without brightness == restore previous brightness
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.TRANSITION: 1,
        },
        blocking=True,
    )
    mock_dimmer.restore_dimmer_state.assert_called_once_with(1)
    # turn on with brightness == 0
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.BRIGHTNESS: 0,
            LightServiceArgument.TRANSITION: 1,
        },
        blocking=True,
    )
    mock_dimmer.set_dimmer_state.assert_called_with(0, 1)
    assert mock_dimmer.set_dimmer_state.call_count == 2
    # turn on with brightness == 33
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.BRIGHTNESS: 33,
        },
        blocking=True,
    )
    mock_dimmer.set_dimmer_state.assert_called_with(12, 0)
    assert mock_dimmer.set_dimmer_state.call_count == 3


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_actions(
    hass: HomeAssistant,
    mock_button: AsyncMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test every supported button led action."""
    await init_integration(hass, config_entry)
    # turn off
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: "light.bedroom_kid_1_led_buttonon"},
        blocking=True,
    )
    mock_button.set_led_state.assert_called_once_with("off")
    # turn on
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.bedroom_kid_1_led_buttonon"},
        blocking=True,
    )
    mock_button.set_led_state.assert_called_with("on")
    assert mock_button.set_led_state.call_count == 2
    # turn on with FLASH_LONG
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.bedroom_kid_1_led_buttonon",
            LightServiceArgument.FLASH: FLASH_LONG,
        },
        blocking=True,
    )
    mock_button.set_led_state.assert_called_with("slow")
    assert mock_button.set_led_state.call_count == 3
    # turn on with FLASH_SHORT
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.bedroom_kid_1_led_buttonon",
            LightServiceArgument.FLASH: FLASH_SHORT,
        },
        blocking=True,
    )
    mock_button.set_led_state.assert_called_with("fast")
    assert mock_button.set_led_state.call_count == 4
    # turn on with UNKNOWN flash option
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.bedroom_kid_1_led_buttonon",
            LightServiceArgument.FLASH: FLASH_SHORT,
        },
        blocking=True,
    )
    mock_button.set_led_state.assert_called_with("fast")
    assert mock_button.set_led_state.call_count == 5


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_ambient_light_service(
    hass: HomeAssistant,
    mock_edge_ambient: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Edge-lit ambient lights are discovered and accept RGB light service calls."""
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(
        entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6-EdgeLitAmbient_left"
    )
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGB_COLOR: (1, 2, 3),
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )
    mock_edge_ambient.apply_rgb.assert_awaited_with(1, 2, 3, 128, turn_off=False)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_rgb_channel_light_service(
    hass: HomeAssistant,
    controller: MagicMock,
    mock_led_pwm_rgb: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """RGB PWM channels are discovered in production RGBW mode and accept rgb_color."""
    mock_led_pwm_rgb.is_on.return_value = False
    controller.return_value.get_all_led_pwm_light.return_value = [mock_led_pwm_rgb]
    controller.return_value.get_all_edge_lit.return_value = []
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["supported_color_modes"] == [ColorMode.RGBW]
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGB_COLOR: (5, 6, 7),
        },
        blocking=True,
    )
    mock_led_pwm_rgb.set_color.assert_awaited()
    args, kwargs = mock_led_pwm_rgb.set_color.await_args
    # HA converts rgb_color to rgbw_color for RGBW-mode entities.
    assert args == (0, 1, 3)
    assert kwargs["brightness"] == 7
    assert kwargs["white"] == 7


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_rgbw_light_service(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """LED PWM RGBW lights are discovered and accept rgbw_color service calls."""
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGBW_COLOR: (1, 2, 3, 4),
        },
        blocking=True,
    )
    mock_led_pwm_rgbw.set_color.assert_awaited()
    args, kwargs = mock_led_pwm_rgbw.set_color.await_args
    assert args == (1, 2, 3)
    assert kwargs["white"] == 4


def _mock_dimmer_channel() -> MagicMock:
    """Return a dimmer channel for unit tests."""
    channel = MagicMock()
    channel.get_module_serial.return_value = "serial"
    channel.get_module_address.return_value = 1
    channel.get_channel_number.return_value = 2
    channel.is_sub_device.return_value = True
    channel.get_name.return_value = "Dimmer"
    channel.is_on.return_value = True
    channel.get_dimmer_state.return_value = 50
    channel.set_dimmer_state = AsyncMock()
    channel.restore_dimmer_state = AsyncMock()
    return channel


def _mock_button_channel() -> MagicMock:
    """Return a button LED channel for unit tests."""
    channel = MagicMock()
    channel.get_module_serial.return_value = "serial"
    channel.get_module_address.return_value = 1
    channel.get_channel_number.return_value = 1
    channel.is_sub_device.return_value = False
    channel.get_name.return_value = "ButtonOn"
    channel.get_module_type_name.return_value = "VMB4RYLD"
    channel.get_module_type.return_value = 99
    channel.get_full_name.return_value = "Bedroom"
    channel.get_module_sw_version.return_value = "1.0.0"
    channel.is_on.return_value = True
    channel.set_led_state = AsyncMock()
    return channel


def test_dimmer_brightness_and_is_on() -> None:
    """Dimmer brightness is scaled from the channel dimmer state."""
    channel = _mock_dimmer_channel()
    entity = VelbusLight(channel)
    assert entity.is_on is True
    assert entity.brightness == 128


@pytest.mark.asyncio
async def test_dimmer_turn_on_restore_and_brightness() -> None:
    """Dimmer turn on restores, maps zero, and maps non-zero brightness."""
    channel = _mock_dimmer_channel()
    entity = VelbusLight(channel)
    await entity.async_turn_on(transition=2)
    channel.restore_dimmer_state.assert_awaited_once_with(2)
    await entity.async_turn_on(brightness=0, transition=1)
    channel.set_dimmer_state.assert_awaited_with(0, 1)
    await entity.async_turn_on(brightness=33)
    channel.set_dimmer_state.assert_awaited_with(12, 0)


@pytest.mark.asyncio
async def test_dimmer_turn_off() -> None:
    """Dimmer turn off sets dimmer state 0."""
    channel = _mock_dimmer_channel()
    entity = VelbusLight(channel)
    await entity.async_turn_off(transition=3)
    channel.set_dimmer_state.assert_awaited_once_with(0, 3)


def test_button_light_is_on() -> None:
    """Button LED reports on from the channel."""
    channel = _mock_button_channel()
    entity = VelbusButtonLight(channel)
    assert entity.is_on is True


@pytest.mark.asyncio
async def test_button_light_flash_and_off() -> None:
    """Button LED turn on/off maps flash options to LED states."""
    channel = _mock_button_channel()
    entity = VelbusButtonLight(channel)
    await entity.async_turn_on()
    channel.set_led_state.assert_awaited_with("on")
    await entity.async_turn_on(flash=FLASH_LONG)
    channel.set_led_state.assert_awaited_with("slow")
    await entity.async_turn_on(flash=FLASH_SHORT)
    channel.set_led_state.assert_awaited_with("fast")
    await entity.async_turn_on(flash="unknown")
    channel.set_led_state.assert_awaited_with("on")
    await entity.async_turn_off()
    channel.set_led_state.assert_awaited_with("off")


def test_edge_lit_light_rgb_mode(mock_edge_ambient: MagicMock) -> None:
    """Edge-lit ambient lights expose RGB color mode."""
    entity = VelbusEdgeLitLight(mock_edge_ambient)
    assert entity.entity_category == EntityCategory.CONFIG
    assert entity.color_mode == ColorMode.RGB
    assert entity.brightness == 200
    assert entity.rgb_color == (10, 20, 30)


def test_edge_lit_off_has_no_color(mock_edge_ambient: MagicMock) -> None:
    """When the edge-lit light is off, color attributes are None."""
    mock_edge_ambient.is_on.return_value = False
    entity = VelbusEdgeLitLight(mock_edge_ambient)
    assert entity.is_on is False
    assert entity.brightness is None
    assert entity.rgb_color is None


@pytest.mark.asyncio
async def test_edge_lit_turn_on_ambient(mock_edge_ambient: MagicMock) -> None:
    """Turning on applies RGB and brightness via apply_rgb."""
    entity = VelbusEdgeLitLight(mock_edge_ambient)
    await entity.async_turn_on(rgb_color=(1, 2, 3), brightness=128)
    mock_edge_ambient.apply_rgb.assert_awaited_once_with(1, 2, 3, 128, turn_off=False)


@pytest.mark.asyncio
async def test_edge_lit_turn_on_keeps_current_color(
    mock_edge_ambient: MagicMock,
) -> None:
    """Turn on without kwargs reuses the current RGB and brightness."""
    entity = VelbusEdgeLitLight(mock_edge_ambient)
    await entity.async_turn_on()
    mock_edge_ambient.apply_rgb.assert_awaited_once_with(
        10, 20, 30, 200, turn_off=False
    )


@pytest.mark.asyncio
async def test_edge_lit_turn_off_ambient(mock_edge_ambient: MagicMock) -> None:
    """Turning off keeps RGB and sets brightness 0 with turn_off True."""
    entity = VelbusEdgeLitLight(mock_edge_ambient)
    await entity.async_turn_off()
    mock_edge_ambient.apply_rgb.assert_awaited_once_with(10, 20, 30, 0, turn_off=True)


def test_edge_lit_feedback_unique_id_and_main_device(
    mock_edge_feedback: MagicMock,
) -> None:
    """Feedback edge-lit lights bind to the module and stay disabled by default."""
    entity = VelbusEdgeLitLight(mock_edge_feedback)
    assert entity.unique_id == "999-edge_feedback_steady_1"
    assert entity.device_info["identifiers"] == {("velbus", "10")}
    assert entity.entity_registry_enabled_default is False


@pytest.mark.parametrize("serial", [None, "", "0"])
def test_edge_lit_feedback_serial_fallback(
    mock_edge_feedback: MagicMock, serial: str | None
) -> None:
    """Missing serial falls back to the module address in the unique_id."""
    mock_edge_feedback.get_module_serial.return_value = serial
    entity = VelbusEdgeLitLight(mock_edge_feedback)
    assert entity.unique_id == "10-edge_feedback_steady_1"


def test_edge_lit_ambient_enabled_by_default(mock_edge_ambient: MagicMock) -> None:
    """Ambient edge-lit lights are enabled in the entity registry by default."""
    entity = VelbusEdgeLitLight(mock_edge_ambient)
    assert entity.entity_registry_enabled_default is True


@pytest.mark.asyncio
async def test_edge_lit_turn_on_rgb_when_stored_brightness_zero(
    mock_edge_feedback: MagicMock,
) -> None:
    """RGB turn-on without brightness uses max channel component when stored is 0."""
    entity = VelbusEdgeLitLight(mock_edge_feedback)
    await entity.async_turn_on(rgb_color=(100, 50, 25))
    mock_edge_feedback.apply_rgb.assert_awaited_once_with(
        100, 50, 25, 100, turn_off=False, activate=True
    )


@pytest.mark.asyncio
async def test_edge_lit_turn_on_feedback(mock_edge_feedback: MagicMock) -> None:
    """Feedback turn on activates the stored RGB with activate=True."""
    mock_edge_feedback.get_rgb.return_value = (9, 8, 7)
    mock_edge_feedback.get_brightness.return_value = 40
    entity = VelbusEdgeLitLight(mock_edge_feedback)
    await entity.async_turn_on(rgb_color=(4, 5, 6), brightness=90)
    mock_edge_feedback.apply_rgb.assert_awaited_once_with(
        4, 5, 6, 90, turn_off=False, activate=True
    )


def test_led_pwm_is_rgbw_isinstance_branches(
    mock_led_pwm_rgbw: MagicMock, mock_led_pwm_rgb: MagicMock
) -> None:
    """RGB vs RGBW classes are distinguished by isinstance."""
    assert _led_pwm_is_rgbw(mock_led_pwm_rgb) is False
    assert _led_pwm_is_rgbw(mock_led_pwm_rgbw) is True


def test_led_pwm_is_rgbw_duck_typed() -> None:
    """A channel with get_rgbw is treated as RGBW when types are unavailable."""
    channel = MagicMock()
    channel.get_rgbw = lambda: (1, 2, 3, 4)
    assert _led_pwm_is_rgbw(channel) is True
    assert _led_pwm_is_rgbw(Mock(spec=["get_rgb"])) is False


def test_led_pwm_read_rgbw_duck_typed_and_rgb_fallback(
    mock_led_pwm_rgb: MagicMock,
) -> None:
    """Duck-typed RGBW uses get_rgbw; RGB channels pad white with 0."""
    duck = MagicMock()
    duck.get_rgbw = lambda: (1, 2, 3, 4)
    duck.get_rgb = lambda: (1, 2, 3)
    assert _led_pwm_read_rgbw(duck) == (1, 2, 3, 4)
    assert _led_pwm_read_rgbw(mock_led_pwm_rgb) == (10, 20, 30, 0)


def test_led_pwm_read_brightness_falls_back_to_max_rgb() -> None:
    """Brightness is max RGBW when get_brightness is missing."""
    channel = Mock(spec=["get_rgb", "get_rgbw"])
    channel.get_rgb.return_value = (10, 50, 20)
    channel.get_rgbw.return_value = (10, 50, 20, 9)
    assert _led_pwm_read_brightness(channel) == 50


def test_led_pwm_read_brightness_includes_white_channel() -> None:
    """White-only RGBW states report white as brightness."""
    channel = Mock(spec=["get_rgb", "get_rgbw"])
    channel.get_rgb.return_value = (0, 0, 0)
    channel.get_rgbw.return_value = (0, 0, 0, 255)
    assert _led_pwm_read_brightness(channel) == 255


def test_scale_rgb_components_handles_zero_old_brightness() -> None:
    """Scaling from zero brightness uses a safe divisor of 1."""
    assert _scale_rgb_components((0, 10, 20), 0, 2) == (0, 20, 40)


def test_scale_rgb_components_preserves_zero_channels() -> None:
    """Zero RGB components stay zero when increasing brightness."""
    assert _scale_rgb_components((50, 0, 0), 50, 100) == (100, 0, 0)


def test_scale_rgbw_components_scales_white_with_rgb() -> None:
    """RGBW brightness scaling preserves the white-to-RGB ratio."""
    assert _scale_rgbw_components((10, 20, 30, 40), 30, 60) == (20, 40, 60, 80)


def test_led_pwm_rgb_channel_exposed_as_rgbw_in_production(
    mock_led_pwm_rgb: MagicMock,
) -> None:
    """Production LED PWM RGB channels are exposed as RGBW for parity."""
    entity = VelbusLedPwmLight(mock_led_pwm_rgb)
    assert entity.color_mode == ColorMode.RGBW
    assert entity.rgbw_color == (10, 20, 30, 0)


def test_led_pwm_light_rgbw_mode(mock_led_pwm_rgbw: MagicMock) -> None:
    """LED PWM RGBW channels are exposed in RGBW color mode."""
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    assert entity.color_mode == ColorMode.RGBW
    assert entity.rgbw_color == (10, 20, 30, 40)
    assert entity.brightness == 30
    assert entity.rgb_color is None


def test_led_pwm_light_off_clears_color(mock_led_pwm_rgbw: MagicMock) -> None:
    """Off RGBW lights report no brightness or color."""
    mock_led_pwm_rgbw.is_on.return_value = False
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    assert entity.is_on is False
    assert entity.brightness is None
    assert entity.rgbw_color is None


def test_led_pwm_rgb_mode_when_not_served_as_rgbw(mock_led_pwm_rgb: MagicMock) -> None:
    """RGB-only subclass exposes RGB color mode."""
    entity = _RgbOnlyLedPwmLight(mock_led_pwm_rgb)
    assert entity.color_mode == ColorMode.RGB
    assert entity.rgb_color == (10, 20, 30)
    assert entity.rgbw_color is None


def test_led_pwm_rgb_mode_off(mock_led_pwm_rgb: MagicMock) -> None:
    """Off RGB lights report no rgb_color."""
    mock_led_pwm_rgb.is_on.return_value = False
    entity = _RgbOnlyLedPwmLight(mock_led_pwm_rgb)
    assert entity.rgb_color is None


@pytest.mark.asyncio
async def test_led_pwm_turn_on_color(mock_led_pwm_rgbw: MagicMock) -> None:
    """Turning on with rgbw_color forwards values to set_color."""
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    await entity.async_turn_on(rgbw_color=(1, 2, 3, 4))
    mock_led_pwm_rgbw.set_color.assert_awaited_once()
    args, kwargs = mock_led_pwm_rgbw.set_color.await_args
    assert args == (1, 2, 3)
    assert kwargs["white"] == 4
    assert kwargs["brightness"] == 30


@pytest.mark.asyncio
async def test_led_pwm_turn_on_rgbw_when_off(mock_led_pwm_rgbw: MagicMock) -> None:
    """When off, RGBW turn on uses max RGB as brightness."""
    mock_led_pwm_rgbw.is_on.return_value = False
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    await entity.async_turn_on(rgbw_color=(1, 8, 3, 4))
    args, kwargs = mock_led_pwm_rgbw.set_color.await_args
    assert args == (1, 8, 3)
    assert kwargs["brightness"] == 8
    assert kwargs["white"] == 4


@pytest.mark.asyncio
async def test_led_pwm_turn_on_rgbw_white_only_when_off(
    mock_led_pwm_rgbw: MagicMock,
) -> None:
    """White-only RGBW turn on while off uses the white level as brightness."""
    mock_led_pwm_rgbw.is_on.return_value = False
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    await entity.async_turn_on(rgbw_color=(0, 0, 0, 200))
    args, kwargs = mock_led_pwm_rgbw.set_color.await_args
    assert args == (0, 0, 0)
    assert kwargs["brightness"] == 200
    assert kwargs["white"] == 200


@pytest.mark.asyncio
async def test_led_pwm_turn_on_brightness_scales_rgb(
    mock_led_pwm_rgbw: MagicMock,
) -> None:
    """Brightness-only turn on scales RGB from the current brightness."""
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    await entity.async_turn_on(brightness=60)
    args, kwargs = mock_led_pwm_rgbw.set_color.await_args
    assert args == (20, 40, 60)
    assert kwargs["brightness"] == 60
    assert kwargs["white"] == 80


@pytest.mark.asyncio
async def test_led_pwm_turn_on_brightness_when_all_zero(
    mock_led_pwm_rgbw: MagicMock,
) -> None:
    """Brightness-only turn on from an all-zero channel applies default white first."""
    mock_led_pwm_rgbw.get_rgbw.return_value = (0, 0, 0, 0)
    mock_led_pwm_rgbw.get_rgb.return_value = (0, 0, 0)
    mock_led_pwm_rgbw.get_brightness.return_value = 0
    mock_led_pwm_rgbw.is_on.return_value = False
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    await entity.async_turn_on(brightness=128)
    args, kwargs = mock_led_pwm_rgbw.set_color.await_args
    assert args == (128, 128, 128)
    assert kwargs["brightness"] == 128
    assert kwargs["white"] == 0


def test_led_pwm_light_white_only_brightness(mock_led_pwm_rgbw: MagicMock) -> None:
    """RGBW entity reports white channel in brightness."""
    mock_led_pwm_rgbw.get_rgbw.return_value = (0, 0, 0, 200)
    mock_led_pwm_rgbw.get_rgb.return_value = (0, 0, 0)
    mock_led_pwm_rgbw.get_brightness.return_value = 200
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    assert entity.brightness == 200


@pytest.mark.asyncio
async def test_led_pwm_turn_on_brightness_and_rgbw(
    mock_led_pwm_rgbw: MagicMock,
) -> None:
    """Brightness plus RGBW uses the new color without scaling."""
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    await entity.async_turn_on(brightness=50, rgbw_color=(1, 2, 3, 9))
    args, kwargs = mock_led_pwm_rgbw.set_color.await_args
    assert args == (1, 2, 3)
    assert kwargs["brightness"] == 50
    assert kwargs["white"] == 9


@pytest.mark.asyncio
async def test_led_pwm_turn_on_brightness_only_rgb(mock_led_pwm_rgb: MagicMock) -> None:
    """RGB mode brightness-only turn on scales from current RGB."""
    entity = _RgbOnlyLedPwmLight(mock_led_pwm_rgb)
    await entity.async_turn_on(brightness=60)
    args, kwargs = mock_led_pwm_rgb.set_color.await_args
    assert args == (20, 40, 60)
    assert kwargs["brightness"] == 60


@pytest.mark.asyncio
async def test_led_pwm_turn_on_brightness_and_rgb(mock_led_pwm_rgb: MagicMock) -> None:
    """RGB mode turn on with brightness and rgb_color sets components."""
    entity = _RgbOnlyLedPwmLight(mock_led_pwm_rgb)
    await entity.async_turn_on(brightness=40, rgb_color=(5, 6, 7))
    args, kwargs = mock_led_pwm_rgb.set_color.await_args
    assert args == (5, 6, 7)
    assert kwargs["brightness"] == 40


@pytest.mark.asyncio
async def test_led_pwm_turn_on_rgb_color(mock_led_pwm_rgb: MagicMock) -> None:
    """RGB mode turn on with rgb_color uses current or max brightness."""
    entity = _RgbOnlyLedPwmLight(mock_led_pwm_rgb)
    await entity.async_turn_on(rgb_color=(5, 15, 7))
    args, kwargs = mock_led_pwm_rgb.set_color.await_args
    assert args == (5, 15, 7)
    assert kwargs["brightness"] == 30


@pytest.mark.asyncio
async def test_led_pwm_turn_on_default_white_when_off(
    mock_led_pwm_rgbw: MagicMock,
) -> None:
    """Turn on without color uses a default white when the light was off."""
    mock_led_pwm_rgbw.is_on.return_value = False
    mock_led_pwm_rgbw.get_rgbw.return_value = (0, 0, 0, 0)
    mock_led_pwm_rgbw.get_rgb.return_value = (0, 0, 0)
    mock_led_pwm_rgbw.get_brightness.return_value = 0
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    await entity.async_turn_on()
    mock_led_pwm_rgbw.set_color.assert_awaited_once_with(
        254, 254, 254, brightness=254, white=0
    )


@pytest.mark.asyncio
async def test_led_pwm_turn_on_when_off_preserves_stored_color(
    mock_led_pwm_rgbw: MagicMock,
) -> None:
    """Parameterless turn on restores stored PWM levels when the light is off."""
    mock_led_pwm_rgbw.is_on.return_value = False
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    await entity.async_turn_on()
    mock_led_pwm_rgbw.set_color.assert_awaited_once_with(
        10, 20, 30, brightness=30, white=40
    )


@pytest.mark.asyncio
async def test_led_pwm_turn_on_when_on_preserves_color(
    mock_led_pwm_rgbw: MagicMock,
) -> None:
    """Parameterless turn on reapplies the current RGBW when already on."""
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    await entity.async_turn_on()
    mock_led_pwm_rgbw.set_color.assert_awaited_once_with(
        10, 20, 30, brightness=30, white=40
    )


@pytest.mark.asyncio
async def test_led_pwm_turn_off(mock_led_pwm_rgbw: MagicMock) -> None:
    """Turning off sends zeros to set_color."""
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    await entity.async_turn_off()
    mock_led_pwm_rgbw.set_color.assert_awaited_once_with(0, 0, 0, brightness=0, white=0)
