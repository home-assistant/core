"""Test homee lights."""

from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import MagicMock, _Call, call, patch

from pyHomee.const import AttributeType
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import build_mock_node, setup_integration


@pytest.fixture(autouse=True)
async def platforms() -> AsyncGenerator[None]:
    """Return the platforms to be loaded for this test."""
    with patch("homeassistant.components.homee.PLATFORMS", [Platform.LIGHT]):
        yield


def mock_attribute_map(attributes) -> dict:
    """Mock the attribute map of a Homee node."""
    attribute_map = {}
    for a in attributes:
        attribute_map[a.type] = a

    return attribute_map


async def setup_mock_light(
    hass: HomeAssistant,
    mock_homee: MagicMock,
    mock_config_entry: MockConfigEntry,
    file: str,
) -> None:
    """Setups the light node for the tests."""
    mock_homee.nodes = [build_mock_node(file)]
    mock_homee.nodes[0].attribute_map = mock_attribute_map(
        mock_homee.nodes[0].attributes
    )
    await setup_integration(hass, mock_config_entry)


@pytest.mark.parametrize(
    ("data", "calls"),
    [
        ({}, [call(1, 1, 1)]),
        ({LightServiceArgument.BRIGHTNESS: 255}, [call(1, 2, 100)]),
        (
            {
                LightServiceArgument.BRIGHTNESS: 255,
                LightServiceArgument.COLOR_TEMP_KELVIN: 4300,
            },
            [call(1, 2, 100), call(1, 4, 4300)],
        ),
        (
            {LightServiceArgument.HS_COLOR: (100, 100)},
            [call(1, 1, 1), call(1, 3, 5635840)],
        ),
        (
            {LightServiceArgument.XY_COLOR: (0.3, 0.6)},
            [call(1, 1, 1), call(1, 3, 10223427)],
        ),
    ],
)
async def test_turn_on(
    hass: HomeAssistant,
    mock_homee: MagicMock,
    mock_config_entry: MockConfigEntry,
    data: dict[str, Any],
    calls: list[_Call],
) -> None:
    """Test turning on the light."""
    await setup_mock_light(hass, mock_homee, mock_config_entry, "lights.json")

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.test_light_light_1"} | data,
        blocking=True,
    )
    assert mock_homee.set_value.call_args_list == calls


async def test_turn_off(
    hass: HomeAssistant,
    mock_homee: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test turning off a light."""
    await setup_mock_light(hass, mock_homee, mock_config_entry, "lights.json")

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: "light.test_light_light_1",
        },
        blocking=True,
    )
    mock_homee.set_value.assert_called_once_with(1, 1, 0)


async def test_toggle(
    hass: HomeAssistant,
    mock_homee: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test toggling a light."""
    await setup_mock_light(hass, mock_homee, mock_config_entry, "lights.json")

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TOGGLE,
        {
            TargetKey.ENTITY_ID: "light.test_light_light_1",
        },
        blocking=True,
    )
    mock_homee.set_value.assert_called_once_with(1, 1, 0)

    mock_homee.nodes[0].attributes[0].current_value = 0.0
    mock_homee.nodes[0].add_on_changed_listener.call_args_list[0][0][0](
        mock_homee.nodes[0]
    )
    await hass.async_block_till_done()
    mock_homee.reset_mock()

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TOGGLE,
        {
            TargetKey.ENTITY_ID: "light.test_light_light_1",
        },
        blocking=True,
    )
    mock_homee.set_value.assert_called_once_with(1, 1, 1)


@pytest.mark.parametrize(
    ("homee_mode", "expected_color_mode", "expected_color_temp"),
    [
        pytest.param(0.0, ColorMode.HS, None, id="hue_saturation"),
        pytest.param(1.0, ColorMode.XY, None, id="xy"),
        pytest.param(2.0, ColorMode.COLOR_TEMP, 366, id="color_temp"),
    ],
)
async def test_light_color_mode_attribute(
    hass: HomeAssistant,
    mock_homee: MagicMock,
    mock_config_entry: MockConfigEntry,
    homee_mode: float,
    expected_color_mode: ColorMode,
    expected_color_temp: int | None,
) -> None:
    """Test that the color mode follows the COLOR_MODE attribute."""
    await setup_mock_light(hass, mock_homee, mock_config_entry, "lights.json")

    color_mode_attribute = next(
        attribute
        for attribute in mock_homee.nodes[0].attributes
        if attribute.type == AttributeType.COLOR_MODE
    )
    color_mode_attribute.current_value = homee_mode
    mock_homee.nodes[0].add_on_changed_listener.call_args_list[0][0][0](
        mock_homee.nodes[0]
    )
    await hass.async_block_till_done()

    state = hass.states.get("light.test_light_light_1")
    assert state is not None
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == expected_color_mode
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN]
        == expected_color_temp
    )


async def test_light_unsupported_color_mode_falls_back(
    hass: HomeAssistant,
    mock_homee: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a reported mode outside the supported modes falls back."""
    mock_homee.nodes = [build_mock_node("lights.json")]
    mock_homee.nodes[0].attribute_map = mock_attribute_map(
        mock_homee.nodes[0].attributes
    )
    attributes = mock_homee.nodes[0].attributes
    temp_attribute = next(
        attribute
        for attribute in attributes
        if attribute.type == AttributeType.COLOR_TEMPERATURE and attribute.instance == 1
    )
    temp_attribute.editable = False
    mode_attribute = next(
        attribute
        for attribute in attributes
        if attribute.type == AttributeType.COLOR_MODE
    )
    mode_attribute.current_value = 2.0
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("light.test_light_light_1")
    assert state is not None
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.HS


async def test_light_snapshot(
    hass: HomeAssistant,
    mock_homee: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test snapshot of lights."""
    mock_homee.nodes = [
        build_mock_node("lights.json"),
        build_mock_node("light_single.json"),
    ]
    for i in range(2):
        mock_homee.nodes[i].attribute_map = mock_attribute_map(
            mock_homee.nodes[i].attributes
        )
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
