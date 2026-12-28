"""Test helpers."""

from collections.abc import Generator
from unittest.mock import AsyncMock, Mock, patch

from pyfibaro.fibaro_device import SceneEvent
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.fibaro.const import CONF_IMPORT_PLUGINS, DOMAIN
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant

TEST_SERIALNUMBER = "HC2-111111"
TEST_NAME = "my_fibaro_home_center"
TEST_URL = "http://192.168.1.1/api/"
TEST_USERNAME = "user"
TEST_PASSWORD = "password"
TEST_VERSION = "4.360"
TEST_MODEL = "HC3"


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.fibaro.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_scene() -> Mock:
    """Fixture for an individual scene."""
    scene = Mock()
    scene.fibaro_id = 1
    scene.name = "Test scene"
    scene.room_id = 1
    scene.visible = True
    return scene


@pytest.fixture
def mock_room() -> Mock:
    """Fixture for an individual room."""
    room = Mock()
    room.fibaro_id = 1
    room.name = "Room 1"
    return room


@pytest.fixture
def mock_power_sensor() -> Mock:
    """Fixture for an individual power sensor without value."""
    sensor = Mock()
    sensor.fibaro_id = 1
    sensor.parent_fibaro_id = 0
    sensor.has_endpoint_id = False
    sensor.name = "Test sensor"
    sensor.room_id = 1
    sensor.visible = True
    sensor.enabled = True
    sensor.type = "com.fibaro.powerMeter"
    sensor.base_type = "com.fibaro.device"
    sensor.properties = {
        "zwaveCompany": "Goap",
        "endPointId": "2",
        "manufacturer": "",
        "power": "6.60",
    }
    sensor.actions = {}
    sensor.has_central_scene_event = False
    sensor.raw_data = {
        "fibaro_id": 1,
        "name": "Test sensor",
        "properties": {"power": 6.6, "password": "mysecret"},
    }
    sensor.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = False
    value_mock.is_bool_value = False
    sensor.value = value_mock
    return sensor


@pytest.fixture
def mock_positionable_cover() -> Mock:
    """Fixture for a positionable cover."""
    cover = Mock()
    cover.fibaro_id = 2
    cover.parent_fibaro_id = 0
    cover.has_endpoint_id = False
    cover.name = "Test cover"
    cover.room_id = 1
    cover.dead = False
    cover.visible = True
    cover.enabled = True
    cover.type = "com.fibaro.FGR"
    cover.base_type = "com.fibaro.device"
    cover.properties = {"manufacturer": ""}
    cover.actions = {"open": 0, "close": 0}
    cover.supported_features = {}
    cover.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.int_value.return_value = 20
    cover.value = value_mock
    value2_mock = Mock()
    value2_mock.has_value = False
    cover.value_2 = value2_mock
    state_mock = Mock()
    state_mock.has_value = True
    state_mock.str_value.return_value = "opening"
    cover.state = state_mock
    return cover


@pytest.fixture
def mock_cover() -> Mock:
    """Fixture for a cover supporting slats but without positioning."""
    cover = Mock()
    cover.fibaro_id = 4
    cover.parent_fibaro_id = 0
    cover.has_endpoint_id = False
    cover.name = "Test cover"
    cover.room_id = 1
    cover.dead = False
    cover.visible = True
    cover.enabled = True
    cover.type = "com.fibaro.baseShutter"
    cover.base_type = "com.fibaro.actor"
    cover.properties = {"manufacturer": ""}
    cover.actions = {
        "open": 0,
        "close": 0,
        "stop": 0,
        "rotateSlatsUp": 0,
        "rotateSlatsDown": 0,
        "stopSlats": 0,
    }
    cover.supported_features = {}
    cover.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = False
    cover.value = value_mock
    value2_mock = Mock()
    value2_mock.has_value = False
    cover.value_2 = value2_mock
    state_mock = Mock()
    state_mock.has_value = True
    state_mock.str_value.return_value = "closed"
    cover.state = state_mock
    return cover


