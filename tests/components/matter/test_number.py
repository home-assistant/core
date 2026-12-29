"""Test Matter number entities."""

import base64
from unittest.mock import MagicMock, call

from chip.clusters import Objects as clusters
from chip.clusters.ClusterObjects import ClusterAttributeDescriptor
from matter_server.client.models.node import MatterNode
from matter_server.common import custom_clusters
from matter_server.common.errors import MatterError
from matter_server.common.helpers.util import create_attribute_path_from_attribute
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .common import (
    set_node_attribute,
    set_node_attribute_and_notify,
    snapshot_matter_entities,
    trigger_subscription_callback,
)

POWER_ON_COLOR_TEMPERATURE_ENTITY_ID = (
    "number.mock_color_temperature_light_power_on_color_temperature"
)
UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID = (
    "number.mock_thermostat_unoccupied_heating_setpoint"
)
UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID = (
    "number.mock_thermostat_unoccupied_cooling_setpoint"
)
AQARA_SEGMENT_COUNT_ENTITY_ID = "number.aqara_led_strip_t2_segment_count"
AQARA_LED_MASK_32 = base64.b64encode(b"\x00" * 12 + b"\xff" * 4).decode()
AQARA_LED_MASK_ZERO = base64.b64encode(b"\x00" * 16).decode()
# The mock thermostat's FeatureMap (423) without AutoMode (32), so the
# MinSetpointDeadBand doesn't narrow the limits
NO_AUTO_FEATURE_MAP = {"1/513/65532": 391}


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.NUMBER


@pytest.mark.usefixtures("matter_devices")
async def test_numbers(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test numbers."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.NUMBER)


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_level_control_config_entities(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test number entities are created for LevelControl cluster attributes."""
    state = hass.states.get("number.mock_dimmable_light_on_level")
    assert state
    assert state.state == "255"

    state = hass.states.get("number.mock_dimmable_light_power_on_level")
    assert state
    assert state.state == "255"

    state = hass.states.get("number.mock_dimmable_light_on_transition_time")
    assert state
    assert state.state == "0.0"

    state = hass.states.get("number.mock_dimmable_light_off_transition_time")
    assert state
    assert state.state == "0.0"

    state = hass.states.get("number.mock_dimmable_light_on_off_transition_time")
    assert state
    assert state.state == "0.0"

    set_node_attribute(matter_node, 1, 0x00000008, 0x0011, 20)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("number.mock_dimmable_light_on_level")
    assert state
    assert state.state == "20"

    set_node_attribute(matter_node, 1, 0x00000008, 0x4000, 128)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("number.mock_dimmable_light_power_on_level")
    assert state
    assert state.state == "128"

    set_node_attribute(matter_node, 1, 0x00000008, 0x4000, 255)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("number.mock_dimmable_light_power_on_level")
    assert state
    assert state.state == "255"
    # Set a concrete value (not null)
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": "number.mock_dimmable_light_power_on_level",
            "value": 128,
        },
        blocking=True,
    )

    # Verify write
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args_list[0] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.LevelControl.Attributes.StartUpCurrentLevel,
        ),
        value=128,
    )

    matter_client.write_attribute.reset_mock()
    # Set a null-equivalent value (255 should map to None on the wire)
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": "number.mock_dimmable_light_power_on_level",
            "value": 255,
        },
        blocking=True,
    )

    # Verify write
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args_list[0] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.LevelControl.Attributes.StartUpCurrentLevel,
        ),
        value=None,
    )


@pytest.mark.parametrize("node_fixture", ["color_temperature_light"])
async def test_power_on_color_temperature(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the power-on color temperature number entity."""
    entity_id = POWER_ON_COLOR_TEMPERATURE_ENTITY_ID

    # fixture value 65535 is out of range, shown as 0 (keep previous)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0"
    assert state.attributes["min"] == 0
    # ColorTempPhysicalMinMireds 153 -> 6535 K
    assert state.attributes["max"] == 6535
    assert state.attributes["unit_of_measurement"] == "K"

    # the maximum follows ColorTempPhysicalMinMireds (250 mireds -> 4000 K)
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=0x00000300,
        attribute_id=0x400B,
        value=250,
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["max"] == 4000

    # an invalid 0 falls back to the default maximum
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=0x00000300,
        attribute_id=0x400B,
        value=0,
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["max"] == 6535

    set_node_attribute(matter_node, 1, 0x00000300, 0x4010, 370)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "2702"

    set_node_attribute(matter_node, 1, 0x00000300, 0x4010, None)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0"


@pytest.mark.parametrize("node_fixture", ["color_temperature_light"])
@pytest.mark.parametrize(
    ("value", "physical_max", "expected"),
    [
        pytest.param(2700, 500, 370, id="kelvin_to_mireds"),
        pytest.param(0, 500, None, id="keep_previous"),
        pytest.param(1000, 500, 500, id="below_physical_range"),
        pytest.param(1000, 0, 1000, id="physical_max_zero"),
        pytest.param(1000, None, 1000, id="physical_max_missing"),
    ],
)
async def test_power_on_color_temperature_set_value(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    value: int,
    physical_max: int | None,
    expected: int | None,
) -> None:
    """Test setting the power-on color temperature."""
    set_node_attribute(matter_node, 1, 0x00000300, 0x400C, physical_max)
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": POWER_ON_COLOR_TEMPERATURE_ENTITY_ID, "value": value},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args_list[0] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.ColorControl.Attributes.StartUpColorTemperatureMireds,
        ),
        value=expected,
    )


