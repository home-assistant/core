"""Test Control4 Climate."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityFeature,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.components.control4.const import DOMAIN
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from . import setup_integration

ENTITY_ID = "climate.studio_residential_thermostat_v2"


def _make_climate_data(
    hvac_state: str = "off",
    hvac_mode: str = "Heat",
    temperature: float = 72.0,
    humidity: int = 50,
    cool_setpoint: float = 75.0,
    heat_setpoint: float = 68.0,
    scale: str = "FAHRENHEIT",
) -> dict[int, dict[str, Any]]:
    """Build mock climate variable data for item ID 123 (Fahrenheit)."""
    return {
        123: {
            "HVAC_STATE": hvac_state,
            "HVAC_MODE": hvac_mode,
            "TEMPERATURE_F": temperature,
            "HUMIDITY": humidity,
            "COOL_SETPOINT_F": cool_setpoint,
            "HEAT_SETPOINT_F": heat_setpoint,
            "SCALE": scale,
        }
    }


@pytest.fixture
def platforms() -> list[Platform]:
    """Platforms which should be loaded during the test."""
    return [Platform.CLIMATE]


@pytest.fixture
async def init_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the Control4 integration for testing."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await setup_integration(hass, mock_config_entry)
    return mock_config_entry


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_climate_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test climate entities are set up correctly with proper attributes."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("mock_climate_variables", "expected_action"),
    [
        pytest.param(
            _make_climate_data(hvac_state="Off", hvac_mode="Off"),
            HVACAction.OFF,
            id="off",
        ),
        pytest.param(
            _make_climate_data(hvac_state="Heat"),
            HVACAction.HEATING,
            id="heat",
        ),
        pytest.param(
            _make_climate_data(hvac_state="Cool", hvac_mode="Cool"),
            HVACAction.COOLING,
            id="cool",
        ),
        pytest.param(
            _make_climate_data(hvac_state="Dry"),
            HVACAction.DRYING,
            id="dry",
        ),
        pytest.param(
            _make_climate_data(hvac_state="Fan"),
            HVACAction.FAN,
            id="fan",
        ),
        pytest.param(
            _make_climate_data(hvac_state="Idle"),
            HVACAction.IDLE,
            id="idle",
        ),
        pytest.param(
            _make_climate_data(hvac_state="Stage 1 Heat"),
            HVACAction.HEATING,
            id="stage_1_heat",
        ),
        pytest.param(
            _make_climate_data(hvac_state="Stage 2 Cool", hvac_mode="Cool"),
            HVACAction.COOLING,
            id="stage_2_cool",
        ),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_hvac_action_mapping(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    expected_action: HVACAction,
) -> None:
    """Test all 5 official Control4 HVAC states map to correct HA actions."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["hvac_action"] == expected_action


@pytest.mark.parametrize(
    (
        "mock_climate_variables",
        "expected_hvac_mode",
        "expected_hvac_action",
        "expected_temperature",
        "expected_temp_high",
        "expected_temp_low",
    ),
    [
        pytest.param(
            _make_climate_data(hvac_state="Off", hvac_mode="Off"),
            HVACMode.OFF,
            HVACAction.OFF,
            None,
            None,
            None,
            id="off",
        ),
        pytest.param(
            _make_climate_data(
                hvac_state="Cool",
                hvac_mode="Cool",
                temperature=74.0,
                humidity=55,
                cool_setpoint=72.0,
            ),
            HVACMode.COOL,
            HVACAction.COOLING,
            72.0,
            None,
            None,
            id="cool",
        ),
        pytest.param(
            _make_climate_data(
                hvac_state="Heat",
                hvac_mode="Auto",
                temperature=65.0,
                humidity=40,
            ),
            HVACMode.HEAT_COOL,
            HVACAction.HEATING,
            None,
            75.0,
            68.0,
            id="auto",
        ),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_climate_states(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    expected_hvac_mode: HVACMode,
    expected_hvac_action: HVACAction,
    expected_temperature: float | None,
    expected_temp_high: float | None,
    expected_temp_low: float | None,
) -> None:
    """Test climate entity in different states."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == expected_hvac_mode
    assert state.attributes["hvac_action"] == expected_hvac_action

    assert state.attributes.get("temperature") == expected_temperature

    assert state.attributes.get("target_temp_high") == expected_temp_high
    assert state.attributes.get("target_temp_low") == expected_temp_low


@pytest.mark.parametrize(
    ("hvac_mode", "expected_c4_mode"),
    [
        pytest.param(HVACMode.COOL, "Cool", id="cool"),
        pytest.param(HVACMode.OFF, "Off", id="off"),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_set_hvac_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_climate: MagicMock,
    hvac_mode: HVACMode,
    expected_c4_mode: str,
) -> None:
    """Test setting HVAC mode."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.HVAC_MODE: hvac_mode},
        blocking=True,
    )
    mock_c4_climate.set_hvac_mode.assert_called_once_with(expected_c4_mode)


@pytest.mark.parametrize(
    ("mock_climate_variables", "method_name"),
    [
        pytest.param(
            _make_climate_data(
                hvac_state="Off",
                temperature=72.5,
                humidity=45,
            ),
            "set_heat_setpoint_f",
            id="heat",
        ),
        pytest.param(
            _make_climate_data(
                hvac_state="Cool",
                hvac_mode="Cool",
                temperature=74.0,
                cool_setpoint=72.0,
            ),
            "set_cool_setpoint_f",
            id="cool",
        ),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_set_temperature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_climate: MagicMock,
    method_name: str,
) -> None:
    """Test setting temperature in different modes."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 70.0},
        blocking=True,
    )
    getattr(mock_c4_climate, method_name).assert_called_once_with(70.0)


@pytest.mark.parametrize(
    "mock_climate_variables",
    [
        _make_climate_data(hvac_state="Off", hvac_mode="Auto"),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_set_temperature_range_auto_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_climate: MagicMock,
) -> None:
    """Test setting temperature range in auto mode."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TARGET_TEMP_LOW: 65.0,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 78.0,
        },
        blocking=True,
    )
    mock_c4_climate.set_heat_setpoint_f.assert_called_once_with(65.0)
    mock_c4_climate.set_cool_setpoint_f.assert_called_once_with(78.0)


