"""Hue BLE light tests."""

from unittest.mock import AsyncMock

from HueBLE import EffectType
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.hue_ble.const import EFFECT_SPEED
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    EFFECT_OFF,
    ColorMode,
    LightEntityStateAttribute,
    LightServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import TEST_DEVICE_NAME


async def test_light(
    hass: HomeAssistant,
    mock_light: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test light entity setup."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    "supports_effects_api",
    [pytest.param(False, id="legacy_api"), pytest.param(True, id="effects_api")],
)
async def test_light_control_basic(
    hass: HomeAssistant,
    mock_light: AsyncMock,
    mock_config_entry: MockConfigEntry,
    supports_effects_api: bool,
) -> None:
    """Test on/off and brightness control."""
    mock_light.supports_effects = supports_effects_api
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    entity_id = f"light.{TEST_DEVICE_NAME.lower().replace(' ', '_')}"

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.BRIGHTNESS] == 100

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_off",
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == "off"
    assert not mock_light.power_state

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: 50},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.BRIGHTNESS] == 50
    assert mock_light.power_state

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: 200},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.BRIGHTNESS] == 200
    assert mock_light.power_state


async def test_light_control_color_temp(
    hass: HomeAssistant,
    mock_light: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test color temperature control."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    entity_id = f"light.{TEST_DEVICE_NAME.lower().replace(' ', '_')}"

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 4000
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    assert mock_light.colour_temp == 250

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.COLOR_TEMP_KELVIN: 3000},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 3003
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    assert mock_light.colour_temp == 333


async def test_light_control_color_xy(
    hass: HomeAssistant,
    mock_light: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test color (xy) control."""

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    entity_id = f"light.{TEST_DEVICE_NAME.lower().replace(' ', '_')}"

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.XY_COLOR] == (0.42, 0.365)
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    assert mock_light.colour_xy == (0.0, 0.0)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.XY_COLOR: (0.1, 0.1)},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.XY_COLOR] == (0.1, 0.1)
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.XY
    assert mock_light.colour_xy == (0.1, 0.1)


async def test_light_control_effect_xy(
    hass: HomeAssistant,
    mock_light: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test color effect control."""

    mock_light.supports_effects = True
    mock_light.effect = EffectType.NONE, EFFECT_SPEED

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    entity_id = f"light.{TEST_DEVICE_NAME.lower().replace(' ', '_')}"

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.EFFECT] == EFFECT_OFF
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.EFFECT: EffectType.CANDLE.name.lower(),
            LightServiceArgument.XY_COLOR: (0.3, 0.3),
        },
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert (
        attributes[LightEntityStateAttribute.EFFECT] == EffectType.CANDLE.name.lower()
    )
    assert attributes[LightEntityStateAttribute.XY_COLOR] == (0.3, 0.3)
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.XY
    assert mock_light.effect == (EffectType.CANDLE, EFFECT_SPEED)
    assert not mock_light.colour_temp_mode

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.XY_COLOR: (0.5, 0.5),
        },
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert (
        attributes[LightEntityStateAttribute.EFFECT] == EffectType.CANDLE.name.lower()
    )
    assert attributes[LightEntityStateAttribute.XY_COLOR] == (0.5, 0.5)
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.XY
    assert mock_light.effect == (EffectType.CANDLE, EFFECT_SPEED)
    assert not mock_light.colour_temp_mode


async def test_light_control_effect_temp(
    hass: HomeAssistant,
    mock_light: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test temperature effect control."""

    mock_light.supports_effects = True
    mock_light.effect = EffectType.NONE, EFFECT_SPEED

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    entity_id = f"light.{TEST_DEVICE_NAME.lower().replace(' ', '_')}"

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.EFFECT] == EFFECT_OFF
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.EFFECT: EffectType.COSMOS.name.lower(),
        },
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert (
        attributes[LightEntityStateAttribute.EFFECT] == EffectType.COSMOS.name.lower()
    )
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    assert mock_light.effect == (EffectType.COSMOS, EFFECT_SPEED)
    assert mock_light.colour_temp_mode

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.EFFECT: EffectType.CANDLE.name.lower(),
            LightServiceArgument.XY_COLOR: (0.3, 0.3),
        },
        blocking=True,
    )
    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.COLOR_TEMP_KELVIN: 4000},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert (
        attributes[LightEntityStateAttribute.EFFECT] == EffectType.CANDLE.name.lower()
    )
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    assert attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 4000
    assert mock_light.effect == (EffectType.CANDLE, EFFECT_SPEED)
    assert mock_light.colour_temp_mode


async def test_light_bad_effect(
    hass: HomeAssistant,
    mock_light: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test trying to set an invalid effect."""

    mock_light.supports_effects = True
    mock_light.effect = EffectType.NONE, EFFECT_SPEED

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    entity_id = f"light.{TEST_DEVICE_NAME.lower().replace(' ', '_')}"

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.EFFECT] == EFFECT_OFF
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            "turn_on",
            {
                TargetKey.ENTITY_ID: entity_id,
                LightServiceArgument.EFFECT: "invalid_effect_name",
                LightServiceArgument.XY_COLOR: (0.3, 0.3),
            },
            blocking=True,
        )

    state = hass.states.get(entity_id)
    assert state.state == "on"
    attributes = state.attributes
    assert attributes[LightEntityStateAttribute.EFFECT] == EFFECT_OFF
    assert attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