@pytest.mark.parametrize("node_fixture", ["eve_weather_sensor"])
async def test_eve_weather_sensor_altitude(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test weather sensor created from (Eve) custom cluster."""
    # pressure sensor on Eve custom cluster
    state = hass.states.get("number.eve_weather_altitude_above_sea_level")
    assert state
    assert state.state == "40.0"

    set_node_attribute(matter_node, 1, 319486977, 319422483, 800)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("number.eve_weather_altitude_above_sea_level")
    assert state
    assert state.state == "800.0"

    # test set value
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": "number.eve_weather_altitude_above_sea_level",
            "value": 500,
        },
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args_list[0] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.EveCluster.Attributes.Altitude,
        ),
        value=500,
    )


@pytest.mark.parametrize("node_fixture", ["silabs_refrigerator"])
async def test_temperature_control_temperature_setpoint(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test TemperatureSetpoint from TemperatureControl."""
    # TemperatureSetpoint
    state = hass.states.get("number.refrigerator_temperature_setpoint_2")
    assert state
    assert state.state == "-18.0"
    # Step of 100 (0.01 °C units) -> 1.0 °C
    assert state.attributes["step"] == 1.0

    set_node_attribute(matter_node, 2, 86, 0, -1600)
    set_node_attribute(matter_node, 2, 86, 3, 50)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("number.refrigerator_temperature_setpoint_2")
    assert state
    assert state.state == "-16.0"
    assert state.attributes["step"] == 0.5

    # test set value
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": "number.refrigerator_temperature_setpoint_2",
            "value": -17,
        },
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=2,
        command=clusters.TemperatureControl.Commands.SetTemperature(
            targetTemperature=-1700
        ),
    )

    # only the Step subscription (2/86/3) is notified
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=2,
        cluster_id=86,
        attribute_id=3,
        value=10,
    )
    state = hass.states.get("number.refrigerator_temperature_setpoint_2")
    assert state
    assert state.attributes["step"] == 0.1


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_matter_exception_on_write_attribute(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test MatterError converts to HomeAssistantError for dimmable_light."""
    state = hass.states.get("number.mock_dimmable_light_on_level")
    assert state
    matter_client.write_attribute.side_effect = MatterError("Boom")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "number",
            "set_value",
            {
                "entity_id": "number.mock_dimmable_light_on_level",
                "value": 500,
            },
            blocking=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_pump"])
async def test_pump_level(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test level control for pump."""
    # CurrentLevel on LevelControl cluster
    state = hass.states.get("number.mock_pump_setpoint")
    assert state
    assert state.state == "100.0"

    set_node_attribute(matter_node, 1, 8, 0, 100)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("number.mock_pump_setpoint")
    assert state
    assert state.state == "50.0"

    # test set value
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": "number.mock_pump_setpoint",
            "value": 75,
        },
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        # 75 * 2 = 150, value is multiplied by 2 in HA to
        # native value conversion
        command=clusters.LevelControl.Commands.MoveToLevel(level=150),
    )


@pytest.mark.parametrize("node_fixture", ["mock_microwave_oven"])
async def test_microwave_oven(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Cooktime for microwave oven."""

    # Cooktime on MicrowaveOvenControl cluster (1/96/2)
    state = hass.states.get("number.mock_microwave_oven_cooking_time")
    assert state
    assert state.state == "30"

    # test set value
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": "number.mock_microwave_oven_cooking_time",
            "value": 60,  # 60 seconds
        },
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.MicrowaveOvenControl.Commands.SetCookingParameters(
            cookTime=60,  # 60 seconds
        ),
    )


@pytest.mark.parametrize("node_fixture", ["aqara_thermostat_w500"])
async def test_thermostat_occupied_setback(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test thermostat occupied setback number entity."""

    entity_id = "number.floor_heating_thermostat_occupied_setback"

    # Initial value comes from 1/513/52 with scale /10 (5 -> 0.5 °C)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0.5"

    # Update attribute to 30 (-> 3.0 °C)
    set_node_attribute(matter_node, 1, 513, 52, 30)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "3.0"

    # Setting value to 2.0 °C writes 20 to OccupiedSetback (scale x10)
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": entity_id,
            "value": 2.0,
        },
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.Thermostat.Attributes.OccupiedSetback,
        ),
        value=20,
    )


@pytest.mark.parametrize(
    ("entity_id", "attribute_id", "value", "attribute"),
    [
        pytest.param(
            UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID,
            20,
            15.5,
            clusters.Thermostat.Attributes.UnoccupiedHeatingSetpoint,
            id="heating",
        ),
        pytest.param(
            UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID,
            19,
            27.0,
            clusters.Thermostat.Attributes.UnoccupiedCoolingSetpoint,
            id="cooling",
        ),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
async def test_thermostat_unoccupied_setpoint(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    attribute_id: int,
    value: float,
    attribute: type[clusters.ClusterAttributeDescriptor],
) -> None:
    """Test thermostat unoccupied setpoint number entities."""
    set_node_attribute(matter_node, 1, 513, attribute_id, 1850)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "18.5"

    matter_client.write_attribute.return_value = [
        {
            "Path": {"EndpointId": 1, "ClusterId": 513, "AttributeId": attribute_id},
            "Status": 0,
        }
    ]
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id, "value": value},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=attribute,
        ),
        value=round(value * 100),
    )


