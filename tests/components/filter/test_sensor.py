"""The test for the data filter sensor platform."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    assert_setup_component,
    get_fixture_path,
)

from homeassistant import config as hass_config
from homeassistant.components.filter.const import (
    CONF_FILTER_NAME,
    CONF_FILTER_PRECISION,
    CONF_FILTER_WINDOW_SIZE,
    CONF_TIME_SMA_TYPE,
    DEFAULT_NAME,
    DEFAULT_PRECISION,
    DOMAIN,
    FILTER_NAME_TIME_SMA,
    TIME_SMA_LAST,
)
from homeassistant.components.filter.sensor import (
    PLATFORM_SCHEMA,
    LowPassFilter,
    OutlierFilter,
    RangeFilter,
    ThrottleFilter,
    TimeSMAFilter,
    TimeThrottleFilter,
)
from homeassistant.components.recorder import Recorder
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_NAME,
    SERVICE_RELOAD,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfTemperature,
)
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.fixture(name="values")
def values_fixture() -> list[State]:
    """Fixture for a list of test States."""
    values = []
    raw_values = [20, 19, 18, 21, 22, 0]
    timestamp = dt_util.utcnow()
    for val in raw_values:
        values.append(State("sensor.test_monitored", str(val), last_updated=timestamp))
        timestamp += timedelta(minutes=1)
    return values


async def test_setup_fail(hass: HomeAssistant) -> None:
    """Test if filter doesn't exist."""
    config = {
        "sensor": {
            "platform": "filter",
            "entity_id": "sensor.test_monitored",
            "filters": [{"filter": "nonexisting"}],
        }
    }
    with assert_setup_component(0):
        assert await async_setup_component(hass, "sensor", config)
        await hass.async_block_till_done()


@pytest.mark.parametrize(
    "filter_config",
    [
        pytest.param({"filter": "lowpass"}, id="lowpass"),
        pytest.param(
            {"filter": "time_simple_moving_average", "window_size": "00:05:00"},
            id="time_simple_moving_average",
        ),
        pytest.param(
            {"filter": "time_throttle", "window_size": "00:05:00"}, id="time_throttle"
        ),
    ],
)
@pytest.mark.parametrize(
    ("max_sub_interval", "expected"),
    [
        pytest.param("00:01:30", timedelta(minutes=1, seconds=30), id="string"),
        pytest.param({"seconds": 30}, timedelta(seconds=30), id="dict"),
        pytest.param("00:00:00", None, id="zero_turns_off"),
    ],
)
def test_max_sub_interval_yaml(
    filter_config: dict[str, str],
    max_sub_interval: str | dict[str, int],
    expected: timedelta | None,
) -> None:
    """Test the time-based filters accept max_sub_interval in YAML."""
    config = PLATFORM_SCHEMA(
        {
            "platform": "filter",
            "entity_id": "sensor.test_monitored",
            "filters": [{**filter_config, "max_sub_interval": max_sub_interval}],
        }
    )

    assert config["filters"][0]["max_sub_interval"] == expected


@pytest.mark.parametrize(
    "filter_config",
    [
        pytest.param(
            {"filter": "lowpass", "max_sub_interval": "-00:01:00"},
            id="negative",
        ),
        pytest.param(
            {"filter": "outlier", "max_sub_interval": "00:01:00"}, id="outlier"
        ),
        pytest.param({"filter": "range", "max_sub_interval": "00:01:00"}, id="range"),
        pytest.param(
            {"filter": "throttle", "max_sub_interval": "00:01:00"}, id="throttle"
        ),
    ],
)
async def test_max_sub_interval_yaml_invalid(
    hass: HomeAssistant, filter_config: dict[str, str]
) -> None:
    """Test an invalid max_sub_interval or one on another filter is rejected."""
    config = {
        "sensor": {
            "platform": "filter",
            "entity_id": "sensor.test_monitored",
            "filters": [filter_config],
        }
    }
    with assert_setup_component(0):
        assert await async_setup_component(hass, "sensor", config)
        await hass.async_block_till_done()


