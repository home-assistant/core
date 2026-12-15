"""Package to test the get_accessory method."""

from unittest.mock import Mock, patch

import pytest

from homeassistant.components.climate import (
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
)
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.components.homekit import TYPE_AIR_PURIFIER
from homeassistant.components.homekit.accessories import (
    TYPES,
    climate_supports_heater_cooler,
    get_accessory,
)
from homeassistant.components.homekit.const import (
    ATTR_INTEGRATION,
    CONF_FEATURE_LIST,
    FEATURE_ON_OFF,
    TYPE_FAN,
    TYPE_FAUCET,
    TYPE_HEATER_COOLER,
    TYPE_MULTI_LIGHT,
    TYPE_MULTI_OUTLET,
    TYPE_MULTI_SWITCH,
    TYPE_OUTLET,
    TYPE_SET_TOP_BOX,
    TYPE_SHOWER,
    TYPE_SPRINKLER,
    TYPE_STREAMING_STICK,
    TYPE_SWITCH,
    TYPE_TELEVISION,
    TYPE_THERMOSTAT,
    TYPE_VALVE,
)
from homeassistant.components.homekit.type_sensors import (
    AirQualitySensor,
    CarbonDioxideSensor,
    PM10Sensor,
    PM25Sensor,
    TemperatureSensor,
)
from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntityFeature,
)
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.switch import SwitchDeviceClass
from homeassistant.components.vacuum import VacuumEntityFeature
from homeassistant.const import (
    ATTR_CODE,
    ATTR_ENTITY_ID,
    CONF_NAME,
    CONF_TYPE,
    LIGHT_LUX,
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfTemperature,
)
from homeassistant.core import State


def get_identified_type(entity_id, attrs, config=None):
    """Helper to return the accessory type name selected by get_accessory."""

    def passthrough(type: type):
        return lambda *args, **kwargs: type

    # Patch TYPES so that get_accessory returns a type instead of an instance.
    with patch.dict(
        TYPES, {type_name: passthrough(v) for type_name, v in TYPES.items()}
    ):
        entity_state = State(entity_id, "irrelevant", attrs)
        return get_accessory(None, None, entity_state, 2, config or {})


def test_not_supported(caplog: pytest.LogCaptureFixture) -> None:
    """Test if none is returned if entity isn't supported."""
    # not supported entity
    assert get_accessory(None, None, State("demo.demo", "on"), 2, {}) is None

    # invalid aid
    assert get_accessory(None, None, State("light.demo", "on"), None, None) is None

    # Vacuums can only be switched on when they support starting
    entity_state = State(
        "vacuum.demo",
        "docked",
        {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.RETURN_HOME},
    )
    assert get_accessory(None, None, entity_state, 2, {}) is None
    assert caplog.records[0].levelname == "WARNING"
    assert "invalid aid" in caplog.records[0].msg


def test_not_supported_sensor(caplog: pytest.LogCaptureFixture) -> None:
    """Test if none is returned if entity isn't supported."""
    assert get_accessory(None, None, State("sensor.xyz", "on"), 2, {}) is None
    assert "Unsupported sensor type (device_class=None)" in caplog.text


def test_not_supported_media_player() -> None:
    """Test if mode isn't supported and if no supported modes."""
    # selected mode for entity not supported
    config = {CONF_FEATURE_LIST: {FEATURE_ON_OFF: None}}
    entity_state = State("media_player.demo", "on")
    assert get_accessory(None, None, entity_state, 2, config) is None

    # no supported modes for entity
    entity_state = State("media_player.demo", "on")
    assert get_accessory(None, None, entity_state, 2, {}) is None


@pytest.mark.parametrize(
    ("config", "name"), [({CONF_NAME: "Customize Name"}, "Customize Name")]
)
def test_customize_options(config, name) -> None:
    """Test with customized options."""
    mock_type = Mock()
    conf = config.copy()
    conf[ATTR_INTEGRATION] = "platform_name"
    with patch.dict(TYPES, {"Light": mock_type}):
        entity_state = State("light.demo", "on")
        get_accessory(None, None, entity_state, 2, conf)
    mock_type.assert_called_with(None, None, name, "light.demo", 2, conf)