@pytest.mark.parametrize(
    ("attributes", "entity_id", "expected_min", "expected_max"),
    [
        pytest.param(
            NO_AUTO_FEATURE_MAP | {"1/513/21": 1000, "1/513/22": 2500},
            UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID,
            10.0,
            25.0,
            id="heating_setpoint_limits",
        ),
        pytest.param(
            NO_AUTO_FEATURE_MAP
            | {"1/513/21": None, "1/513/22": None, "1/513/3": 500, "1/513/4": 3500},
            UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID,
            5.0,
            35.0,
            id="heating_absolute_limits",
        ),
        pytest.param(
            NO_AUTO_FEATURE_MAP
            | {"1/513/21": None, "1/513/22": None, "1/513/3": None, "1/513/4": None},
            UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID,
            7.0,
            30.0,
            id="heating_spec_defaults",
        ),
        pytest.param(
            NO_AUTO_FEATURE_MAP | {"1/513/23": 1800, "1/513/24": 3000},
            UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID,
            18.0,
            30.0,
            id="cooling_setpoint_limits",
        ),
        pytest.param(
            NO_AUTO_FEATURE_MAP
            | {"1/513/23": None, "1/513/24": None, "1/513/5": 1500, "1/513/6": 3500},
            UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID,
            15.0,
            35.0,
            id="cooling_absolute_limits",
        ),
        pytest.param(
            NO_AUTO_FEATURE_MAP
            | {"1/513/23": None, "1/513/24": None, "1/513/5": None, "1/513/6": None},
            UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID,
            16.0,
            32.0,
            id="cooling_spec_defaults",
        ),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
@pytest.mark.usefixtures("matter_node")
async def test_thermostat_unoccupied_setpoint_limits(
    hass: HomeAssistant,
    entity_id: str,
    expected_min: float,
    expected_max: float,
) -> None:
    """Test unoccupied setpoint limits fall back as the Matter spec defines."""
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["min"] == expected_min
    assert state.attributes["max"] == expected_max


@pytest.mark.parametrize(
    ("attributes", "entity_id", "limit_ids", "abs_limit_ids", "expected"),
    [
        pytest.param(
            NO_AUTO_FEATURE_MAP
            | {"1/513/21": 1000, "1/513/22": 2500, "1/513/3": 500, "1/513/4": 3500},
            UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID,
            (21, 22),
            (3, 4),
            [(10.0, 25.0), (5.0, 35.0), (7.0, 30.0)],
            id="heating",
        ),
        pytest.param(
            NO_AUTO_FEATURE_MAP
            | {"1/513/23": 1800, "1/513/24": 3000, "1/513/5": 1500, "1/513/6": 3500},
            UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID,
            (23, 24),
            (5, 6),
            [(18.0, 30.0), (15.0, 35.0), (16.0, 32.0)],
            id="cooling",
        ),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
async def test_thermostat_unoccupied_setpoint_limits_removed(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    limit_ids: tuple[int, int],
    abs_limit_ids: tuple[int, int],
    expected: list[tuple[float, float]],
) -> None:
    """Test unoccupied setpoint limits fall back when no longer reported."""
    limits, abs_limits, spec_defaults = expected
    state = hass.states.get(entity_id)
    assert state
    assert (state.attributes["min"], state.attributes["max"]) == limits

    for attribute_id in limit_ids:
        set_node_attribute(matter_node, 1, 513, attribute_id, None)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert (state.attributes["min"], state.attributes["max"]) == abs_limits

    for attribute_id in abs_limit_ids:
        set_node_attribute(matter_node, 1, 513, attribute_id, None)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert (state.attributes["min"], state.attributes["max"]) == spec_defaults


@pytest.mark.parametrize(
    ("attributes", "entity_id", "expected_min", "expected_max"),
    [
        pytest.param(
            NO_AUTO_FEATURE_MAP
            | {"1/513/21": None, "1/513/22": None, "1/513/3": None, "1/513/4": None},
            UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID,
            44.6,
            86.0,
            id="heating",
        ),
        pytest.param(
            NO_AUTO_FEATURE_MAP
            | {"1/513/23": None, "1/513/24": None, "1/513/5": None, "1/513/6": None},
            UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID,
            60.8,
            89.6,
            id="cooling",
        ),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
@pytest.mark.usefixtures("matter_node")
async def test_thermostat_unoccupied_setpoint_fahrenheit_limits(
    hass: HomeAssistant,
    matter_client: MagicMock,
    entity_id: str,
    expected_min: float,
    expected_max: float,
) -> None:
    """Test the spec default limits convert exactly to °F."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    # Rewrite the state in the new unit system
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["unit_of_measurement"] == "°F"
    assert state.attributes["min"] == expected_min
    assert state.attributes["max"] == expected_max


# The number platform rounds the °F state to the decimals of the °C value, so
# some whole-°F setpoints read back as x.01 / x.99
@pytest.mark.parametrize(
    ("value", "raw_value", "expected_state"),
    [
        pytest.param(72, 2222, "72.0", id="72F"),
        pytest.param(71, 2167, "71.01", id="71F"),
        pytest.param(74, 2333, "73.99", id="74F"),
        pytest.param(68.19, 2011, "68.2", id="68.19F"),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
async def test_thermostat_unoccupied_setpoint_fahrenheit(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    value: float,
    raw_value: int,
    expected_state: str,
) -> None:
    """Test how unoccupied setpoints are written and shown in °F."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    matter_client.write_attribute.return_value = [
        {
            "Path": {"EndpointId": 1, "ClusterId": 513, "AttributeId": 20},
            "Status": 0,
        }
    ]
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID, "value": value},
        blocking=True,
    )
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.Thermostat.Attributes.UnoccupiedHeatingSetpoint,
        ),
        value=raw_value,
    )

    set_node_attribute(matter_node, 1, 513, 20, raw_value)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID)
    assert state
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("entity_id", "attribute_id"),
    [
        pytest.param(UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID, 20, id="heating"),
        pytest.param(UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID, 19, id="cooling"),
    ],
)
@pytest.mark.parametrize(
    "raw_value",
    [
        pytest.param(2223, id="72.01F"),
        pytest.param(2220, id="72.0F_rounded_up"),
        pytest.param(2167, id="71.01F"),
        pytest.param(2333, id="73.99F"),
    ],
)
@pytest.mark.parametrize("direction", [1, -1], ids=["increment", "decrement"])
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
async def test_thermostat_unoccupied_setpoint_fahrenheit_step(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    attribute_id: int,
    raw_value: int,
    direction: int,
) -> None:
    """Test one step in °F changes the setpoint after it is read back."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    # Widen the limits so every value can be set on both entities
    for limit_id in (3, 5, 21, 23):
        set_node_attribute(matter_node, 1, 513, limit_id, 700)
    for limit_id in (4, 6, 22, 24):
        set_node_attribute(matter_node, 1, 513, limit_id, 3200)
    set_node_attribute(matter_node, 1, 513, attribute_id, raw_value)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["step"] == 0.1
    before = float(state.state)

    matter_client.write_attribute.return_value = [
        {
            "Path": {"EndpointId": 1, "ClusterId": 513, "AttributeId": attribute_id},
            "Status": 0,
        }
    ]
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": entity_id,
            "value": before + direction * state.attributes["step"],
        },
        blocking=True,
    )
    written = matter_client.write_attribute.call_args.kwargs["value"]
    assert (written - raw_value) * direction > 0

    set_node_attribute(matter_node, 1, 513, attribute_id, written)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert (float(state.state) - before) * direction > 0


@pytest.mark.parametrize(
    ("attributes", "heating", "cooling"),
    [
        pytest.param({}, (7.0, 23.5), (18.5, 32.0), id="fixture_dead_band"),
        pytest.param({"1/513/25": 10}, (7.0, 25.0), (17.0, 32.0), id="dead_band_1C"),
        pytest.param({"1/513/25": None}, (7.0, 23.5), (18.5, 32.0), id="default"),
        pytest.param(
            {"1/513/19": 3300, "1/513/20": 600},
            (7.0, 30.0),
            (16.0, 32.0),
            id="outside_limits",
        ),
        pytest.param(
            {"1/513/19": 900, "1/513/20": 3100},
            (7.0, 7.0),
            (32.0, 32.0),
            id="within_dead_band_of_limits",
        ),
        pytest.param(NO_AUTO_FEATURE_MAP, (7.0, 30.0), (16.0, 32.0), id="no_auto"),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
@pytest.mark.usefixtures("matter_node")
async def test_thermostat_unoccupied_setpoint_dead_band(
    hass: HomeAssistant,
    heating: tuple[float, float],
    cooling: tuple[float, float],
) -> None:
    """Test AutoMode keeps the unoccupied setpoints MinSetpointDeadBand apart."""
    # The fixture's unoccupied cooling setpoint is 26 °C, heating 16 °C,
    # MinSetpointDeadBand 2.5 °C, and the limits the spec defaults
    for entity_id, expected in (
        (UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID, heating),
        (UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID, cooling),
    ):
        state = hass.states.get(entity_id)
        assert state
        assert (state.attributes["min"], state.attributes["max"]) == expected


@pytest.mark.parametrize(
    "attributes",
    [{"1/513/21": None, "1/513/22": None, "1/513/23": None, "1/513/24": None}],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
async def test_thermostat_unoccupied_setpoint_dead_band_follows(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the dead band limits follow the other setpoint and the dead band."""
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=513,
        attribute_id=19,
        value=2400,
    )
    state = hass.states.get(UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID)
    assert state
    assert state.attributes["max"] == 21.5

    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=513,
        attribute_id=20,
        value=1900,
    )
    state = hass.states.get(UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID)
    assert state
    assert state.attributes["min"] == 21.5

    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=513,
        attribute_id=25,
        value=5,
    )
    state = hass.states.get(UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID)
    assert state
    assert state.attributes["max"] == 23.5
    state = hass.states.get(UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID)
    assert state
    assert state.attributes["min"] == 19.5


