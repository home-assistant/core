"""Velbus light platform tests."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from velbusaio.channels.led_pwm import LedPwmColorBase, LedPwmRgbw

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
)
from homeassistant.const import EntityCategory, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import get_entity_id, init_integration


def _spy_async_method(channel: object, name: str) -> AsyncMock:
    """Wrap a channel coroutine so service tests can assert call arguments."""
    original = getattr(channel, name)
    spy: AsyncMock = AsyncMock(wraps=original)
    setattr(channel, name, spy)
    return spy


# --- Integration: snapshot and classic light services ---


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
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.TRANSITION: 2,
        },
        blocking=True,
    )
    mock_dimmer.set_dimmer_state.assert_called_once_with(0, 2)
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
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: "light.bedroom_kid_1_led_buttonon"},
        blocking=True,
    )
    mock_button.set_led_state.assert_called_once_with("off")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.bedroom_kid_1_led_buttonon"},
        blocking=True,
    )
    mock_button.set_led_state.assert_called_with("on")
    assert mock_button.set_led_state.call_count == 2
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


# --- Edge-lit: discovery, state, and light services ---


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_discovery_and_state(
    hass: HomeAssistant,
    controller: MagicMock,
    mock_edge_ambient: MagicMock,
    mock_edge_feedback: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Ambient and feedback edge-lit lights are discovered with expected states."""
    controller.return_value.get_all_edge_lit.return_value = [
        mock_edge_ambient,
        mock_edge_feedback,
    ]
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)

    ambient_id = get_entity_id(
        entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6-EdgeLitAmbient_left"
    )
    feedback_id = get_entity_id(
        entity_registry, LIGHT_DOMAIN, "999-edge_feedback_steady_1"
    )

    ambient_state = hass.states.get(ambient_id)
    assert ambient_state is not None
    assert ambient_state.attributes["color_mode"] == ColorMode.RGB
    assert ambient_state.attributes["rgb_color"] == (10, 20, 30)
    assert ambient_state.attributes["brightness"] == 200

    feedback_state = hass.states.get(feedback_id)
    assert feedback_state is not None
    assert feedback_state.attributes["supported_color_modes"] == [ColorMode.RGB]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_ambient_light_service(
    hass: HomeAssistant,
    mock_edge_ambient: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Edge-lit ambient lights accept RGB light service calls."""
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
async def test_edge_lit_ambient_turn_on_restores_color(
    hass: HomeAssistant,
    mock_edge_ambient: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Parameterless turn-on reuses stored RGB and brightness."""
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(
        entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6-EdgeLitAmbient_left"
    )
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_edge_ambient.apply_rgb.assert_awaited_with(10, 20, 30, 200, turn_off=False)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_ambient_turn_off_service(
    hass: HomeAssistant,
    mock_edge_ambient: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Turn off via service keeps RGB and sets turn_off."""
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(
        entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6-EdgeLitAmbient_left"
    )
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_edge_ambient.apply_rgb.assert_awaited_with(10, 20, 30, 0, turn_off=True)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_feedback_light_service(
    hass: HomeAssistant,
    controller: MagicMock,
    mock_edge_feedback: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Feedback edge-lit turn-on uses activate=True."""
    controller.return_value.get_all_edge_lit.return_value = [mock_edge_feedback]
    mock_edge_feedback.get_rgb.return_value = (9, 8, 7)
    mock_edge_feedback.get_brightness.return_value = 40
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(
        entity_registry, LIGHT_DOMAIN, "999-edge_feedback_steady_1"
    )
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGB_COLOR: (4, 5, 6),
            LightServiceArgument.BRIGHTNESS: 90,
        },
        blocking=True,
    )
    mock_edge_feedback.apply_rgb.assert_awaited_with(
        4, 5, 6, 90, turn_off=False, activate=True
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_feedback_turn_off_service(
    hass: HomeAssistant,
    controller: MagicMock,
    mock_edge_feedback: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Feedback edge-lit turn-off uses activate=True."""
    controller.return_value.get_all_edge_lit.return_value = [mock_edge_feedback]
    mock_edge_feedback.get_rgb.return_value = (9, 8, 7)
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(
        entity_registry, LIGHT_DOMAIN, "999-edge_feedback_steady_1"
    )
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_edge_feedback.apply_rgb.assert_awaited_with(
        9, 8, 7, 0, turn_off=True, activate=True
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_ambient_turn_on_derives_brightness_when_stored_zero(
    hass: HomeAssistant,
    mock_edge_ambient: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Parameterless turn-on uses max RGB when stored brightness is zero."""
    mock_edge_ambient.get_brightness.return_value = 0
    mock_edge_ambient.get_rgb.return_value = (10, 20, 30)
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(
        entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6-EdgeLitAmbient_left"
    )
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_edge_ambient.apply_rgb.assert_awaited_with(10, 20, 30, 30, turn_off=False)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_turn_on_defaults_white_when_stored_black(
    hass: HomeAssistant,
    mock_edge_ambient: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Turn-on without color uses white when stored RGB is black."""
    mock_edge_ambient.get_rgb.return_value = (0, 0, 0)
    mock_edge_ambient.get_brightness.return_value = 50
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(
        entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6-EdgeLitAmbient_left"
    )
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_edge_ambient.apply_rgb.assert_awaited_with(255, 255, 255, 50, turn_off=False)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_brightness_only_defaults_white_when_stored_black(
    hass: HomeAssistant,
    mock_edge_ambient: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Brightness-only turn-on uses white when stored RGB is black."""
    mock_edge_ambient.get_rgb.return_value = (0, 0, 0)
    mock_edge_ambient.get_brightness.return_value = 0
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
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )
    mock_edge_ambient.apply_rgb.assert_awaited_with(255, 255, 255, 128, turn_off=False)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_explicit_black_rgb_preserved(
    hass: HomeAssistant,
    mock_edge_ambient: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Explicit rgb_color black is not replaced by the white default."""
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
            LightServiceArgument.RGB_COLOR: (0, 0, 0),
            LightServiceArgument.BRIGHTNESS: 100,
        },
        blocking=True,
    )
    mock_edge_ambient.apply_rgb.assert_awaited_with(0, 0, 0, 100, turn_off=False)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_edge_lit_brightness_zero_turns_off_via_service(
    hass: HomeAssistant,
    mock_edge_ambient: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """light.turn_on with brightness 0 routes to turn off."""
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
            LightServiceArgument.BRIGHTNESS: 0,
        },
        blocking=True,
    )
    mock_edge_ambient.apply_rgb.assert_awaited_with(10, 20, 30, 0, turn_off=True)


# --- LED PWM: discovery, state, and light services ---


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_rgbw_discovery_state(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """RGBW PWM lights publish RGBW color mode and attributes."""
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["color_mode"] == ColorMode.RGBW
    assert state.attributes["rgbw_color"] == (10, 20, 30, 40)
    assert state.attributes["brightness"] == 40


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_rgb_channel_light_service(
    hass: HomeAssistant,
    controller: MagicMock,
    mock_led_pwm_rgb: MagicMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """RGB PWM channels stay in RGB mode and pass rgb_color through services."""
    mock_led_pwm_rgb._is_on = False
    controller.return_value.get_all_led_pwm_light.return_value = [mock_led_pwm_rgb]
    controller.return_value.get_all_edge_lit.return_value = []
    set_rgb_spy = _spy_async_method(mock_led_pwm_rgb, "set_rgb_preserve_brightness")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["supported_color_modes"] == [ColorMode.RGB]
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGB_COLOR: (5, 6, 7),
        },
        blocking=True,
    )
    set_rgb_spy.assert_awaited_once_with(5, 6, 7)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_turn_on_rgb_color_via_service(
    hass: HomeAssistant,
    controller: MagicMock,
    mock_led_pwm_rgb: LedPwmColorBase,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """RGB-only turn-on without brightness preserves channel levels."""
    mock_led_pwm_rgb._is_on = True
    controller.return_value.get_all_led_pwm_light.return_value = [mock_led_pwm_rgb]
    controller.return_value.get_all_edge_lit.return_value = []
    set_rgb_spy = _spy_async_method(mock_led_pwm_rgb, "set_rgb_preserve_brightness")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGB_COLOR: (5, 15, 7),
        },
        blocking=True,
    )
    set_rgb_spy.assert_awaited_once_with(5, 15, 7)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_rgbw_light_service(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """LED PWM RGBW lights accept rgbw_color service calls."""
    set_rgbw_spy = _spy_async_method(mock_led_pwm_rgbw, "set_rgbw_preserve_brightness")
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
    set_rgbw_spy.assert_awaited_once_with(1, 2, 3, 4)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_turn_on_rgbw_when_off_via_service(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """RGBW turn on while off uses max RGB as brightness."""
    mock_led_pwm_rgbw._is_on = False
    set_rgbw_spy = _spy_async_method(mock_led_pwm_rgbw, "set_rgbw_preserve_brightness")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGBW_COLOR: (1, 8, 3, 4),
        },
        blocking=True,
    )
    set_rgbw_spy.assert_awaited_once_with(1, 8, 3, 4)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_turn_on_rgbw_white_only_when_off_via_service(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """White-only RGBW turn on while off uses the white level as brightness."""
    mock_led_pwm_rgbw._is_on = False
    set_rgbw_spy = _spy_async_method(mock_led_pwm_rgbw, "set_rgbw_preserve_brightness")
    set_color_spy = _spy_async_method(mock_led_pwm_rgbw, "set_color")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGBW_COLOR: (0, 0, 0, 200),
        },
        blocking=True,
    )
    set_rgbw_spy.assert_awaited_once_with(0, 0, 0, 200)
    assert set_color_spy.await_args.kwargs["brightness"] == 200
    assert set_color_spy.await_args.kwargs["white"] == 200


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_brightness_only_scales_via_service(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Brightness-only turn on scales RGBW through the channel helper."""
    set_color_spy = _spy_async_method(mock_led_pwm_rgbw, "set_color")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.BRIGHTNESS: 60,
        },
        blocking=True,
    )
    set_color_spy.assert_awaited_once()
    args, kwargs = set_color_spy.await_args
    assert (args[0], args[1], args[2]) == (15, 30, 45)
    assert kwargs["brightness"] == 60
    assert kwargs["white"] == 60


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_brightness_only_rgb_via_service(
    hass: HomeAssistant,
    controller: MagicMock,
    mock_led_pwm_rgb: LedPwmColorBase,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """RGB mode brightness-only turn on scales from current RGB."""
    controller.return_value.get_all_led_pwm_light.return_value = [mock_led_pwm_rgb]
    controller.return_value.get_all_edge_lit.return_value = []
    set_color_spy = _spy_async_method(mock_led_pwm_rgb, "set_color")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.BRIGHTNESS: 60,
        },
        blocking=True,
    )
    set_color_spy.assert_awaited_once()
    args, kwargs = set_color_spy.await_args
    assert (args[0], args[1], args[2]) == (20, 40, 60)
    assert kwargs["brightness"] == 60


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_turn_on_brightness_and_rgbw_via_service(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Brightness plus RGBW uses the new color without scaling."""
    set_rgbw_spy = _spy_async_method(mock_led_pwm_rgbw, "set_rgbw_color")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.BRIGHTNESS: 50,
            LightServiceArgument.RGBW_COLOR: (1, 2, 3, 9),
        },
        blocking=True,
    )
    set_rgbw_spy.assert_awaited_once_with(
        1, 2, 3, 9, brightness=50, reference_brightness=50
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_turn_on_brightness_and_rgb_via_service(
    hass: HomeAssistant,
    controller: MagicMock,
    mock_led_pwm_rgb: LedPwmColorBase,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """RGB mode turn on with brightness and rgb_color sets components."""
    controller.return_value.get_all_led_pwm_light.return_value = [mock_led_pwm_rgb]
    controller.return_value.get_all_edge_lit.return_value = []
    set_rgb_spy = _spy_async_method(mock_led_pwm_rgb, "set_rgb_color")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.BRIGHTNESS: 40,
            LightServiceArgument.RGB_COLOR: (5, 6, 7),
        },
        blocking=True,
    )
    set_rgb_spy.assert_awaited_once_with(
        5, 6, 7, brightness=40, reference_brightness=40
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_turn_on_restores_stored_color_when_off(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Parameterless turn on restores stored PWM levels when the light is off."""
    mock_led_pwm_rgbw._is_on = False
    set_color_spy = _spy_async_method(mock_led_pwm_rgbw, "set_color")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    set_color_spy.assert_awaited_once_with(10, 20, 30, brightness=40, white=40)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_turn_on_reapplies_color_when_already_on(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Parameterless turn on reapplies the current RGBW when already on."""
    set_color_spy = _spy_async_method(mock_led_pwm_rgbw, "set_color")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    set_color_spy.assert_awaited_once_with(10, 20, 30, brightness=40, white=40)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_turn_on_default_white_when_off_via_service(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Turn on without color uses a default white when stored levels are zero."""
    mock_led_pwm_rgbw._red = 0
    mock_led_pwm_rgbw._green = 0
    mock_led_pwm_rgbw._blue = 0
    mock_led_pwm_rgbw._white = 0
    mock_led_pwm_rgbw._is_on = False
    set_color_spy = _spy_async_method(mock_led_pwm_rgbw, "set_color")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    set_color_spy.assert_awaited_once()
    assert set_color_spy.await_args.args[0] == 254


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_brightness_zero_turns_off_via_service(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """light.turn_on with brightness 0 routes to set_color off."""
    set_color_spy = _spy_async_method(mock_led_pwm_rgbw, "set_color")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.BRIGHTNESS: 0,
        },
        blocking=True,
    )
    set_color_spy.assert_awaited_once_with(0, 0, 0, brightness=0, white=0)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_turn_off_via_service(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Turning off via service sends zeros to set_color."""
    set_color_spy = _spy_async_method(mock_led_pwm_rgbw, "set_color")
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    set_color_spy.assert_awaited_once_with(0, 0, 0, brightness=0, white=0)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_pwm_brightness_slider_preserves_color_reference_via_service(
    hass: HomeAssistant,
    mock_led_pwm_rgbw: LedPwmRgbw,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Brightness-only changes scale from the stored reference."""
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, LIGHT_DOMAIN, "a1b2c3d4e5f6g7-6")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGBW_COLOR: (255, 128, 64, 128),
        },
        blocking=True,
    )
    set_color_spy = _spy_async_method(mock_led_pwm_rgbw, "set_color")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.BRIGHTNESS: 1,
        },
        blocking=True,
    )
    low_args, _low_kwargs = set_color_spy.await_args
    set_color_spy.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.BRIGHTNESS: 255,
        },
        blocking=True,
    )
    set_color_spy.assert_awaited_once()
    high_args, high_kwargs = set_color_spy.await_args
    assert (high_args[0], high_args[1], high_args[2]) == (255, 128, 64)
    assert high_kwargs["white"] == 128
    assert (low_args[0], low_args[1], low_args[2]) != (
        high_args[0],
        high_args[1],
        high_args[2],
    )