@pytest.mark.parametrize(
    ("type_name", "entity_id", "state", "attrs", "config"),
    [
        ("Fan", "fan.test", "on", {}, {}),
        ("Light", "light.test", "on", {}, {}),
        ("Light", "light.test", "on", {}, {CONF_TYPE: TYPE_MULTI_LIGHT}),
        (
            "MultiLight",
            "light.test",
            STATE_UNAVAILABLE,
            {},
            {CONF_TYPE: TYPE_MULTI_LIGHT},
        ),
        (
            "MultiLight",
            "light.test",
            "on",
            {ATTR_ENTITY_ID: ["light.a", "light.b"]},
            {CONF_TYPE: TYPE_MULTI_LIGHT},
        ),
        ("Lock", "lock.test", "locked", {}, {ATTR_CODE: "1234"}),
        (
            "SecuritySystem",
            "alarm_control_panel.test",
            "armed_away",
            {},
            {ATTR_CODE: "1234"},
        ),
        ("Thermostat", "climate.test", "auto", {}, {}),
        (
            "Thermostat",
            "climate.test",
            "auto",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            },
            {},
        ),
        ("HumidifierDehumidifier", "humidifier.test", "auto", {}, {}),
        ("WaterHeater", "water_heater.test", "auto", {}, {}),
    ],
)
def test_types(type_name, entity_id, state, attrs, config) -> None:
    """Test if types are associated correctly."""
    mock_type = Mock()
    with patch.dict(TYPES, {type_name: mock_type}):
        entity_state = State(entity_id, state, attrs)
        get_accessory(None, None, entity_state, 2, config)
    assert mock_type.called

    if config:
        assert mock_type.call_args[0][-1] == config


@pytest.mark.parametrize(
    ("type_name", "entity_id", "state", "attrs"),
    [
        (
            "GarageDoorOpener",
            "cover.garage_door",
            "open",
            {
                EntityStateAttribute.DEVICE_CLASS: "garage",
                EntityStateAttribute.SUPPORTED_FEATURES: CoverEntityFeature.OPEN
                | CoverEntityFeature.CLOSE,
            },
        ),
        (
            "Window",
            "cover.set_position",
            "open",
            {
                EntityStateAttribute.DEVICE_CLASS: "window",
                EntityStateAttribute.SUPPORTED_FEATURES: CoverEntityFeature.SET_POSITION,
            },
        ),
        (
            "WindowCovering",
            "cover.set_position",
            "open",
            {EntityStateAttribute.SUPPORTED_FEATURES: CoverEntityFeature.SET_POSITION},
        ),
        (
            "WindowCovering",
            "cover.tilt",
            "open",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: CoverEntityFeature.SET_TILT_POSITION
            },
        ),
        (
            "WindowCoveringBasic",
            "cover.open_window",
            "open",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: (
                    CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
                )
            },
        ),
        (
            "WindowCoveringBasic",
            "cover.open_window",
            "open",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: (
                    CoverEntityFeature.OPEN
                    | CoverEntityFeature.CLOSE
                    | CoverEntityFeature.SET_TILT_POSITION
                )
            },
        ),
        (
            "Door",
            "cover.door",
            "open",
            {
                EntityStateAttribute.DEVICE_CLASS: "door",
                EntityStateAttribute.SUPPORTED_FEATURES: CoverEntityFeature.SET_POSITION,
            },
        ),
    ],
)
def test_type_covers(type_name, entity_id, state, attrs) -> None:
    """Test if cover types are associated correctly."""
    mock_type = Mock()
    with patch.dict(TYPES, {type_name: mock_type}):
        entity_state = State(entity_id, state, attrs)
        get_accessory(None, None, entity_state, 2, {})
    assert mock_type.called