@pytest.mark.parametrize(
    ("attribute_id", "entity_id", "limits"),
    [
        pytest.param(
            19, UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID, (7.0, 30.0), id="null_cooling"
        ),
        pytest.param(
            20, UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID, (16.0, 32.0), id="null_heating"
        ),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
async def test_thermostat_unoccupied_setpoint_dead_band_null_paired(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    attribute_id: int,
    entity_id: str,
    limits: tuple[float, float],
) -> None:
    """Test a null paired setpoint leaves the limits without the dead band."""
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=513,
        attribute_id=attribute_id,
        value=None,
    )
    state = hass.states.get(entity_id)
    assert state
    assert (state.attributes["min"], state.attributes["max"]) == limits


# The fixture's FeatureMap is 423: Heating (1), Cooling (2) and Occupancy (4)
@pytest.mark.parametrize(
    ("attributes", "heating", "cooling"),
    [
        pytest.param({"1/513/65532": 419}, False, False, id="no_occupancy"),
        pytest.param({"1/513/65532": 422}, False, True, id="no_heating"),
        pytest.param({"1/513/65532": 421}, True, False, id="no_cooling"),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
@pytest.mark.usefixtures("matter_node")
async def test_thermostat_unoccupied_setpoint_needs_features(
    hass: HomeAssistant,
    heating: bool,
    cooling: bool,
) -> None:
    """Test each unoccupied setpoint needs Occupancy and its Heating/Cooling feature."""
    assert bool(hass.states.get(UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID)) is heating
    assert bool(hass.states.get(UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID)) is cooling


@pytest.mark.parametrize(
    ("feature_map", "heating", "cooling"),
    [
        pytest.param(419, False, False, id="occupancy_removed"),
        pytest.param(422, False, True, id="heating_removed"),
        pytest.param(421, True, False, id="cooling_removed"),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
async def test_thermostat_unoccupied_setpoint_feature_removed(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    feature_map: int,
    heating: bool,
    cooling: bool,
) -> None:
    """Test an unoccupied setpoint is removed when one of its features is removed."""
    assert hass.states.get(UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID)
    assert hass.states.get(UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID)

    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=513,
        attribute_id=65532,
        value=feature_map,
    )

    assert bool(hass.states.get(UNOCCUPIED_HEATING_SETPOINT_ENTITY_ID)) is heating
    assert bool(hass.states.get(UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID)) is cooling


@pytest.mark.parametrize(
    ("status", "translation_key"),
    [
        pytest.param(
            clusters.Globals.Enums.status.kConstraintError,
            "setpoint_out_of_range",
            id="constraint_error",
        ),
        pytest.param(
            clusters.Globals.Enums.status.kBusy,
            "setpoint_write_failed",
            id="busy",
        ),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
@pytest.mark.usefixtures("matter_node")
async def test_thermostat_unoccupied_setpoint_write_rejected(
    hass: HomeAssistant,
    matter_client: MagicMock,
    status: int,
    translation_key: str,
) -> None:
    """Test a setpoint write the device rejects raises instead of passing silently."""
    entity_id = UNOCCUPIED_COOLING_SETPOINT_ENTITY_ID
    # The Matter Server answers a rejected write with a status, not an error
    matter_client.write_attribute.return_value = [
        {
            "Path": {"EndpointId": 1, "ClusterId": 513, "AttributeId": 19},
            "Status": status,
        }
    ]

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": entity_id, "value": 20},
            blocking=True,
        )

    assert exc_info.value.translation_key == translation_key
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "26.0"


@pytest.mark.parametrize("node_fixture", ["aqara_thermostat_w500"])
async def test_thermostat_temperature_offset(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test thermostat temperature offset number entity."""

    entity_id = "number.floor_heating_thermostat_temperature_offset"

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0.0"

    # Setting value to 0.3 °C writes 3 to LocalTemperatureCalibration (scale x10),
    # a value only reachable with the 0.1 °C step
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": entity_id,
            "value": 0.3,
        },
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.Thermostat.Attributes.LocalTemperatureCalibration,
        ),
        value=3,
    )


@pytest.mark.parametrize(
    ("node_fixture", "attributes", "entity_id", "expected_min", "expected_max"),
    [
        pytest.param(
            "aqara_thermostat_w500",
            {},
            "number.floor_heating_thermostat_temperature_offset",
            -2.5,
            2.5,
            id="cluster_revision_6_legacy_range",
        ),
        pytest.param(
            "mock_thermostat",
            {},
            "number.mock_thermostat_temperature_offset",
            -12.7,
            12.7,
            id="cluster_revision_9_extended_range",
        ),
        pytest.param(
            "mock_thermostat",
            {"1/513/65533": 0},
            "number.mock_thermostat_temperature_offset",
            -2.5,
            2.5,
            id="cluster_revision_unreadable_legacy_range",
        ),
        pytest.param(
            "eve_thermo_v5",
            {"1/513/65533": 0},
            "number.eve_thermo_20ecd1701_temperature_offset",
            -2.5,
            2.5,
            id="eve_cluster_revision_unreadable_legacy_range",
        ),
    ],
)
@pytest.mark.usefixtures("matter_node")
async def test_thermostat_temperature_offset_cluster_revision_range(
    hass: HomeAssistant,
    entity_id: str,
    expected_min: float,
    expected_max: float,
) -> None:
    """Test TemperatureOffset bounds depend on the Thermostat ClusterRevision."""
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["min"] == expected_min
    assert state.attributes["max"] == expected_max


@pytest.mark.parametrize("node_fixture", ["aqara_multi_state_p100"])
async def test_boolean_state_configuration_current_sensitivity_level(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test sensitivity level number entity for Aqara P100."""
    entity_id = "number.multi_state_sensor_p100_sensitivity"

    state = hass.states.get(entity_id)
    assert state
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": entity_id,
            "value": 1,
        },
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=(
                clusters.BooleanStateConfiguration.Attributes.CurrentSensitivityLevel
            ),
        ),
        value=0,
    )

    set_node_attribute(matter_node, 1, 128, 0, 4)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state.state == "5"


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_lock_attributes(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test door lock attributes."""
    # WrongCodeEntryLimit for door lock
    state = hass.states.get("number.mock_door_lock_wrong_code_limit")
    assert state
    assert state.state == "3"

    set_node_attribute(matter_node, 1, 257, 48, 10)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("number.mock_door_lock_wrong_code_limit")
    assert state
    assert state.state == "10"

    # UserCodeTemporaryDisableTime for door lock
    state = hass.states.get("number.mock_door_lock_user_code_temporary_disable_time")
    assert state
    assert state.state == "10"

    set_node_attribute(matter_node, 1, 257, 49, 30)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("number.mock_door_lock_user_code_temporary_disable_time")
    assert state
    assert state.state == "30"


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_matter_exception_on_door_lock_write_attribute(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test that MatterError is handled for write_attribute call."""
    entity_id = "number.mock_door_lock_wrong_code_limit"
    state = hass.states.get(entity_id)
    assert state
    matter_client.write_attribute.side_effect = MatterError("Boom!")
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            "number",
            "set_value",
            {
                "entity_id": entity_id,
                "value": 1,
            },
            blocking=True,
        )

    assert str(exc_info.value) == "Boom!"


@pytest.mark.parametrize("node_fixture", ["mock_valve"])
async def test_valve_default_open_duration_nullable(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the DefaultOpenDuration number entity when the attribute is null."""
    entity_id = "number.mock_valve_default_open_duration"
    state = hass.states.get(entity_id)
    assert state
    # null on the device (no default duration configured) is represented
    # as 0 in HA, since the attribute's minimum value on the wire is 1.
    assert state.state == "0"

    set_node_attribute(matter_node, 1, 129, 1, 30)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "30"

    # Setting a concrete (non-zero) value writes it as-is to the device.
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": entity_id,
            "value": 45,
        },
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.ValveConfigurationAndControl.Attributes.DefaultOpenDuration,
        ),
        value=45,
    )
    matter_client.write_attribute.reset_mock()

    # Setting the value back to 0 in HA clears the default duration
    # (null) on the device.
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": entity_id,
            "value": 0,
        },
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.ValveConfigurationAndControl.Attributes.DefaultOpenDuration,
        ),
        value=None,
    )


@pytest.mark.parametrize("node_fixture", ["mock_occupancy_sensor_pir"])
async def test_occupancy_sensing_pir_attributes(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test PIR occupancy sensor attributes."""
    # PIRUnoccupiedToOccupiedDelay
    state = hass.states.get("number.mock_pir_occupancy_sensor_detection_delay")
    assert state
    assert state.state == "10"
    assert state.attributes["min"] == 0
    assert state.attributes["max"] == 65534
    assert state.attributes["unit_of_measurement"] == "s"

    set_node_attribute(matter_node, 1, 1030, 17, 20)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("number.mock_pir_occupancy_sensor_detection_delay")
    assert state
    assert state.state == "20"

    # PIRUnoccupiedToOccupiedThreshold
    state = hass.states.get("number.mock_pir_occupancy_sensor_detection_threshold")
    assert state
    assert state.state == "1"
    assert state.attributes["min"] == 1
    assert state.attributes["max"] == 254

    set_node_attribute(matter_node, 1, 1030, 18, 5)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("number.mock_pir_occupancy_sensor_detection_threshold")
    assert state
    assert state.state == "5"

    # Test set value for delay
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": "number.mock_pir_occupancy_sensor_detection_delay",
            "value": 15,
        },
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args_list[0] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.OccupancySensing.Attributes.PIRUnoccupiedToOccupiedDelay,
        ),
        value=15,
    )

    # Test set value for threshold
    matter_client.write_attribute.reset_mock()
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": "number.mock_pir_occupancy_sensor_detection_threshold",
            "value": 3,
        },
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args_list[0] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.OccupancySensing.Attributes.PIRUnoccupiedToOccupiedThreshold,
        ),
        value=3,
    )


