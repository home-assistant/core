"""Number tests of Electrolux integration."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberEntityCapabilityAttribute,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import load_appliance, merge_dict_recursive, setup_integration


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Override PLATFORMS."""
    with patch("homeassistant.components.electrolux.PLATFORMS", [Platform.NUMBER]):
        yield


@pytest.mark.usefixtures("appliances")
async def test_number(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test states of the number entity."""
    await setup_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("appliance_fixture", "temp_unit", "entity_id", "command_value", "command_payload"),
    [
        (
            "fenix_oven",
            "CELSIUS",
            "number.fenix_target_temperature",
            90.0,
            {"targetTemperatureC": 90.0},
        ),
        (
            "fenix_oven",
            "CELSIUS",
            "number.fenix_target_temperature",
            91.0,
            {"targetTemperatureC": 90.0},
        ),
        (
            "supex_structured_oven",
            "CELSIUS",
            "number.supex_oven_upper_cavity_target_temperature",
            90.0,
            {"upperOven": {"targetTemperatureC": 90.0}},
        ),
        (
            "supex_structured_oven",
            "CELSIUS",
            "number.supex_oven_upper_cavity_target_temperature",
            91.0,
            {"upperOven": {"targetTemperatureC": 90.0}},
        ),
        (
            "supex_structured_oven",
            "FAHRENHEIT",
            "number.supex_oven_upper_cavity_target_temperature",
            91.0,  # Value in Home Assistant is always Celsius, even if native value of number entity is Fahrenheit
            {"upperOven": {"targetTemperatureF": 195.0}},
        ),
        (
            "supex_structured_oven",
            "FAHRENHEIT",
            "number.supex_oven_upper_cavity_target_temperature",
            92.0,  # Value in Home Assistant is always Celsius, even if native value of number entity is Fahrenheit
            {"upperOven": {"targetTemperatureF": 200.0}},
        ),
        (
            "ayran_fridge",
            "CELSIUS",
            "number.ayran_freezer_target_temperature",
            -20.0,
            {"freezer": {"targetTemperatureC": -20.0}},
        ),
        (
            "ayran_fridge",
            "CELSIUS",
            "number.ayran_freezer_target_temperature",
            -19.1,
            {"freezer": {"targetTemperatureC": -20.0}},
        ),
        (
            "ayran_fridge",
            "CELSIUS",
            "number.ayran_fridge_target_temperature",
            4.0,
            {"fridge": {"targetTemperatureC": 4.0}},
        ),
        (
            "ayran_fridge",
            "CELSIUS",
            "number.ayran_fridge_target_temperature",
            4.4,
            {"fridge": {"targetTemperatureC": 4.0}},
        ),
    ],
)
async def test_set_value_temperature(
    hass: HomeAssistant,
    appliances: AsyncMock,
    mock_config_entry: MockConfigEntry,
    appliance_fixture: str,
    temp_unit: str,
    entity_id: str,
    command_value: float,
    command_payload: dict[str, Any],
) -> None:
    """Test states of the number entity."""

    appliance_id = load_appliance(appliance_fixture).applianceId

    appliance_state = await appliances.get_appliance_state(appliance_id)
    appliance_state.properties["reported"]["temperatureRepresentation"] = temp_unit

    appliances.get_appliance_state.side_effect = None
    appliances.get_appliance_state.return_value = appliance_state

    await setup_integration(hass, mock_config_entry)

    appliance_id = load_appliance(appliance_fixture).applianceId

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: command_value},
        blocking=True,
    )
    appliances.send_command.assert_called_once_with(
        appliance_id,
        command_payload,
    )


@pytest.mark.parametrize(
    ("appliance_fixture", "reported_program", "entity_id", "fixed_temperature"),
    [
        pytest.param(
            "fenix_oven",
            {"program": "KEEP_WARM"},
            "number.fenix_target_temperature",
            50.0,
            id="oven",
        ),
        pytest.param(
            "supex_structured_oven",
            {"upperOven": {"program": "STEAM_CLEAN_LIGHT"}},
            "number.supex_oven_upper_cavity_target_temperature",
            70.0,
            id="structured_oven",
        ),
    ],
)
async def test_fixed_temperature_program_at_startup(
    hass: HomeAssistant,
    appliances: AsyncMock,
    mock_config_entry: MockConfigEntry,
    appliance_fixture: str,
    reported_program: dict[str, Any],
    entity_id: str,
    fixed_temperature: float,
) -> None:
    """Test starting with a fixed temperature program, which reports a step of 0."""
    appliance_id = load_appliance(appliance_fixture).applianceId

    appliance_state = await appliances.get_appliance_state(appliance_id)
    appliance_state.properties["reported"] = merge_dict_recursive(
        appliance_state.properties["reported"], reported_program
    )

    appliances.get_appliance_state.side_effect = None
    appliances.get_appliance_state.return_value = appliance_state

    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[NumberEntityCapabilityAttribute.MIN] == fixed_temperature
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == fixed_temperature
    # No valid step has been reported yet, so the default step is kept
    assert state.attributes[NumberEntityCapabilityAttribute.STEP] == 1.0


@pytest.mark.parametrize(
    (
        "appliance_fixture",
        "reported_program",
        "program_property",
        "fixed_program",
        "entity_id",
        "fixed_temperature",
    ),
    [
        pytest.param(
            "fenix_oven",
            {"program": "TRUE_FAN"},
            "program",
            "KEEP_WARM",
            "number.fenix_target_temperature",
            50.0,
            id="oven",
        ),
        pytest.param(
            "supex_structured_oven",
            {"upperOven": {"program": "TRUE_FAN"}},
            "upperOven/program",
            "STEAM_CLEAN_LIGHT",
            "number.supex_oven_upper_cavity_target_temperature",
            70.0,
            id="structured_oven",
        ),
    ],
)
async def test_switch_to_fixed_temperature_program(
    hass: HomeAssistant,
    appliances: AsyncMock,
    mock_config_entry: MockConfigEntry,
    appliance_fixture: str,
    reported_program: dict[str, Any],
    program_property: str,
    fixed_program: str,
    entity_id: str,
    fixed_temperature: float,
) -> None:
    """Test the last valid step is kept when switching to a fixed temperature program."""
    appliance_id = load_appliance(appliance_fixture).applianceId

    appliance_state = await appliances.get_appliance_state(appliance_id)
    appliance_state.properties["reported"] = merge_dict_recursive(
        appliance_state.properties["reported"], reported_program
    )

    appliances.get_appliance_state.side_effect = None
    appliances.get_appliance_state.return_value = appliance_state

    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[NumberEntityCapabilityAttribute.STEP] == 5.0

    handle_event = appliances.add_listener.call_args.args[1]
    handle_event(
        {
            "applianceId": appliance_id,
            "property": program_property,
            "value": fixed_program,
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[NumberEntityCapabilityAttribute.MIN] == fixed_temperature
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == fixed_temperature
    assert state.attributes[NumberEntityCapabilityAttribute.STEP] == 5.0


@pytest.mark.parametrize("appliance_fixture", ["supex_structured_oven"])
@pytest.mark.parametrize(
    "reported_program",
    [
        pytest.param("GUIDED_SOUS_VIDE", id="capability_spelling"),
        pytest.param("GUIDED_SOUSVIDE", id="compact_spelling"),
    ],
)
async def test_structured_oven_temperature_limits_of_reported_program(
    hass: HomeAssistant,
    appliances: AsyncMock,
    mock_config_entry: MockConfigEntry,
    reported_program: str,
) -> None:
    """Test the limits of a program reported without the underscores of the capability."""
    await setup_integration(hass, mock_config_entry)

    handle_event = appliances.add_listener.call_args.args[1]
    handle_event(
        {
            "applianceId": load_appliance("supex_structured_oven").applianceId,
            "property": "upperOven/program",
            "value": reported_program,
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get("number.supex_oven_upper_cavity_target_temperature")
    assert state is not None
    assert state.attributes[NumberEntityCapabilityAttribute.MIN] == 50.0
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == 95.0
    assert state.attributes[NumberEntityCapabilityAttribute.STEP] == 1.0