@pytest.mark.parametrize(
    ("type_name", "entity_id", "state", "attrs", "config"),
    [
        (
            "MediaPlayer",
            "media_player.test",
            "on",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.TURN_ON
                | MediaPlayerEntityFeature.TURN_OFF
            },
            {CONF_FEATURE_LIST: {FEATURE_ON_OFF: None}},
        ),
        (
            "TelevisionMediaPlayer",
            "media_player.tv",
            "on",
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV},
            {},
        ),
        (
            "ReceiverMediaPlayer",
            "media_player.receiver",
            "on",
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.RECEIVER},
            {},
        ),
        (
            "TelevisionMediaPlayer",
            "media_player.projector",
            "on",
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.PROJECTOR},
            {},
        ),
        (
            "TelevisionMediaPlayer",
            "media_player.tv",
            "on",
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV},
            {CONF_TYPE: TYPE_TELEVISION},
        ),
        (
            "SetTopBoxMediaPlayer",
            "media_player.set_top_box",
            "on",
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV},
            {CONF_TYPE: TYPE_SET_TOP_BOX},
        ),
        (
            "SetTopBoxMediaPlayer",
            "media_player.projector",
            "on",
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.PROJECTOR},
            {CONF_TYPE: TYPE_SET_TOP_BOX},
        ),
        (
            "StreamingStickMediaPlayer",
            "media_player.streaming_stick",
            "on",
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV},
            {CONF_TYPE: TYPE_STREAMING_STICK},
        ),
        (
            "ReceiverMediaPlayer",
            "media_player.receiver",
            "on",
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.RECEIVER},
            {CONF_TYPE: TYPE_SET_TOP_BOX},
        ),
        (
            "MediaPlayer",
            "media_player.test",
            "on",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.TURN_ON
                | MediaPlayerEntityFeature.TURN_OFF
            },
            {CONF_FEATURE_LIST: {FEATURE_ON_OFF: None}, CONF_TYPE: TYPE_SET_TOP_BOX},
        ),
    ],
)
def test_type_media_player(type_name, entity_id, state, attrs, config) -> None:
    """Test if media_player types are associated correctly."""
    mock_type = Mock()
    with patch.dict(TYPES, {type_name: mock_type}):
        entity_state = State(entity_id, state, attrs)
        get_accessory(None, None, entity_state, 2, config)
    assert mock_type.called

    if config:
        assert mock_type.call_args[0][-1] == config


@pytest.mark.parametrize(
    ("type_name", "entity_id", "state", "attrs"),
    [
        (
            "BinarySensor",
            "binary_sensor.opening",
            "on",
            {EntityStateAttribute.DEVICE_CLASS: "opening"},
        ),
        ("BinarySensor", "device_tracker.someone", "not_home", {}),
        ("BinarySensor", "person.someone", "home", {}),
        ("PM10Sensor", "sensor.air_quality_pm10", "30", {}),
        (
            "PM10Sensor",
            "sensor.air_quality",
            "30",
            {EntityStateAttribute.DEVICE_CLASS: "pm10"},
        ),
        ("PM25Sensor", "sensor.air_quality_pm25", "40", {}),
        (
            "PM25Sensor",
            "sensor.air_quality",
            "40",
            {EntityStateAttribute.DEVICE_CLASS: "pm25"},
        ),
        (
            "NitrogenDioxideSensor",
            "sensor.air_quality_nitrogen_dioxide",
            "50",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.NITROGEN_DIOXIDE},
        ),
        (
            "VolatileOrganicCompoundsSensor",
            "sensor.air_quality_volatile_organic_compounds",
            "55",
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS
            },
        ),
        (
            "OzoneSensor",
            "sensor.air_quality_ozone",
            "40",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.OZONE},
        ),
        (
            "SulphurDioxideSensor",
            "sensor.air_quality_sulphur_dioxide",
            "20",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.SULPHUR_DIOXIDE},
        ),
        (
            "CarbonMonoxideSensor",
            "sensor.co",
            "2",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.CO},
        ),
        ("CarbonDioxideSensor", "sensor.airmeter_co2", "500", {}),
        (
            "CarbonDioxideSensor",
            "sensor.co2",
            "500",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.CO2},
        ),
        (
            "HumiditySensor",
            "sensor.humidity",
            "20",
            {
                EntityStateAttribute.DEVICE_CLASS: "humidity",
                EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE,
            },
        ),
        (
            "LightSensor",
            "sensor.light",
            "900",
            {EntityStateAttribute.DEVICE_CLASS: "illuminance"},
        ),
        (
            "LightSensor",
            "sensor.light",
            "900",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: LIGHT_LUX},
        ),
        (
            "TemperatureSensor",
            "sensor.temperature",
            "23",
            {EntityStateAttribute.DEVICE_CLASS: "temperature"},
        ),
        (
            "TemperatureSensor",
            "sensor.temperature",
            "23",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
        ),
        (
            "TemperatureSensor",
            "sensor.temperature",
            "74",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT},
        ),
    ],
)
def test_type_sensors(type_name, entity_id, state, attrs) -> None:
    """Test if sensor types are associated correctly."""
    mock_type = Mock()
    with patch.dict(TYPES, {type_name: mock_type}):
        entity_state = State(entity_id, state, attrs)
        get_accessory(None, None, entity_state, 2, {})
    assert mock_type.called


