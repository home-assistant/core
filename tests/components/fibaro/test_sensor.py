"""Test the Fibaro sensor platform."""

from unittest.mock import Mock, PropertyMock, patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import init_integration


async def test_power_sensor_detected(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_power_sensor: Mock,
    mock_room: Mock,
) -> None:
    """Test that the strange power entity is detected.

    Similar to a Qubino 3-Phase power meter.
    """
    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_power_sensor]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.SENSOR]):
        # Act
        await init_integration(hass, mock_config_entry)
        # Assert
        entry = entity_registry.async_get("sensor.my_fibaro_home_center_power")
        assert entry
        assert entry.unique_id == "hc2_111111.1_power"
        assert entry.original_name == "Power"
        assert entry.original_device_class == SensorDeviceClass.POWER


async def test_voltage_sensor_detected(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_multilevel_sensor: Mock,
    mock_room: Mock,
) -> None:
    """Test that the sensor entity is detected."""
    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_multilevel_sensor]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.SENSOR]):
        # Act
        await init_integration(hass, mock_config_entry)
        # Assert
        entry = entity_registry.async_get("sensor.test_multilevel_sensor_voltage")
        assert entry
        assert entry.unique_id == "hc2_111111.12"
        assert entry.original_name == "Voltage"
        assert entry.original_device_class == SensorDeviceClass.VOLTAGE


async def test_only_one_battery_sensor_detected(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_thermostat_parent: Mock,
    mock_thermostat_with_operating_mode: Mock,
    mock_room: Mock,
) -> None:
    """Test that only one battery entity is detected.

    Check that only one battery sensor is created even when main and
    child fibaro devices expose the battery level.
    """
    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [
        mock_thermostat_parent,
        mock_thermostat_with_operating_mode,
    ]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.SENSOR]):
        # Act
        await init_integration(hass, mock_config_entry)
        # Assert
        entry = entity_registry.async_get("sensor.test_climate_battery")
        assert entry
        assert entry.unique_id == "hc2_111111.5_battery"
        assert entry.original_name == "Battery"
        assert entry.original_device_class == SensorDeviceClass.BATTERY

        entries = er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        assert len(entries) == 1


async def test_battery_sensor_value_updates(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_thermostat_parent: Mock,
    mock_room: Mock,
) -> None:
    """Test that the battery sensor value initial value is set and it updates."""
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_thermostat_parent]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.SENSOR]):
        await init_integration(hass, mock_config_entry)

    entity_id = "sensor.test_climate_battery"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "80"

    update_handler = mock_fibaro_client.register_update_handler.call_args.args[0]
    mock_thermostat_parent.battery_level = 50
    update_handler(
        {"changes": [{"id": mock_thermostat_parent.fibaro_id, "battery_level": 50}]}
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "50"


async def test_battery_sensor_invalid_value(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_thermostat_parent: Mock,
    mock_room: Mock,
) -> None:
    """Test that the battery sensor value initial value is set and it updates."""
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_thermostat_parent]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.SENSOR]):
        await init_integration(hass, mock_config_entry)

    update_handler = mock_fibaro_client.register_update_handler.call_args.args[0]
    type(mock_thermostat_parent).battery_level = PropertyMock(side_effect=ValueError)
    update_handler(
        {
            "changes": [
                {"id": mock_thermostat_parent.fibaro_id, "battery_level": "invalid"}
            ]
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_climate_battery")
    assert state
    assert state.state == STATE_UNAVAILABLE