async def test_dimmer_turn_on_brightness_zero_internal() -> None:
    """Entity turn-on with brightness 0 maps to dimmer level 0 (not via light service)."""
    channel = MagicMock()
    channel.is_on.return_value = True
    channel.get_dimmer_state.return_value = 50
    channel.set_dimmer_state = AsyncMock()
    entity = VelbusLight(channel)
    await entity.async_turn_on(brightness=0, transition=2)
    channel.set_dimmer_state.assert_awaited_once_with(0, 2)


# --- Thin unit tests: properties and registry metadata only ---


def test_dimmer_brightness_and_is_on() -> None:
    """Dimmer brightness is scaled from the channel dimmer state."""
    channel = MagicMock()
    channel.get_dimmer_state.return_value = 50
    channel.is_on.return_value = True
    entity = VelbusLight(channel)
    assert entity.is_on is True
    assert entity.brightness == 128


def test_button_light_is_on() -> None:
    """Button LED reports on from the channel."""
    channel = MagicMock()
    channel.is_on.return_value = True
    channel.get_name.return_value = "ButtonOn"
    entity = VelbusButtonLight(channel)
    assert entity.is_on is True


async def test_button_light_unknown_flash_defaults_to_on() -> None:
    """Unknown flash kwargs fall back to steady on (not accepted by light service schema)."""
    channel = MagicMock()
    channel.get_name.return_value = "ButtonOn"
    channel.set_led_state = AsyncMock()
    entity = VelbusButtonLight(channel)
    await entity.async_turn_on(flash="not-a-real-flash")
    channel.set_led_state.assert_awaited_once_with("on")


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


