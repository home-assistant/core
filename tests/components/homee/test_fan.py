"""Test Homee fans."""

from collections.abc import AsyncGenerator
from unittest.mock import MagicMock, call, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanService,
    FanServiceArgument,
)
from homeassistant.components.homee.const import (
    DOMAIN,
    PRESET_AUTO,
    PRESET_MANUAL,
    PRESET_SUMMER,
)
from homeassistant.const import ATTR_ENTITY_ID, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import build_mock_node, setup_integration


@pytest.fixture(autouse=True)
async def platforms() -> AsyncGenerator[None]:
    """Return the platforms to be loaded for this test."""
    with patch("homeassistant.components.homee.PLATFORMS", [Platform.FAN]):
        yield


@pytest.mark.parametrize(
    ("speed", "expected"),
    [
        (0, 0),
        (1, 12),
        (2, 25),
        (3, 37),
        (4, 50),
        (5, 62),
        (6, 75),
        (7, 87),
        (8, 100),
    ],
)
async def test_percentage(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_homee: MagicMock,
    speed: int,
    expected: int,
) -> None:
    """Test percentage."""
    mock_homee.nodes = [build_mock_node("fan.json")]
    mock_homee.nodes[0].attributes[0].current_value = speed
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("fan.test_fan").attributes["percentage"] == expected


@pytest.mark.parametrize(
    ("mode_value", "expected"),
    [
        (0, "manual"),
        (1, "auto"),
        (2, "summer"),
    ],
)
async def test_preset_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_homee: MagicMock,
    mode_value: int,
    expected: str,
) -> None:
    """Test preset mode."""
    mock_homee.nodes = [build_mock_node("fan.json")]
    mock_homee.nodes[0].attributes[1].current_value = mode_value
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("fan.test_fan").attributes["preset_mode"] == expected


@pytest.mark.parametrize(
    ("service", "options", "expected"),
    [
        (FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 100}, (77, 1, 8)),
        (FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 86}, (77, 1, 7)),
        (FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 63}, (77, 1, 6)),
        (FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 60}, (77, 1, 5)),
        (FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 50}, (77, 1, 4)),
        (FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 34}, (77, 1, 3)),
        (FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 17}, (77, 1, 2)),
        (FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 8}, (77, 1, 1)),
        (FanService.TURN_ON, {}, (77, 1, 6)),
        (FanService.TURN_OFF, {}, (77, 1, 0)),
        (FanService.INCREASE_SPEED, {}, (77, 1, 4)),
        (FanService.DECREASE_SPEED, {}, (77, 1, 2)),
        (FanService.SET_PERCENTAGE, {FanServiceArgument.PERCENTAGE: 42}, (77, 1, 4)),
        (
            FanService.SET_PRESET_MODE,
            {FanServiceArgument.PRESET_MODE: PRESET_MANUAL},
            (77, 2, 0),
        ),
        (
            FanService.SET_PRESET_MODE,
            {FanServiceArgument.PRESET_MODE: PRESET_AUTO},
            (77, 2, 1),
        ),
        (
            FanService.SET_PRESET_MODE,
            {FanServiceArgument.PRESET_MODE: PRESET_SUMMER},
            (77, 2, 2),
        ),
        (FanService.TOGGLE, {}, (77, 1, 0)),
    ],
)
async def test_fan_services(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_homee: MagicMock,
    service: str,
    options: int | None,
    expected: tuple[int, int, int],
) -> None:
    """Test fan services."""
    mock_homee.nodes = [build_mock_node("fan.json")]
    await setup_integration(hass, mock_config_entry)

    OPTIONS = {ATTR_ENTITY_ID: "fan.test_fan"}
    OPTIONS.update(options)

    await hass.services.async_call(
        FAN_DOMAIN,
        service,
        OPTIONS,
        blocking=True,
    )

    mock_homee.set_value.assert_called_once_with(*expected)


async def test_turn_on_preset_last_value_zero(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_homee: MagicMock,
) -> None:
    """Test turn on with preset last value == 0."""
    mock_homee.nodes = [build_mock_node("fan.json")]
    mock_homee.nodes[0].attributes[0].last_value = 0
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "fan.test_fan",
            FanServiceArgument.PRESET_MODE: PRESET_MANUAL,
        },
        blocking=True,
    )

    assert mock_homee.set_value.call_args_list == [
        call(77, 2, 0),
        call(77, 1, 8),
    ]


async def test_turn_on_invalid_preset(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_homee: MagicMock,
) -> None:
    """Test turn on with invalid preset."""
    mock_homee.nodes = [build_mock_node("fan.json")]
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            FAN_DOMAIN,
            FanService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "fan.test_fan",
                FanServiceArgument.PRESET_MODE: PRESET_AUTO,
            },
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "invalid_preset_mode"


async def test_fan_snapshot(
    hass: HomeAssistant,
    mock_homee: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the fan snapshot."""
    mock_homee.nodes = [build_mock_node("fan.json")]
    mock_homee.get_node_by_id.return_value = mock_homee.nodes[0]
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
