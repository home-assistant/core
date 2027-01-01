"""Test Tuya light platform."""

import json
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from tuya_device_handlers.device_wrapper.light import ColorTempWrapper
from tuya_sharing import CustomerDevice, Manager

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightEntityCapabilityAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import initialize_entry


@pytest.fixture(autouse=True)
def platform_autouse():
    """Platform fixture."""
    with patch("homeassistant.components.tuya.PLATFORMS", [Platform.LIGHT]):
        yield


@pytest.mark.usefixtures("no_quirk")
async def test_platform_setup_and_discovery(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_devices: list[CustomerDevice],
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test platform setup and discovery."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_devices)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize("mock_device_code", ["jg_z3srxdwcicg3bla4"])
async def test_wine_cooler_light(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the light of a wine cooler re-categorized as kt by a quirk."""
    # The kt category is only provided by a quirk
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("mock_device_code", "entity_id", "service", "service_data", "expected_commands"),
    [
        (
            "dj_mki13ie507rlry4r",
            "light.garage_light",
            LightService.TURN_ON,
            {
                LightServiceArgument.WHITE: True,
            },
            [
                {"code": "switch_led", "value": True},
                {"code": "work_mode", "value": "white"},
                {"code": "bright_value_v2", "value": 546},
            ],
        ),
        (
            "dj_mki13ie507rlry4r",
            "light.garage_light",
            LightService.TURN_ON,
            {
                LightServiceArgument.BRIGHTNESS: 150,
            },
            [
                {"code": "switch_led", "value": True},
                {"code": "bright_value_v2", "value": 592},
            ],
        ),
        (
            "dj_mki13ie507rlry4r",
            "light.garage_light",
            LightService.TURN_ON,
            {
                LightServiceArgument.WHITE: True,
                LightServiceArgument.BRIGHTNESS: 150,
            },
            [
                {"code": "switch_led", "value": True},
                {"code": "work_mode", "value": "white"},
                {"code": "bright_value_v2", "value": 592},
            ],
        ),
        (
            "dj_mki13ie507rlry4r",
            "light.garage_light",
            LightService.TURN_ON,
            {
                LightServiceArgument.WHITE: 150,
            },
            [
                {"code": "switch_led", "value": True},
                {"code": "work_mode", "value": "white"},
                {"code": "bright_value_v2", "value": 592},
            ],
        ),
        (
            "dj_mki13ie507rlry4r",
            "light.garage_light",
            LightService.TURN_ON,
            {
                LightServiceArgument.BRIGHTNESS: 255,
                LightServiceArgument.HS_COLOR: (10.1, 20.2),
            },
            [
                {"code": "switch_led", "value": True},
                {"code": "work_mode", "value": "colour"},
                {"code": "colour_data_v2", "value": '{"h": 10, "s": 202, "v": 1000}'},
            ],
        ),
        (
            "dj_mki13ie507rlry4r",
            "light.garage_light",
            LightService.TURN_OFF,
            {},
            [{"code": "switch_led", "value": False}],
        ),
        (
            "jg_z3srxdwcicg3bla4",
            "light.evol_beer_wine_jc_115_light",
            LightService.TURN_ON,
            {},
            [{"code": "switch_led", "value": True}],
        ),
        (
            "jg_z3srxdwcicg3bla4",
            "light.evol_beer_wine_jc_115_light",
            LightService.TURN_OFF,
            {},
            [{"code": "switch_led", "value": False}],
        ),
        (
            "dj_ilddqqih3tucdk68",
            "light.ieskas",
            LightService.TURN_ON,
            {
                LightServiceArgument.BRIGHTNESS: 255,
                LightServiceArgument.COLOR_TEMP_KELVIN: 5000,
            },
            [
                {"code": "switch_led", "value": True},
                {"code": "temp_value", "value": 221},
                {"code": "bright_value", "value": 255},
            ],
        ),
    ],
)
async def test_action(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    entity_id: str,
    service: str,
    service_data: dict[str, Any],
    expected_commands: list[dict[str, Any]],
) -> None:
    """Test light action."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    await hass.services.async_call(
        LIGHT_DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: entity_id,
            **service_data,
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id,
        expected_commands,
    )


@pytest.mark.parametrize("mock_device_code", ["dj_ilddqqih3tucdk68"])
async def test_color_temp_range_override(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Test the entity reports the Kelvin range exposed by the wrapper."""
    with (
        patch.object(ColorTempWrapper, "min_kelvin", 1600),
        patch.object(ColorTempWrapper, "max_kelvin", 4000),
    ):
        await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get("light.ieskas")
    assert state is not None
    assert (
        state.attributes[LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN] == 1600
    )
    assert (
        state.attributes[LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN] == 4000
    )


@pytest.mark.parametrize("mock_device_code", ["dj_mki13ie507rlry4r"])
async def test_hs_color_without_colour_work_mode(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Test HS color does not send an unsupported colour work mode."""
    mock_device.function["work_mode"].values = json.dumps({"range": ["music"]})
    mock_device.status_range["work_mode"].values = json.dumps({"range": ["music"]})
    mock_device.status["work_mode"] = "music"
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.garage_light",
            LightServiceArgument.BRIGHTNESS: 255,
            LightServiceArgument.HS_COLOR: (10.1, 20.2),
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id,
        [
            {"code": "switch_led", "value": True},
            {"code": "colour_data_v2", "value": '{"h": 10, "s": 202, "v": 1000}'},
        ],
    )
