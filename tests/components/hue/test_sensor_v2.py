"""Philips Hue sensor platform tests for V2 bridge/api."""

from unittest.mock import Mock

from aiohue.v2.models.zigbee_connectivity import ConnectivityServiceStatus
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import hue
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.json import JsonArrayType

from .conftest import setup_bridge, setup_platform
from .const import FAKE_DEVICE, FAKE_SENSOR, FAKE_ZIGBEE_CONNECTIVITY


async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
) -> None:
    """Test if all v2 sensors get created with correct features."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.SENSOR)
    # there shouldn't have been any requests at this point
    assert len(mock_bridge_v2.mock_requests) == 0
    # 7 entities should be created from test data
    assert len(hass.states.async_all()) == 7

    # test temperature sensor
    sensor = hass.states.get("sensor.hue_motion_sensor_temperature")
    assert sensor is not None
    assert sensor.state == "18.1"
    assert sensor.attributes["friendly_name"] == "Hue motion sensor Temperature"
    assert sensor.attributes["device_class"] == "temperature"
    assert sensor.attributes["state_class"] == "measurement"
    assert sensor.attributes["unit_of_measurement"] == "°C"

    # test illuminance sensor
    sensor = hass.states.get("sensor.hue_motion_sensor_illuminance")
    assert sensor is not None
    assert sensor.state == "63"
    assert sensor.attributes["friendly_name"] == "Hue motion sensor Illuminance"
    assert sensor.attributes["device_class"] == "illuminance"
    assert sensor.attributes["state_class"] == "measurement"
    assert sensor.attributes["unit_of_measurement"] == "lx"
    assert sensor.attributes["light_level"] == 18027

    # test battery sensor
    sensor = hass.states.get("sensor.wall_switch_with_2_controls_battery")
    assert sensor is not None
    assert sensor.state == "100"
    assert sensor.attributes["friendly_name"] == "Wall switch with 2 controls Battery"
    assert sensor.attributes["device_class"] == "battery"
    assert sensor.attributes["state_class"] == "measurement"
    assert sensor.attributes["unit_of_measurement"] == "%"
    assert sensor.attributes["battery_state"] == "normal"

    # test grouped light level sensor
    sensor = hass.states.get("sensor.sensor_group_illuminance")
    assert sensor is not None
    assert sensor.state == "0"
    assert sensor.attributes["friendly_name"] == "Sensor group Illuminance"
    assert sensor.attributes["device_class"] == "illuminance"
    assert sensor.attributes["state_class"] == "measurement"
    assert sensor.attributes["unit_of_measurement"] == "lx"
    assert sensor.attributes["light_level"] == 0

    # test disabled zigbee_connectivity sensor
    entity_id = "sensor.wall_switch_with_2_controls_zigbee_connectivity"
    entity_entry = entity_registry.async_get(entity_id)

    assert entity_entry
    assert entity_entry.disabled
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_enable_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
    mock_config_entry_v2: MockConfigEntry,
) -> None:
    """Test enabling of the by default disabled zigbee_connectivity sensor."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)
    await setup_bridge(hass, mock_bridge_v2, mock_config_entry_v2)

    assert await async_setup_component(hass, hue.DOMAIN, {}) is True
    await hass.async_block_till_done()
    await hass.config_entries.async_forward_entry_setups(
        mock_config_entry_v2, [Platform.SENSOR]
    )

    entity_id = "sensor.wall_switch_with_2_controls_zigbee_connectivity"
    entity_entry = entity_registry.async_get(entity_id)

    assert entity_entry
    assert entity_entry.disabled
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    # enable the entity
    updated_entry = entity_registry.async_update_entity(
        entity_entry.entity_id, disabled_by=None
    )
    assert updated_entry != entity_entry
    assert updated_entry.disabled is False

    # reload platform and check if entity is correctly there
    await hass.config_entries.async_forward_entry_unload(
        mock_config_entry_v2, Platform.SENSOR
    )
    await hass.config_entries.async_forward_entry_setups(
        mock_config_entry_v2, [Platform.SENSOR]
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "connected"
    assert state.attributes["mac_address"] == "00:17:88:01:0b:aa:bb:99"


@pytest.mark.parametrize(
    "status", [status.value for status in ConnectivityServiceStatus]
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_zigbee_connectivity_status(
    hass: HomeAssistant, mock_bridge_v2: Mock, status: str
) -> None:
    """Test every status the bridge can report is a valid sensor state."""
    await mock_bridge_v2.api.load_test_data(
        [FAKE_DEVICE, {**FAKE_ZIGBEE_CONNECTIVITY, "status": status}]
    )
    await setup_platform(hass, mock_bridge_v2, Platform.SENSOR)

    state = hass.states.get("sensor.hue_mocked_device_zigbee_connectivity")
    assert state is not None
    assert state.state == status


async def test_sensor_add_update(hass: HomeAssistant, mock_bridge_v2: Mock) -> None:
    """Test if sensors get added/updated from events."""
    await mock_bridge_v2.api.load_test_data([FAKE_DEVICE, FAKE_ZIGBEE_CONNECTIVITY])
    await setup_platform(hass, mock_bridge_v2, Platform.SENSOR)

    test_entity_id = "sensor.hue_mocked_device_temperature"

    # verify entity does not exist before we start
    assert hass.states.get(test_entity_id) is None

    # Add new fake sensor by emitting event
    mock_bridge_v2.api.emit_event("add", FAKE_SENSOR)
    await hass.async_block_till_done()

    # the entity should now be available
    test_entity = hass.states.get(test_entity_id)
    assert test_entity is not None
    assert test_entity.state == "18.0"

    # test update of entity works on incoming event
    updated_sensor = {**FAKE_SENSOR, "temperature": {"temperature": 22.5}}
    mock_bridge_v2.api.emit_event("update", updated_sensor)
    await hass.async_block_till_done()
    test_entity = hass.states.get(test_entity_id)
    assert test_entity is not None
    assert test_entity.state == "22.5"


async def test_grouped_light_level_sensor(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test HueGroupedLightLevelSensor functionality."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)
    await setup_platform(hass, mock_bridge_v2, Platform.SENSOR)

    # test grouped light level sensor exists and has correct state
    sensor = hass.states.get("sensor.sensor_group_illuminance")
    assert sensor is not None
    assert (
        sensor.state == "0"
    )  # Light level 0 translates to 10^((0-1)/10000) ≈ 0 lux (rounded)
    assert sensor.attributes["device_class"] == "illuminance"
    assert sensor.attributes["light_level"] == 0

    # test update of grouped light level sensor works on incoming event
    updated_sensor = {
        "id": "1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
        "type": "grouped_light_level",
        "light": {
            "light_level": 30000,
            "light_level_report": {
                "changed": "2023-09-23T08:20:51.384Z",
                "light_level": 30000,
            },
        },
    }
    mock_bridge_v2.api.emit_event("update", updated_sensor)
    await hass.async_block_till_done()
    sensor = hass.states.get("sensor.sensor_group_illuminance")
    assert (
        sensor.state == "999"
    )  # Light level 30000 translates to 10^((30000-1)/10000) ≈ 999 lux


async def test_temperature_sensor_none_value(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test that temperature sensor handles None value without crashing."""
    for resource in v2_resources_test_data:
        if resource.get("id") == "66466e14-d2fa-4b96-b2a0-e10de9cd8b8b":
            resource["temperature"]["temperature"] = None
            resource["temperature"]["temperature_valid"] = False
            break

    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)
    await setup_platform(hass, mock_bridge_v2, Platform.SENSOR)

    sensor = hass.states.get("sensor.hue_motion_sensor_temperature")
    assert sensor is not None
    assert sensor.state == STATE_UNKNOWN


async def test_light_level_sensor_none_value(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test that light level sensor handles None value without crashing."""
    # Modify the light_level sensor to have None value (simulates sensor unavailability)
    for resource in v2_resources_test_data:
        if resource.get("id") == "d504e7a4-9a18-4854-90fd-c5b6ac102c40":
            resource["light"]["light_level"] = None
            resource["light"]["light_level_valid"] = False
            break

    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)
    await setup_platform(hass, mock_bridge_v2, Platform.SENSOR)

    sensor = hass.states.get("sensor.hue_motion_sensor_illuminance")
    assert sensor is not None
    assert sensor.state == STATE_UNKNOWN