@pytest.mark.parametrize("node_fixture", ["wago_home_blind_control"])
@pytest.mark.parametrize(
    ("entity_id", "attribute", "initial_state", "updated_raw", "updated_state"),
    [
        pytest.param(
            "number.home_blind_wi_fi_travel_time_up",
            clusters.WindowCovering.Attributes.WagoTravelTimeUp,
            "49.0",
            5000,
            "50.0",
            id="travel_time_up",
        ),
        pytest.param(
            "number.home_blind_wi_fi_travel_time_down",
            clusters.WindowCovering.Attributes.WagoTravelTimeDown,
            "46.0",
            4550,
            "45.5",
            id="travel_time_down",
        ),
        pytest.param(
            "number.home_blind_wi_fi_slat_rotation_time",
            clusters.WindowCovering.Attributes.WagoSlatRotationTime,
            "1.3",
            500,
            "0.5",
            id="slat_rotation_time",
        ),
    ],
)
async def test_wago_window_covering_numbers(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    attribute: type[clusters.ClusterAttributeDescriptor],
    initial_state: str,
    updated_raw: int,
    updated_state: str,
) -> None:
    """Test number entities for the WAGO WindowCovering extension attributes."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == initial_state

    # the device re-measures the travel times itself, so verify updates are picked up
    set_node_attribute(matter_node, 1, 258, attribute.attribute_id, updated_raw)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state.state == updated_state


@pytest.mark.parametrize("node_fixture", ["wago_home_blind_control"])
@pytest.mark.parametrize(
    ("entity_id", "attribute", "ha_value", "written_value"),
    [
        pytest.param(
            "number.home_blind_wi_fi_travel_time_up",
            clusters.WindowCovering.Attributes.WagoTravelTimeUp,
            30.5,
            3050,
            id="travel_time_up",
        ),
        pytest.param(
            "number.home_blind_wi_fi_travel_time_down",
            clusters.WindowCovering.Attributes.WagoTravelTimeDown,
            12.3,
            1230,
            id="travel_time_down",
        ),
        pytest.param(
            "number.home_blind_wi_fi_slat_rotation_time",
            clusters.WindowCovering.Attributes.WagoSlatRotationTime,
            0.5,
            500,
            id="slat_rotation_time",
        ),
    ],
)
async def test_wago_window_covering_numbers_set_value(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    attribute: type[clusters.ClusterAttributeDescriptor],
    ha_value: float,
    written_value: int,
) -> None:
    """Test writing the WAGO WindowCovering extension attributes."""
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id, "value": ha_value},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=attribute,
        ),
        value=written_value,
    )


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
async def test_aqara_led_strip_t2(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test number entities on Aqara LED Strip T2."""
    state = hass.states.get("number.aqara_led_strip_t2_music_sync_sensitivity")
    assert state
    assert state.state == "59"

    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": "number.aqara_led_strip_t2_music_sync_sensitivity",
            "value": 80,
        },
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.AqaraLightingCluster.Attributes.MusicSyncSensitivity,
        ),
        value=80,
    )

    set_node_attribute(matter_node, 1, 291503119, 22, 80)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("number.aqara_led_strip_t2_music_sync_sensitivity")
    assert state
    assert state.state == "80"


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
async def test_aqara_led_strip_t2_dimming_range(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test dimming range number entities and dynamic bounds on Aqara LED Strip T2."""
    min_entity_id = "number.aqara_led_strip_t2_minimum_dimming_level"
    max_entity_id = "number.aqara_led_strip_t2_maximum_dimming_level"

    min_state = hass.states.get(min_entity_id)
    assert min_state
    assert min_state.state == "1"
    assert min_state.attributes["min"] == 1
    assert min_state.attributes["max"] == 99

    max_state = hass.states.get(max_entity_id)
    assert max_state
    assert max_state.state == "100"
    assert max_state.attributes["min"] == 2
    assert max_state.attributes["max"] == 100

    # Set minimum dimming level
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": min_entity_id, "value": 20},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.AqaraLightingCluster.Attributes.MinBrightness,
        ),
        value=20,
    )
    matter_client.write_attribute.reset_mock()

    # Updating DimmingRangeMin dynamically updates the minimum bound of DimmingRangeMax
    set_node_attribute(matter_node, 1, 291503119, 2, 20)
    await trigger_subscription_callback(hass, matter_client)

    min_state = hass.states.get(min_entity_id)
    assert min_state
    assert min_state.state == "20"

    max_state = hass.states.get(max_entity_id)
    assert max_state
    assert max_state.attributes["min"] == 21
    assert max_state.attributes["max"] == 100

    # Set maximum dimming level
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": max_entity_id, "value": 80},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.AqaraLightingCluster.Attributes.MaxBrightness,
        ),
        value=80,
    )

    # Updating DimmingRangeMax dynamically updates the maximum bound of DimmingRangeMin
    set_node_attribute(matter_node, 1, 291503119, 1, 80)
    await trigger_subscription_callback(hass, matter_client)

    max_state = hass.states.get(max_entity_id)
    assert max_state
    assert max_state.state == "80"

    min_state = hass.states.get(min_entity_id)
    assert min_state
    assert min_state.attributes["min"] == 1
    assert min_state.attributes["max"] == 79


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
async def test_aqara_led_strip_t2_initial_brightness_and_curvature(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test initial brightness and transition curvature on Aqara LED Strip T2."""
    initial_entity_id = "number.aqara_led_strip_t2_initial_brightness"
    curvature_entity_id = "number.aqara_led_strip_t2_transition_curvature"

    state = hass.states.get(initial_entity_id)
    assert state
    assert state.state == "0"

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": initial_entity_id, "value": 25},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.AqaraLightingCluster.Attributes.InitialBrightness,
        ),
        value=25,
    )
    matter_client.write_attribute.reset_mock()

    set_node_attribute(matter_node, 1, 291503119, 3, 25)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(initial_entity_id)
    assert state
    assert state.state == "25"

    state = hass.states.get(curvature_entity_id)
    assert state
    assert state.state == "1.0"

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": curvature_entity_id, "value": 2.35},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.AqaraLightingCluster.Attributes.LightingCurvePower,
        ),
        value=2.35,
    )

    set_node_attribute(matter_node, 1, 291503119, 4, 2.3499999046325684)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(curvature_entity_id)
    assert state
    assert state.state == "2.35"


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
@pytest.mark.parametrize(
    ("attributes", "expected_state", "expected_max"),
    [
        pytest.param({}, "60", 60, id="trim_zero"),
        pytest.param(
            {"1/291503119/25": {"3": 42}},
            "18",
            60,
            id="trim_nonzero",
        ),
        pytest.param(
            {"1/291503119/25": {"3": 80}},
            "1",
            60,
            id="trim_exceeds_base",
        ),
        pytest.param(
            {"1/291503119/25": None},
            "60",
            60,
            id="config_none_on_light_strip",
        ),
        pytest.param(
            {"1/291503119/25": {}},
            "60",
            60,
            id="trim_null_on_light_strip",
        ),
        pytest.param(
            {"1/291503119/16": 2, "1/291503119/25": {"3": 10}},
            "50",
            60,
            id="trim_present_on_non_light_strip",
        ),
        pytest.param(
            {
                "1/291503119/33": [{"0": i, "1": 0} for i in range(20)],
                "1/291503119/25": {"3": 5},
            },
            "15",
            20,
            id="layout_positions_priority",
        ),
        pytest.param(
            {
                "1/291503119/33": [],
                "1/291503119/17": AQARA_LED_MASK_32,
            },
            "32",
            32,
            id="enable_mask_priority_over_supported",
        ),
        pytest.param(
            {"1/291503119/17": AQARA_LED_MASK_ZERO},
            "60",
            60,
            id="supported_mask_fallback",
        ),
    ],
)
@pytest.mark.usefixtures("matter_node")
async def test_aqara_led_strip_t2_segment_count_reading(
    hass: HomeAssistant,
    expected_state: str,
    expected_max: int,
) -> None:
    """Test discovery and active segment count calculation on Aqara light strip."""
    state = hass.states.get(AQARA_SEGMENT_COUNT_ENTITY_ID)
    assert state
    assert state.state == expected_state
    assert state.attributes["min"] == 1
    assert state.attributes["max"] == expected_max
    assert state.attributes["step"] == 1


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
@pytest.mark.parametrize(
    ("attributes", "expected_config"),
    [
        pytest.param(
            {"1/291503119/25": {"0": 12, "1": 4, "2": 2, "3": 0}},
            custom_clusters.AqaraLightingCluster.Structs.AqaraInstallationConfigurationStruct(
                eavesWhiteLightCount=12,
                eavesBlueLightCount=4,
                stringLightLengthSelection=2,
                lightStripTrimSegmentCount=42,
            ),
            id="preserve_other_fields",
        ),
        pytest.param(
            {"1/291503119/25": None},
            custom_clusters.AqaraLightingCluster.Structs.AqaraInstallationConfigurationStruct(
                lightStripTrimSegmentCount=42,
            ),
            id="config_none",
        ),
    ],
)
async def test_aqara_led_strip_t2_segment_count_write(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    expected_config: custom_clusters.AqaraLightingCluster.Structs.AqaraInstallationConfigurationStruct,
) -> None:
    """Test writing active segment count sets trim count and preserves other fields."""
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": AQARA_SEGMENT_COUNT_ENTITY_ID, "value": 18},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.AqaraLightingCluster.Attributes.InstallationConfiguration,
        ),
        value=expected_config,
    )


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
async def test_aqara_led_strip_t2_segment_count_updates(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test runtime updates to InstallationConfiguration and LED grid masks."""
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=291503119,
        attribute_id=25,
        value={"3": 42},
    )
    state = hass.states.get(AQARA_SEGMENT_COUNT_ENTITY_ID)
    assert state
    assert state.state == "18"

    # Shrinking the enabled mask dynamically updates max and clamps active count
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=291503119,
        attribute_id=17,
        value=AQARA_LED_MASK_32,
    )
    state = hass.states.get(AQARA_SEGMENT_COUNT_ENTITY_ID)
    assert state
    assert state.attributes["max"] == 32
    assert state.state == "1"

    # Clearing all segment masks makes the entity unavailable and skips writes
    set_node_attribute(matter_node, 1, 291503119, 17, AQARA_LED_MASK_ZERO)
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=291503119,
        attribute_id=18,
        value=AQARA_LED_MASK_ZERO,
    )
    state = hass.states.get(AQARA_SEGMENT_COUNT_ENTITY_ID)
    assert state
    assert state.state == STATE_UNAVAILABLE

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": AQARA_SEGMENT_COUNT_ENTITY_ID, "value": 1},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 0

    # Restoring a non-zero mask makes the entity available again
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=291503119,
        attribute_id=17,
        value=AQARA_LED_MASK_32,
    )
    state = hass.states.get(AQARA_SEGMENT_COUNT_ENTITY_ID)
    assert state
    assert state.state == "1"
    assert state.attributes["max"] == 32


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
@pytest.mark.parametrize(
    ("target_value", "expected_trim"),
    [
        pytest.param(1, 59, id="min_bound"),
        pytest.param(60, 0, id="max_bound"),
        pytest.param(18.4, 42, id="round_down"),
        pytest.param(18.6, 41, id="round_up"),
    ],
)
async def test_aqara_led_strip_t2_segment_count_rounding_and_bounds(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    target_value: float,
    expected_trim: int,
) -> None:
    """Test number.set_value rounds fractional values and handles min/max bounds."""
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": AQARA_SEGMENT_COUNT_ENTITY_ID, "value": target_value},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.AqaraLightingCluster.Attributes.InstallationConfiguration,
        ),
        value=custom_clusters.AqaraLightingCluster.Structs.AqaraInstallationConfigurationStruct(
            lightStripTrimSegmentCount=expected_trim,
        ),
    )


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
@pytest.mark.parametrize(
    "target_value",
    [
        pytest.param(0, id="below_min"),
        pytest.param(61, id="above_max"),
    ],
)
@pytest.mark.usefixtures("matter_node")
async def test_aqara_led_strip_t2_segment_count_out_of_range(
    hass: HomeAssistant,
    matter_client: MagicMock,
    target_value: float,
) -> None:
    """Test number.set_value rejects values outside 1..base_segment_count."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": AQARA_SEGMENT_COUNT_ENTITY_ID, "value": target_value},
            blocking=True,
        )

    assert matter_client.write_attribute.call_count == 0


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param(
            {"1/291503119/16": 2, "1/291503119/25": {"0": 10}},
            id="non_light_strip_without_trim_field",
        ),
        pytest.param(
            {"1/291503119/16": 2, "1/291503119/25": None},
            id="non_light_strip_with_null_config",
        ),
        pytest.param(
            {
                "1/291503119/17": AQARA_LED_MASK_ZERO,
                "1/291503119/18": AQARA_LED_MASK_ZERO,
            },
            id="zero_base_segment_count",
        ),
    ],
)
@pytest.mark.usefixtures("matter_node")
async def test_aqara_led_strip_segment_count_not_discovered(
    hass: HomeAssistant,
) -> None:
    """Test segment count entity is not created for ineligible Aqara lighting endpoints."""
    assert hass.states.get(AQARA_SEGMENT_COUNT_ENTITY_ID) is None