@pytest.fixture
def mock_light() -> Mock:
    """Fixture for a dimmmable light."""
    light = Mock()
    light.fibaro_id = 3
    light.parent_fibaro_id = 0
    light.has_endpoint_id = False
    light.name = "Test light"
    light.room_id = 1
    light.dead = False
    light.visible = True
    light.enabled = True
    light.type = "com.fibaro.FGD212"
    light.base_type = "com.fibaro.device"
    light.properties = {"manufacturer": ""}
    light.actions = {"setValue": 1, "on": 0, "off": 0}
    light.supported_features = {}
    light.raw_data = {"fibaro_id": 3, "name": "Test light", "properties": {"value": 20}}
    light.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.int_value.return_value = 20
    light.value = value_mock
    return light


@pytest.fixture
def mock_fgd212_light() -> Mock:
    """Fixture for an FGD212 dimmer without setValue in actions."""
    light = Mock()
    light.fibaro_id = 116
    light.parent_fibaro_id = 113
    light.has_endpoint_id = False
    light.name = "8 Spots"
    light.room_id = 1
    light.dead = False
    light.visible = True
    light.enabled = True
    light.type = "com.fibaro.FGD212"
    light.base_type = "com.fibaro.multilevelSwitch"
    light.properties = {"manufacturer": "", "isLight": True}
    light.actions = {
        "configureFavoritePositions": 1,
        "setAutoOff": 0,
        "setFavoritePosition": 1,
    }
    light.supported_features = {}
    light.has_interface.side_effect = lambda name: name == "levelChange"
    light.raw_data = {
        "fibaro_id": 116,
        "name": "8 Spots",
        "interfaces": ["levelChange", "light"],
        "properties": {"value": 50},
    }
    light.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.int_value.return_value = 50
    light.value = value_mock
    return light


@pytest.fixture
def mock_multilevel_base_type_light() -> Mock:
    """Fixture for dimming via multilevelSwitch base_type without levelChange."""
    light = Mock()
    light.fibaro_id = 42
    light.parent_fibaro_id = 0
    light.has_endpoint_id = False
    light.name = "Base type dimmer"
    light.room_id = 1
    light.dead = False
    light.visible = True
    light.enabled = True
    light.type = "com.fibaro.FGD212"
    light.base_type = "com.fibaro.multilevelSwitch"
    light.properties = {"manufacturer": "", "isLight": True}
    light.actions = {"setValue": 1, "turnOn": 0, "turnOff": 0}
    light.supported_features = {}
    light.has_interface.return_value = False
    light.raw_data = {
        "fibaro_id": 42,
        "name": "Base type dimmer",
        "properties": {"value": 20},
    }
    light.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.int_value.return_value = 20
    light.value = value_mock
    return light


@pytest.fixture
def mock_zigbee_light() -> Mock:
    """Fixture for a dimmmable zigbee light."""
    light = Mock()
    light.fibaro_id = 12
    light.parent_fibaro_id = 0
    light.has_endpoint_id = False
    light.name = "Test light"
    light.room_id = 1
    light.dead = False
    light.visible = True
    light.enabled = True
    light.type = "com.fibaro.multilevelSwitch"
    light.base_type = "com.fibaro.binarySwitch"
    light.properties = {
        "manufacturer": "",
        "isLight": True,
        "interfaces": ["autoTurnOff", "favoritePosition", "light", "zigbee"],
    }
    light.actions = {"setValue": 1, "toggle": 0, "turnOn": 0, "turnOff": 0}
    light.supported_features = {}
    light.has_interface.return_value = False
    light.raw_data = {
        "fibaro_id": 12,
        "name": "Test light",
        "properties": {"value": 20},
    }
    light.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.int_value.return_value = 20
    light.value = value_mock
    return light


@pytest.fixture
def mock_thermostat() -> Mock:
    """Fixture for a thermostat."""
    climate = Mock()
    climate.fibaro_id = 13
    climate.parent_fibaro_id = 0
    climate.has_endpoint_id = False
    climate.name = "Test climate"
    climate.room_id = 1
    climate.dead = False
    climate.visible = True
    climate.enabled = True
    climate.type = "com.fibaro.thermostatDanfoss"
    climate.base_type = "com.fibaro.device"
    climate.properties = {"manufacturer": ""}
    climate.actions = {"setThermostatMode": 1}
    climate.supported_features = {}
    climate.has_supported_thermostat_modes = True
    climate.supported_thermostat_modes = ["Off", "Heat", "CustomerSpecific"]
    climate.has_operating_mode = False
    climate.has_thermostat_mode = True
    climate.thermostat_mode = "CustomerSpecific"
    climate.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.int_value.return_value = 20
    climate.value = value_mock
    return climate


