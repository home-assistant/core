"""Test HomeKit util module."""

from typing import Any
from unittest.mock import MagicMock, Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.homekit.const import (
    BRIDGE_NAME,
    CONF_ADAPTIVE_LIGHTING,
    CONF_AUDIO_CODEC,
    CONF_AUDIO_MAP,
    CONF_AUDIO_PACKET_SIZE,
    CONF_FEATURE,
    CONF_FEATURE_LIST,
    CONF_FLOOR_RGB_COLOR,
    CONF_LINKED_BATTERY_SENSOR,
    CONF_LINKED_DOORBELL_SENSOR,
    CONF_LINKED_MOTION_SENSOR,
    CONF_LINKED_VALVE_DURATION,
    CONF_LINKED_VALVE_END_TIME,
    CONF_LOW_BATTERY_THRESHOLD,
    CONF_MAX_COLOR_TEMP_KELVIN,
    CONF_MAX_FPS,
    CONF_MAX_HEIGHT,
    CONF_MAX_WIDTH,
    CONF_MIN_COLOR_TEMP_KELVIN,
    CONF_RGB_BELOW_KELVIN,
    CONF_STREAM_COUNT,
    CONF_SUPPORT_AUDIO,
    CONF_THRESHOLD_CO,
    CONF_THRESHOLD_CO2,
    CONF_VIDEO_CODEC,
    CONF_VIDEO_MAP,
    CONF_VIDEO_PACKET_SIZE,
    CONF_VIDEO_PROFILE_NAMES,
    CONF_WARM_RGB_COLOR,
    DEFAULT_AUDIO_CODEC,
    DEFAULT_AUDIO_MAP,
    DEFAULT_AUDIO_PACKET_SIZE,
    DEFAULT_CONFIG_FLOW_PORT,
    DEFAULT_LOW_BATTERY_THRESHOLD,
    DEFAULT_MAX_FPS,
    DEFAULT_MAX_HEIGHT,
    DEFAULT_MAX_WIDTH,
    DEFAULT_STREAM_COUNT,
    DEFAULT_SUPPORT_AUDIO,
    DEFAULT_VIDEO_CODEC,
    DEFAULT_VIDEO_MAP,
    DEFAULT_VIDEO_PACKET_SIZE,
    DEFAULT_VIDEO_PROFILE_NAMES,
    DOMAIN,
    FEATURE_ON_OFF,
    FEATURE_PLAY_PAUSE,
    TYPE_FAUCET,
    TYPE_HEATER_COOLER,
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
from homeassistant.components.homekit.models import HomeKitEntryData
from homeassistant.components.homekit.util import (
    accessory_friendly_name,
    async_dismiss_setup_message,
    async_find_next_available_port,
    async_port_is_available,
    async_show_setup_message,
    cleanup_name_for_homekit,
    coerce_int,
    convert_to_float,
    density_to_air_quality,
    format_version,
    state_needs_accessory_mode,
    temperature_to_homekit,
    temperature_to_states,
    validate_entity_config as vec,
    validate_media_player_features,
)
from homeassistant.components.persistent_notification import async_create, async_dismiss
from homeassistant.const import (
    CONF_CODE,
    CONF_NAME,
    CONF_PORT,
    CONF_TYPE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State

from .util import async_init_integration


def _mock_socket(failure_attempts: int = 0) -> MagicMock:
    """Mock a socket that fails to bind failure_attempts amount of times."""
    mock_socket = MagicMock()
    attempts = 0

    def _simulate_bind(*_):
        nonlocal attempts
        attempts += 1
        if attempts <= failure_attempts:
            raise OSError

    mock_socket.bind = Mock(side_effect=_simulate_bind)
    return mock_socket


def test_validate_entity_config() -> None:
    """Test validate entities."""
    configs = [
        None,
        [],
        "string",
        12345,
        {"invalid_entity_id": {}},
        {"demo.test": 1},
        {"binary_sensor.demo": {CONF_LINKED_BATTERY_SENSOR: None}},
        {"binary_sensor.demo": {CONF_LINKED_BATTERY_SENSOR: "switch.demo"}},
        {"binary_sensor.demo": {CONF_LOW_BATTERY_THRESHOLD: "switch.demo"}},
        {"binary_sensor.demo": {CONF_LOW_BATTERY_THRESHOLD: -10}},
        {"demo.test": "test"},
        {"demo.test": [1, 2]},
        {"demo.test": None},
        {"demo.test": {CONF_NAME: None}},
        {"media_player.test": {CONF_FEATURE_LIST: [{CONF_FEATURE: "invalid_feature"}]}},
        {
            "media_player.test": {
                CONF_FEATURE_LIST: [
                    {CONF_FEATURE: FEATURE_ON_OFF},
                    {CONF_FEATURE: FEATURE_ON_OFF},
                ]
            }
        },
        {"media_player.test": {CONF_TYPE: "invalid_type"}},
        {"media_player.test": {CONF_TYPE: TYPE_OUTLET}},
        {"switch.test": {CONF_TYPE: "invalid_type"}},
        {
            "switch.test": {
                CONF_TYPE: "sprinkler",
                # Must be input_number or number entity
                CONF_LINKED_VALVE_DURATION: "sensor.valve_duration",
            }
        },
        {
            "switch.test": {
                CONF_TYPE: "sprinkler",
                # Must be sensor (timestamp) entity
                CONF_LINKED_VALVE_END_TIME: "datetime.valve_end_time",
            }
        },
        {"fan.test": {CONF_TYPE: "invalid_type"}},
        {"climate.test": {CONF_TYPE: "invalid_type"}},
        {
            "valve.test": {
                # Must be input_number or number entity
                CONF_LINKED_VALVE_DURATION: "sensor.valve_duration",
            }
        },
        {
            "valve.test": {
                # Must be sensor (timestamp) entity
                CONF_LINKED_VALVE_END_TIME: "datetime.valve_end_time",
            }
        },
        {"valve.test": {CONF_TYPE: "invalid_type"}},
    ]

    for conf in configs:
        with pytest.raises(probatio.Invalid):
            vec(conf)

    assert vec({}) == {}
    assert vec({"demo.test": {CONF_NAME: "Name"}}) == {
        "demo.test": {CONF_NAME: "Name", CONF_LOW_BATTERY_THRESHOLD: 20}
    }

    assert vec(
        {"binary_sensor.demo": {CONF_LINKED_BATTERY_SENSOR: "sensor.demo_battery"}}
    ) == {
        "binary_sensor.demo": {
            CONF_LINKED_BATTERY_SENSOR: "sensor.demo_battery",
            CONF_LOW_BATTERY_THRESHOLD: 20,
        }
    }
    assert vec({"binary_sensor.demo": {CONF_LOW_BATTERY_THRESHOLD: 50}}) == {
        "binary_sensor.demo": {CONF_LOW_BATTERY_THRESHOLD: 50}
    }

    assert vec({"alarm_control_panel.demo": {}}) == {
        "alarm_control_panel.demo": {CONF_CODE: None, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    assert vec({"alarm_control_panel.demo": {CONF_CODE: "1234"}}) == {
        "alarm_control_panel.demo": {CONF_CODE: "1234", CONF_LOW_BATTERY_THRESHOLD: 20}
    }

    assert vec({"lock.demo": {}}) == {
        "lock.demo": {CONF_CODE: None, CONF_LOW_BATTERY_THRESHOLD: 20}
    }

    assert vec(
        {
            "lock.demo": {
                CONF_CODE: "1234",
                CONF_LINKED_DOORBELL_SENSOR: "event.doorbell",
            }
        }
    ) == {
        "lock.demo": {
            CONF_CODE: "1234",
            CONF_LOW_BATTERY_THRESHOLD: 20,
            CONF_LINKED_DOORBELL_SENSOR: "event.doorbell",
        }
    }

    assert vec({"media_player.demo": {}}) == {
        "media_player.demo": {CONF_FEATURE_LIST: {}, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    config = {
        CONF_FEATURE_LIST: [
            {CONF_FEATURE: FEATURE_ON_OFF},
            {CONF_FEATURE: FEATURE_PLAY_PAUSE},
        ]
    }
    assert vec({"media_player.demo": config}) == {
        "media_player.demo": {
            CONF_FEATURE_LIST: {FEATURE_ON_OFF: {}, FEATURE_PLAY_PAUSE: {}},
            CONF_LOW_BATTERY_THRESHOLD: 20,
        }
    }

    for media_player_type in (
        TYPE_SET_TOP_BOX,
        TYPE_STREAMING_STICK,
        TYPE_TELEVISION,
    ):
        assert vec({"media_player.demo": {CONF_TYPE: media_player_type}}) == {
            "media_player.demo": {
                CONF_FEATURE_LIST: {},
                CONF_LOW_BATTERY_THRESHOLD: 20,
                CONF_TYPE: media_player_type,
            }
        }

    assert vec({"switch.demo": {CONF_TYPE: TYPE_FAUCET}}) == {
        "switch.demo": {CONF_TYPE: TYPE_FAUCET, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    assert vec({"switch.demo": {CONF_TYPE: TYPE_OUTLET}}) == {
        "switch.demo": {CONF_TYPE: TYPE_OUTLET, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    assert vec({"switch.demo": {CONF_TYPE: TYPE_SHOWER}}) == {
        "switch.demo": {CONF_TYPE: TYPE_SHOWER, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    assert vec({"switch.demo": {CONF_TYPE: TYPE_SPRINKLER}}) == {
        "switch.demo": {CONF_TYPE: TYPE_SPRINKLER, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    assert vec({"switch.demo": {CONF_TYPE: TYPE_SWITCH}}) == {
        "switch.demo": {CONF_TYPE: TYPE_SWITCH, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    assert vec({"switch.demo": {CONF_TYPE: TYPE_VALVE}}) == {
        "switch.demo": {CONF_TYPE: TYPE_VALVE, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    assert vec({"climate.demo": {CONF_TYPE: TYPE_HEATER_COOLER}}) == {
        "climate.demo": {CONF_TYPE: TYPE_HEATER_COOLER, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    assert vec({"climate.demo": {CONF_TYPE: TYPE_THERMOSTAT}}) == {
        "climate.demo": {CONF_TYPE: TYPE_THERMOSTAT, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    config = {
        CONF_TYPE: TYPE_SPRINKLER,
        CONF_LINKED_VALVE_DURATION: "input_number.valve_duration",
        CONF_LINKED_VALVE_END_TIME: "sensor.valve_end_time",
    }
    assert vec({"switch.sprinkler": config}) == {
        "switch.sprinkler": {
            CONF_TYPE: TYPE_SPRINKLER,
            CONF_LINKED_VALVE_DURATION: "input_number.valve_duration",
            CONF_LINKED_VALVE_END_TIME: "sensor.valve_end_time",
            CONF_LOW_BATTERY_THRESHOLD: DEFAULT_LOW_BATTERY_THRESHOLD,
        }
    }
    config = {
        CONF_LINKED_VALVE_DURATION: "number.valve_duration",
        CONF_LINKED_VALVE_END_TIME: "sensor.valve_end_time",
    }
    assert vec({"valve.sprinkler": config}) == {
        "valve.sprinkler": {
            CONF_LINKED_VALVE_DURATION: "number.valve_duration",
            CONF_LINKED_VALVE_END_TIME: "sensor.valve_end_time",
            CONF_LOW_BATTERY_THRESHOLD: DEFAULT_LOW_BATTERY_THRESHOLD,
        }
    }
    assert vec({"sensor.co": {CONF_THRESHOLD_CO: 500}}) == {
        "sensor.co": {CONF_THRESHOLD_CO: 500, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    assert vec({"sensor.co2": {CONF_THRESHOLD_CO2: 500}}) == {
        "sensor.co2": {CONF_THRESHOLD_CO2: 500, CONF_LOW_BATTERY_THRESHOLD: 20}
    }
    assert vec(
        {
            "camera.demo": {
                CONF_LINKED_DOORBELL_SENSOR: "event.doorbell",
                CONF_LINKED_MOTION_SENSOR: "event.motion",
            }
        }
    ) == {
        "camera.demo": {
            CONF_LINKED_DOORBELL_SENSOR: "event.doorbell",
            CONF_LINKED_MOTION_SENSOR: "event.motion",
            CONF_AUDIO_CODEC: DEFAULT_AUDIO_CODEC,
            CONF_SUPPORT_AUDIO: DEFAULT_SUPPORT_AUDIO,
            CONF_MAX_WIDTH: DEFAULT_MAX_WIDTH,
            CONF_MAX_HEIGHT: DEFAULT_MAX_HEIGHT,
            CONF_MAX_FPS: DEFAULT_MAX_FPS,
            CONF_AUDIO_MAP: DEFAULT_AUDIO_MAP,
            CONF_VIDEO_MAP: DEFAULT_VIDEO_MAP,
            CONF_STREAM_COUNT: DEFAULT_STREAM_COUNT,
            CONF_VIDEO_CODEC: DEFAULT_VIDEO_CODEC,
            CONF_VIDEO_PROFILE_NAMES: DEFAULT_VIDEO_PROFILE_NAMES,
            CONF_AUDIO_PACKET_SIZE: DEFAULT_AUDIO_PACKET_SIZE,
            CONF_VIDEO_PACKET_SIZE: DEFAULT_VIDEO_PACKET_SIZE,
            CONF_LOW_BATTERY_THRESHOLD: DEFAULT_LOW_BATTERY_THRESHOLD,
        }
    }
    config = {
        CONF_TYPE: TYPE_SPRINKLER,
        CONF_LINKED_VALVE_DURATION: "input_number.valve_duration",
        CONF_LINKED_VALVE_END_TIME: "sensor.valve_end_time",
    }
    assert vec({"valve.demo": config}) == {
        "valve.demo": {
            CONF_TYPE: TYPE_SPRINKLER,
            CONF_LINKED_VALVE_DURATION: "input_number.valve_duration",
            CONF_LINKED_VALVE_END_TIME: "sensor.valve_end_time",
            CONF_LOW_BATTERY_THRESHOLD: DEFAULT_LOW_BATTERY_THRESHOLD,
        }
    }
    config = {
        CONF_TYPE: TYPE_SPRINKLER,
        CONF_LINKED_VALVE_DURATION: "number.valve_duration",
        CONF_LINKED_VALVE_END_TIME: "sensor.valve_end_time",
    }
    assert vec({"switch.sprinkler": config}) == {
        "switch.sprinkler": {
            CONF_TYPE: TYPE_SPRINKLER,
            CONF_LINKED_VALVE_DURATION: "number.valve_duration",
            CONF_LINKED_VALVE_END_TIME: "sensor.valve_end_time",
            CONF_LOW_BATTERY_THRESHOLD: DEFAULT_LOW_BATTERY_THRESHOLD,
        }
    }


def test_validate_media_player_features() -> None:
    """Test validate modes for media players."""
    config = {}
    attrs = {EntityStateAttribute.SUPPORTED_FEATURES: 20873}
    entity_state = State("media_player.demo", "on", attrs)
    assert validate_media_player_features(entity_state, config) is True

    config = {FEATURE_ON_OFF: None}
    assert validate_media_player_features(entity_state, config) is True

    entity_state = State("media_player.demo", "on")
    assert validate_media_player_features(entity_state, config) is False


def test_convert_to_float() -> None:
    """Test convert_to_float method."""
    assert convert_to_float(12) == 12
    assert convert_to_float(12.4) == 12.4
    assert convert_to_float(STATE_UNKNOWN) is None
    assert convert_to_float(None) is None


def test_cleanup_name_for_homekit() -> None:
    """Ensure name sanitize works as expected."""

    assert cleanup_name_for_homekit("abc") == "abc"
    assert cleanup_name_for_homekit("abc ") == "abc"
    assert cleanup_name_for_homekit("a b c") == "a b c"
    assert cleanup_name_for_homekit("ab_c") == "ab c"
    assert (
        cleanup_name_for_homekit('ab!@#$%^&*()-=":.,><?//\\ frog')
        == "ab--#---&----- -.,------ frog"
    )
    assert cleanup_name_for_homekit("の日本_語文字セット") == "の日本 語文字セット"


def test_temperature_to_homekit() -> None:
    """Test temperature conversion from HA to HomeKit."""
    assert temperature_to_homekit(20.46, UnitOfTemperature.CELSIUS) == 20.46
    assert temperature_to_homekit(92.1, UnitOfTemperature.FAHRENHEIT) == pytest.approx(
        33.388888888888886
    )


def test_temperature_to_states() -> None:
    """Test temperature conversion from HomeKit to HA."""
    assert temperature_to_states(20, UnitOfTemperature.CELSIUS) == 20.0
    assert temperature_to_states(20.2, UnitOfTemperature.FAHRENHEIT) == 68.36
    # Float noise like 69.80000000000001 makes some thermostats reject the value
    assert temperature_to_states(21.0, UnitOfTemperature.FAHRENHEIT) == 69.8
    assert temperature_to_states(16.1, UnitOfTemperature.FAHRENHEIT) == 60.98


def test_density_to_air_quality() -> None:
    """Test map PM2.5 density to HomeKit AirQuality level."""
    assert density_to_air_quality(0) == 1
    assert density_to_air_quality(9) == 1
    assert density_to_air_quality(9.1) == 2
    assert density_to_air_quality(12) == 2
    assert density_to_air_quality(35.4) == 2
    assert density_to_air_quality(35.5) == 3
    assert density_to_air_quality(55.4) == 3
    assert density_to_air_quality(55.5) == 4
    assert density_to_air_quality(125.4) == 4
    assert density_to_air_quality(125.5) == 5
    assert density_to_air_quality(200) == 5


async def test_async_show_setup_msg(hass: HomeAssistant, hk_driver) -> None:
    """Test show setup message as persistence notification."""
    pincode = b"123-45-678"

    entry = await async_init_integration(hass)
    assert entry

    with patch(
        "homeassistant.components.persistent_notification.async_create",
        side_effect=async_create,
    ) as mock_create:
        async_show_setup_message(
            hass, entry.entry_id, "bridge_name", pincode, "X-HM://0"
        )
        await hass.async_block_till_done()

    # New tests should not access runtime data.
    # Do not use this pattern for new tests.
    entry_data: HomeKitEntryData = hass.config_entries.async_get_entry(
        entry.entry_id
    ).runtime_data
    assert entry_data.pairing_qr_secret
    assert entry_data.pairing_qr

    assert len(mock_create.mock_calls) == 1
    assert mock_create.mock_calls[0][1][3] == entry.entry_id
    assert pincode.decode() in mock_create.mock_calls[0][1][1]


async def test_async_dismiss_setup_msg(hass: HomeAssistant) -> None:
    """Test dismiss setup message."""
    with patch(
        "homeassistant.components.persistent_notification.async_dismiss",
        side_effect=async_dismiss,
    ) as mock_dismiss:
        async_dismiss_setup_message(hass, "entry_id")
        await hass.async_block_till_done()

    assert len(mock_dismiss.mock_calls) == 1
    assert mock_dismiss.mock_calls[0][1][1] == "entry_id"


async def test_port_is_available(hass: HomeAssistant) -> None:
    """Test we can get an available port and it is actually available."""
    with patch(
        "homeassistant.components.homekit.util.socket.socket",
        return_value=_mock_socket(0),
    ):
        next_port = async_find_next_available_port(hass, DEFAULT_CONFIG_FLOW_PORT)
    assert next_port
    with patch(
        "homeassistant.components.homekit.util.socket.socket",
        return_value=_mock_socket(0),
    ):
        assert async_port_is_available(next_port)

    with patch(
        "homeassistant.components.homekit.util.socket.socket",
        return_value=_mock_socket(5),
    ):
        next_port = async_find_next_available_port(hass, DEFAULT_CONFIG_FLOW_PORT)
    assert next_port == DEFAULT_CONFIG_FLOW_PORT + 5
    with patch(
        "homeassistant.components.homekit.util.socket.socket",
        return_value=_mock_socket(0),
    ):
        assert async_port_is_available(next_port)

    with patch(
        "homeassistant.components.homekit.util.socket.socket",
        return_value=_mock_socket(1),
    ):
        assert not async_port_is_available(next_port)


async def test_port_is_available_skips_existing_entries(hass: HomeAssistant) -> None:
    """Test we can get an available port and it is actually available."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: BRIDGE_NAME, CONF_PORT: DEFAULT_CONFIG_FLOW_PORT},
        options={},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.homekit.util.socket.socket",
        return_value=_mock_socket(),
    ):
        next_port = async_find_next_available_port(hass, DEFAULT_CONFIG_FLOW_PORT)

    assert next_port == DEFAULT_CONFIG_FLOW_PORT + 1

    with patch(
        "homeassistant.components.homekit.util.socket.socket",
        return_value=_mock_socket(),
    ):
        assert async_port_is_available(next_port)

    with patch(
        "homeassistant.components.homekit.util.socket.socket",
        return_value=_mock_socket(4),
    ):
        next_port = async_find_next_available_port(hass, DEFAULT_CONFIG_FLOW_PORT)

    assert next_port == DEFAULT_CONFIG_FLOW_PORT + 5
    with patch(
        "homeassistant.components.homekit.util.socket.socket",
        return_value=_mock_socket(),
    ):
        assert async_port_is_available(next_port)

    with (
        pytest.raises(OSError),
        patch(
            "homeassistant.components.homekit.util.socket.socket",
            return_value=_mock_socket(10),
        ),
    ):
        async_find_next_available_port(hass, 65530)


async def test_format_version() -> None:
    """Test format_version method."""
    assert format_version("soho+3.6.8+soho-release-rt120+10") == "3.6.8"
    assert format_version("undefined-undefined-1.6.8") == "1.6.8"
    assert format_version("56.0-76060") == "56.0.76060"
    assert format_version(3.6) == "3.6"
    assert format_version("AK001-ZJ100") == "1.100"
    assert format_version("HF-LPB100-") == "100"
    assert format_version("AK001-ZJ2149") == "1.2149"
    assert format_version("13216407885") == "4294967295"  # max value
    assert format_version("000132 16407885") == "132.16407885"
    assert format_version("0.1") == "0.1"
    assert format_version("0") is None
    assert format_version("unknown") is None


async def test_coerce_int() -> None:
    """Test coerce_int method."""
    assert coerce_int("1") == 1
    assert coerce_int("") == 0
    assert coerce_int(0) == 0


async def test_accessory_friendly_name() -> None:
    """Test we provide a helpful friendly name."""

    accessory = Mock()
    accessory.display_name = "same"
    assert accessory_friendly_name("Same", accessory) == "Same"
    assert accessory_friendly_name("hass title", accessory) == "hass title (same)"
    accessory.display_name = "Hass title 123"
    assert accessory_friendly_name("hass title", accessory) == "Hass title 123"


async def test_lock_state_needs_accessory_mode(hass: HomeAssistant) -> None:
    """Test that locks are setup as accessories."""
    hass.states.async_set("lock.mine", "locked")
    assert state_needs_accessory_mode(hass.states.get("lock.mine")) is True


def test_validate_entity_config_warm_rgb_color() -> None:
    """The warm colour and its floor are accepted together."""
    assert vec(
        {
            "light.demo": {
                CONF_RGB_BELOW_KELVIN: 2700,
                CONF_WARM_RGB_COLOR: [255, 124, 7],
                CONF_FLOOR_RGB_COLOR: [255, 130, 30],
            }
        }
    )["light.demo"][CONF_FLOOR_RGB_COLOR] == (255, 130, 30)


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({CONF_RGB_BELOW_KELVIN: 2700}, id="missing_warm_rgb_color"),
        pytest.param(
            {CONF_WARM_RGB_COLOR: [255, 124, 7]}, id="missing_rgb_below_kelvin"
        ),
        pytest.param(
            {CONF_RGB_BELOW_KELVIN: 2700, CONF_WARM_RGB_COLOR: [255, 124]},
            id="warm_rgb_color_too_short",
        ),
        pytest.param(
            {CONF_RGB_BELOW_KELVIN: 2700, CONF_WARM_RGB_COLOR: [256, 124, 7]},
            id="warm_rgb_color_out_of_range",
        ),
        pytest.param(
            {
                CONF_RGB_BELOW_KELVIN: 2700,
                CONF_WARM_RGB_COLOR: [255, 124, 7],
                CONF_FLOOR_RGB_COLOR: [255, 130],
            },
            id="floor_rgb_color_too_short",
        ),
        pytest.param(
            {CONF_FLOOR_RGB_COLOR: [255, 130, 30]},
            id="floor_rgb_color_without_warm_options",
        ),
    ],
)
def test_validate_entity_config_rejects_bad_warm_rgb(config: dict) -> None:
    """Malformed warm colour options are rejected."""
    with pytest.raises(probatio.Invalid):
        vec({"light.demo": config})


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({CONF_MIN_COLOR_TEMP_KELVIN: 2700}, id="minimum"),
        pytest.param({CONF_MAX_COLOR_TEMP_KELVIN: 6500}, id="maximum"),
        pytest.param(
            {CONF_MIN_COLOR_TEMP_KELVIN: 2700, CONF_MAX_COLOR_TEMP_KELVIN: 6500},
            id="both",
        ),
        pytest.param(
            {CONF_MIN_COLOR_TEMP_KELVIN: 4000, CONF_MAX_COLOR_TEMP_KELVIN: 4000},
            id="one_whole_mired",
        ),
    ],
)
def test_validate_entity_config_color_temp_range(config: dict[str, int]) -> None:
    """The colour temperature limits are accepted alone or in order."""
    assert vec({"light.demo": config})["light.demo"].items() >= config.items()


@pytest.mark.parametrize(
    ("config", "message"),
    [
        pytest.param(
            {CONF_MIN_COLOR_TEMP_KELVIN: 0},
            "value must be at least 1",
            id="zero_minimum",
        ),
        pytest.param(
            {CONF_MAX_COLOR_TEMP_KELVIN: 0},
            "value must be at least 1",
            id="zero_maximum",
        ),
        pytest.param(
            {CONF_RGB_BELOW_KELVIN: 0, CONF_WARM_RGB_COLOR: [255, 124, 7]},
            "value must be at least 1",
            id="zero_rgb_below",
        ),
        pytest.param(
            {CONF_MIN_COLOR_TEMP_KELVIN: 6500, CONF_MAX_COLOR_TEMP_KELVIN: 2700},
            "leave no colour temperature between them",
            id="inverted_range",
        ),
        pytest.param(
            {CONF_MIN_COLOR_TEMP_KELVIN: 2700, CONF_MAX_COLOR_TEMP_KELVIN: 2701},
            "leave no colour temperature between them",
            id="no_whole_mired_between",
        ),
        pytest.param(
            {CONF_MIN_COLOR_TEMP_KELVIN: 2700, CONF_MAX_COLOR_TEMP_KELVIN: 2700},
            "leave no colour temperature between them",
            id="equal_between_two_mireds",
        ),
    ],
)
def test_validate_entity_config_rejects_bad_kelvin(
    config: dict[str, Any], message: str
) -> None:
    """A temperature of zero or an inverted range is an error, not ignored."""
    with pytest.raises(probatio.Invalid, match=message):
        vec({"light.demo": config})


@pytest.mark.parametrize(
    ("entity", "config"),
    [
        pytest.param(
            "switch.demo", {CONF_ADAPTIVE_LIGHTING: True}, id="adaptive_on_switch"
        ),
        pytest.param(
            "sensor.demo",
            {CONF_MIN_COLOR_TEMP_KELVIN: 3000},
            id="kelvin_override_on_sensor",
        ),
    ],
)
def test_validate_entity_config_light_options_only_on_lights(
    entity: str, config: dict
) -> None:
    """Light-only options are rejected on other domains."""
    with pytest.raises(probatio.Invalid):
        vec({entity: config})