@pytest.mark.parametrize("node_fixture", ["aqara_presence_fp400"])
async def test_aqara_presence_fp400(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test mounting height number entity on Aqara Spatial Multi-Sensor FP400."""
    entity_id = "number.aqara_spatial_multi_sensor_fp400_mounting_height"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "2200"
    assert state.attributes["min"] == 1500
    assert state.attributes["max"] == 4000

    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": entity_id,
            "value": 2500,
        },
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.InstallHeightSetting,
        ),
        value=2500,
    )

    set_node_attribute(matter_node, 1, 291503114, 4, 2500)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "2500"

    set_node_attribute(matter_node, 1, 291503114, 5, 1800)
    await trigger_subscription_callback(
        hass,
        matter_client,
        node_id=matter_node.node_id,
        attribute_path="1/291503114/5",
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["min"] == 1800

    set_node_attribute(matter_node, 1, 291503114, 6, 3500)
    await trigger_subscription_callback(
        hass,
        matter_client,
        node_id=matter_node.node_id,
        attribute_path="1/291503114/6",
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["max"] == 3500


@pytest.mark.parametrize("node_fixture", ["zimi_smarter_switch_6_gang"])
@pytest.mark.parametrize(
    (
        "entity_id",
        "endpoint_id",
        "attribute",
        "initial_value",
        "new_value",
    ),
    [
        pytest.param(
            "number.smsw6_led_brightness_min",
            0,
            custom_clusters.ZimiSenoaCluster.Attributes.MinBrightness,
            "30",
            20,
            id="led_brightness_min",
        ),
        pytest.param(
            "number.smsw6_led_brightness_idle",
            0,
            custom_clusters.ZimiSenoaCluster.Attributes.ProxIdleBrightness,
            "0",
            5,
            id="led_brightness_idle",
        ),
        pytest.param(
            "number.smsw6_all_buttons_led_off_white_tone",
            0,
            custom_clusters.ZimiSenoaCluster.Attributes.OffSoftTone,
            "3",
            43,
            id="all_buttons_led_off_white_tone",
        ),
        pytest.param(
            "number.smsw6_top_left_auto_off_time",
            1,
            custom_clusters.ZimiSwitchCluster.Attributes.AutoOffTimeSecond,
            "30",
            600,
            id="auto_off_time",
        ),
    ],
)
async def test_zimi_numbers(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    endpoint_id: int,
    attribute: type[ClusterAttributeDescriptor],
    initial_value: str,
    new_value: int,
) -> None:
    """Test number entities on the Zimi Smarter Switch."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == initial_value

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id, "value": new_value},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=endpoint_id,
            attribute=attribute,
        ),
        value=new_value,
    )

    set_node_attribute(
        matter_node,
        endpoint_id,
        attribute.cluster_id,
        attribute.attribute_id,
        new_value,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == str(new_value)


@pytest.mark.parametrize("node_fixture", ["zimi_smarter_switch_6_gang"])
async def test_zimi_led_brightness_range(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the Zimi LED brightness minimum can't exceed the maximum."""
    state = hass.states.get("number.smsw6_led_brightness_min")
    assert state
    assert state.attributes["max"] == 100
    state = hass.states.get("number.smsw6_led_brightness_max")
    assert state
    assert state.attributes["min"] == 30

    set_node_attribute(matter_node, 0, 354614272, 19, 60)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("number.smsw6_led_brightness_min")
    assert state
    assert state.attributes["max"] == 60


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
async def test_evse_user_max_charge_current(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the EVSE user maximum charge current number entity."""
    entity_id = "number.evse_user_max_charge_current"

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "32.0"

    # the range follows MinimumChargeCurrent and CircuitCapacity
    set_node_attribute(matter_node, 1, 153, 6, 6000)
    set_node_attribute(matter_node, 1, 153, 5, 16000)
    set_node_attribute(matter_node, 1, 153, 9, 16000)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "16.0"
    assert state.attributes["min"] == 6.0
    assert state.attributes["max"] == 16.0

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id, "value": 10.5},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.EnergyEvse.Attributes.UserMaximumChargeCurrent,
        ),
        value=10500,
    )

    # a circuit capacity below the minimum caps the minimum
    set_node_attribute(matter_node, 1, 153, 5, 0)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["min"] == 0.0
    assert state.attributes["max"] == 0.0