@pytest.mark.parametrize(
    ("type_name", "entity_id", "state", "attrs", "config"),
    [
        ("Outlet", "switch.test", "on", {}, {CONF_TYPE: TYPE_OUTLET}),
        (
            "MultiOutlet",
            "switch.test",
            "on",
            {ATTR_ENTITY_ID: ["switch.a", "switch.b"]},
            {CONF_TYPE: TYPE_MULTI_OUTLET},
        ),
        ("Outlet", "switch.test", "on", {}, {CONF_TYPE: TYPE_MULTI_OUTLET}),
        (
            "MultiOutlet",
            "switch.test",
            STATE_UNAVAILABLE,
            {},
            {CONF_TYPE: TYPE_MULTI_OUTLET},
        ),
        (
            "MultiSwitch",
            "switch.test",
            "on",
            {ATTR_ENTITY_ID: ["switch.a", "switch.b"]},
            {CONF_TYPE: TYPE_MULTI_SWITCH},
        ),
        ("Switch", "switch.test", "on", {}, {CONF_TYPE: TYPE_MULTI_SWITCH}),
        (
            "Outlet",
            "switch.test",
            "on",
            {EntityStateAttribute.DEVICE_CLASS: SwitchDeviceClass.OUTLET},
            {},
        ),
        ("Switch", "automation.test", "on", {}, {}),
        ("Switch", "button.test", STATE_UNKNOWN, {}, {}),
        ("Switch", "input_boolean.test", "on", {}, {}),
        ("Switch", "input_button.test", STATE_UNKNOWN, {}, {}),
        ("Switch", "remote.test", "on", {}, {}),
        ("Switch", "scene.test", "on", {}, {}),
        ("Switch", "script.test", "on", {}, {}),
        ("SelectSwitch", "input_select.test", "option1", {}, {}),
        ("SelectSwitch", "select.test", "option1", {}, {}),
        ("Switch", "switch.test", "on", {}, {}),
        ("Switch", "switch.test", "on", {}, {CONF_TYPE: TYPE_SWITCH}),
        ("ValveSwitch", "switch.test", "on", {}, {CONF_TYPE: TYPE_FAUCET}),
        ("ValveSwitch", "switch.test", "on", {}, {CONF_TYPE: TYPE_VALVE}),
        ("ValveSwitch", "switch.test", "on", {}, {CONF_TYPE: TYPE_SHOWER}),
        ("ValveSwitch", "switch.test", "on", {}, {CONF_TYPE: TYPE_SPRINKLER}),
    ],
)
def test_type_switches(type_name, entity_id, state, attrs, config) -> None:
    """Test if switch types are associated correctly."""
    mock_type = Mock()
    with patch.dict(TYPES, {type_name: mock_type}):
        entity_state = State(entity_id, state, attrs)
        get_accessory(None, None, entity_state, 2, config)
    assert mock_type.called


@pytest.mark.parametrize(
    ("type_name", "entity_id", "state", "attrs", "config"),
    [
        ("Fan", "fan.test", "on", {}, {}),
        ("Fan", "fan.test", "on", {}, {CONF_TYPE: TYPE_FAN}),
        ("AirPurifier", "fan.test", "on", {}, {CONF_TYPE: TYPE_AIR_PURIFIER}),
    ],
)
def test_type_fans(type_name, entity_id, state, attrs, config) -> None:
    """Test if switch types are associated correctly."""
    mock_type = Mock()
    with patch.dict(TYPES, {type_name: mock_type}):
        entity_state = State(entity_id, state, attrs)
        get_accessory(None, None, entity_state, 2, config)
    assert mock_type.called


@pytest.mark.parametrize(
    ("type_name", "entity_id", "state", "attrs"),
    [
        ("Valve", "valve.test", "on", {}),
    ],
)
def test_type_valve(type_name, entity_id, state, attrs) -> None:
    """Test if valve types are associated correctly."""
    mock_type = Mock()
    with patch.dict(TYPES, {type_name: mock_type}):
        entity_state = State(entity_id, state, attrs)
        get_accessory(None, None, entity_state, 2, {})
    assert mock_type.called