@pytest.mark.parametrize("mock_climate_variables", [{}])
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_climate_not_created_when_no_initial_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test climate entity is not created when coordinator has no initial data."""
    # Entity should not be created if there's no data during initial setup
    state = hass.states.get(ENTITY_ID)
    assert state is None


@pytest.mark.parametrize(
    "mock_climate_variables",
    [
        {
            123: {
                "HVAC_STATE": "Off",
                "HVAC_MODE": "Heat",
                # Missing TEMPERATURE_F and HUMIDITY
                "COOL_SETPOINT_F": 75.0,
                "HEAT_SETPOINT_F": 68.0,
                "SCALE": "FAHRENHEIT",
            }
        }
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_climate_missing_variables(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test climate entity handles missing variables gracefully."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes.get("current_temperature") is None
    assert state.attributes.get("current_humidity") is None
    assert state.attributes["temperature"] == 68.0


@pytest.mark.parametrize(
    "mock_climate_variables",
    [
        _make_climate_data(hvac_state="off", hvac_mode="UnknownMode"),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_climate_unknown_hvac_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test climate entity handles unknown HVAC mode."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF  # Defaults to OFF for unknown modes


@pytest.mark.parametrize(
    "mock_climate_variables",
    [
        _make_climate_data(hvac_state="unknown_state"),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_climate_unknown_hvac_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test climate entity handles unknown HVAC state."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get("hvac_action") is None


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_set_fan_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_climate: MagicMock,
) -> None:
    """Test setting fan mode."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: "on"},
        blocking=True,
    )
    # Verify the Control4 API is called with the C4 format ("On" not "on")
    mock_c4_climate.set_fan_mode.assert_called_once_with("On")