async def test_chain(
    recorder_mock: Recorder, hass: HomeAssistant, values: list[State]
) -> None:
    """Test if filter chaining works."""
    config = {
        "sensor": {
            "platform": "filter",
            "name": "test",
            "entity_id": "sensor.test_monitored",
            "filters": [
                {"filter": "outlier", "window_size": 10, "radius": 4.0},
                {"filter": "lowpass", "time_constant": 10, "precision": 2},
                {"filter": "throttle", "window_size": 1},
            ],
        }
    }

    with assert_setup_component(1, "sensor"):
        assert await async_setup_component(hass, "sensor", config)
        await hass.async_block_till_done()

        for value in values:
            hass.states.async_set(config["sensor"]["entity_id"], value.state)
            await hass.async_block_till_done()

        state = hass.states.get("sensor.test")
        assert state.state == "18.05"


@pytest.mark.parametrize(
    ("readings", "expected_states"),
    [
        pytest.param(
            [("10", None), ("20", None), ("30", None)],
            ["10.0", "11.0", "12.9"],
            id="no_unit",
        ),
        pytest.param(
            [("10", "W"), ("20", "W"), ("30", "W")],
            ["10.0", "11.0", "12.9"],
            id="constant_unit",
        ),
        pytest.param(
            [("10", "W"), ("20", "W"), ("30", "kW"), ("40", "kW")],
            ["10.0", "11.0", "30.0", "31.0"],
            id="unit_change_resets_filters",
        ),
    ],
)
async def test_unit_of_measurement_reset(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    readings: list[tuple[str, str | None]],
    expected_states: list[str],
) -> None:
    """Test filters are reset before, not after, a reading with a new unit."""
    config = {
        "sensor": {
            "platform": "filter",
            "name": "test",
            "entity_id": "sensor.test_monitored",
            "filters": [{"filter": "lowpass", "time_constant": 10, "precision": 2}],
        }
    }
    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    states = []
    for value, unit in readings:
        hass.states.async_set(
            "sensor.test_monitored",
            value,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: unit},
        )
        await hass.async_block_till_done()
        states.append(hass.states.get("sensor.test").state)

    assert states == expected_states