@pytest.fixture
def mock_thermostat_parent() -> Mock:
    """Fixture for a thermostat."""
    climate = Mock()
    climate.fibaro_id = 5
    climate.parent_fibaro_id = 0
    climate.has_endpoint_id = False
    climate.name = "Test climate"
    climate.room_id = 1
    climate.dead = False
    climate.visible = True
    climate.enabled = True
    climate.type = "com.fibaro.device"
    climate.base_type = "com.fibaro.device"
    climate.properties = {"manufacturer": ""}
    climate.actions = []
    climate.has_battery_level = True
    climate.battery_level = 80
    return climate


@pytest.fixture
def mock_thermostat_with_operating_mode() -> Mock:
    """Fixture for a thermostat."""
    climate = Mock()
    climate.fibaro_id = 6
    climate.has_endpoint_id = True
    climate.endpoint_id = 1
    climate.parent_fibaro_id = 5
    climate.name = "Test climate"
    climate.room_id = 1
    climate.dead = False
    climate.visible = True
    climate.enabled = True
    climate.type = "com.fibaro.thermostatDanfoss"
    climate.base_type = "com.fibaro.device"
    climate.properties = {"manufacturer": ""}
    climate.actions = {"setOperatingMode": 1, "setTargetLevel": 1}
    climate.supported_features = {}
    climate.has_supported_operating_modes = True
    climate.supported_operating_modes = [0, 1, 15]
    climate.has_operating_mode = True
    climate.operating_mode = 15
    climate.has_supported_thermostat_modes = False
    climate.has_thermostat_mode = False
    climate.has_unit = True
    climate.unit = "C"
    climate.has_heating_thermostat_setpoint = False
    climate.has_heating_thermostat_setpoint_future = False
    climate.target_level = 23
    climate.has_battery_level = True
    climate.battery_level = 80
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.float_value.return_value = 20
    climate.value = value_mock
    return climate


@pytest.fixture
def mock_thermostat_quickapp_1() -> Mock:
    """Fixture for a thermostat."""
    climate = Mock()
    climate.fibaro_id = 9
    climate.parent_fibaro_id = 0
    climate.has_endpoint_id = False
    climate.name = "Test climate"
    climate.room_id = 1
    climate.dead = False
    climate.visible = True
    climate.enabled = True
    climate.type = "com.fibaro.hvacSystemHeat"
    climate.base_type = "com.fibaro.hvacSystem"
    climate.properties = {"manufacturer": ""}
    climate.actions = {"setHeatingThermostatSetpoint": 1, "setThermostatMode": 1}
    climate.supported_features = {}
    climate.has_supported_operating_modes = False
    climate.has_supported_thermostat_modes = True
    climate.supported_thermostat_modes = ["Off", "Heat"]
    climate.has_thermostat_mode = True
    climate.thermostat_mode = "Heat"
    climate.has_unit = False
    climate.has_heating_thermostat_setpoint = False
    climate.has_heating_thermostat_setpoint_future = False
    climate.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = False
    climate.value = value_mock
    return climate


@pytest.fixture
def mock_thermostat_quickapp_2() -> Mock:
    """Fixture for a thermostat."""
    climate = Mock()
    climate.fibaro_id = 10
    climate.parent_fibaro_id = 0
    climate.has_endpoint_id = False
    climate.name = "Test climate 2"
    climate.room_id = 1
    climate.dead = False
    climate.visible = True
    climate.enabled = True
    climate.type = "com.fibaro.hvacSystemHeat"
    climate.base_type = "com.fibaro.hvacSystem"
    climate.properties = {"manufacturer": ""}
    climate.actions = {"setHeatingThermostatSetpoint": 1, "setThermostatMode": 1}
    climate.supported_features = {}
    climate.has_supported_operating_modes = False
    climate.has_supported_thermostat_modes = True
    climate.supported_thermostat_modes = ["Off", "Heat"]
    climate.has_thermostat_mode = True
    climate.thermostat_mode = "Heat"
    climate.has_unit = False
    climate.has_heating_thermostat_setpoint = False
    climate.has_heating_thermostat_setpoint_future = False
    climate.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = False
    climate.value = value_mock
    return climate


