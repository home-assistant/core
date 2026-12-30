"""Test Matter sensors."""

from typing import Any
from unittest.mock import MagicMock

from chip.clusters import Objects as clusters
from chip.clusters.ClusterObjects import ClusterAttributeDescriptor
from freezegun.api import FrozenDateTimeFactory
from matter_server.client.models.node import MatterNode
from matter_server.common.custom_clusters import IkeaValveCalibrationCluster
import pytest
from pytest_homeassistant.common import (
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache_with_extra_data,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.matter.sensor import AIR_QUALITY_MAP
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorEntityStateAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    Platform,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.util import dt as dt_util

from .common import (
    EVSE_V2X_ATTRIBUTES,
    set_node_attribute,
    setup_integration_with_node_fixture,
    snapshot_matter_entities,
    trigger_subscription_callback,
)


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.SENSOR


@pytest.mark.timeout(30)  # sets up every node fixture and snapshots all sensors
@pytest.mark.freeze_time("2025-01-01T14:00:00+00:00")
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "matter_devices")
async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test sensors."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.SENSOR)


@pytest.mark.parametrize("node_fixture", ["mock_flow_sensor"])
async def test_sensor_null_value(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test flow sensor."""
    state = hass.states.get("sensor.mock_flow_sensor_flow")
    assert state
    assert state.state == "0.0"

    set_node_attribute(matter_node, 1, 1028, 0, None)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_flow_sensor_flow")
    assert state
    assert state.state == "unknown"


@pytest.mark.parametrize("node_fixture", ["mock_flow_sensor"])
@pytest.mark.parametrize("attributes", [{"1/1028/0": None}])
async def test_flow_sensor_discovered_with_null_value_at_startup(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test flow sensor is still discovered when its value is null at startup.

    This test helps prevent regressions if allow_none_value=True is removed
    from the FlowSensor discovery schema.
    """
    state = hass.states.get("sensor.mock_flow_sensor_flow")
    assert state
    assert state.state == "unknown"

    set_node_attribute(matter_node, 1, 1028, 0, 20)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_flow_sensor_flow")
    assert state
    assert state.state == "2.0"


@pytest.mark.parametrize("node_fixture", ["mock_battery_storage"])
@pytest.mark.parametrize("attributes", [{"1/47/13": None, "1/47/27": None}])
async def test_battery_time_sensors_discovered_with_null_value_at_startup(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test battery time sensors are still discovered when their value is null at startup.

    BatTimeRemaining and BatTimeToFullCharge are nullable per the Matter spec
    (e.g. BatTimeToFullCharge is null while the battery is fully charged). This
    test helps prevent regressions if allow_none_value=True is removed from
    their discovery schemas.
    """
    remaining_state = hass.states.get("sensor.mock_battery_storage_time_remaining")
    assert remaining_state
    assert remaining_state.state == "unknown"

    full_charge_state = hass.states.get(
        "sensor.mock_battery_storage_time_to_full_charge"
    )
    assert full_charge_state
    assert full_charge_state.state == "unknown"

    set_node_attribute(matter_node, 1, 47, 13, 7200)
    set_node_attribute(matter_node, 1, 47, 27, 1800)
    await trigger_subscription_callback(hass, matter_client)

    remaining_state = hass.states.get("sensor.mock_battery_storage_time_remaining")
    assert remaining_state
    assert remaining_state.state == "120.0"

    full_charge_state = hass.states.get(
        "sensor.mock_battery_storage_time_to_full_charge"
    )
    assert full_charge_state
    assert full_charge_state.state == "30.0"


@pytest.mark.parametrize("node_fixture", ["mock_flow_sensor"])
async def test_flow_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test flow sensor."""
    state = hass.states.get("sensor.mock_flow_sensor_flow")
    assert state
    assert state.state == "0.0"

    set_node_attribute(matter_node, 1, 1028, 0, 20)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_flow_sensor_flow")
    assert state
    assert state.state == "2.0"


@pytest.mark.parametrize("node_fixture", ["mock_humidity_sensor"])
async def test_humidity_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test humidity sensor."""
    state = hass.states.get("sensor.mock_humidity_sensor_humidity")
    assert state
    assert state.state == "0.0"

    set_node_attribute(matter_node, 1, 1029, 0, 4000)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_humidity_sensor_humidity")
    assert state
    assert state.state == "40.0"


@pytest.mark.parametrize("node_fixture", ["mock_soil_sensor"])
async def test_soil_moisture_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test soil moisture sensor."""
    state = hass.states.get("sensor.mock_soil_sensor_moisture")
    assert state
    assert state.state == "50"

    set_node_attribute(matter_node, 1, 1072, 1, 75)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_soil_sensor_moisture")
    assert state
    assert state.state == "75"


@pytest.mark.parametrize("node_fixture", ["mock_light_sensor"])
async def test_light_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test light sensor."""
    state = hass.states.get("sensor.mock_light_sensor_illuminance")
    assert state
    assert state.state == "1.3"

    set_node_attribute(matter_node, 1, 1024, 0, 3000)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_light_sensor_illuminance")
    assert state
    assert state.state == "2.0"


@pytest.mark.parametrize("node_fixture", ["mock_temperature_sensor"])
async def test_temperature_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test temperature sensor."""
    state = hass.states.get("sensor.mock_temperature_sensor_temperature")
    assert state
    assert state.state == "21.0"

    set_node_attribute(matter_node, 1, 1026, 0, 2500)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_temperature_sensor_temperature")
    assert state
    assert state.state == "25.0"


@pytest.mark.parametrize("node_fixture", ["eve_contact_sensor"])
async def test_battery_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test battery sensor."""
    entity_id = "sensor.eve_door_battery"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "100"

    set_node_attribute(matter_node, 1, 47, 12, 100)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "50"

    entry = entity_registry.async_get(entity_id)

    assert entry
    assert entry.entity_category == EntityCategory.DIAGNOSTIC


@pytest.mark.parametrize("node_fixture", ["eve_contact_sensor"])
async def test_battery_sensor_voltage(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test battery voltage sensor."""
    entity_id = "sensor.eve_door_battery_voltage"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "3.558"

    set_node_attribute(matter_node, 1, 47, 11, 4234)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "4.234"

    entry = entity_registry.async_get(entity_id)

    assert entry
    assert entry.entity_category == EntityCategory.DIAGNOSTIC


@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
async def test_battery_sensor_description(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test battery replacement description sensor."""
    state = hass.states.get("sensor.smoke_sensor_battery_type")
    assert state
    assert state.state == "CR123A"

    set_node_attribute(matter_node, 1, 47, 19, "CR2032")
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.smoke_sensor_battery_type")
    assert state
    assert state.state == "CR2032"

    # case with a empty string to check if the attribute is indeed ignored
    set_node_attribute(matter_node, 1, 47, 19, "")
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.smoke_sensor_battery_type") is None


@pytest.mark.parametrize("node_fixture", ["eve_thermo_v4"])
async def test_eve_thermo_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Eve Thermo."""
    # Valve position
    state = hass.states.get("sensor.eve_thermo_20ebp1701_valve_position")
    assert state
    assert state.state == "10"

    set_node_attribute(matter_node, 1, 319486977, 319422488, 0)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.eve_thermo_20ebp1701_valve_position")
    assert state
    assert state.state == "0"

    # LocalTemperature
    state = hass.states.get("sensor.eve_thermo_20ebp1701_temperature")
    assert state
    assert state.state == "21.0"

    set_node_attribute(matter_node, 1, 513, 0, 1800)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.eve_thermo_20ebp1701_temperature")
    assert state
    assert state.state == "18.0"


@pytest.mark.parametrize("node_fixture", ["longan_link_thermostat"])
async def test_thermostat_outdoor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test OutdoorTemperature."""
    # OutdoorTemperature
    state = hass.states.get("sensor.longan_link_hvac_outdoor_temperature")
    assert state
    assert state.state == "12.5"

    set_node_attribute(matter_node, 1, 513, 1, -550)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.longan_link_hvac_outdoor_temperature")
    assert state
    assert state.state == "-5.5"


@pytest.mark.parametrize("node_fixture", ["mock_pressure_sensor"])
async def test_pressure_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test pressure sensor."""
    state = hass.states.get("sensor.mock_pressure_sensor_pressure")
    assert state
    assert state.state == "0.0"

    set_node_attribute(matter_node, 1, 1027, 0, 1010)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_pressure_sensor_pressure")
    assert state
    assert state.state == "101.0"


@pytest.mark.parametrize("node_fixture", ["eve_weather_sensor"])
async def test_eve_weather_sensor_custom_cluster(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test weather sensor created from (Eve) custom cluster."""
    # pressure sensor on Eve custom cluster
    state = hass.states.get("sensor.eve_weather_pressure")
    assert state
    assert state.state == "1008.5"

    set_node_attribute(matter_node, 1, 319486977, 319422484, 800)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("sensor.eve_weather_pressure")
    assert state
    assert state.state == "800.0"


def test_air_quality_map_complete() -> None:
    """Test every Matter air quality value is mapped."""
    assert set(AIR_QUALITY_MAP) == set(clusters.AirQuality.Enums.AirQualityEnum)


@pytest.mark.parametrize("node_fixture", ["air_quality_sensor"])
async def test_air_quality_out_of_range(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test an out of spec AirQuality value reports unknown."""
    set_node_attribute(matter_node, 1, 91, 0, 1)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_air_quality")
    assert state
    assert state.state == "good"

    set_node_attribute(matter_node, 1, 91, 0, 255)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_air_quality")
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("node_fixture", ["air_quality_sensor"])
@pytest.mark.parametrize("attributes", [{"1/1070/8": 1}])
async def test_air_quality_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test air quality sensor."""
    # Carbon Dioxide
    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_carbon_dioxide")
    assert state
    assert state.state == "678.0"
    assert state.attributes["unit_of_measurement"] == "ppm"

    set_node_attribute(matter_node, 1, 1037, 0, 789)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_carbon_dioxide")
    assert state
    assert state.state == "789.0"

    # TVOC
    state = hass.states.get(
        "sensor.lightfi_aq1_air_quality_sensor_volatile_organic_compounds_parts"
    )
    assert state
    assert state.state == "189.0"
    assert state.attributes["unit_of_measurement"] == "ppb"

    # Nitrogen Dioxide
    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_nitrogen_dioxide")
    assert state
    assert state.state == "0.0"
    assert state.attributes["device_class"] == "nitrogen_dioxide"
    assert state.attributes["unit_of_measurement"] == "ppm"

    set_node_attribute(matter_node, 1, 1043, 0, 12.5)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_nitrogen_dioxide")
    assert state
    assert state.state == "12.5"

    # PM1
    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_pm1")
    assert state
    assert state.state == "3.0"
    assert state.attributes["unit_of_measurement"] == "μg/m³"

    set_node_attribute(matter_node, 1, 1068, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_pm1")
    assert state
    assert state.state == "50.0"

    # PM2.5
    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_pm2_5")
    assert state
    assert state.state == "3.0"

    set_node_attribute(matter_node, 1, 1066, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_pm2_5")
    assert state
    assert state.state == "50.0"

    # PM10
    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_pm10")
    assert state
    assert state.state == "3.0"

    set_node_attribute(matter_node, 1, 1069, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_pm10")
    assert state
    assert state.state == "50.0"

    # Radon
    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_radon_concentration")
    assert state
    assert state.state == "60.0"
    assert state.attributes["unit_of_measurement"] == "Bq/m³"

    set_node_attribute(matter_node, 1, 1071, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_radon_concentration")
    assert state
    assert state.state == "50.0"


@pytest.mark.parametrize("node_fixture", ["mock_air_purifier"])
async def test_tvoc_level_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test TVOC level sensor (LevelIndication feature)."""
    # TVOC Level - initial state is low (attribute 10 = 1 in fixture)
    state = hass.states.get("sensor.mock_air_purifier_tvoc_level")
    assert state
    assert state.state == "low"
    assert state.attributes["device_class"] == "enum"
    assert state.attributes["options"] == ["low", "medium", "high", "critical"]

    # Test changing to medium level (2)
    set_node_attribute(matter_node, 2, 1070, 10, 2)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_air_purifier_tvoc_level")
    assert state
    assert state.state == "medium"

    # Test changing to high level (3)
    set_node_attribute(matter_node, 2, 1070, 10, 3)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_air_purifier_tvoc_level")
    assert state
    assert state.state == "high"

    # Test changing to critical level (4)
    set_node_attribute(matter_node, 2, 1070, 10, 4)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_air_purifier_tvoc_level")
    assert state
    assert state.state == "critical"

    # Test changing to unknown level (0)
    set_node_attribute(matter_node, 2, 1070, 10, 0)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_air_purifier_tvoc_level")
    assert state
    assert state.state == "unknown"


@pytest.mark.parametrize("node_fixture", ["mock_air_purifier"])
@pytest.mark.usefixtures("matter_node")
async def test_tvoc_concentration_sensor_ugm3(hass: HomeAssistant) -> None:
    """Test TVOC concentration sensor with µg/m³ unit and matching device class."""
    state = hass.states.get("sensor.mock_air_purifier_volatile_organic_compounds")
    assert state
    assert state.state == "2.0"
    assert state.attributes["device_class"] == "volatile_organic_compounds"
    assert state.attributes["unit_of_measurement"] == "μg/m³"


@pytest.mark.parametrize("node_fixture", ["air_quality_sensor"])
@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param({"1/1037/8": 1}, id="unit_rejected_by_device_class"),
        pytest.param({"1/1037/8": 2}, id="unit_without_ha_equivalent"),
    ],
)
@pytest.mark.usefixtures("matter_node")
async def test_concentration_sensor_unit_fallback(hass: HomeAssistant) -> None:
    """Test the statically defined unit is kept for unusable MeasurementUnits."""
    state = hass.states.get("sensor.lightfi_aq1_air_quality_sensor_carbon_dioxide")
    assert state
    assert state.attributes["device_class"] == "carbon_dioxide"
    assert state.attributes["unit_of_measurement"] == "ppm"


@pytest.mark.parametrize("node_fixture", ["silabs_dishwasher"])
async def test_operational_state_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Operational State sensor, using a dishwasher fixture."""
    # OperationalState Cluster / OperationalState attribute (1/96/4)
    state = hass.states.get("sensor.dishwasher_operational_state")
    assert state
    assert state.state == "stopped"
    assert state.attributes["options"] == [
        "stopped",
        "running",
        "paused",
        "error",
        "extra_state",
    ]

    set_node_attribute(matter_node, 1, 96, 4, 8)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.dishwasher_operational_state")
    assert state
    assert state.state == "extra_state"


@pytest.mark.parametrize("node_fixture", ["silabs_dishwasher"])
async def test_operational_error_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Operational Error sensor, using a dishwasher fixture."""
    # OperationalState Cluster / OperationalError attribute (1/96/5)
    state = hass.states.get("sensor.dishwasher_operational_error")
    assert state
    assert state.state == "no_error"
    assert state.attributes["options"] == [
        "no_error",
        "unable_to_start_or_resume",
        "unable_to_complete_operation",
        "command_invalid_in_state",
    ]
    set_node_attribute(matter_node, 1, 96, 5, {0: 1})
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.dishwasher_operational_error")
    assert state
    assert state.state == "unable_to_start_or_resume"


@pytest.mark.parametrize("node_fixture", ["yandex_smart_socket"])
async def test_draft_electrical_measurement_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Draft Electrical Measurement sensors with Yandex Smart Socket."""
    state = hass.states.get("sensor.yndx_00540_power")
    assert state
    assert state.state == "70.0"

    # AcPowerDivisor
    set_node_attribute(matter_node, 1, 2820, 1541, 0)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.yndx_00540_power")
    assert state
    assert state.state == "unknown"

    # ActivePower
    set_node_attribute(matter_node, 1, 2820, 1291, None)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.yndx_00540_power")
    assert state
    assert state.state == "unknown"


@pytest.mark.freeze_time("2025-01-01T14:00:00+00:00")
@pytest.mark.parametrize("node_fixture", ["mock_microwave_oven"])
async def test_countdown_time_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test CountdownTime sensor."""
    # OperationalState Cluster / CountdownTime (1/96/2)
    state = hass.states.get("sensor.mock_microwave_oven_estimated_end_time")
    assert state
    # 1/96/2 = 30 seconds, so 30 s should be added to the current time.
    assert state.state == "2025-01-01T14:00:30+00:00"


@pytest.mark.parametrize("node_fixture", ["silabs_laundrywasher"])
async def test_list_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Matter List sensor."""
    # OperationalState Cluster / CurrentPhase attribute (1/96/1)
    state = hass.states.get("sensor.laundrywasher_current_phase")
    assert state
    assert state.state == "pre-soak"

    set_node_attribute(matter_node, 1, 96, 1, 1)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.laundrywasher_current_phase")
    assert state
    assert state.state == "rinse"


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
@pytest.mark.parametrize("attributes", [EVSE_V2X_ATTRIBUTES])
async def test_evse_v2x_sensors(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test EVSE sensors with the V2X feature."""
    state = hass.states.get("sensor.evse_max_discharge_current")
    assert state
    assert state.state == "0.0"

    state = hass.states.get("sensor.evse_session_energy_discharged")
    assert state
    assert state.state == "1.5"

    set_node_attribute(matter_node, 1, 153, 8, 16000)
    set_node_attribute(matter_node, 1, 153, 67, None)
    await trigger_subscription_callback(hass, matter_client)

    assert hass.states.get("sensor.evse_max_discharge_current").state == "16.0"
    assert hass.states.get("sensor.evse_session_energy_discharged").state == "unknown"


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
@pytest.mark.parametrize("attributes", [{**EVSE_V2X_ATTRIBUTES, "1/153/67": None}])
@pytest.mark.usefixtures("matter_node")
async def test_evse_session_energy_discharged_null_at_startup(
    hass: HomeAssistant,
) -> None:
    """Test the session energy discharged sensor is created when null at startup."""
    state = hass.states.get("sensor.evse_session_energy_discharged")
    assert state
    assert state.state == "unknown"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
async def test_evse_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test evse sensors."""
    # EnergyEvseFaultState
    state = hass.states.get("sensor.evse_fault_state")
    assert state
    assert state.state == "no_error"

    set_node_attribute(matter_node, 1, 153, 2, 4)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.evse_fault_state")
    assert state
    assert state.state == "over_current"

    # EnergyEvseCircuitCapacity
    state = hass.states.get("sensor.evse_circuit_capacity")
    assert state
    assert state.state == "32.0"

    set_node_attribute(matter_node, 1, 153, 5, 63000)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.evse_circuit_capacity")
    assert state
    assert state.state == "63.0"

    # EnergyEvseMinimumChargeCurrent
    state = hass.states.get("sensor.evse_min_charge_current")
    assert state
    assert state.state == "2.0"

    set_node_attribute(matter_node, 1, 153, 6, 5000)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.evse_min_charge_current")
    assert state
    assert state.state == "5.0"

    # EnergyEvseMaximumChargeCurrent
    state = hass.states.get("sensor.evse_max_charge_current")
    assert state
    assert state.state == "30.0"

    set_node_attribute(matter_node, 1, 153, 7, 20000)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.evse_max_charge_current")
    assert state
    assert state.state == "20.0"

    # EnergyEvseUserMaximumChargeCurrent
    state = hass.states.get("sensor.evse_user_max_charge_current")
    assert state
    assert state.state == "32.0"

    set_node_attribute(matter_node, 1, 153, 9, 63000)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.evse_user_max_charge_current")
    assert state
    assert state.state == "63.0"

    # EnergyEvseSessionDuration
    state = hass.states.get("sensor.evse_session_duration")
    assert state
    assert state.state == "0.0"

    set_node_attribute(matter_node, 1, 153, 65, 5400)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.evse_session_duration")
    assert state
    assert state.state == "90.0"

    set_node_attribute(matter_node, 1, 153, 65, None)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.evse_session_duration")
    assert state
    assert state.state == STATE_UNKNOWN

    # EnergyEvseSessionEnergyCharged
    state = hass.states.get("sensor.evse_session_energy_charged")
    assert state
    assert state.state == "0.0"

    set_node_attribute(matter_node, 1, 153, 66, 12345000)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.evse_session_energy_charged")
    assert state
    assert state.state == "12.345"

    set_node_attribute(matter_node, 1, 153, 66, None)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.evse_session_energy_charged")
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("node_fixture", ["silabs_water_heater"])
async def test_water_heater(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test water heater sensor."""
    # TankVolume
    state = hass.states.get("sensor.water_heater_tank_volume")
    assert state
    assert state.state == "200"

    set_node_attribute(matter_node, 2, 148, 2, 100)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.water_heater_tank_volume")
    assert state
    assert state.state == "100"

    # EstimatedHeatRequired
    state = hass.states.get("sensor.water_heater_required_heating_energy")
    assert state
    assert state.state == "4.0"

    set_node_attribute(matter_node, 2, 148, 3, 1000000)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.water_heater_required_heating_energy")
    assert state
    assert state.state == "1.0"

    # TankPercentage
    state = hass.states.get("sensor.water_heater_hot_water_level")
    assert state
    assert state.state == "40"

    set_node_attribute(matter_node, 2, 148, 4, 50)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.water_heater_hot_water_level")
    assert state
    assert state.state == "50"

    # DeviceEnergyManagement -> ESAState attribute
    state = hass.states.get("sensor.water_heater_appliance_energy_state")
    assert state
    assert state.state == "online"

    set_node_attribute(matter_node, 2, 152, 2, 0)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.water_heater_appliance_energy_state")
    assert state
    assert state.state == "offline"

    # DeviceEnergyManagement -> OptOutState attribute
    state = hass.states.get("sensor.water_heater_energy_optimization_opt_out")
    assert state
    assert state.state == "no_opt_out"

    set_node_attribute(matter_node, 2, 152, 7, 3)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.water_heater_energy_optimization_opt_out")
    assert state
    assert state.state == "opt_out"


@pytest.mark.parametrize("node_fixture", ["mock_pump"])
async def test_pump(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test pump sensors."""
    # ControlMode
    state = hass.states.get("sensor.mock_pump_control_mode")
    assert state
    assert state.state == "constant_temperature"

    set_node_attribute(matter_node, 1, 512, 33, 7)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_pump_control_mode")
    assert state
    assert state.state == "automatic"

    # Speed
    state = hass.states.get("sensor.mock_pump_rotation_speed")
    assert state
    assert state.state == "1000"

    set_node_attribute(matter_node, 1, 512, 20, 500)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_pump_rotation_speed")
    assert state
    assert state.state == "500"


@pytest.mark.parametrize("node_fixture", ["mock_vacuum_cleaner"])
async def test_vacuum_actions(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test vacuum sensors."""
    # EstimatedEndTime
    state = hass.states.get("sensor.mock_vacuum_estimated_end_time")
    assert state
    assert state.state == "2025-08-29T21:00:00+00:00"

    set_node_attribute(matter_node, 1, 336, 4, 809817200)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_vacuum_estimated_end_time")
    assert state
    assert state.state == "2025-08-29T21:13:20+00:00"


@pytest.mark.parametrize("node_fixture", ["mock_vacuum_cleaner"])
async def test_vacuum_operational_error_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test RVC Operational Error sensor, using a vacuum cleaner fixture."""
    # RvcOperationalState Cluster / OperationalError attribute (1/97/5)
    state = hass.states.get("sensor.mock_vacuum_operational_error")
    assert state
    assert state.state == "no_error"
    assert state.attributes["options"] == [
        "no_error",
        "unable_to_start_or_resume",
        "unable_to_complete_operation",
        "command_invalid_in_state",
        "failed_to_find_charging_dock",
        "stuck",
        "dust_bin_missing",
        "dust_bin_full",
        "water_tank_empty",
        "water_tank_missing",
        "water_tank_lid_open",
        "mop_cleaning_pad_missing",
        "low_battery",
        "cannot_reach_target_area",
        "dirty_water_tank_full",
        "dirty_water_tank_missing",
        "wheels_jammed",
        "brush_jammed",
        "navigation_sensor_obscured",
    ]
    # test Rvc error
    set_node_attribute(matter_node, 1, 97, 5, {0: 66})
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_vacuum_operational_error")
    assert state
    assert state.state == "dust_bin_missing"

    # test unknown errorStateID == 192 (0xC0)
    set_node_attribute(matter_node, 1, 97, 5, {0: 192})
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_vacuum_operational_error")
    assert state
    assert state.state == "unknown"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("node_fixture", ["mock_lock"])
async def test_optional_door_event_sensors_from_featuremap(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test discovery of optional door event sensors in doorlock featuremap."""
    entity_id_open = "sensor.mock_lock_door_open_events"
    entity_id_closed = "sensor.mock_lock_door_closed_events"

    # Check that the entities are created
    state = hass.states.get(entity_id_open)
    assert state
    assert state.state == "5"

    state = hass.states.get(entity_id_closed)
    assert state
    assert state.state == "3"

    # Test updating the sensor values
    set_node_attribute(matter_node, 1, 257, 4, 10)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id_open)
    assert state
    assert state.state == "10"

    set_node_attribute(matter_node, 1, 257, 5, 8)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id_closed)
    assert state
    assert state.state == "8"


@pytest.mark.parametrize("node_fixture", ["mock_valve"])
async def test_valve(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test valve AutoCloseTime sensor with Matter epoch microseconds conversion."""
    # ValveConfigurationAndControl Cluster / AutoCloseTime attribute (1/129/2)
    # Initial value is 789004800000000 microseconds = 2025-01-01 00:00:00 UTC
    state = hass.states.get("sensor.mock_valve_auto_close_time")
    assert state
    assert state.state == "2025-01-01T00:00:00+00:00"

    # Set to another timestamp: 820540800000000 microseconds
    # = 820540800 seconds since 2000-01-01 = 1767225600 Unix epoch
    # = 2026-01-01 00:00:00 UTC
    set_node_attribute(matter_node, 1, 129, 2, 820540800000000)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_valve_auto_close_time")
    assert state
    assert state.state == "2026-01-01T00:00:00+00:00"

    # Test setting to 0 (invalid/null) - should result in unknown state
    set_node_attribute(matter_node, 1, 129, 2, 0)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.mock_valve_auto_close_time")
    assert state
    assert state.state == "unknown"


@pytest.mark.parametrize("node_fixture", ["aqara_thermostat_w500"])
async def test_aqara_thermostat_w500_entity_exists_and_unknown(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Ensure the Aqara W500 entity is created and its state is unknown.

    This test helps prevent regressions if allow_none_value=True is removed.
    """
    state = hass.states.get("sensor.floor_heating_thermostat_active_current")
    assert state is not None
    assert state.state == "unknown"


@pytest.mark.parametrize("node_fixture", ["aqara_thermostat_w500_presets"])
async def test_aqara_thermostat_w500_setpoint_change_source_options(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Aqara Thermostat W500 SetpointChangeSource sensor options."""
    state = hass.states.get("sensor.floor_heating_thermostat_setpoint_change_source")
    assert state
    assert state.attributes["options"] == ["manual", "schedule", "external"]


@pytest.mark.parametrize("node_fixture", ["aqara_thermostat_w500_presets"])
@pytest.mark.parametrize(
    ("entity_id", "attribute_id", "initial_state", "updates"),
    [
        pytest.param(
            "sensor.floor_heating_thermostat_setpoint_change_source",
            48,
            "manual",
            [(1, "schedule"), (2, "external")],
            id="setpoint_change_source",
        ),
        pytest.param(
            "sensor.floor_heating_thermostat_last_setpoint_change",
            50,
            "2026-10-11T22:28:52+00:00",
            [(757382400, "2024-01-01T00:00:00+00:00"), (0, "unknown")],
            id="setpoint_change_source_timestamp",
        ),
        pytest.param(
            "sensor.floor_heating_thermostat_setpoint_change_amount",
            49,
            "-0.5",
            [(200, "2.0"), (-50, "-0.5")],
            id="setpoint_change_amount",
        ),
    ],
)
async def test_aqara_thermostat_w500_setpoint_change(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    attribute_id: int,
    initial_state: str,
    updates: list[tuple[int, str]],
) -> None:
    """Test Aqara Thermostat W500 setpoint change sensors."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == initial_state

    for value, expected_state in updates:
        set_node_attribute(matter_node, 1, 513, attribute_id, value)
        await trigger_subscription_callback(hass, matter_client)

        state = hass.states.get(entity_id)
        assert state
        assert state.state == expected_state


@pytest.mark.parametrize("node_fixture", ["aqara_thermostat_w500_presets"])
@pytest.mark.parametrize("attributes", [{"1/513/49": None}])
async def test_aqara_thermostat_w500_setpoint_change_amount_null_at_startup(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test SetpointChangeAmount sensor is discovered when its value is null at startup.

    This test helps prevent regressions if allow_none_value=True is removed
    from the ThermostatSetpointChangeAmount discovery schema.
    """
    state = hass.states.get("sensor.floor_heating_thermostat_setpoint_change_amount")
    assert state
    assert state.state == "unknown"

    set_node_attribute(matter_node, 1, 513, 49, 200)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.floor_heating_thermostat_setpoint_change_amount")
    assert state
    assert state.state == "2.0"


@pytest.mark.parametrize("node_fixture", ["ikea_liljebagge_radiator_thermostat"])
async def test_ikea_valve_calibration_status_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the IKEA ValveCalibration status sensor."""
    entity_id = "sensor.liljebagge_radiator_thermostat_calibration_status"
    cluster_id = IkeaValveCalibrationCluster.id
    attribute_id = IkeaValveCalibrationCluster.Attributes.CalibrationStatus.attribute_id

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "calibrated"

    set_node_attribute(matter_node, 1, cluster_id, attribute_id, 1)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "in_progress"

    set_node_attribute(matter_node, 1, cluster_id, attribute_id, 0)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "not_calibrated"

    # Unknown values are not mapped
    set_node_attribute(matter_node, 1, cluster_id, attribute_id, 7)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("node_fixture", ["eve_thermo_v5"])
async def test_eve_thermo_v5_setpoint_change_not_discovered(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the setpoint change sensors are not discovered when never recorded.

    The Eve Thermo v5 fixture reports SetpointChangeSourceTimestamp as 0
    (never recorded), so the sensors should not be created until the
    device actually reports a setpoint change.
    """
    assert hass.states.get("sensor.eve_thermo_20ecd1701_setpoint_change_source") is None
    assert hass.states.get("sensor.eve_thermo_20ecd1701_last_setpoint_change") is None
    assert hass.states.get("sensor.eve_thermo_20ecd1701_setpoint_change_amount") is None


@pytest.mark.parametrize("node_fixture", ["atios_knx_bridge"])
async def test_bridged_device_reachable_updates_availability(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test bridged endpoint availability follows Reachable updates."""
    entity_ids = (
        "sensor.electricity_monitor_ac_energy",
        "sensor.electricity_monitor_ac_power",
    )

    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.state != STATE_UNAVAILABLE

    set_node_attribute(matter_node, 29, 57, 17, False)
    await trigger_subscription_callback(hass, matter_client)

    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.state == STATE_UNAVAILABLE

    set_node_attribute(matter_node, 29, 57, 17, True)
    await trigger_subscription_callback(hass, matter_client)

    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("node_fixture", ["device_diagnostics"])
async def test_wifi_rssi_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test WiFiNetworkDiagnostics RSSI sensor."""
    # RSSI = -56
    state = hass.states.get("sensor.m5stamp_lighting_app_wi_fi_rssi")
    assert state
    assert state.state == "-56"

    set_node_attribute(
        matter_node,
        0,
        clusters.WiFiNetworkDiagnostics.id,
        clusters.WiFiNetworkDiagnostics.Attributes.Rssi.attribute_id,
        -72,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.m5stamp_lighting_app_wi_fi_rssi")
    assert state
    assert state.state == "-72"

    entry = entity_registry.async_get("sensor.m5stamp_lighting_app_wi_fi_rssi")
    assert entry
    assert entry.entity_category == EntityCategory.DIAGNOSTIC


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("entity_id", "attribute", "initial_state", "updated_value", "updated_state"),
    [
        (
            "sensor.multi_state_sensor_p100_thread_channel",
            clusters.ThreadNetworkDiagnostics.Attributes.Channel,
            "25",
            20,
            "20",
        ),
        (
            "sensor.multi_state_sensor_p100_thread_network_name",
            clusters.ThreadNetworkDiagnostics.Attributes.NetworkName,
            "MyHome1895415629",
            "OtherNet",
            "OtherNet",
        ),
    ],
)
@pytest.mark.parametrize("node_fixture", ["aqara_multi_state_p100"])
async def test_thread_diagnostic_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    attribute: ClusterAttributeDescriptor,
    initial_state: str,
    updated_value: int | str,
    updated_state: str,
) -> None:
    """Test ThreadNetworkDiagnostics Channel and NetworkName sensors."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == initial_state

    set_node_attribute(
        matter_node, 0, attribute.cluster_id, attribute.attribute_id, updated_value
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == updated_state

    entry = entity_registry.async_get(entity_id)
    assert entry
    assert entry.entity_category == EntityCategory.DIAGNOSTIC


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("routing_role_value", "expected_state"),
    [
        (0, "unspecified"),
        (1, "unassigned"),
        (2, "sleepy_end_device"),
        (3, "end_device"),
        (4, "reed"),
        (5, "router"),
        (6, "leader"),
    ],
)
@pytest.mark.parametrize("node_fixture", ["aqara_multi_state_p100"])
async def test_thread_routing_role_enum_mapping(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
    routing_role_value: int,
    expected_state: str,
) -> None:
    """Test ThreadNetworkDiagnostics RoutingRole enum maps every value to a translatable state."""
    entity_id = "sensor.multi_state_sensor_p100_thread_routing_role"

    set_node_attribute(
        matter_node,
        0,
        clusters.ThreadNetworkDiagnostics.id,
        clusters.ThreadNetworkDiagnostics.Attributes.RoutingRole.attribute_id,
        routing_role_value,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state

    entry = entity_registry.async_get(entity_id)
    assert entry
    assert entry.entity_category == EntityCategory.DIAGNOSTIC
    assert entry.capabilities is not None
    assert expected_state in entry.capabilities["options"]


@pytest.mark.freeze_time("2025-01-01T14:00:00+00:00")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("node_fixture", ["device_diagnostics"])
async def test_general_diagnostics_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test GeneralDiagnostics cluster sensors."""
    # RebootCount (cluster 51, attr 1) = 3
    state = hass.states.get("sensor.m5stamp_lighting_app_reboot_count")
    assert state
    assert state.state == "3"

    set_node_attribute(matter_node, 0, 51, 1, 5)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.m5stamp_lighting_app_reboot_count")
    assert state
    assert state.state == "5"

    entry = entity_registry.async_get("sensor.m5stamp_lighting_app_reboot_count")
    assert entry
    assert entry.entity_category == EntityCategory.DIAGNOSTIC

    # UpTime (cluster 51, attr 2) = 213 seconds → boot at now - 213s
    state = hass.states.get("sensor.m5stamp_lighting_app_uptime")
    assert state
    assert state.state == "2025-01-01T13:56:27+00:00"

    set_node_attribute(matter_node, 0, 51, 2, 3600)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.m5stamp_lighting_app_uptime")
    assert state
    assert state.state == "2025-01-01T13:00:00+00:00"

    # BootReason (cluster 51, attr 4) = 1 (PowerOnReboot)
    state = hass.states.get("sensor.m5stamp_lighting_app_boot_reason")
    assert state
    assert state.state == "power_on_reboot"

    set_node_attribute(matter_node, 0, 51, 4, 6)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("sensor.m5stamp_lighting_app_boot_reason")
    assert state
    assert state.state == "software_reset"

    entry = entity_registry.async_get("sensor.m5stamp_lighting_app_boot_reason")
    assert entry
    assert entry.entity_category == EntityCategory.DIAGNOSTIC


@pytest.mark.parametrize("node_fixture", ["device_diagnostics"])
async def test_general_diagnostics_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test GeneralDiagnostics sensors are disabled by default."""
    for entity_id in (
        "sensor.m5stamp_lighting_app_reboot_count",
        "sensor.m5stamp_lighting_app_uptime",
        "sensor.m5stamp_lighting_app_boot_reason",
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry, f"Expected {entity_id} to be registered"
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.parametrize("node_fixture", ["mock_thermostat_with_suggestions"])
@pytest.mark.parametrize("attributes", [{"1/513/85": None, "1/513/86": None}])
async def test_thermostat_suggestion_sensors_without_suggestion_at_setup(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the suggestion sensors exist before the first suggestion is received."""
    entity_ids = [
        "sensor.mock_thermostat_with_suggestions_suggestion_effective",
        "sensor.mock_thermostat_with_suggestions_suggestion_expires",
        "sensor.mock_thermostat_with_suggestions_suggestion_status",
    ]
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.state == STATE_UNKNOWN

    set_node_attribute(
        matter_node, 1, 513, 85, {"0": 7, "1": "AQ==", "2": 789004800, "3": 789008400}
    )
    set_node_attribute(matter_node, 1, 513, 86, 1)
    await trigger_subscription_callback(hass, matter_client)

    assert [hass.states.get(entity_id).state for entity_id in entity_ids] == [
        "2025-01-01T00:00:00+00:00",
        "2025-01-01T01:00:00+00:00",
        "demand_response_event",
    ]


@pytest.mark.parametrize("node_fixture", ["mock_thermostat_with_suggestions"])
@pytest.mark.parametrize("attributes", [{"1/29/0": [{"0": 114, "1": 2}]}])
@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize("key", ["effective", "expires", "status"])
async def test_thermostat_suggestion_sensors_room_air_conditioner(
    hass: HomeAssistant, key: str
) -> None:
    """Test the suggestion sensors are created for a room air conditioner."""
    assert hass.states.get(f"sensor.mock_thermostat_with_suggestions_suggestion_{key}")


@pytest.mark.parametrize("node_fixture", ["mock_thermostat_with_suggestions"])
@pytest.mark.parametrize(
    ("attributes", "expected_state"),
    [
        pytest.param({"1/513/86": None}, "following", id="following"),
        pytest.param(
            {"1/513/85": None, "1/513/86": None}, STATE_UNKNOWN, id="no_suggestion"
        ),
        pytest.param({"1/513/86": 0}, "other", id="reason_outside_bitmap"),
        pytest.param({"1/513/86": 1 << 8}, "other", id="undefined_bit"),
        pytest.param({"1/513/86": 1}, "demand_response_event", id="demand_response"),
        pytest.param({"1/513/86": 2}, "ongoing_hold", id="ongoing_hold"),
        pytest.param({"1/513/86": 4}, "schedule", id="schedule"),
        pytest.param({"1/513/86": 8}, "occupancy", id="occupancy"),
        pytest.param({"1/513/86": 16}, "vacation_mode", id="vacation_mode"),
        pytest.param({"1/513/86": 32}, "time_of_use_cost_savings", id="time_of_use"),
        pytest.param(
            {"1/513/86": 64}, "pre_cooling_or_pre_heating", id="pre_conditioning"
        ),
        pytest.param(
            {"1/513/85": None, "1/513/86": 128},
            "conflicting_suggestions",
            id="conflicting_suggestions",
        ),
        pytest.param({"1/513/86": 3}, "multiple", id="multiple_reasons"),
    ],
)
@pytest.mark.usefixtures("matter_node")
async def test_thermostat_suggestion_status_sensor(
    hass: HomeAssistant, expected_state: str
) -> None:
    """Test the suggestion status sensor."""
    state = hass.states.get("sensor.mock_thermostat_with_suggestions_suggestion_status")
    assert state
    assert state.state == expected_state


@pytest.mark.parametrize("node_fixture", ["mock_thermostat_with_suggestions"])
@pytest.mark.parametrize("attributes", [{"1/513/85": None, "1/513/86": None}])
async def test_thermostat_suggestion_status_follows_current_suggestion(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the status updates when only the current suggestion changes."""
    set_node_attribute(
        matter_node, 1, 513, 85, {"0": 7, "1": "AQ==", "2": 789004800, "3": 789008400}
    )
    await trigger_subscription_callback(hass, matter_client, attribute_path="1/513/85")

    state = hass.states.get("sensor.mock_thermostat_with_suggestions_suggestion_status")
    assert state
    assert state.state == "following"


@pytest.mark.parametrize(
    "node_fixture",
    ["mock_meter_identification"],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("entity_id", "attribute", "initial", "new_value", "expected"),
    [
        pytest.param(
            "sensor.mock_meter_identification_meter_serial_number",
            clusters.MeterIdentification.Attributes.MeterSerialNumber,
            "METER_001",
            "987654321",
            "987654321",
            id="meter_serial_number",
        ),
        pytest.param(
            "sensor.mock_meter_identification_meter_serial_number",
            clusters.MeterIdentification.Attributes.MeterSerialNumber,
            "METER_001",
            None,
            "unknown",
            id="meter_serial_number_null",
        ),
        pytest.param(
            "sensor.mock_meter_identification_point_of_delivery",
            clusters.MeterIdentification.Attributes.PointOfDelivery,
            "12345678901234",
            "12345678904321",
            "12345678904321",
            id="point_of_delivery",
        ),
        pytest.param(
            "sensor.mock_meter_identification_meter_protocol_version",
            clusters.MeterIdentification.Attributes.ProtocolVersion,
            "IEC 62056-21",
            "1",
            "1",
            id="meter_protocol_version",
        ),
        pytest.param(
            "sensor.mock_meter_identification_meter_type",
            clusters.MeterIdentification.Attributes.MeterType,
            "utility",
            1,
            "private",
            id="meter_type_private",
        ),
        pytest.param(
            "sensor.mock_meter_identification_meter_type",
            clusters.MeterIdentification.Attributes.MeterType,
            "utility",
            2,
            "generic",
            id="meter_type_generic",
        ),
        pytest.param(
            "sensor.mock_meter_identification_meter_type",
            clusters.MeterIdentification.Attributes.MeterType,
            "utility",
            3,
            "unknown",
            id="meter_type_unknown_value",
        ),
    ],
)
async def test_meter_identification_attributes(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    attribute: ClusterAttributeDescriptor,
    initial: str,
    new_value: str | int | None,
    expected: str,
) -> None:
    """Test meter identification attributes update their sensors."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == initial

    set_node_attribute(
        matter_node,
        1,
        attribute.cluster_id,
        attribute.attribute_id,
        new_value,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected


@pytest.mark.parametrize("node_fixture", ["mock_meter_identification"])
@pytest.mark.parametrize(
    "attributes",
    [{"1/2822/0": None, "1/2822/1": None, "1/2822/2": None, "1/2822/3": None}],
)
async def test_meter_identification_discovered_with_null_value_at_startup(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test meter identification sensors are still discovered when null at startup.

    All four MeterIdentification attributes are nullable per the Matter spec.
    This test helps prevent regressions if allow_none_value=True is removed
    from their discovery schemas.
    """
    meter_type_state = hass.states.get("sensor.mock_meter_identification_meter_type")
    assert meter_type_state
    assert meter_type_state.state == "unknown"

    point_of_delivery_state = hass.states.get(
        "sensor.mock_meter_identification_point_of_delivery"
    )
    assert point_of_delivery_state
    assert point_of_delivery_state.state == "unknown"

    meter_serial_number_state = hass.states.get(
        "sensor.mock_meter_identification_meter_serial_number"
    )
    assert meter_serial_number_state
    assert meter_serial_number_state.state == "unknown"

    protocol_version_state = hass.states.get(
        "sensor.mock_meter_identification_meter_protocol_version"
    )
    assert protocol_version_state
    assert protocol_version_state.state == "unknown"

    set_node_attribute(matter_node, 1, 2822, 0, 0)
    set_node_attribute(matter_node, 1, 2822, 1, "12345678901234")
    set_node_attribute(matter_node, 1, 2822, 2, "METER_001")
    set_node_attribute(matter_node, 1, 2822, 3, "IEC 62056-21")
    await trigger_subscription_callback(hass, matter_client)

    meter_type_state = hass.states.get("sensor.mock_meter_identification_meter_type")
    assert meter_type_state
    assert meter_type_state.state == "utility"

    point_of_delivery_state = hass.states.get(
        "sensor.mock_meter_identification_point_of_delivery"
    )
    assert point_of_delivery_state
    assert point_of_delivery_state.state == "12345678901234"

    meter_serial_number_state = hass.states.get(
        "sensor.mock_meter_identification_meter_serial_number"
    )
    assert meter_serial_number_state
    assert meter_serial_number_state.state == "METER_001"

    protocol_version_state = hass.states.get(
        "sensor.mock_meter_identification_meter_protocol_version"
    )
    assert protocol_version_state
    assert protocol_version_state.state == "IEC 62056-21"


@pytest.mark.parametrize("node_fixture", ["mock_electrical_utility_meter"])
async def test_commodity_price_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Commodity Price sensor."""

    entity_id = "sensor.mock_commodity_price_current_price"

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0.25"
    assert state.attributes["unit_of_measurement"] == "EUR/kWh"

    # Update CurrentPrice
    set_node_attribute(
        matter_node,
        3,
        149,
        2,
        {
            0: 784976400,
            1: 784980000,
            2: 32,
        },
    )

    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0.32"
    assert state.attributes["unit_of_measurement"] == "EUR/kWh"

    # Open-ended period: periodEnd is None
    set_node_attribute(
        matter_node,
        3,
        149,
        2,
        {
            0: 784976400,
            1: None,
            2: 25,
        },
    )

    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0.25"
    assert state.attributes["unit_of_measurement"] == "EUR/kWh"

    # Null CurrentPrice: the price is unknown
    set_node_attribute(matter_node, 3, 149, 2, None)

    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes["unit_of_measurement"] == "EUR/kWh"

    # CurrentPrice without Price: the price is unknown
    set_node_attribute(
        matter_node,
        3,
        149,
        2,
        {
            0: 784976400,
            1: 784980000,
        },
    )

    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("node_fixture", ["mock_electrical_utility_meter"])
@pytest.mark.parametrize(
    ("attribute_id", "value", "expected_state", "expected_unit"),
    [
        pytest.param(0, 1, "0.25", "EUR/kVAh", id="kvah"),
        pytest.param(1, {0: 752, 1: 2}, "0.25", "SEK/kWh", id="known_currency"),
        pytest.param(1, {0: 999, 1: 2}, "0.25", None, id="unknown_currency"),
        pytest.param(1, None, "unknown", None, id="null_currency"),
    ],
)
async def test_commodity_price_sensor_currency_and_tariff(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    attribute_id: int,
    value: Any,
    expected_state: str,
    expected_unit: str | None,
) -> None:
    """Test Commodity Price unit when currency or tariff unit changes."""
    entity_id = "sensor.mock_commodity_price_current_price"

    set_node_attribute(matter_node, 3, 149, attribute_id, value)

    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes.get("unit_of_measurement") == expected_unit


@pytest.mark.parametrize("node_fixture", ["lixee_zlinky_tic"])
async def test_commodity_price_sensor_real_device(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Commodity Price sensor against a real LiXee ZLinky_TIC device.

    This fixture reports a Currency.decimalPoints of 4 (instead of 2), to
    guard against regressions in the price scaling.
    """
    state = hass.states.get("sensor.zlinky_current_price")
    assert state
    assert state.state == "0.1807"
    assert state.attributes["unit_of_measurement"] == "EUR/kWh"


REQUIRED_AUXILIARY_LOAD_STATE = (
    "sensor.mock_electrical_energy_tariff_required_auxiliary_load_state"
)


@pytest.mark.parametrize("node_fixture", ["mock_electrical_energy_tariff"])
@pytest.mark.parametrize(
    ("components", "expected_state"),
    [
        pytest.param([{"0": 2, "3": {"0": 1, "1": 0}, "6": None}], "off", id="off"),
        pytest.param(
            [{"0": 2, "3": {"0": 1, "1": 2}, "6": None}],
            "not_required",
            id="not_required",
        ),
        pytest.param(
            [
                {"0": 2, "3": {"0": 2, "1": 1}, "6": None},
                {"0": 3, "3": {"0": 1, "1": 0}, "6": None},
            ],
            "off",
            id="ignores_other_switch",
        ),
        pytest.param(
            [
                {"0": 2, "3": {"0": 1, "1": 1}, "6": 0},
                {"0": 3, "3": {"0": 1, "1": 0}, "6": 1000},
            ],
            STATE_UNKNOWN,
            id="conflicting_components",
        ),
        pytest.param(
            [{"0": 2, "3": {"0": 1, "1": 9}, "6": None}],
            STATE_UNKNOWN,
            id="unknown_enum_value",
        ),
        pytest.param(
            [{"0": 2, "1": None, "6": None}], STATE_UNKNOWN, id="no_auxiliary_load"
        ),
        pytest.param([], STATE_UNKNOWN, id="no_components"),
        pytest.param(None, STATE_UNKNOWN, id="null_components"),
    ],
)
async def test_required_auxiliary_load_state(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    components: list[dict[str, Any]] | None,
    expected_state: str,
) -> None:
    """Test the state the current tariff requires for the auxiliary load switch."""
    assert hass.states.get(REQUIRED_AUXILIARY_LOAD_STATE).state == "on"

    set_node_attribute(matter_node, 1, 1792, 15, components)
    await trigger_subscription_callback(hass, matter_client)

    assert hass.states.get(REQUIRED_AUXILIARY_LOAD_STATE).state == expected_state


@pytest.mark.parametrize("node_fixture", ["mock_electrical_energy_tariff"])
@pytest.mark.parametrize("attributes", [{"1/1792/15": None}])
@pytest.mark.usefixtures("matter_node")
async def test_auxiliary_load_null_at_startup(hass: HomeAssistant) -> None:
    """Test the sensor is created before the device publishes a tariff."""
    assert hass.states.get(REQUIRED_AUXILIARY_LOAD_STATE).state == STATE_UNKNOWN


@pytest.mark.parametrize("node_fixture", ["mock_electrical_energy_tariff"])
@pytest.mark.parametrize("attributes", [{"1/1792/65532": 1}])
@pytest.mark.usefixtures("matter_node")
async def test_auxiliary_load_feature_not_supported(hass: HomeAssistant) -> None:
    """Test the sensor is not created without the AuxiliaryLoad feature."""
    assert hass.states.get(REQUIRED_AUXILIARY_LOAD_STATE) is None


GRID_CARBON_INTENSITY = "sensor.mock_electrical_grid_conditions_grid_carbon_intensity"
GRID_CARBON_LEVEL = "sensor.mock_electrical_grid_conditions_grid_carbon_level"
LOCAL_CARBON_INTENSITY = "sensor.mock_electrical_grid_conditions_local_carbon_intensity"
LOCAL_CARBON_LEVEL = "sensor.mock_electrical_grid_conditions_local_carbon_level"


@pytest.mark.parametrize("node_fixture", ["mock_electrical_grid_conditions"])
async def test_electrical_grid_conditions_local_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_node: MatterNode,
) -> None:
    """Test the local carbon sensors are disabled by default."""
    for entity_id in (LOCAL_CARBON_INTENSITY, LOCAL_CARBON_LEVEL):
        entry = entity_registry.async_get(entity_id)
        assert entry
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    for entity_id in (GRID_CARBON_INTENSITY, GRID_CARBON_LEVEL):
        entry = entity_registry.async_get(entity_id)
        assert entry
        assert entry.disabled_by is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("node_fixture", ["mock_electrical_grid_conditions"])
async def test_electrical_grid_conditions(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the electrical grid conditions sensors follow CurrentConditions."""
    assert hass.states.get(GRID_CARBON_INTENSITY).state == "50"
    assert hass.states.get(GRID_CARBON_LEVEL).state == "medium"
    assert hass.states.get(LOCAL_CARBON_INTENSITY).state == "20"
    assert hass.states.get(LOCAL_CARBON_LEVEL).state == "low"

    set_node_attribute(
        matter_node,
        1,
        160,
        1,
        {"0": 789051600, "1": None, "2": -5, "3": 2, "4": 120, "5": 7},
    )
    await trigger_subscription_callback(hass, matter_client)

    assert hass.states.get(GRID_CARBON_INTENSITY).state == "-5"
    assert hass.states.get(GRID_CARBON_LEVEL).state == "high"
    assert hass.states.get(LOCAL_CARBON_INTENSITY).state == "120"
    # 7 is not a valid ThreeLevelEnum value
    assert hass.states.get(LOCAL_CARBON_LEVEL).state == STATE_UNKNOWN

    set_node_attribute(matter_node, 1, 160, 1, None)
    await trigger_subscription_callback(hass, matter_client)

    for entity_id in (
        GRID_CARBON_INTENSITY,
        GRID_CARBON_LEVEL,
        LOCAL_CARBON_INTENSITY,
        LOCAL_CARBON_LEVEL,
    ):
        assert hass.states.get(entity_id).state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("node_fixture", ["mock_electrical_grid_conditions"])
@pytest.mark.parametrize("attributes", [{"1/160/1": None}])
async def test_electrical_grid_conditions_null_at_startup(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the sensors are discovered when CurrentConditions is null at startup."""
    for entity_id in (
        GRID_CARBON_INTENSITY,
        GRID_CARBON_LEVEL,
        LOCAL_CARBON_INTENSITY,
        LOCAL_CARBON_LEVEL,
    ):
        assert hass.states.get(entity_id).state == STATE_UNKNOWN

    set_node_attribute(
        matter_node,
        1,
        160,
        1,
        {"0": 789048000, "1": None, "2": 80, "3": 2, "4": 30, "5": 0},
    )
    await trigger_subscription_callback(hass, matter_client)

    assert hass.states.get(GRID_CARBON_INTENSITY).state == "80"
    assert hass.states.get(GRID_CARBON_LEVEL).state == "high"
    assert hass.states.get(LOCAL_CARBON_INTENSITY).state == "30"
    assert hass.states.get(LOCAL_CARBON_LEVEL).state == "low"


PERIODIC_ENERGY_ENTITY_ID = "sensor.mock_periodicenergymeter_periodic_energy"
# Matter epoch seconds of 2025-01-01T00:00:00 UTC
MATTER_EPOCH_2025_01_01 = 789004800
# The fixture's period, in system time, reported at 2025-01-01T14:00:00
PERIODIC_ENERGY_REPORT = {"0": 6767, "3": 508013602, "4": 508913257}


def _matter_epoch(hours: int, minutes: int, seconds: int = 0) -> int:
    """Return Matter epoch seconds of a time on 2025-01-01 (UTC)."""
    return MATTER_EPOCH_2025_01_01 + hours * 3600 + minutes * 60 + seconds


@pytest.mark.freeze_time("2025-01-01T14:00:00+00:00")
@pytest.mark.parametrize("node_fixture", ["mock_periodic_energy_meter"])
@pytest.mark.parametrize(
    "steps",
    [
        pytest.param(
            [("14:00:30", PERIODIC_ENERGY_REPORT, "0.006767", "13:45:00.345")],
            id="same-period-again",
        ),
        pytest.param(
            [
                (
                    "14:00:30",
                    {
                        "0": 6767,
                        "1": _matter_epoch(13, 45, 0),
                        "3": 508013602,
                        "4": 508913257,
                    },
                    "0.006767",
                    "13:45:00.345",
                ),
            ],
            id="timestamp-added-to-same-period",
        ),
        pytest.param(
            [
                (
                    "14:00:20",
                    {
                        "0": 6767,
                        "1": _matter_epoch(13, 45, 0),
                        "3": 508013602,
                        "4": 508913257,
                    },
                    "0.006767",
                    "13:45:00.345",
                ),
                ("14:00:30", PERIODIC_ENERGY_REPORT, "0.006767", "13:45:00.345"),
                (
                    "14:00:40",
                    {"0": 6767, "1": _matter_epoch(13, 45, 0)},
                    "0.006767",
                    "13:45:00.345",
                ),
            ],
            id="same-period-with-different-start-fields",
        ),
        pytest.param(
            [
                (
                    "14:16",
                    {
                        "0": 2000,
                        "1": _matter_epoch(14, 0, 10),
                        "2": _matter_epoch(14, 15, 10),
                    },
                    "0.002",
                    "14:00:10",
                ),
                (
                    "14:16:10",
                    {
                        "0": 2000,
                        "1": _matter_epoch(14, 0, 10),
                        "2": _matter_epoch(14, 15, 10),
                        "3": 0,
                        "4": 900000,
                    },
                    "0.002",
                    "14:00:10",
                ),
                ("14:16:20", {"0": 2000, "3": 0, "4": 900000}, "0.002", "14:00:10"),
            ],
            id="same-period-with-zero-system-time",
        ),
        pytest.param(
            [
                (
                    "14:16",
                    {"0": 2000, "1": 0, "3": 508920000, "4": 509820000},
                    "0.002",
                    "14:01:00",
                ),
            ],
            id="zero-timestamp-ignored",
        ),
        pytest.param(
            [
                (
                    "14:05",
                    {"0": 1000, "3": 508920000, "4": 509213257},
                    "0.001",
                    "14:00:06.743",
                ),
                (
                    "14:15:10",
                    {"0": 5000, "3": 508920000, "4": 509820000},
                    "0.005",
                    "14:00:06.743",
                ),
            ],
            id="new-period-in-progress",
        ),
        pytest.param(
            [
                (
                    "14:16",
                    {
                        "0": 4000,
                        "1": _matter_epoch(14, 0, 10),
                        "2": _matter_epoch(14, 15, 10),
                    },
                    "0.004",
                    "14:00:10",
                ),
                (
                    "14:16:30",
                    {
                        "0": 4500,
                        "1": _matter_epoch(14, 0, 10),
                        "2": _matter_epoch(14, 15, 10),
                    },
                    "0.0045",
                    "14:00:10",
                ),
            ],
            id="utc",
        ),
        pytest.param(
            [
                # UTC learned during the period: start in system time, end in both
                (
                    "14:15:10",
                    {
                        "0": 5000,
                        "3": 508920000,
                        "2": _matter_epoch(14, 15, 6),
                        "4": 509820000,
                    },
                    "0.005",
                    "14:00:06",
                ),
                (
                    "14:30:20",
                    {
                        "0": 4000,
                        "1": _matter_epoch(14, 15, 8),
                        "2": _matter_epoch(14, 30, 8),
                    },
                    "0.004",
                    "14:15:08",
                ),
            ],
            id="system-time-then-utc",
        ),
        pytest.param(
            [("14:16", {"0": 2000, "3": 1000, "4": 901000}, "0.002", "14:01:00")],
            id="device-rebooted",
        ),
        pytest.param(
            [
                (
                    "14:15:05",
                    {"0": 3000, "1": _matter_epoch(14, 0), "2": _matter_epoch(14, 15)},
                    "0.003",
                    "14:00:00",
                ),
                (
                    "14:20:05",
                    {"0": 3100, "1": _matter_epoch(14, 5), "2": _matter_epoch(14, 20)},
                    "0.003",
                    "14:00:00",
                ),
                (
                    "14:25:05",
                    {"0": 3200, "1": _matter_epoch(14, 10), "2": _matter_epoch(14, 25)},
                    "0.003",
                    "14:00:00",
                ),
                (
                    "14:30:05",
                    {"0": 2900, "1": _matter_epoch(14, 15), "2": _matter_epoch(14, 30)},
                    "0.0029",
                    "14:15:00",
                ),
            ],
            id="overlapping-periods-ignored",
        ),
        pytest.param(
            [
                (
                    "14:10:05",
                    {"0": 1000, "1": _matter_epoch(14, 0), "2": _matter_epoch(14, 10)},
                    "0.001",
                    "14:00:00",
                ),
                (
                    "14:15:05",
                    {"0": 3000, "1": _matter_epoch(14, 0), "2": _matter_epoch(14, 15)},
                    "0.003",
                    "14:00:00",
                ),
                (
                    "14:27:05",
                    {"0": 500, "1": _matter_epoch(14, 12), "2": _matter_epoch(14, 27)},
                    "0.003",
                    "14:00:00",
                ),
            ],
            id="overlap-with-latest-end-of-counted-period",
        ),
        pytest.param(
            [
                (
                    "14:15:05",
                    {"0": 3000, "1": _matter_epoch(14, 0), "2": _matter_epoch(14, 15)},
                    "0.003",
                    "14:00:00",
                ),
                (
                    "14:20:05",
                    {"0": 1000, "1": _matter_epoch(14, 5)},
                    "0.001",
                    "14:05:00",
                ),
            ],
            id="overlap-needs-both-timestamps",
        ),
        pytest.param(
            [
                (
                    "14:15:05",
                    {
                        "0": 3000,
                        "1": _matter_epoch(14, 0),
                        "2": _matter_epoch(14, 15, 1),
                    },
                    "0.003",
                    "14:00:00",
                ),
                (
                    "14:30:05",
                    {
                        "0": 2900,
                        "1": _matter_epoch(14, 15),
                        "2": _matter_epoch(14, 30, 1),
                    },
                    "0.0029",
                    "14:15:00",
                ),
                (
                    "14:45:05",
                    {
                        "0": 3100,
                        "1": _matter_epoch(14, 30),
                        "2": _matter_epoch(14, 45, 1),
                    },
                    "0.0031",
                    "14:30:00",
                ),
            ],
            id="end-stamped-late-is-not-an-overlap",
        ),
        pytest.param(
            [
                (
                    "14:15:05",
                    {"0": 3000, "1": _matter_epoch(14, 0), "2": _matter_epoch(23, 0)},
                    "0.003",
                    "14:00:00",
                ),
                (
                    "14:30:05",
                    {"0": 2900, "1": _matter_epoch(14, 15), "2": _matter_epoch(14, 30)},
                    "0.0029",
                    "14:15:00",
                ),
            ],
            id="future-end-ignored",
        ),
        pytest.param(
            [
                (
                    "14:10:05",
                    {"0": 1000, "1": _matter_epoch(14, 0), "2": _matter_epoch(14, 10)},
                    "0.001",
                    "14:00:00",
                ),
                (
                    "14:15:05",
                    {"0": 3000, "1": _matter_epoch(14, 0), "2": _matter_epoch(23, 0)},
                    "0.003",
                    "14:00:00",
                ),
                (
                    "14:25:05",
                    {"0": 500, "1": _matter_epoch(14, 10), "2": _matter_epoch(14, 25)},
                    "0.0005",
                    "14:10:00",
                ),
            ],
            id="future-end-of-same-period-ignored",
        ),
        pytest.param(
            [
                (
                    "14:15:05",
                    {"0": 3000, "1": _matter_epoch(14, 0), "2": _matter_epoch(14, 15)},
                    "0.003",
                    "14:00:00",
                ),
                (
                    "14:29:05",
                    {"0": 2900, "1": _matter_epoch(14, 14), "2": _matter_epoch(14, 29)},
                    "0.0029",
                    "14:14:00",
                ),
            ],
            id="overlap-within-tolerance-counted",
        ),
        pytest.param(
            [
                (
                    "14:15:05",
                    {"0": 3000, "1": _matter_epoch(14, 0), "2": _matter_epoch(14, 15)},
                    "0.003",
                    "14:00:00",
                ),
                (
                    "14:29:05",
                    {
                        "0": 2900,
                        "1": _matter_epoch(14, 13, 59),
                        "2": _matter_epoch(14, 28, 59),
                    },
                    "0.003",
                    "14:00:00",
                ),
            ],
            id="overlap-beyond-tolerance-ignored",
        ),
        pytest.param(
            [
                ("14:16", None, STATE_UNKNOWN, "13:45:00.345"),
                ("14:16", {"0": 1000, "4": 901000}, STATE_UNKNOWN, "13:45:00.345"),
            ],
            id="null-or-no-start",
        ),
    ],
)
async def test_periodic_energy_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
    steps: list[tuple[str, dict[str, int] | None, str, str]],
) -> None:
    """Test energy from a device that reports periodic energy only."""
    for moment, value, expected_state, expected_last_reset in steps:
        freezer.move_to(f"2025-01-01T{moment}+00:00")
        set_node_attribute(matter_node, 1, 145, 3, value)
        await trigger_subscription_callback(hass, matter_client)
        state = hass.states.get(PERIODIC_ENERGY_ENTITY_ID)
        assert state
        assert state.state == expected_state
        assert dt_util.parse_datetime(
            state.attributes[SensorEntityStateAttribute.LAST_RESET]
        ) == (dt_util.parse_datetime(f"2025-01-01T{expected_last_reset}+00:00"))


@pytest.mark.parametrize("node_fixture", ["mock_periodic_energy_meter"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/145/1": {"0": 100000, "4": 508913257},
            "1/145/65532": 13,
            "1/145/65531": [0, 1, 3, 65528, 65529, 65531, 65532, 65533],
        }
    ],
)
@pytest.mark.usefixtures("matter_node")
async def test_periodic_energy_not_discovered_with_cumulative(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that cumulative energy is used when a device reports both."""
    energy_entities = [
        entry
        for entry in entity_registry.entities.values()
        if entry.original_device_class == SensorDeviceClass.ENERGY
    ]
    assert len(energy_entities) == 1
    state = hass.states.get(energy_entities[0].entity_id)
    assert state
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL_INCREASING
    )


@pytest.mark.freeze_time("2025-01-01T14:10:00+00:00")
@pytest.mark.parametrize(
    ("stored", "expected_last_reset"),
    [
        pytest.param(
            {
                "native_value": 6767,
                "native_unit_of_measurement": "mWh",
                "period_start": [None, 508013602],
                "last_reset": "2025-01-01T13:45:00.345000+00:00",
            },
            "2025-01-01T13:45:00.345000+00:00",
            id="counted-period",
        ),
        pytest.param({}, "2025-01-01T13:55:00.345000+00:00", id="no-stored-data"),
        pytest.param(
            {"period_start": [None, 508013602]},
            "2025-01-01T13:55:00.345000+00:00",
            id="invalid-stored-data",
        ),
        pytest.param(
            {
                "native_value": 6767,
                "native_unit_of_measurement": "mWh",
                "period_start": [None, "508013602"],
                "last_reset": "2025-01-01T13:45:00.345000+00:00",
            },
            "2025-01-01T13:55:00.345000+00:00",
            id="malformed-period-start",
        ),
        pytest.param(
            {
                "native_value": 6767,
                "native_unit_of_measurement": "mWh",
                "period_start": None,
                "last_reset": None,
            },
            "2025-01-01T13:55:00.345000+00:00",
            id="no-counted-period",
        ),
    ],
)
async def test_periodic_energy_restore(
    hass: HomeAssistant,
    matter_client: MagicMock,
    stored: dict[str, Any],
    expected_last_reset: str,
) -> None:
    """Test that a restart keeps the cycle of the counted period.

    The node data is 10 minutes old, so an estimate from it would be late.
    """
    mock_restore_cache_with_extra_data(
        hass, [(State(PERIODIC_ENERGY_ENTITY_ID, "0.006767"), stored)]
    )
    matter_node = await setup_integration_with_node_fixture(
        hass, "mock_periodic_energy_meter", matter_client
    )
    state = hass.states.get(PERIODIC_ENERGY_ENTITY_ID)
    assert state
    assert state.state == "0.006767"
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET] == expected_last_reset
    )

    set_node_attribute(
        matter_node, 1, 145, 3, {"0": 2000, "3": 509830000, "4": 510730000}
    )
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(PERIODIC_ENERGY_ENTITY_ID)
    assert state
    assert state.state == "0.002"
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == "2025-01-01T13:55:00+00:00"
    )


@pytest.mark.freeze_time("2025-01-01T14:00:00+00:00")
async def test_periodic_energy_restore_rejects_invalid_end(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    matter_client: MagicMock,
) -> None:
    """Test that a stored period end that is not an integer is not restored."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(PERIODIC_ENERGY_ENTITY_ID, "0.006767"),
                {
                    "native_value": 6767,
                    "native_unit_of_measurement": "mWh",
                    "period_start": [None, 508013602],
                    "period_end": True,
                    "last_reset": "2025-01-01T13:45:00.345000+00:00",
                },
            )
        ],
    )
    await setup_integration_with_node_fixture(
        hass, "mock_periodic_energy_meter", matter_client
    )
    await async_mock_restore_state_shutdown_restart(hass)

    (saved,) = [
        stored
        for stored in hass_storage[RESTORE_STATE_KEY]["data"]
        if stored["state"]["entity_id"] == PERIODIC_ENERGY_ENTITY_ID
    ]
    assert saved["extra_data"]["period_start"] == [None, 508013602]
    assert saved["extra_data"]["period_end"] is None


@pytest.mark.freeze_time("2025-01-01T14:20:05+00:00")
async def test_periodic_energy_overlap_after_restore(
    hass: HomeAssistant,
    matter_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a period overlapping the restored counted period is ignored."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(PERIODIC_ENERGY_ENTITY_ID, "0.003"),
                {
                    "native_value": 3000,
                    "native_unit_of_measurement": "mWh",
                    "period_start": [_matter_epoch(14, 0), None],
                    "period_end": _matter_epoch(14, 15),
                    "last_reset": "2025-01-01T14:00:00+00:00",
                },
            )
        ],
    )
    await setup_integration_with_node_fixture(
        hass,
        "mock_periodic_energy_meter",
        matter_client,
        {
            "1/145/3": {
                "0": 3100,
                "1": _matter_epoch(14, 5),
                "2": _matter_epoch(14, 20),
            }
        },
    )
    state = hass.states.get(PERIODIC_ENERGY_ENTITY_ID)
    assert state
    assert state.state == "0.003"
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == "2025-01-01T14:00:00+00:00"
    )
    assert "its period overlaps the one counted last" in caplog.text


@pytest.mark.freeze_time("2025-01-01T14:00:00+00:00")
@pytest.mark.parametrize("node_fixture", ["mock_periodic_energy_meter"])
@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        pytest.param(
            {},
            {
                "native_value": 6767,
                "native_unit_of_measurement": "mWh",
                "period_start": [None, 508013602],
                "period_end": None,
                "last_reset": "2025-01-01T13:45:00.345000+00:00",
            },
            id="counted-period",
        ),
        pytest.param(
            {
                "1/145/3": {
                    "0": 3000,
                    "1": _matter_epoch(13, 45),
                    "2": _matter_epoch(14, 0),
                }
            },
            {
                "native_value": 3000,
                "native_unit_of_measurement": "mWh",
                "period_start": [_matter_epoch(13, 45), None],
                "period_end": _matter_epoch(14, 0),
                "last_reset": "2025-01-01T13:45:00+00:00",
            },
            id="counted-utc-period",
        ),
        pytest.param(
            {"1/145/3": None},
            {
                "native_value": None,
                "native_unit_of_measurement": "mWh",
                "period_start": None,
                "period_end": None,
                "last_reset": None,
            },
            id="no-period-yet",
        ),
    ],
)
@pytest.mark.usefixtures("matter_node")
async def test_periodic_energy_restore_state_saved(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Test the data saved at shutdown, which is the data that is restored."""
    await async_mock_restore_state_shutdown_restart(hass)

    (saved,) = [
        stored
        for stored in hass_storage[RESTORE_STATE_KEY]["data"]
        if stored["state"]["entity_id"] == PERIODIC_ENERGY_ENTITY_ID
    ]
    assert saved["extra_data"] == expected


@pytest.mark.parametrize("node_fixture", ["aqara_presence_fp400"])
async def test_aqara_presence_fp400_sensors(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test custom sensors on Aqara Spatial Multi-Sensor FP400."""
    human_count = "sensor.aqara_spatial_multi_sensor_fp400_human_count_1"
    state = hass.states.get(human_count)
    assert state
    assert state.state == "0"
    assert (
        hass.states.get("sensor.aqara_spatial_multi_sensor_fp400_human_count_3") is None
    )

    set_node_attribute(matter_node, 1, 291503115, 2, 3)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(human_count)
    assert state
    assert state.state == "3"

    set_node_attribute(matter_node, 1, 291503115, 2, None)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(human_count)
    assert state
    assert state.state == "unknown"

    mounting_angle = "sensor.aqara_spatial_multi_sensor_fp400_mounting_angle"
    state = hass.states.get(mounting_angle)
    assert state
    assert state.state == "24"

    set_node_attribute(matter_node, 1, 291503114, 8, 15)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(mounting_angle)
    assert state
    assert state.state == "15"

    mounting_orientation = (
        "sensor.aqara_spatial_multi_sensor_fp400_mounting_orientation"
    )
    state = hass.states.get(mounting_orientation)
    assert state
    assert state.state == "reverse_tilted_facing_down"

    set_node_attribute(matter_node, 1, 291503114, 7, 3)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(mounting_orientation)
    assert state
    assert state.state == "side_facing_forward"

    detection_zones = "sensor.aqara_spatial_multi_sensor_fp400_detection_zones"
    state = hass.states.get(detection_zones)
    assert state
    assert state.state == "8"

    set_node_attribute(matter_node, 1, 291503114, 16, [])
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(detection_zones)
    assert state
    assert state.state == "0"
