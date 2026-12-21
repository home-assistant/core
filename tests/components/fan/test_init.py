"""Tests for fan platforms."""

from enum import StrEnum
from types import ModuleType

import pytest
from pytest_homeassistant.common import (
    import_and_test_deprecated_constant,
    import_and_test_deprecated_constant_enum,
    setup_test_component_platform,
)

from homeassistant.components import fan
from homeassistant.components.fan import (
    DOMAIN,
    FanEntity,
    FanEntityCapabilityAttribute,
    FanEntityFeature,
    FanEntityStateAttribute,
    FanService,
    FanServiceArgument,
    NotValidPresetModeError,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .common import MockFan


class BaseFan(FanEntity):
    """Implementation of the abstract FanEntity."""

    def __init__(self) -> None:
        """Initialize the fan."""


def test_fanentity() -> None:
    """Test fan entity methods."""
    fan = BaseFan()
    assert fan.state == "off"
    assert fan.preset_modes is None
    assert fan.supported_features == 0
    assert fan.percentage_step == 1
    assert fan.speed_count == 100
    assert fan.capability_attributes == {}
    # Test set_speed not required
    with pytest.raises(NotImplementedError):
        fan.oscillate(True)
    with pytest.raises(AttributeError):
        fan.set_speed("low")
    with pytest.raises(NotImplementedError):
        fan.set_percentage(0)
    with pytest.raises(NotImplementedError):
        fan.set_preset_mode("auto")
    with pytest.raises(NotImplementedError):
        fan.turn_on()
    with pytest.raises(NotImplementedError):
        fan.turn_off()


async def test_async_fanentity(hass: HomeAssistant) -> None:
    """Test async fan entity methods."""
    fan = BaseFan()
    fan.hass = hass
    assert fan.state == "off"
    assert fan.preset_modes is None
    assert fan.supported_features == 0
    assert fan.percentage_step == 1
    assert fan.speed_count == 100
    assert fan.capability_attributes == {}
    # Test set_speed not required
    with pytest.raises(NotImplementedError):
        await fan.async_oscillate(True)
    with pytest.raises(AttributeError):
        await fan.async_set_speed("low")
    with pytest.raises(NotImplementedError):
        await fan.async_set_percentage(0)
    with pytest.raises(NotImplementedError):
        await fan.async_set_preset_mode("auto")
    with pytest.raises(NotImplementedError):
        await fan.async_turn_on()
    with pytest.raises(NotImplementedError):
        await fan.async_turn_off()
    with pytest.raises(NotImplementedError):
        await fan.async_increase_speed()
    with pytest.raises(NotImplementedError):
        await fan.async_decrease_speed()


@pytest.mark.parametrize(
    ("attribute_name", "attribute_value"),
    [
        ("current_direction", "forward"),
        ("oscillating", True),
        ("percentage", 50),
        ("preset_mode", "medium"),
        ("preset_modes", ["low", "medium", "high"]),
        ("speed_count", 50),
        ("supported_features", 1),
    ],
)
def test_fanentity_attributes(attribute_name, attribute_value) -> None:
    """Test fan entity attribute shorthand."""
    fan = BaseFan()
    setattr(fan, f"_attr_{attribute_name}", attribute_value)
    assert getattr(fan, attribute_name) == attribute_value


async def test_preset_mode_validation(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test preset mode validation."""
    await hass.async_block_till_done()

    test_fan = MockFan(
        name="Support fan with preset_mode support",
        supported_features=FanEntityFeature.PRESET_MODE,
        unique_id="unique_support_preset_mode",
        preset_modes=["auto", "eco"],
    )
    setup_test_component_platform(hass, "fan", [test_fan])

    assert await async_setup_component(hass, DOMAIN, {"fan": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get("fan.support_fan_with_preset_mode_support")
    assert state.attributes.get(FanEntityCapabilityAttribute.PRESET_MODES) == [
        "auto",
        "eco",
    ]

    await hass.services.async_call(
        DOMAIN,
        FanService.SET_PRESET_MODE,
        {
            "entity_id": "fan.support_fan_with_preset_mode_support",
            "preset_mode": "eco",
        },
        blocking=True,
    )

    state = hass.states.get("fan.support_fan_with_preset_mode_support")
    assert state.attributes.get(FanEntityStateAttribute.PRESET_MODE) == "eco"

    with pytest.raises(NotValidPresetModeError) as exc:
        await hass.services.async_call(
            DOMAIN,
            FanService.SET_PRESET_MODE,
            {
                "entity_id": "fan.support_fan_with_preset_mode_support",
                "preset_mode": "invalid",
            },
            blocking=True,
        )
    assert exc.value.translation_key == "not_valid_preset_mode"

    with pytest.raises(NotValidPresetModeError) as exc:
        await test_fan._valid_preset_mode_or_raise("invalid")
    assert exc.value.translation_key == "not_valid_preset_mode"


@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(
            FanEntityCapabilityAttribute.PRESET_MODES, "ATTR_", id="ATTR_PRESET_MODES"
        ),
        pytest.param(
            FanService.DECREASE_SPEED, "SERVICE_", id="SERVICE_DECREASE_SPEED"
        ),
        pytest.param(
            FanService.INCREASE_SPEED, "SERVICE_", id="SERVICE_INCREASE_SPEED"
        ),
        pytest.param(FanService.OSCILLATE, "SERVICE_", id="SERVICE_OSCILLATE"),
        pytest.param(FanService.SET_DIRECTION, "SERVICE_", id="SERVICE_SET_DIRECTION"),
        pytest.param(
            FanService.SET_PERCENTAGE, "SERVICE_", id="SERVICE_SET_PERCENTAGE"
        ),
        pytest.param(
            FanService.SET_PRESET_MODE, "SERVICE_", id="SERVICE_SET_PRESET_MODE"
        ),
    ],
)
@pytest.mark.parametrize("module", [fan, fan.const])
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    replacement: StrEnum,
    constant_prefix: str,
    module: ModuleType,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, constant_prefix, "2028.2.0"
    )


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(FanService.TOGGLE, id="SERVICE_TOGGLE"),
        pytest.param(FanService.TURN_OFF, id="SERVICE_TURN_OFF"),
        pytest.param(FanService.TURN_ON, id="SERVICE_TURN_ON"),
    ],
)
def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture,
    replacement: FanService,
) -> None:
    """Test the deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, fan, replacement, "SERVICE_", "2028.2.0"
    )


@pytest.mark.parametrize(
    ("module", "constant_name", "replacement_name", "replacement"),
    [
        pytest.param(
            fan,
            "ATTR_DIRECTION",
            "FanEntityStateAttribute.DIRECTION or FanServiceArgument.DIRECTION",
            FanEntityStateAttribute.DIRECTION,
            id="fan-ATTR_DIRECTION",
        ),
        pytest.param(
            fan.const,
            "ATTR_DIRECTION",
            "FanEntityStateAttribute.DIRECTION or FanServiceArgument.DIRECTION",
            FanEntityStateAttribute.DIRECTION,
            id="fan.const-ATTR_DIRECTION",
        ),
        pytest.param(
            fan,
            "ATTR_OSCILLATING",
            "FanEntityStateAttribute.OSCILLATING or FanServiceArgument.OSCILLATING",
            FanEntityStateAttribute.OSCILLATING,
            id="fan-ATTR_OSCILLATING",
        ),
        pytest.param(
            fan.const,
            "ATTR_OSCILLATING",
            "FanEntityStateAttribute.OSCILLATING or FanServiceArgument.OSCILLATING",
            FanEntityStateAttribute.OSCILLATING,
            id="fan.const-ATTR_OSCILLATING",
        ),
        pytest.param(
            fan,
            "ATTR_PERCENTAGE",
            "FanEntityStateAttribute.PERCENTAGE or FanServiceArgument.PERCENTAGE",
            FanEntityStateAttribute.PERCENTAGE,
            id="fan-ATTR_PERCENTAGE",
        ),
        pytest.param(
            fan.const,
            "ATTR_PERCENTAGE",
            "FanEntityStateAttribute.PERCENTAGE or FanServiceArgument.PERCENTAGE",
            FanEntityStateAttribute.PERCENTAGE,
            id="fan.const-ATTR_PERCENTAGE",
        ),
        pytest.param(
            fan,
            "ATTR_PERCENTAGE_STEP",
            "FanEntityStateAttribute.PERCENTAGE_STEP or FanServiceArgument.PERCENTAGE_STEP",
            FanEntityStateAttribute.PERCENTAGE_STEP,
            id="fan-ATTR_PERCENTAGE_STEP",
        ),
        pytest.param(
            fan.const,
            "ATTR_PERCENTAGE_STEP",
            "FanEntityStateAttribute.PERCENTAGE_STEP or FanServiceArgument.PERCENTAGE_STEP",
            FanEntityStateAttribute.PERCENTAGE_STEP,
            id="fan.const-ATTR_PERCENTAGE_STEP",
        ),
        pytest.param(
            fan,
            "ATTR_PRESET_MODE",
            "FanServiceArgument.PRESET_MODE or FanEntityStateAttribute.PRESET_MODE",
            FanServiceArgument.PRESET_MODE,
            id="fan-ATTR_PRESET_MODE",
        ),
        pytest.param(
            fan.const,
            "ATTR_PRESET_MODE",
            "FanServiceArgument.PRESET_MODE or FanEntityStateAttribute.PRESET_MODE",
            FanServiceArgument.PRESET_MODE,
            id="fan.const-ATTR_PRESET_MODE",
        ),
    ],
)
def test_deprecated_constants_with_several_replacements(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    constant_name: str,
    replacement_name: str,
    replacement: StrEnum,
) -> None:
    """Test deprecated constants with several replacements."""
    import_and_test_deprecated_constant(
        caplog, module, constant_name, replacement_name, replacement, "2028.2.0"
    )