@pytest.mark.parametrize(
    "mock_climate_variables",
    [
        {
            123: {
                "HVAC_STATE": "idle",
                "HVAC_MODE": "Heat",
                "TEMPERATURE_F": 72.0,
                "HUMIDITY": 50,
                "COOL_SETPOINT_F": 75.0,
                "HEAT_SETPOINT_F": 68.0,
                "SCALE": "FAHRENHEIT",
                # No FAN_MODE or FAN_MODES_LIST
            }
        }
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_fan_mode_not_supported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test fan mode feature not set when device doesn't support it."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get("fan_mode") is None
    assert state.attributes.get("fan_modes") is None
    assert not (
        state.attributes.get("supported_features") & ClimateEntityFeature.FAN_MODE
    )


# Temperature unit tests - verify correct API methods are called based on SCALE


@pytest.mark.parametrize(
    ("mock_climate_variables", "expected_method", "unexpected_method"),
    [
        pytest.param(
            _make_climate_data(hvac_state="Off", hvac_mode="Heat"),
            "set_heat_setpoint_f",
            "set_heat_setpoint_c",
            id="fahrenheit_heat_calls_F_not_C",
        ),
        pytest.param(
            _make_climate_data(hvac_state="Cool", hvac_mode="Cool"),
            "set_cool_setpoint_f",
            "set_cool_setpoint_c",
            id="fahrenheit_cool_calls_F_not_C",
        ),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_climate_update_variables",
    "init_integration",
)
async def test_set_temperature_calls_correct_api(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_climate: MagicMock,
    expected_method: str,
    unexpected_method: str,
) -> None:
    """Test setting temperature calls correct API method based on SCALE.

    Verifies that when setting temperature:
    - The correct method for the scale is called
    - The wrong scale's method is NOT called
    """
    # Reset mock to clear any calls from previous parametrized test runs
    mock_c4_climate.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 70.0},
        blocking=True,
    )
    getattr(mock_c4_climate, expected_method).assert_called_once_with(70.0)
    getattr(mock_c4_climate, unexpected_method).assert_not_called()


@pytest.mark.usefixtures("mock_c4_account", "mock_climate_update_variables")
@pytest.mark.parametrize("platforms", [[Platform.SENSOR]])
@pytest.mark.parametrize(
    ("item_id", "missing_field", "expected"),
    [(123, "name", "Studio"), (456, "roomName", "Residential Thermostat V2")],
)
async def test_thermostat_sensor_fallback(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_director: MagicMock,
    item_id: int,
    missing_field: str,
    expected: str,
) -> None:
    """Keep thermostat readings when the Director omits a name or room."""
    items = mock_c4_director.get_all_item_info.return_value
    del next(item for item in items if item["id"] == item_id)[missing_field]
    await setup_integration(hass, mock_config_entry)
    assert {state.name for state in hass.states.async_all(Platform.SENSOR)} == {
        f"{expected} Temperature",
        f"{expected} Humidity",
    }


@pytest.mark.usefixtures("mock_c4_account", "mock_climate_update_variables")
@pytest.mark.parametrize("platforms", [[Platform.CLIMATE, Platform.SENSOR]])
@pytest.mark.parametrize(
    ("proxy_name", "device_name", "friendly_name"),
    [
        ("Residential Thermostat V2", "Studio", "Studio Residential Thermostat V2"),
        ("Studio Temperature", "Studio", "Studio Temperature"),
        ("Studio Humidity", "Studio", "Studio Humidity"),
        ("Studio Sensor", "Studio Sensor", "Studio Sensor"),
        ("Studio Floor", "Studio Floor", "Studio Floor"),
        ("StudioThermostat", "StudioThermostat", "StudioThermostat"),
        ("Fireplace", "Studio", "Studio Fireplace"),
    ],
)
async def test_thermostat_names(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_director: MagicMock,
    device_registry: dr.DeviceRegistry,
    proxy_name: str,
    device_name: str,
    friendly_name: str,
) -> None:
    """Keep room context for the thermostat and its readings without repeating it."""
    items = mock_c4_director.get_all_item_info.return_value
    next(item for item in items if item["id"] == 123)["name"] = proxy_name
    next(item for item in items if item["id"] == 456)["name"] = "Thermostat"
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "456"), mock_config_entry.entry_id
    )
    assert device and device.name == device_name
    assert [state.name for state in hass.states.async_all(Platform.CLIMATE)] == [
        friendly_name
    ]
    assert {state.name for state in hass.states.async_all(Platform.SENSOR)} == {
        f"{device_name} Temperature",
        f"{device_name} Humidity",
    }


@pytest.mark.usefixtures("mock_c4_account", "mock_climate_update_variables")
@pytest.mark.parametrize("platforms", [[Platform.CLIMATE, Platform.SENSOR]])
@pytest.mark.parametrize(
    ("parent_name", "expected"),
    [
        (None, "Studio"),
        ("C4-TSTAT", "Studio"),
        ("Thermostat", "Studio"),
        ("Residential Thermostat V2", "Studio"),
        ("West Wing", "West Wing"),
    ],
)
async def test_shared_thermostat_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_director: MagicMock,
    device_registry: dr.DeviceRegistry,
    parent_name: str | None,
    expected: str,
) -> None:
    """Retain room context when a thermostat shares its parent with another proxy."""
    items = mock_c4_director.get_all_item_info.return_value
    if parent_name is not None:
        next(item for item in items if item["id"] == 456)["name"] = parent_name
    items.append(
        {"id": 789, "type": 7, "parentId": 456, "name": "Aux", "categories": ["other"]}
    )
    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "456"), mock_config_entry.entry_id
    )
    assert device and device.name == expected
    assert [state.name for state in hass.states.async_all(Platform.CLIMATE)] == [
        f"{expected} Residential Thermostat V2"
    ]
    assert {state.name for state in hass.states.async_all(Platform.SENSOR)} == {
        f"{expected} Temperature",
        f"{expected} Humidity",
    }