@pytest.mark.parametrize(
    ("type_name", "entity_id", "state", "attrs"),
    [
        (
            "Vacuum",
            "vacuum.dock_vacuum",
            "docked",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.START
                | VacuumEntityFeature.RETURN_HOME
            },
        ),
        (
            "Vacuum",
            "vacuum.basic_vacuum",
            "docked",
            {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.START},
        ),
    ],
)
def test_type_vacuum(type_name, entity_id, state, attrs) -> None:
    """Test if vacuum types are associated correctly."""
    mock_type = Mock()
    with patch.dict(TYPES, {type_name: mock_type}):
        entity_state = State(entity_id, state, attrs)
        get_accessory(None, None, entity_state, 2, {})
    assert mock_type.called


@pytest.mark.parametrize(
    ("type_name", "entity_id", "state", "attrs"),
    [("Camera", "camera.basic", "on", {})],
)
def test_type_camera(type_name, entity_id, state, attrs) -> None:
    """Test if camera types are associated correctly."""
    mock_type = Mock()
    with patch.dict(TYPES, {type_name: mock_type}):
        entity_state = State(entity_id, state, attrs)
        get_accessory(None, None, entity_state, 2, {})
    assert mock_type.called


@pytest.mark.parametrize(
    ("type_name", "entity_id", "state", "attrs"),
    [
        # Basic climate without fan/swing support -> Thermostat
        ("Thermostat", "climate.basic", "heat", {}),
        # Climate with only FAN_MODE feature but no fan_modes -> Thermostat
        (
            "Thermostat",
            "climate.fan_feature_only",
            "heat",
            {EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE},
        ),
        # Climate with only SWING_MODE feature but no swing_modes -> Thermostat
        (
            "Thermostat",
            "climate.swing_feature_only",
            "heat",
            {EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.SWING_MODE},
        ),
        # Climate with FAN_MODE feature and fan_modes list -> HeaterCooler
        (
            "HeaterCooler",
            "climate.with_fan",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
                "fan_modes": ["low", "medium", "high"],
            },
        ),
        # Timing fan modes (auto/on/off/circulate) are not predefined speeds, so
        # an entity exposing only those has zero speeds -> Thermostat
        (
            "Thermostat",
            "climate.timing_fan_modes_only",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
                "fan_modes": ["off", "auto", "on", "circulate"],
            },
        ),
        # Those timing modes plus a single predefined speed still count as one
        # speed, which cannot drive the slider -> Thermostat
        (
            "Thermostat",
            "climate.single_fan_speed",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
                "fan_modes": ["off", "auto", "on", "circulate", "high"],
            },
        ),
        # Timing modes are ignored, but two real speeds among them qualify
        (
            "HeaterCooler",
            "climate.two_speeds_with_timing_modes",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
                "fan_modes": ["off", "auto", "on", "circulate", "low", "high"],
            },
        ),
        # A single predefined fan speed plus a swing mode -> HeaterCooler
        (
            "HeaterCooler",
            "climate.single_fan_speed_with_swing",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE
                | ClimateEntityFeature.SWING_MODE,
                "fan_modes": ["auto", "high"],
                "swing_modes": ["on", "off"],
            },
        ),
        # Climate with SWING_MODE feature and swing_modes list -> HeaterCooler
        (
            "HeaterCooler",
            "climate.with_swing",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.SWING_MODE,
                "swing_modes": ["on", "off"],
            },
        ),
        # Climate with both FAN_MODE and SWING_MODE features and modes -> HeaterCooler
        (
            "HeaterCooler",
            "climate.with_fan_and_swing",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE
                | ClimateEntityFeature.SWING_MODE,
                "fan_modes": ["low", "high"],
                "swing_modes": ["on", "off"],
            },
        ),
        # Climate with FAN_MODE feature and empty fan_modes list -> Thermostat
        (
            "Thermostat",
            "climate.empty_fan_modes",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
                "fan_modes": [],
            },
        ),
        # Climate with SWING_MODE feature and empty swing_modes list -> Thermostat
        (
            "Thermostat",
            "climate.empty_swing_modes",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.SWING_MODE,
                "swing_modes": [],
            },
        ),
        # Climate with only custom (non-predefined) fan modes -> Thermostat
        (
            "Thermostat",
            "climate.custom_fan_modes",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
                "fan_modes": ["quiet", "turbo"],
            },
        ),
        # Climate with only custom (non-predefined) swing modes -> Thermostat
        (
            "Thermostat",
            "climate.custom_swing_modes",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.SWING_MODE,
                "swing_modes": ["off", "custom"],
            },
        ),
        # Swing without an advertised off mode -> Thermostat (off writes
        # would be rejected by the entity)
        (
            "Thermostat",
            "climate.swing_without_off",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.SWING_MODE,
                "swing_modes": ["vertical"],
            },
        ),
        # Climate with other features but no fan/swing -> Thermostat
        (
            "Thermostat",
            "climate.other_features",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: (
                    ClimateEntityFeature.TARGET_TEMPERATURE
                    | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
                )
            },
        ),
        # Fan speeds with a humidity setpoint -> Thermostat (controls humidity)
        (
            "Thermostat",
            "climate.fan_and_target_humidity",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE
                | ClimateEntityFeature.TARGET_HUMIDITY,
                "fan_modes": ["low", "high"],
            },
        ),
        # Fan speeds with display-only humidity -> HeaterCooler (kept via sensor)
        (
            "HeaterCooler",
            "climate.fan_and_current_humidity",
            "heat",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
                "fan_modes": ["low", "high"],
                ClimateEntityStateAttribute.CURRENT_HUMIDITY: 45,
            },
        ),
    ],
)
def test_climate_supports_heater_cooler(
    type_name: str, entity_id: str, state: str, attrs: dict[str, object]
) -> None:
    """Test the capability predicate behind automatic HeaterCooler routing."""
    entity_state = State(entity_id, state, attrs)
    assert climate_supports_heater_cooler(entity_state) is (type_name == "HeaterCooler")