@pytest.fixture
def mock_fan_device() -> Mock:
    """Fixture for a fan endpoint of a thermostat device."""
    climate = Mock()
    climate.fibaro_id = 7
    climate.has_endpoint_id = True
    climate.endpoint_id = 1
    climate.parent_fibaro_id = 5
    climate.name = "Test fan"
    climate.room_id = 1
    climate.dead = False
    climate.visible = True
    climate.enabled = True
    climate.type = "com.fibaro.fan"
    climate.base_type = "com.fibaro.device"
    climate.properties = {"manufacturer": ""}
    climate.actions = {"setFanMode": 1}
    climate.supported_modes = [0, 1, 2]
    climate.mode = 1
    climate.has_battery_level = False
    return climate


@pytest.fixture
def mock_hvac_system() -> Mock:
    """Fixture for an HC3 fan coil thermostat with fan modes and cooling."""
    climate = Mock()
    climate.fibaro_id = 8
    climate.has_endpoint_id = True
    climate.endpoint_id = 1
    climate.parent_fibaro_id = 5
    climate.name = "Test climate"
    climate.room_id = 1
    climate.dead = False
    climate.visible = True
    climate.enabled = True
    climate.type = "com.fibaro.hvacSystem"
    climate.base_type = "com.fibaro.device"
    climate.properties = {
        "manufacturer": "",
        "coolingThermostatSetpoint": 25,
        "coolingThermostatSetpointFuture": 24,
        "supportedThermostatFanModes": ["Low", "High", "Medium", "Auto Low"],
        "thermostatFanMode": "Low",
    }
    climate.actions = {
        "setThermostatMode": 1,
        "setHeatingThermostatSetpoint": 1,
        "setCoolingThermostatSetpoint": 1,
        "setThermostatFanMode": 1,
    }
    climate.supported_features = {}
    climate.has_supported_thermostat_modes = True
    climate.supported_thermostat_modes = ["Off", "Heat", "Cool"]
    climate.has_operating_mode = False
    climate.has_thermostat_mode = True
    climate.thermostat_mode = "Heat"
    climate.has_thermostat_operating_state = False
    climate.has_unit = True
    climate.unit = "C"
    climate.has_heating_thermostat_setpoint = True
    climate.heating_thermostat_setpoint = 20.5
    climate.has_heating_thermostat_setpoint_future = True
    climate.heating_thermostat_setpoint_future = 21.5
    climate.has_cooling_thermostat_setpoint = True
    climate.cooling_thermostat_setpoint = 25.0
    climate.has_cooling_thermostat_setpoint_future = True
    climate.cooling_thermostat_setpoint_future = 24.0
    climate.thermostat_fan_mode = "Low"
    climate.supported_thermostat_fan_modes = ["Low", "High", "Medium", "Auto Low"]
    value_mock = Mock()
    value_mock.has_value = False
    climate.value = value_mock
    return climate


@pytest.fixture
def mock_button_device() -> Mock:
    """Fixture for a button device."""
    climate = Mock()
    climate.fibaro_id = 8
    climate.parent_fibaro_id = 0
    climate.has_endpoint_id = False
    climate.name = "Test button"
    climate.room_id = 1
    climate.dead = False
    climate.visible = True
    climate.enabled = True
    climate.type = "com.fibaro.remoteController"
    climate.base_type = "com.fibaro.actor"
    climate.properties = {"manufacturer": ""}
    climate.central_scene_event = [SceneEvent(1, "Pressed")]
    climate.actions = {}
    climate.interfaces = ["zwaveCentralScene"]
    climate.has_battery_level = True
    climate.battery_level = 100
    climate.armed = False
    return climate


@pytest.fixture
def mock_switch() -> Mock:
    """Fixture for a switch."""
    switch = Mock()
    switch.fibaro_id = 9
    switch.parent_fibaro_id = 0
    switch.has_endpoint_id = False
    switch.name = "Test switch"
    switch.room_id = 1
    switch.dead = False
    switch.visible = True
    switch.enabled = True
    switch.type = "com.fibaro.binarySwitch"
    switch.base_type = "com.fibaro.actor"
    switch.properties = {"manufacturer": ""}
    switch.actions = {"turnOn": 0, "turnOff": 0}
    switch.supported_features = {}
    switch.raw_data = {
        "fibaro_id": 9,
        "name": "Test button",
        "properties": {"value": True},
    }
    switch.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.bool_value.return_value = True
    switch.value = value_mock
    return switch