async def test_from_config_entry(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    """Test if filter works loaded from config entry."""

    state = hass.states.get("sensor.filtered_sensor")
    assert state.state == "22.0"


@pytest.mark.parametrize(
    "get_config",
    [
        {
            CONF_NAME: DEFAULT_NAME,
            CONF_ENTITY_ID: "sensor.test_monitored",
            CONF_FILTER_NAME: FILTER_NAME_TIME_SMA,
            CONF_TIME_SMA_TYPE: TIME_SMA_LAST,
            CONF_FILTER_WINDOW_SIZE: {"hours": 40, "minutes": 5, "seconds": 5},
            CONF_FILTER_PRECISION: DEFAULT_PRECISION,
        }
    ],
)
async def test_from_config_entry_duration(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    """Test if filter works loaded from config entry with duration."""

    state = hass.states.get("sensor.filtered_sensor")
    assert state.state == "20.0"


@pytest.mark.usefixtures("recorder_mock")
async def test_device_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    filter_config_entry: MockConfigEntry,
    sensor_entity_entry: er.RegistryEntry,
) -> None:
    """Test the filter sensor is linked to the source entity's device."""
    assert await hass.config_entries.async_setup(filter_config_entry.entry_id)
    await hass.async_block_till_done()

    filter_entity = entity_registry.async_get("sensor.mock_title_my_filter")
    assert filter_entity is not None
    assert filter_entity.device_id == sensor_entity_entry.device_id


@pytest.mark.usefixtures("recorder_mock")
async def test_device_id_yaml(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    sensor_entity_entry: er.RegistryEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test no device is set for a YAML-configured filter sensor."""
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": {
                "platform": "filter",
                "name": "test",
                "unique_id": "filter_yaml",
                "entity_id": sensor_entity_entry.entity_id,
                "filters": [{"filter": "outlier", "window_size": 10, "radius": 4.0}],
            }
        },
    )
    await hass.async_block_till_done()

    filter_entity = entity_registry.async_get("sensor.test")
    assert filter_entity is not None
    assert filter_entity.device_id is None
    assert "attempts to attach a device to an entity" not in caplog.text


@pytest.mark.parametrize("missing", [True, False])
async def test_chain_history(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    values: list[State],
    missing: bool,
) -> None:
    """Test if filter chaining works, when a source is and isn't recorded."""
    config = {
        "sensor": {
            "platform": "filter",
            "name": "test",
            "entity_id": "sensor.test_monitored",
            "filters": [
                {"filter": "outlier", "window_size": 10, "radius": 4.0},
                {"filter": "lowpass", "time_constant": 10, "precision": 2},
                {"filter": "throttle", "window_size": 1},
            ],
        },
    }

    t_0 = dt_util.utcnow() - timedelta(minutes=1)
    t_1 = dt_util.utcnow() - timedelta(minutes=2)
    t_2 = dt_util.utcnow() - timedelta(minutes=3)
    t_3 = dt_util.utcnow() - timedelta(minutes=4)

    if missing:
        fake_states = {}
    else:
        fake_states = {
            "sensor.test_monitored": [
                State("sensor.test_monitored", "18.0", last_changed=t_0),
                State("sensor.test_monitored", "unknown", last_changed=t_1),
                State("sensor.test_monitored", "19.0", last_changed=t_2),
                State("sensor.test_monitored", "18.2", last_changed=t_3),
            ]
        }

    with (
        patch(
            "homeassistant.components.recorder.history.state_changes_during_period",
            return_value=fake_states,
        ),
        patch(
            "homeassistant.components.recorder.history.get_last_state_changes",
            return_value=fake_states,
        ),
    ):
        with assert_setup_component(1, "sensor"):
            assert await async_setup_component(hass, "sensor", config)
            await hass.async_block_till_done()

        for value in values:
            hass.states.async_set(config["sensor"]["entity_id"], value.state)
            await hass.async_block_till_done()

        state = hass.states.get("sensor.test")
        if missing:
            assert state.state == "18.05"
        else:
            assert state.state == "17.05"


async def test_source_state_none(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Test is source sensor state is null and sets state to STATE_UNKNOWN."""

    await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": [
                {
                    "platform": "filter",
                    "name": "test",
                    "entity_id": "sensor.template_test",
                    "filters": [
                        {
                            "filter": "time_simple_moving_average",
                            "window_size": "00:01",
                            "precision": "2",
                        }
                    ],
                },
            ],
        },
    )
    await async_setup_component(
        hass,
        "template",
        {
            "template": {
                "sensor": {
                    "name": "template_test",
                    "state": "{{ states.sensor.test_state.state }}",
                }
            }
        },
    )
    await hass.async_block_till_done()

    hass.states.async_set("sensor.test_state", 0)

    await hass.async_block_till_done()
    state = hass.states.get("sensor.template_test")
    assert state.state == "0"

    await hass.async_block_till_done()
    state = hass.states.get("sensor.test")
    assert state.state == "0.0"

    # Force Template Reload
    yaml_path = get_fixture_path("sensor_configuration.yaml", "template")
    with patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            "template",
            SERVICE_RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    # Template state gets to None
    state = hass.states.get("sensor.template_test")
    assert state is None

    # Filter sensor ignores None state setting state to STATE_UNKNOWN
    state = hass.states.get("sensor.test")
    assert state.state == STATE_UNKNOWN


async def test_history_time(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Test loading from history based on a time window."""
    config = {
        "sensor": {
            "platform": "filter",
            "name": "test",
            "entity_id": "sensor.test_monitored",
            "filters": [{"filter": "time_throttle", "window_size": "00:01"}],
        },
    }

    t_0 = dt_util.utcnow() - timedelta(minutes=1)
    t_1 = dt_util.utcnow() - timedelta(minutes=2)
    t_2 = dt_util.utcnow() - timedelta(minutes=3)

    fake_states = {
        "sensor.test_monitored": [
            State("sensor.test_monitored", "18.0", last_changed=t_0),
            State("sensor.test_monitored", "19.0", last_changed=t_1),
            State("sensor.test_monitored", "18.2", last_changed=t_2),
        ]
    }
    with (
        patch(
            "homeassistant.components.recorder.history.state_changes_during_period",
            return_value=fake_states,
        ),
        patch(
            "homeassistant.components.recorder.history.get_last_state_changes",
            return_value=fake_states,
        ),
    ):
        with assert_setup_component(1, "sensor"):
            assert await async_setup_component(hass, "sensor", config)
            await hass.async_block_till_done()

        await hass.async_block_till_done()
        state = hass.states.get("sensor.test")
        assert state.state == "18.0"


POWER_ATTRIBUTES = {
    EntityStateAttribute.UNIT_OF_MEASUREMENT: "W",
    EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.POWER,
    SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.MEASUREMENT,
}


@pytest.mark.parametrize(
    ("recorded_states", "source_state", "expected_state"),
    [
        pytest.param(
            [STATE_UNAVAILABLE], "-6", "-6.0", id="source_back_while_starting"
        ),
        pytest.param([], "-6", "-6.0", id="no_recorded_history"),
        pytest.param(["5"], STATE_UNKNOWN, "5.0", id="source_unknown_at_start"),
        pytest.param(["5"], STATE_UNAVAILABLE, "5.0", id="source_unavailable_at_start"),
    ],
)
async def test_source_state_set_while_starting(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    recorded_states: list[str],
    source_state: str,
    expected_state: str,
) -> None:
    """Test the filter picks up a source state set before Home Assistant started."""
    hass.set_state(CoreState.not_running)
    fake_states = {
        "sensor.test_monitored": [
            State(
                "sensor.test_monitored",
                recorded_state,
                POWER_ATTRIBUTES,
                last_updated=dt_util.utcnow() - timedelta(hours=1),
            )
            for recorded_state in recorded_states
        ]
    }
    with patch(
        "homeassistant.components.recorder.history.get_last_state_changes",
        return_value=fake_states,
    ):
        assert await async_setup_component(
            hass,
            "sensor",
            {
                "sensor": {
                    "platform": "filter",
                    "name": "test",
                    "entity_id": "sensor.test_monitored",
                    "filters": [{"filter": "throttle", "window_size": 1}],
                }
            },
        )
        await hass.async_block_till_done()

    # Not tracked yet, so this is only seen once Home Assistant has started
    hass.states.async_set("sensor.test_monitored", source_state, POWER_ATTRIBUTES)
    await hass.async_block_till_done()

    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test")
    assert state.state == expected_state
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "W"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.POWER
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )


async def test_replayed_source_state_not_filtered_twice(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test the current source state is not filtered again if it was replayed."""
    hass.states.async_set("sensor.test_monitored", "20")
    fake_states = {
        "sensor.test_monitored": [
            State(
                "sensor.test_monitored",
                "10",
                last_updated=dt_util.utcnow() - timedelta(minutes=1),
            ),
            hass.states.get("sensor.test_monitored"),
        ]
    }
    with patch(
        "homeassistant.components.recorder.history.get_last_state_changes",
        return_value=fake_states,
    ):
        assert await async_setup_component(
            hass,
            "sensor",
            {
                "sensor": {
                    "platform": "filter",
                    "name": "test",
                    "entity_id": "sensor.test_monitored",
                    "filters": [
                        {"filter": "lowpass", "window_size": 2, "time_constant": 10}
                    ],
                }
            },
        )
        await hass.async_block_till_done()

    # 10 * 0.9 + 20 * 0.1, filtering 20 again would give 11.9
    assert hass.states.get("sensor.test").state == "11.0"


async def test_setup(
    recorder_mock: Recorder, hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test if filter attributes are inherited."""
    config = {
        "sensor": {
            "platform": "filter",
            "name": "test",
            "unique_id": "uniqueid_sensor_test",
            "entity_id": "sensor.test_monitored",
            "filters": [
                {"filter": "outlier", "window_size": 10, "radius": 4.0},
            ],
        }
    }

    with assert_setup_component(1, "sensor"):
        assert await async_setup_component(hass, "sensor", config)
        await hass.async_block_till_done()

        hass.states.async_set(
            "sensor.test_monitored",
            1,
            {
                "icon": "mdi:test",
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
                SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.MEASUREMENT,
            },
        )
        await hass.async_block_till_done()
        state = hass.states.get("sensor.test")
        assert state.attributes["icon"] == "mdi:test"
        assert (
            state.attributes[EntityStateAttribute.DEVICE_CLASS]
            == SensorDeviceClass.TEMPERATURE
        )
        assert (
            state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
            is SensorStateClass.MEASUREMENT
        )
        assert state.state == "1.0"

        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, "uniqueid_sensor_test"
        )
        assert entity_id == "sensor.test"


async def test_invalid_state(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Test if filter attributes are inherited."""
    config = {
        "sensor": {
            "platform": "filter",
            "name": "test",
            "entity_id": "sensor.test_monitored",
            "filters": [
                {"filter": "outlier", "window_size": 10, "radius": 4.0},
            ],
        }
    }

    with assert_setup_component(1, "sensor"):
        assert await async_setup_component(hass, "sensor", config)
        await hass.async_block_till_done()

        hass.states.async_set("sensor.test_monitored", "unknown")
        await hass.async_block_till_done()

        state = hass.states.get("sensor.test")
        assert state.state == STATE_UNKNOWN

        hass.states.async_set("sensor.test_monitored", STATE_UNAVAILABLE)
        await hass.async_block_till_done()

        state = hass.states.get("sensor.test")
        assert state.state == STATE_UNAVAILABLE

        hass.states.async_set("sensor.test_monitored", "invalid")
        await hass.async_block_till_done()

        state = hass.states.get("sensor.test")
        assert state.state == STATE_UNAVAILABLE


async def test_timestamp_state(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Test if filter state is a datetime."""
    config = {
        "sensor": {
            "platform": "filter",
            "name": "test",
            "entity_id": "sensor.test_monitored",
            "filters": [
                {"filter": "time_throttle", "window_size": "00:02"},
            ],
        }
    }

    with assert_setup_component(1, "sensor"):
        assert await async_setup_component(hass, "sensor", config)
        await hass.async_block_till_done()

        hass.states.async_set(
            "sensor.test_monitored",
            "2022-02-01T23:04:05+00:00",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TIMESTAMP},
        )
        await hass.async_block_till_done()

        state = hass.states.get("sensor.test")
        assert state.state == "2022-02-01T23:04:05+00:00"
        assert (
            state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
            == SensorDeviceClass.TIMESTAMP
        )


async def test_outlier(values: list[State]) -> None:
    """Test if outlier filter works."""
    filt = OutlierFilter(window_size=3, precision=2, entity=None, radius=4.0)
    for state in values:
        filtered = filt.filter_state(state)
    assert filtered.state == 21


def test_outlier_step(values: list[State]) -> None:
    """Test step-change handling in outlier.

    Test if outlier filter handles long-running step-changes correctly.
    It should converge to no longer filter once just over half the
    window_size is occupied by the new post step-change values.
    """
    filt = OutlierFilter(window_size=3, precision=2, entity=None, radius=1.1)
    values[-1].state = 22
    for state in values:
        filtered = filt.filter_state(state)
    assert filtered.state == 22


def test_initial_outlier(values: list[State]) -> None:
    """Test issue #13363."""
    filt = OutlierFilter(window_size=3, precision=2, entity=None, radius=4.0)
    out = State("sensor.test_monitored", "4000")
    for state in (out, *values):
        filtered = filt.filter_state(state)
    assert filtered.state == 21


def test_unknown_state_outlier(values: list[State]) -> None:
    """Test issue #32395."""
    filt = OutlierFilter(window_size=3, precision=2, entity=None, radius=4.0)
    out = State("sensor.test_monitored", "unknown")
    for state in (out, *values, out):
        try:
            filtered = filt.filter_state(state)
        except ValueError:
            assert state.state == "unknown"
    assert filtered.state == 21


def test_precision_zero(values: list[State]) -> None:
    """Test if precision of zero returns an integer."""
    filt = LowPassFilter(window_size=10, precision=0, entity=None, time_constant=10)
    for state in values:
        filtered = filt.filter_state(state)
    assert isinstance(filtered.state, int)


def test_lowpass(values: list[State]) -> None:
    """Test if lowpass filter works."""
    filt = LowPassFilter(window_size=10, precision=2, entity=None, time_constant=10)
    out = State("sensor.test_monitored", "unknown")
    for state in (out, *values, out):
        try:
            filtered = filt.filter_state(state)
        except ValueError:
            assert state.state == "unknown"
    assert filtered.state == 18.05


def test_range(values: list[State]) -> None:
    """Test if range filter works."""
    lower = 10
    upper = 20
    filt = RangeFilter(entity=None, precision=2, lower_bound=lower, upper_bound=upper)
    for unf_state in values:
        unf = float(unf_state.state)
        filtered = filt.filter_state(unf_state)
        if unf < lower:
            assert lower == filtered.state
        elif unf > upper:
            assert upper == filtered.state
        else:
            assert unf == filtered.state


def test_range_zero(values: list[State]) -> None:
    """Test if range filter works with zeroes as bounds."""
    lower = 0
    upper = 0
    filt = RangeFilter(entity=None, precision=2, lower_bound=lower, upper_bound=upper)
    for unf_state in values:
        unf = float(unf_state.state)
        filtered = filt.filter_state(unf_state)
        if unf < lower:
            assert lower == filtered.state
        elif unf > upper:
            assert upper == filtered.state
        else:
            assert unf == filtered.state


def test_throttle(values: list[State]) -> None:
    """Test if lowpass filter works."""
    filt = ThrottleFilter(window_size=3, precision=2, entity=None)
    filtered = []
    for state in values:
        new_state = filt.filter_state(state)
        if not filt.skip_processing:
            filtered.append(new_state)
    assert [f.state for f in filtered] == [20, 21]


def test_time_throttle(values: list[State]) -> None:
    """Test if lowpass filter works."""
    filt = TimeThrottleFilter(
        window_size=timedelta(minutes=2), precision=2, entity=None
    )
    filtered = []
    for state in values:
        new_state = filt.filter_state(state)
        if not filt.skip_processing:
            filtered.append(new_state)
    assert [f.state for f in filtered] == [20, 18, 22]


def test_time_sma(values: list[State]) -> None:
    """Test if time_sma filter works."""
    filt = TimeSMAFilter(
        window_size=timedelta(minutes=2), precision=2, entity=None, type="last"
    )
    for state in values:
        filtered = filt.filter_state(state)
    assert filtered.state == 21.5


def test_time_sma_window() -> None:
    """Test the time SMA as samples leave the window one by one, then all at once."""
    filt = TimeSMAFilter(
        window_size=timedelta(minutes=2), precision=2, entity=None, type="last"
    )
    start = dt_util.utcnow()
    samples = [(0, 10), (60, 20), (120, 30), (180, 40), (240, 50), (600, 60), (630, 70)]

    filtered = [
        filt.filter_state(
            State(
                "sensor.test_monitored",
                str(value),
                last_updated=start + timedelta(seconds=offset),
            )
        ).state
        for offset, value in samples
    ]

    # a value counts from its own timestamp until the next sample, and the value
    # that left the window last covers the stretch before the oldest sample in it
    assert filtered == [10, 10, 15, 25, 35, 50, 52.5]


async def test_reload(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Verify we can reload filter sensors."""
    hass.states.async_set("sensor.test_monitored", 12345)
    await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": {
                "platform": "filter",
                "name": "test",
                "entity_id": "sensor.test_monitored",
                "filters": [
                    {"filter": "outlier", "window_size": 10, "radius": 4.0},
                    {"filter": "lowpass", "time_constant": 10, "precision": 2},
                    {"filter": "throttle", "window_size": 1},
                ],
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 2

    assert hass.states.get("sensor.test")

    yaml_path = get_fixture_path("configuration.yaml", "filter")

    with patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 2

    assert hass.states.get("sensor.test") is None
    assert hass.states.get("sensor.filtered_realistic_humidity")


def _state_at(value: float, start: datetime, minutes: float) -> State:
    """Return a source state with the given value at start + minutes."""
    return State(
        "sensor.test_monitored",
        str(value),
        last_updated=start + timedelta(minutes=minutes),
    )


def test_time_sma_repeated_value_reaches_steady_value() -> None:
    """Test repeating an unchanged value later lets the time SMA converge."""
    filt = TimeSMAFilter(
        window_size=timedelta(hours=1), precision=2, entity=None, type="last"
    )
    start = dt_util.utcnow()

    assert filt.filter_state(_state_at(20, start, 0)).state == 20
    assert filt.filter_state(_state_at(25, start, 10)).state == 20
    # Half the window is 20 and half is 25
    assert filt.filter_state(_state_at(25, start, 40)).state == 22.5
    assert filt.filter_state(_state_at(25, start, 70)).state == 25


def test_lowpass_repeated_value_moves_toward_steady_value() -> None:
    """Test repeating an unchanged value moves the lowpass toward it."""
    filt = LowPassFilter(window_size=10, precision=2, entity=None, time_constant=10)
    start = dt_util.utcnow()

    filt.filter_state(_state_at(20, start, 0))
    previous = 20.0
    for refresh in range(1, 50):
        current = filt.filter_state(_state_at(25, start, refresh * 5)).state
        assert previous <= current <= 25
        previous = current
    # The rounded value is fed back, so it settles just below 25
    assert previous >= 24.9