def test_led_pwm_rgb_channel_exposed_as_rgb(mock_led_pwm_rgb: MagicMock) -> None:
    """RGB hardware is exposed in RGB color mode."""
    entity = VelbusLedPwmLight(mock_led_pwm_rgb)
    assert entity.color_mode == ColorMode.RGB
    assert entity.rgb_color == (10, 20, 30)
    assert entity.rgbw_color is None


def test_led_pwm_light_rgbw_mode(mock_led_pwm_rgbw: MagicMock) -> None:
    """LED PWM RGBW channels are exposed in RGBW color mode."""
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    assert entity.color_mode == ColorMode.RGBW
    assert entity.rgbw_color == (10, 20, 30, 40)
    assert entity.brightness == 40
    assert entity.rgb_color is None


def test_led_pwm_light_off_clears_color(mock_led_pwm_rgbw: MagicMock) -> None:
    """Off RGBW lights report no brightness or color."""
    mock_led_pwm_rgbw._is_on = False
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    assert entity.is_on is False
    assert entity.brightness is None
    assert entity.rgbw_color is None


def test_led_pwm_rgb_mode_off(mock_led_pwm_rgb: MagicMock) -> None:
    """Off RGB lights report no rgb_color."""
    mock_led_pwm_rgb._is_on = False
    entity = VelbusLedPwmLight(mock_led_pwm_rgb)
    assert entity.rgb_color is None


def test_led_pwm_light_white_only_brightness(mock_led_pwm_rgbw: MagicMock) -> None:
    """RGBW entity reports white channel in brightness."""
    mock_led_pwm_rgbw._red = 0
    mock_led_pwm_rgbw._green = 0
    mock_led_pwm_rgbw._blue = 0
    mock_led_pwm_rgbw._white = 200
    entity = VelbusLedPwmLight(mock_led_pwm_rgbw)
    assert entity.brightness == 200