def test_climate_without_configured_type_is_thermostat() -> None:
    """Test a climate entity without a configured type gets the Thermostat."""
    attrs = {
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
        "fan_modes": ["low", "high"],
    }
    mock_type = Mock()
    with patch.dict(TYPES, {"Thermostat": mock_type}):
        entity_state = State("climate.test", "heat", attrs)
        get_accessory(None, None, entity_state, 2, {})
    assert mock_type.called


@pytest.mark.parametrize(
    ("config_type", "attrs", "type_name"),
    [
        # Would auto-route to Thermostat, but the config forces HeaterCooler
        (
            TYPE_HEATER_COOLER,
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            },
            "HeaterCooler",
        ),
        # Would auto-route to HeaterCooler, but the config forces Thermostat
        (
            TYPE_THERMOSTAT,
            {
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE
                | ClimateEntityFeature.SWING_MODE,
                "fan_modes": ["low", "high"],
                "swing_modes": ["on", "off"],
            },
            "Thermostat",
        ),
    ],
)
def test_climate_accessory_type_override(
    config_type: str, attrs: dict[str, object], type_name: str
) -> None:
    """Test a configured type overrides the capability based routing."""
    mock_type = Mock()
    with patch.dict(TYPES, {type_name: mock_type}):
        entity_state = State("climate.test", "heat", attrs)
        get_accessory(None, None, entity_state, 2, {CONF_TYPE: config_type})
    assert mock_type.called


@pytest.mark.parametrize(
    ("expected_type", "entity_id", "attrs"),
    [
        (
            PM10Sensor,
            "sensor.air_quality_pm25",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.PM10},
        ),
        (
            PM25Sensor,
            "sensor.air_quality_pm10",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.PM25},
        ),
        (
            AirQualitySensor,
            "sensor.co2_sensor",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.GAS},
        ),
        (
            CarbonDioxideSensor,
            "sensor.air_quality_gas",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.CO2},
        ),
        (
            TemperatureSensor,
            "sensor.random_sensor",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE},
        ),
    ],
)
def test_explicit_device_class_takes_precedence(
    expected_type, entity_id, attrs
) -> None:
    """Test that explicit device_class takes precedence over entity_id hints."""
    identified_type = get_identified_type(entity_id, attrs=attrs)
    assert identified_type == expected_type


@pytest.mark.parametrize(
    ("expected_type", "entity_id", "attrs"),
    [
        (PM10Sensor, "sensor.air_quality_pm10", {}),
        (PM25Sensor, "sensor.air_quality_pm25", {}),
        (AirQualitySensor, "sensor.air_quality_gas", {}),
        (CarbonDioxideSensor, "sensor.airmeter_co2", {}),
    ],
)
def test_entity_id_fallback_when_no_device_class(
    expected_type, entity_id, attrs
) -> None:
    """Test that entity_id is used as fallback when device_class is not set."""
    identified_type = get_identified_type(entity_id, attrs=attrs)
    assert identified_type == expected_type