@pytest.fixture
def mock_binary_sensor() -> Mock:
    """Fixture for a binary sensor (motion sensor)."""
    sensor = Mock()
    sensor.fibaro_id = 10
    sensor.parent_fibaro_id = 0
    sensor.has_endpoint_id = False
    sensor.name = "Test motion sensor"
    sensor.room_id = 1
    sensor.dead = False
    sensor.visible = True
    sensor.enabled = True
    sensor.type = "com.fibaro.FGMS001v2"
    sensor.base_type = "com.fibaro.FGMS001"
    sensor.properties = {"manufacturer": ""}
    sensor.actions = {"setArmed": 1}
    sensor.supported_features = {}
    sensor.raw_data = {
        "fibaro_id": 9,
        "name": "Test motion sensor",
        "properties": {"value": True},
    }
    sensor.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.int_value.return_value = True
    sensor.value = value_mock
    return sensor


@pytest.fixture
def mock_lock() -> Mock:
    """Fixture for a lock."""
    lock = Mock()
    lock.fibaro_id = 11
    lock.parent_fibaro_id = 0
    lock.has_endpoint_id = False
    lock.name = "Test lock"
    lock.room_id = 1
    lock.dead = False
    lock.visible = True
    lock.enabled = True
    lock.type = "com.fibaro.gerda"
    lock.base_type = "com.fibaro.doorLock"
    lock.properties = {"manufacturer": ""}
    lock.actions = {"secure": 0, "unsecure": 0}  # codespell:ignore unsecure
    lock.supported_features = {}
    lock.raw_data = {
        "fibaro_id": 11,
        "name": "Test lock",
        "properties": {"value": False},
    }
    lock.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.int_value.return_value = False
    lock.value = value_mock
    return lock


@pytest.fixture
def mock_multilevel_sensor() -> Mock:
    """Fixture for an individual multilevel sensor."""
    sensor = Mock()
    sensor.fibaro_id = 12
    sensor.parent_fibaro_id = 0
    sensor.has_endpoint_id = False
    sensor.name = "Test multilevel sensor"
    sensor.room_id = 1
    sensor.unit = "V"
    sensor.dead = False
    sensor.visible = True
    sensor.enabled = True
    sensor.type = "com.fibaro.multilevelSensor"
    sensor.base_type = "com.fibaro.sensor"
    sensor.properties = {"zwaveCompany": "Goap", "unit": "V"}
    sensor.actions = {}
    sensor.raw_data = {
        "fibaro_id": 12,
        "name": "Test multilevel sensor",
        "properties": {"unit": "V", "value": "230.1"},
    }
    sensor.has_battery_level = False
    value_mock = Mock()
    value_mock.has_value = True
    value_mock.float_value.return_value = 230.1
    sensor.value = value_mock
    return sensor


@pytest.fixture
def mock_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return the default mocked config entry."""
    mock_config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_URL: TEST_URL,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_IMPORT_PLUGINS: True,
        },
        version=2,
    )
    mock_config_entry.add_to_hass(hass)
    return mock_config_entry


@pytest.fixture
def mock_fibaro_client() -> Generator[Mock]:
    """Return a mocked FibaroClient."""
    info_mock = Mock()
    info_mock.serial_number = TEST_SERIALNUMBER
    info_mock.hc_name = TEST_NAME
    info_mock.current_version = TEST_VERSION
    info_mock.platform = TEST_MODEL
    info_mock.manufacturer_name = "Fibaro"
    info_mock.model_name = "Home Center 2"
    info_mock.mac_address = "00:22:4d:b7:13:24"

    with patch(
        "homeassistant.components.fibaro.FibaroClient", autospec=True
    ) as fibaro_client_mock:
        client = fibaro_client_mock.return_value
        client.connect_with_credentials.return_value = info_mock
        client.read_info.return_value = info_mock
        client.read_rooms.return_value = []
        client.read_scenes.return_value = []
        client.read_devices.return_value = []
        client.register_update_handler.return_value = None
        client.unregister_update_handler.return_value = None
        client.frontend_url.return_value = TEST_URL.removesuffix("/api/")
        yield client


async def init_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Set up the fibaro integration for testing."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
