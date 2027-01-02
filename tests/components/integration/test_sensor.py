"""The tests for the integration sensor platform."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache_with_extra_data,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.integration.const import DOMAIN
from homeassistant.components.integration.sensor import IntegrationSensorExtraStoredData
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfDataRate,
    UnitOfEnergy,
    UnitOfInformation,
    UnitOfPower,
    UnitOfTime,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import (
    CoreState,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import (
    condition,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

DEFAULT_MAX_SUB_INTERVAL = {"minutes": 1}


@pytest.mark.parametrize(
    ("unit_of_measurement", "device_class", "unit_time"),
    [
        (UnitOfPower.KILO_WATT, SensorDeviceClass.POWER, "h"),
        (UnitOfPower.KILO_WATT, None, "h"),
        (UnitOfPower.BTU_PER_HOUR, SensorDeviceClass.POWER, "h"),
        (
            UnitOfVolumeFlowRate.CUBIC_FEET_PER_MINUTE,
            SensorDeviceClass.VOLUME_FLOW_RATE,
            "min",
        ),
    ],
)
async def test_initial_state(
    hass: HomeAssistant,
    unit_of_measurement: str,
    device_class: SensorDeviceClass,
    unit_time: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test integration sensor state."""
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.source",
            "round": 2,
            "method": "left",
            "unit_time": unit_time,
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    hass.states.async_set(
        "sensor.source",
        "1",
        {
            EntityStateAttribute.DEVICE_CLASS: device_class,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: unit_of_measurement,
        },
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.integration") == snapshot


@pytest.mark.parametrize("method", ["trapezoidal", "left", "right"])
async def test_state(hass: HomeAssistant, method) -> None:
    """Test integration sensor state."""
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.power",
            "round": 2,
            "method": method,
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None
    assert state.attributes.get("state_class") is SensorStateClass.TOTAL
    assert "device_class" not in state.attributes

    now = dt_util.utcnow()
    with freeze_time(now):
        entity_id = config["sensor"]["source"]
        hass.states.async_set(
            entity_id,
            1,
            {
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT,
            },
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None
    assert state.attributes.get("state_class") is SensorStateClass.TOTAL
    assert "device_class" not in state.attributes

    now += timedelta(seconds=3600)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            1,
            {
                "device_class": SensorDeviceClass.POWER,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT,
            },
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None

    # Testing a power sensor at 1 KiloWatts for 1hour = 1kWh
    assert round(float(state.state), config["sensor"]["round"]) == 1.0

    assert state.attributes.get("unit_of_measurement") == UnitOfEnergy.KILO_WATT_HOUR
    assert state.attributes.get("device_class") == SensorDeviceClass.ENERGY
    assert state.attributes.get("state_class") is SensorStateClass.TOTAL

    # 1 hour after last update, power sensor is unavailable
    now += timedelta(seconds=3600)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            STATE_UNAVAILABLE,
            {
                "device_class": SensorDeviceClass.POWER,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT,
            },
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state.state == STATE_UNAVAILABLE

    # 1 hour after last update, power sensor is back to normal
    # at 2 KiloWatts and stays for 1 hour += 2kWh
    now += timedelta(seconds=3600)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            2,
            {
                "device_class": SensorDeviceClass.POWER,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT,
            },
            force_update=True,
        )
        await hass.async_block_till_done()
    state = hass.states.get("sensor.integration")
    assert (
        round(float(state.state), config["sensor"]["round"]) == 3.0
        if method == "right"
        else 1.0
    )

    now += timedelta(seconds=3600)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            2,
            {
                "device_class": SensorDeviceClass.POWER,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT,
            },
            force_update=True,
        )
        await hass.async_block_till_done()
    state = hass.states.get("sensor.integration")
    assert (
        round(float(state.state), config["sensor"]["round"]) == 5.0
        if method == "right"
        else 3.0
    )


@pytest.mark.parametrize(
    ("round_options", "first", "second", "display_precision"),
    [
        pytest.param({"round": 0.0}, "1", "1", 0, id="zero"),
        pytest.param({"round": 2.0}, "0.62", "1.25", 2, id="two-decimals"),
        pytest.param({}, "0.624", "1.248", 2, id="omitted"),
    ],
)
async def test_rounding_precision(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    round_options: dict[str, float],
    first: str,
    second: str,
    display_precision: int,
) -> None:
    """Test that rounding the reported value preserves the accumulated integral."""
    options: dict[str, Any] = {
        "source": "sensor.power",
        "method": "left",
        "unit_time": "h",
        **round_options,
    }
    entry = MockConfigEntry(domain=DOMAIN, title="Integration", options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with freeze_time(dt_util.utcnow()) as freezer:
        await _update_source_sensor(hass, "0.624")
        freezer.tick(3600)
        await _update_source_sensor(hass, "0.624")
        assert hass.states.is_state("sensor.integration", first)

        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.is_state("sensor.integration", first)

        freezer.tick(3600)
        await _update_source_sensor(hass, "0.624")
        assert hass.states.is_state("sensor.integration", second)

    sensor = entity_registry.async_get("sensor.integration")
    assert sensor is not None
    assert sensor.options["sensor"]["suggested_display_precision"] == display_precision


@pytest.mark.parametrize(("precision", "expected"), [(2, "100.62"), (0, "101")])
async def test_restore_state(
    hass: HomeAssistant, precision: int, expected: str
) -> None:
    """Test integration sensor state is restored correctly."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "sensor.integration",
                    STATE_UNAVAILABLE,
                    {
                        "device_class": SensorDeviceClass.ENERGY,
                        "unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                    },
                ),
                {
                    "native_value": None,
                    "native_unit_of_measurement": "kWh",
                    "source_entity": "sensor.power",
                    "last_valid_state": "100.62",
                },
            ),
        ],
    )
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.power",
            "round": precision,
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state
    assert state.state == expected


@pytest.mark.parametrize(
    "extra_attributes",
    [
        {
            "native_unit_of_measurement": "kWh",
            "source_entity": "sensor.power",
            "last_valid_state": "100.00",
        },
        {
            "native_value": None,
            "native_unit_of_measurement": "kWh",
            "source_entity": "sensor.power",
            "last_valid_state": "None",
        },
    ],
)
async def test_restore_state_failed(hass: HomeAssistant, extra_attributes) -> None:
    """Test integration sensor state is restored correctly."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "sensor.integration",
                    STATE_UNAVAILABLE,
                    {
                        "device_class": SensorDeviceClass.ENERGY,
                        "unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                    },
                ),
                extra_attributes,
            ),
        ],
    )
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.power",
            "round": 2,
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "last_valid_state",
    [
        pytest.param(Decimal(0), id="zero"),
        pytest.param(Decimal("12.5"), id="non_zero"),
    ],
)
def test_extra_restore_state_data_roundtrip(last_valid_state: Decimal) -> None:
    """Test the extra restore state data survives a roundtrip, including a 0 state."""
    data = IntegrationSensorExtraStoredData(
        last_valid_state, "kWh", "sensor.power", last_valid_state
    )

    restored = IntegrationSensorExtraStoredData.from_dict(data.as_dict())

    assert restored is not None
    assert restored.native_value == last_valid_state
    assert restored.last_valid_state == last_valid_state


@pytest.mark.parametrize("extra_config", [{}, {"max_sub_interval": {"minutes": 9999}}])
@pytest.mark.parametrize("force_update", [False, True])
@pytest.mark.parametrize(
    ("sequence", "expected_states"),
    [
        # time, value, attributes
        (
            (
                (0, 0, {}),
                (20, 10, {}),
                (30, 30, {}),
                (40, 5, {}),
                (50, 5, {}),  # This fires a state report
                (60, 5, {}),  # This fires a state report
                (70, 0, {}),
            ),
            (0, 1.67, 5.0, 7.92, 8.75, 9.58, 10.0),
        ),
        (
            (
                (0, 0, {}),
                (20, 10, {}),
                (30, 30, {}),
                (40, 5, {}),
                (50, 5, {"foo": "bar"}),  # This fires a state change
                (60, 5, {"foo": "baz"}),  # This fires a state change
                (70, 0, {}),
            ),
            (0, 1.67, 5.0, 7.92, 8.75, 9.58, 10.0),
        ),
    ],
)
async def test_trapezoidal(
    hass: HomeAssistant,
    sequence: tuple[tuple[float, float, dict[str, Any], float], ...],
    force_update: bool,
    extra_config: dict[str, Any],
    expected_states: tuple[float, ...],
) -> None:
    """Test integration sensor state."""
    events: list[Event[EventStateChangedData]] = []

    @callback
    def _capture_event(event: Event) -> None:
        events.append(event)

    async_track_state_change_event(hass, "sensor.integration", _capture_event)

    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.power",
            "round": 2,
        }
        | extra_config
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.integration")
    assert state.state == STATE_UNKNOWN

    entity_id = config["sensor"]["source"]
    hass.states.async_set(entity_id, 0, {})
    await hass.async_block_till_done()
    state = hass.states.get("sensor.integration")
    assert state.state == STATE_UNKNOWN

    start_time = dt_util.utcnow()
    with freeze_time(start_time) as freezer:
        # Testing a power sensor with non-monotonic intervals and values
        for time, value, extra_attributes in sequence:
            freezer.move_to(start_time + timedelta(minutes=time))
            hass.states.async_set(
                entity_id,
                value,
                {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT}
                | extra_attributes,
                force_update=force_update,
            )

    await hass.async_block_till_done()
    await hass.async_block_till_done()
    states = [events[0].data["new_state"].state] + [
        round(float(event.data["new_state"].state), config["sensor"]["round"])
        for event in events[1:]
    ]
    assert states == ["unknown", *expected_states]

    state = events[-1].data["new_state"]
    assert state.attributes.get("unit_of_measurement") == UnitOfEnergy.KILO_WATT_HOUR


@pytest.mark.parametrize("extra_config", [{}, {"max_sub_interval": {"minutes": 9999}}])
@pytest.mark.parametrize("force_update", [False, True])
@pytest.mark.parametrize(
    ("sequence", "expected_states"),
    [
        (  # time, value, attributes, expected
            (
                (20, 10, {}),
                (30, 30, {}),
                (40, 5, {}),
                (50, 5, {}),  # This fires a state report
                (60, 5, {}),  # This fires a state report
                (70, 0, {}),
            ),
            (0, 1.67, 6.67, 7.5, 8.33, 9.17),
        ),
        (
            (
                (20, 10, {}),
                (30, 30, {}),
                (40, 5, {}),
                (50, 5, {"foo": "bar"}),
                (60, 5, {"foo": "baz"}),
                (70, 0, {}),
            ),
            (0, 1.67, 6.67, 7.5, 8.33, 9.17),
        ),
    ],
)
async def test_left(
    hass: HomeAssistant,
    sequence: tuple[tuple[float, float, dict[str, Any], float], ...],
    force_update: bool,
    extra_config: dict[str, Any],
    expected_states: tuple[float, ...],
) -> None:
    """Test integration sensor state with left Riemann method."""
    events: list[Event[EventStateChangedData]] = []

    @callback
    def _capture_event(event: Event) -> None:
        events.append(event)

    async_track_state_change_event(hass, "sensor.integration", _capture_event)

    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "method": "left",
            "source": "sensor.power",
            "round": 2,
        }
        | extra_config
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.integration")
    assert state.state == STATE_UNKNOWN

    entity_id = config["sensor"]["source"]
    hass.states.async_set(
        entity_id, 0, {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT}
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.integration")
    assert state.state == STATE_UNKNOWN

    # Testing a power sensor with non-monotonic intervals and values
    start_time = dt_util.utcnow()
    with freeze_time(start_time) as freezer:
        for time, value, extra_attributes in sequence:
            freezer.move_to(start_time + timedelta(minutes=time))
            hass.states.async_set(
                entity_id,
                value,
                {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT}
                | extra_attributes,
                force_update=force_update,
            )

    await hass.async_block_till_done()
    await hass.async_block_till_done()
    states = (
        [events[0].data["new_state"].state]
        + [events[1].data["new_state"].state]
        + [
            round(float(event.data["new_state"].state), config["sensor"]["round"])
            for event in events[2:]
        ]
    )
    assert states == ["unknown", "unknown", *expected_states]

    state = events[-1].data["new_state"]
    assert state.attributes.get("unit_of_measurement") == UnitOfEnergy.KILO_WATT_HOUR


@pytest.mark.parametrize("extra_config", [{}, {"max_sub_interval": {"minutes": 9999}}])
@pytest.mark.parametrize("force_update", [False, True])
@pytest.mark.parametrize(
    ("sequence", "expected_states"),
    [
        # time, value, attributes, expected
        (
            (
                (20, 10, {}),
                (30, 30, {}),
                (40, 5, {}),
                (50, 5, {}),  # This fires a state report
                (60, 5, {}),  # This fires a state report
                (70, 0, {}),
            ),
            (3.33, 8.33, 9.17, 10.0, 10.83),
        ),
        (
            (
                (20, 10, {}),
                (30, 30, {}),
                (40, 5, {}),
                (50, 5, {"foo": "bar"}),  # This fires a state change
                (60, 5, {"foo": "baz"}),  # This fires a state change
                (70, 0, {}),
            ),
            (3.33, 8.33, 9.17, 10.0, 10.83),
        ),
    ],
)
async def test_right(
    hass: HomeAssistant,
    sequence: tuple[tuple[float, float, dict[str, Any], float], ...],
    force_update: bool,
    extra_config: dict[str, Any],
    expected_states: tuple[float, ...],
) -> None:
    """Test integration sensor state with right Riemann method."""
    events: list[Event[EventStateChangedData]] = []

    @callback
    def _capture_event(event: Event) -> None:
        events.append(event)

    async_track_state_change_event(hass, "sensor.integration", _capture_event)

    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "method": "right",
            "source": "sensor.power",
            "round": 2,
        }
        | extra_config
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.integration")
    assert state.state == STATE_UNKNOWN

    entity_id = config["sensor"]["source"]
    hass.states.async_set(
        entity_id, 0, {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT}
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.integration")
    assert state.state == STATE_UNKNOWN

    # Testing a power sensor with non-monotonic intervals and values
    start_time = dt_util.utcnow()
    with freeze_time(start_time) as freezer:
        for time, value, extra_attributes in sequence:
            freezer.move_to(start_time + timedelta(minutes=time))
            hass.states.async_set(
                entity_id,
                value,
                {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT}
                | extra_attributes,
                force_update=force_update,
            )

    await hass.async_block_till_done()
    await hass.async_block_till_done()
    states = (
        [events[0].data["new_state"].state]
        + [events[1].data["new_state"].state]
        + [
            round(float(event.data["new_state"].state), config["sensor"]["round"])
            for event in events[2:]
        ]
    )
    assert states == ["unknown", "unknown", *expected_states]

    state = events[-1].data["new_state"]
    assert state.attributes.get("unit_of_measurement") == UnitOfEnergy.KILO_WATT_HOUR


async def test_prefix(hass: HomeAssistant) -> None:
    """Test integration sensor state using a power source."""
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.power",
            "round": 2,
            "unit_prefix": "k",
        }
    }

    assert await async_setup_component(hass, "sensor", config)

    entity_id = config["sensor"]["source"]
    hass.states.async_set(entity_id, 1000, {"unit_of_measurement": UnitOfPower.WATT})
    await hass.async_block_till_done()

    now = dt_util.utcnow() + timedelta(seconds=3600)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            1000,
            {"unit_of_measurement": UnitOfPower.WATT},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None

    # Testing a power sensor at 1000 Watts for 1hour = 1kWh
    assert round(float(state.state), config["sensor"]["round"]) == 1.0
    assert state.attributes.get("unit_of_measurement") == UnitOfEnergy.KILO_WATT_HOUR


async def test_suffix(hass: HomeAssistant) -> None:
    """Test integration sensor state using a network counter source."""
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.bytes_per_second",
            "round": 2,
            "unit_prefix": "k",
            "unit_time": UnitOfTime.SECONDS,
        }
    }

    assert await async_setup_component(hass, "sensor", config)

    entity_id = config["sensor"]["source"]
    hass.states.async_set(
        entity_id,
        1000,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfDataRate.BYTES_PER_SECOND},
    )
    await hass.async_block_till_done()

    now = dt_util.utcnow() + timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            1000,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfDataRate.BYTES_PER_SECOND},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None

    # Testing a network speed sensor at 1000 bytes/s over 10s  = 10kbytes
    assert round(float(state.state)) == 10
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfInformation.KILOBYTES
    )


async def test_suffix_2(hass: HomeAssistant) -> None:
    """Test integration sensor state."""
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.cubic_meters_per_hour",
            "round": 2,
            "unit_time": UnitOfTime.HOURS,
        }
    }

    assert await async_setup_component(hass, "sensor", config)

    entity_id = config["sensor"]["source"]
    hass.states.async_set(
        entity_id, 1000, {EntityStateAttribute.UNIT_OF_MEASUREMENT: "m³/h"}
    )
    await hass.async_block_till_done()

    now = dt_util.utcnow() + timedelta(hours=1)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            1000,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "m³/h"},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None

    # Testing a flow sensor at 1000 m³/h over 1h = 1000 m³
    assert round(float(state.state)) == 1000
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "m³"


async def test_units(hass: HomeAssistant) -> None:
    """Test integration sensor units using a power source."""
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.power",
        }
    }

    assert await async_setup_component(hass, "sensor", config)

    entity_id = config["sensor"]["source"]
    # This replicates the current sequence when HA starts up in a real runtime
    # by updating the base sensor state before the base sensor's units
    # or state have been correctly populated.  Those interim updates
    # include states of None and Unknown
    hass.states.async_set(entity_id, 100, {"unit_of_measurement": None})
    await hass.async_block_till_done()
    hass.states.async_set(entity_id, 200, {"unit_of_measurement": None})
    await hass.async_block_till_done()
    hass.states.async_set(entity_id, 300, {"unit_of_measurement": UnitOfPower.WATT})
    await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None

    # Testing the sensor ignored the source sensor's units until
    # they became valid
    assert state.attributes.get("unit_of_measurement") == UnitOfEnergy.WATT_HOUR

    # When source state goes to None / Unknown, expect an early exit without
    # changes to the state or unit_of_measurement
    hass.states.async_set(entity_id, None, {"unit_of_measurement": UnitOfPower.WATT})
    await hass.async_block_till_done()

    new_state = hass.states.get("sensor.integration")
    assert state == new_state
    assert state.attributes.get("unit_of_measurement") == UnitOfEnergy.WATT_HOUR

    # When source state goes to unavailable, expect sensor to also become unavailable
    hass.states.async_set(entity_id, STATE_UNAVAILABLE, None)
    await hass.async_block_till_done()

    new_state = hass.states.get("sensor.integration")
    assert new_state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("source_config", "extra_config", "expected_class"),
    [
        (
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "m³/h"},
            {
                "source": "sensor.cubic_meters_per_hour",
                "unit_time": UnitOfTime.HOURS,
                "device_class": SensorDeviceClass.WATER,
            },
            SensorDeviceClass.WATER,
        ),
        (
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "m³/h"},
            {
                "source": "sensor.cubic_meters_per_hour",
                "unit_time": UnitOfTime.HOURS,
                "device_class": SensorDeviceClass.ENERGY,
            },
            None,
        ),
        (
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "m³/h"},
            {
                "source": "sensor.cubic_meters_per_hour",
                "unit_time": UnitOfTime.HOURS,
            },
            None,
        ),
        (
            {
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT,
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.POWER,
            },
            {
                "source": "sensor.power",
                "unit_time": UnitOfTime.HOURS,
                "device_class": SensorDeviceClass.WATER,
            },
            SensorDeviceClass.ENERGY,
        ),
        (
            {
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT,
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.POWER,
            },
            {
                "source": "sensor.power",
                "unit_time": UnitOfTime.HOURS,
            },
            SensorDeviceClass.ENERGY,
        ),
        (
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "m³/h"},
            {
                "source": "sensor.cubic_meters_per_hour",
                "unit_time": UnitOfTime.HOURS,
                "device_class": SensorDeviceClass.DATE,
            },
            None,
        ),
        (
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "m³/h"},
            {
                "source": "sensor.cubic_meters_per_hour",
                "unit_time": UnitOfTime.HOURS,
                "device_class": SensorDeviceClass.MONETARY,
            },
            SensorDeviceClass.MONETARY,
        ),
        (
            {
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT,
                EntityStateAttribute.DEVICE_CLASS: "NotADeviceClass",
            },
            {
                "source": "sensor.bad_sensor_class",
                "unit_time": UnitOfTime.HOURS,
            },
            None,
        ),
    ],
)
async def test_device_class_user(
    hass: HomeAssistant,
    source_config: dict[str, Any],
    extra_config: dict[str, Any],
    expected_class: SensorDeviceClass | None,
) -> None:
    """Test the user-supplied device class hint is applied based on unit and state class compatibility."""

    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "method": "trapezoidal",
            "round": 2,
        }
        | extra_config,
    }

    assert await async_setup_component(hass, "sensor", config)

    entity_id = config["sensor"]["source"]

    await _setup_device_class_test(hass, entity_id)

    hass.states.async_set(entity_id, 300, source_config, force_update=True)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None

    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == expected_class


async def test_device_class_user_incompatible_logs_warning(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test an incompatible configured device class logs a warning."""
    caplog.set_level("WARNING", logger="homeassistant.components.integration.sensor")
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.cubic_meters_per_hour",
            "round": 2,
            "method": "trapezoidal",
            "unit_time": UnitOfTime.HOURS,
            "device_class": SensorDeviceClass.ENERGY,
        }
    }
    assert await async_setup_component(hass, "sensor", config)

    entity_id = config["sensor"]["source"]

    await _setup_device_class_test(hass, entity_id)

    hass.states.async_set(
        entity_id,
        300,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: "m³/h"},
        force_update=True,
    )

    await hass.async_block_till_done()

    assert "Specified device class" in caplog.text


@pytest.mark.parametrize("method", ["trapezoidal", "left", "right"])
async def test_device_class(hass: HomeAssistant, method) -> None:
    """Test integration sensor units using a power source."""
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.power",
            "method": method,
        }
    }

    assert await async_setup_component(hass, "sensor", config)

    entity_id = config["sensor"]["source"]

    await _setup_device_class_test(hass, entity_id)

    hass.states.async_set(
        entity_id,
        300,
        {
            "device_class": SensorDeviceClass.POWER,
            "unit_of_measurement": UnitOfPower.WATT,
        },
        force_update=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None
    # Testing the sensor ignored the source sensor's device class until
    # it became valid
    assert state.attributes.get("device_class") == SensorDeviceClass.ENERGY


@pytest.mark.parametrize(
    ("method", "expected_states"),
    [
        ("trapezoidal", [STATE_UNKNOWN, "0.500", "0.500"]),
        ("left", [STATE_UNKNOWN, "0.000", "1.000"]),
        ("right", ["0.000", "1.000", "1.000"]),
    ],
)
async def test_calc_errors(
    hass: HomeAssistant, method: str, expected_states: list[str]
) -> None:
    """Test integration sensor units using a power source."""
    config = {
        "sensor": {
            "platform": "integration",
            "name": "integration",
            "source": "sensor.power",
            "method": method,
        }
    }

    assert await async_setup_component(hass, "sensor", config)

    entity_id = config["sensor"]["source"]

    now = dt_util.utcnow()
    hass.states.async_set(entity_id, None, {})
    await hass.async_block_till_done()

    # With the source sensor in a None state, the Reimann sensor should be
    # unknown
    state = hass.states.get("sensor.integration")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    # Moving from an unknown state to a value is a calc error and should
    # not change the value of the Reimann sensor, unless the method used is "right".
    now += timedelta(seconds=3600)
    with freeze_time(now):
        hass.states.async_set(entity_id, 0, {"device_class": None})
        await hass.async_block_till_done()
    await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None
    assert state.state == expected_states[0]

    # With the source sensor updated successfully, the Reimann sensor
    # should have a zero (known) value.
    now += timedelta(seconds=3600)
    with freeze_time(now):
        hass.states.async_set(entity_id, 1, {"device_class": None})
        await hass.async_block_till_done()
    await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None
    assert state.state == expected_states[1]

    # Set the source sensor back to a non numeric state
    now += timedelta(seconds=3600)
    with freeze_time(now):
        hass.states.async_set(entity_id, "unexpected", {"device_class": None})
        await hass.async_block_till_done()
    await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert state is not None
    assert state.state == expected_states[2]


async def test_device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test for source entity device for Riemann sum integral."""
    source_config_entry = MockConfigEntry()
    source_config_entry.add_to_hass(hass)
    source_device_entry = device_registry.async_get_or_create(
        config_entry_id=source_config_entry.entry_id,
        identifiers={("sensor", "identifier_test")},
        connections={("mac", "30:31:32:33:34:35")},
    )
    source_entity = entity_registry.async_get_or_create(
        "sensor",
        "test",
        "source",
        config_entry=source_config_entry,
        device_id=source_device_entry.id,
    )
    await hass.async_block_till_done()
    assert entity_registry.async_get("sensor.mock_title") is not None

    integration_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "method": "trapezoidal",
            "name": "integration",
            "round": 1.0,
            "source": "sensor.mock_title",
            "unit_prefix": "k",
            "unit_time": "min",
        },
        title="Integration",
    )

    integration_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(integration_config_entry.entry_id)
    await hass.async_block_till_done()

    integration_entity = entity_registry.async_get("sensor.mock_title_integration")
    assert integration_entity is not None
    assert integration_entity.device_id == source_entity.device_id


async def test_device_id_yaml(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test no device is set for a YAML-configured Riemann sum integral."""
    source_config_entry = MockConfigEntry()
    source_config_entry.add_to_hass(hass)
    source_device_entry = device_registry.async_get_or_create(
        config_entry_id=source_config_entry.entry_id,
        identifiers={("sensor", "identifier_test")},
        connections={("mac", "30:31:32:33:34:35")},
    )
    entity_registry.async_get_or_create(
        "sensor",
        "test",
        "source",
        config_entry=source_config_entry,
        device_id=source_device_entry.id,
    )
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": {
                "platform": "integration",
                "name": "integration",
                "source": "sensor.test_source",
                "method": "right",
                "unique_id": "integration_yaml",
            }
        },
    )
    await hass.async_block_till_done()

    integration_entity = entity_registry.async_get("sensor.integration")
    assert integration_entity is not None
    assert integration_entity.device_id is None
    assert "attempts to attach a device to an entity" not in caplog.text


def _integral_sensor_config(max_sub_interval: dict[str, int] | None) -> dict[str, Any]:
    sensor = {
        "platform": "integration",
        "name": "integration",
        "source": "sensor.power",
        "method": "right",
    }
    if max_sub_interval is not None:
        sensor["max_sub_interval"] = max_sub_interval
    return {"sensor": sensor}


async def _setup_integral_sensor(
    hass: HomeAssistant, max_sub_interval: dict[str, int] | None
) -> None:
    await async_setup_component(
        hass, "sensor", _integral_sensor_config(max_sub_interval=max_sub_interval)
    )
    await hass.async_block_till_done()


async def _setup_device_class_test(hass: HomeAssistant, entity_id: str) -> None:
    # This replicates the current sequence when HA starts up in a real runtime
    # by updating the base sensor state before the base sensor's units
    # or state have been correctly populated.  Those interim updates
    # include states of None and Unknown
    hass.states.async_set(entity_id, STATE_UNKNOWN, {})
    await hass.async_block_till_done()
    hass.states.async_set(
        entity_id, 100, {"device_class": None, "unit_of_measurement": None}
    )
    await hass.async_block_till_done()
    hass.states.async_set(
        entity_id, 200, {"device_class": None, "unit_of_measurement": None}
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.integration")
    assert "device_class" not in state.attributes


async def _update_source_sensor(hass: HomeAssistant, value: int | str) -> None:
    hass.states.async_set(
        _integral_sensor_config(max_sub_interval=DEFAULT_MAX_SUB_INTERVAL)["sensor"][
            "source"
        ],
        value,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT},
        force_update=True,
    )
    await hass.async_block_till_done()


async def test_on_valid_source_expect_update_on_time(
    hass: HomeAssistant,
) -> None:
    """Test whether time based integration updates the integral on a valid source."""
    start_time = dt_util.utcnow()

    with freeze_time(start_time) as freezer:
        await _setup_integral_sensor(hass, max_sub_interval=DEFAULT_MAX_SUB_INTERVAL)
        await _update_source_sensor(hass, 100)
        state_before_max_sub_interval_exceeded = hass.states.get("sensor.integration")

        freezer.tick(61)
        async_fire_time_changed(hass, dt_util.now())
        await hass.async_block_till_done()

        state = hass.states.get("sensor.integration")
        assert (
            condition.async_numeric_state(hass, state_before_max_sub_interval_exceeded)
            is False
        )
        assert state_before_max_sub_interval_exceeded.state != state.state
        assert condition.async_numeric_state(hass, state) is True
        assert float(state.state) > 1.69  # approximately 100 * 61 / 3600
        assert float(state.state) < 1.8


async def test_on_0_source_expect_0_and_update_when_source_gets_positive(
    hass: HomeAssistant,
) -> None:
    """Test time based integration updates integral on valid zero source."""
    start_time = dt_util.utcnow()

    with freeze_time(start_time) as freezer:
        await _setup_integral_sensor(hass, max_sub_interval=DEFAULT_MAX_SUB_INTERVAL)
        await _update_source_sensor(hass, 0)
        await hass.async_block_till_done()

        # wait one minute and one second
        freezer.tick(61)
        async_fire_time_changed(hass, dt_util.now())
        await hass.async_block_till_done()

        state = hass.states.get("sensor.integration")

        assert condition.async_numeric_state(hass, state) is True
        assert float(state.state) == 0  # integral is 0 after integration of 0

        # wait one second and update state
        freezer.tick(1)
        async_fire_time_changed(hass, dt_util.now())
        await _update_source_sensor(hass, 100)
        await hass.async_block_till_done()

        state = hass.states.get("sensor.integration")

        # approx 100*1/3600 (right method after 1 second since last integration)
        assert 0.027 < float(state.state) < 0.029


async def test_on_unvailable_source_expect_no_update_on_time(
    hass: HomeAssistant,
) -> None:
    """Test time based integration handles source unavailability."""

    start_time = dt_util.utcnow()
    with freeze_time(start_time) as freezer:
        await _setup_integral_sensor(hass, max_sub_interval=DEFAULT_MAX_SUB_INTERVAL)
        await _update_source_sensor(hass, 100)
        freezer.tick(61)
        async_fire_time_changed(hass, dt_util.now())
        await hass.async_block_till_done()

        state = hass.states.get("sensor.integration")
        assert condition.async_numeric_state(hass, state) is True

        await _update_source_sensor(hass, STATE_UNAVAILABLE)
        await hass.async_block_till_done()

        freezer.tick(61)
        async_fire_time_changed(hass, dt_util.now())
        await hass.async_block_till_done()

        state = hass.states.get("sensor.integration")
        assert condition.state(hass, state, STATE_UNAVAILABLE) is True


async def test_on_statechanges_source_expect_no_update_on_time(
    hass: HomeAssistant,
) -> None:
    """Test whether state changes cancel time based integration."""

    start_time = dt_util.utcnow()
    with freeze_time(start_time) as freezer:
        await _setup_integral_sensor(hass, max_sub_interval=DEFAULT_MAX_SUB_INTERVAL)
        await _update_source_sensor(hass, 100)

        freezer.tick(30)
        await hass.async_block_till_done()
        await _update_source_sensor(hass, 101)

        state_after_30s = hass.states.get("sensor.integration")
        assert condition.async_numeric_state(hass, state_after_30s) is True

        freezer.tick(35)
        async_fire_time_changed(hass, dt_util.now())
        await hass.async_block_till_done()
        state_after_65s = hass.states.get("sensor.integration")
        assert (dt_util.now() - start_time).total_seconds() > 60
        # No state change because the timer was cancelled because of an update after 30s
        assert state_after_65s == state_after_30s

        freezer.tick(35)
        async_fire_time_changed(hass, dt_util.now())
        await hass.async_block_till_done()
        state_after_105s = hass.states.get("sensor.integration")
        # Update based on time
        assert float(state_after_105s.state) > float(state_after_65s.state)


async def test_on_no_max_sub_interval_expect_no_timebased_updates(
    hass: HomeAssistant,
) -> None:
    """Test integral not updated by time without max_sub_interval."""

    start_time = dt_util.utcnow()
    with freeze_time(start_time) as freezer:
        await _setup_integral_sensor(hass, max_sub_interval=None)
        await _update_source_sensor(hass, 100)
        await hass.async_block_till_done()
        await _update_source_sensor(hass, 101)
        await hass.async_block_till_done()

        state_after_last_state_change = hass.states.get("sensor.integration")

        assert (
            condition.async_numeric_state(hass, state_after_last_state_change) is True
        )

        freezer.tick(100)
        async_fire_time_changed(hass, dt_util.now())
        await hass.async_block_till_done()
        state_after_100s = hass.states.get("sensor.integration")
        assert state_after_100s == state_after_last_state_change


async def test_no_integration_while_stopping(
    hass: HomeAssistant,
) -> None:
    """Test integral does not advance once Home Assistant is stopping."""
    start_time = dt_util.utcnow()
    with freeze_time(start_time) as freezer:
        await _setup_integral_sensor(hass, max_sub_interval=DEFAULT_MAX_SUB_INTERVAL)
        await _update_source_sensor(hass, 100)

        freezer.tick(30)
        async_fire_time_changed(hass, dt_util.now())
        await _update_source_sensor(hass, 100)

        state_before_stop = hass.states.get("sensor.integration")
        assert state_before_stop is not None
        assert float(state_before_stop.state) > 0

        hass.set_state(CoreState.stopping)

        freezer.tick(30)
        async_fire_time_changed(hass, dt_util.now())
        await _update_source_sensor(hass, 200)

        state_after_event = hass.states.get("sensor.integration")
        assert state_after_event is not None
        assert state_after_event.state == state_before_stop.state

        freezer.tick(61)
        async_fire_time_changed(hass, dt_util.now())
        await hass.async_block_till_done()

        state_after_timer = hass.states.get("sensor.integration")
        assert state_after_timer is not None
        assert state_after_timer.state == state_before_stop.state


@pytest.mark.parametrize(
    "source_state",
    [
        pytest.param(
            ("100", {"device_class": "power", "unit_of_measurement": "W"}),
            id="available",
        ),
        pytest.param((STATE_UNKNOWN, {}), id="unknown"),
        pytest.param(None, id="missing"),
    ],
)
@pytest.mark.freeze_time("2026-01-01 00:00:00+00:00")
async def test_restore_state_keeps_selected_unit(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    source_state: tuple[str, dict[str, str]] | None,
) -> None:
    """Test the first state after a restart is in the unit selected by the user."""
    entry = entity_registry.async_get_or_create(
        "sensor", "integration", "very_unique", suggested_object_id="integration"
    )
    entity_registry.async_update_entity_options(
        entry.entity_id, "sensor", {"unit_of_measurement": "kWh"}
    )
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "sensor.integration",
                    "734.213",
                    # The published device class can differ from the sensor's own
                    {"device_class": "energy_storage", "unit_of_measurement": "kWh"},
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "734213",
                    },
                    "native_unit_of_measurement": "Wh",
                    "source_entity": "sensor.power",
                    "last_valid_state": "734213",
                    "device_class": "energy",
                },
            )
        ],
    )
    if source_state is not None:
        hass.states.async_set("sensor.power", *source_state)
    states: list[tuple[str, str | None]] = []

    @callback
    def record(event: Event[EventStateChangedData]) -> None:
        if (new_state := event.data["new_state"]) is not None:
            states.append(
                (new_state.state, new_state.attributes.get("unit_of_measurement"))
            )

    async_track_state_change_event(hass, "sensor.integration", record)
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": {
                "platform": "integration",
                "name": "integration",
                "unique_id": "very_unique",
                "source": "sensor.power",
                "round": 3,
            }
        },
    )
    await hass.async_block_till_done()

    # The unit is kept while the source has no value
    hass.states.async_set("sensor.power", STATE_UNKNOWN, {})
    await hass.async_block_till_done()
    hass.states.async_set(
        "sensor.power",
        "100",
        {"device_class": "power", "unit_of_measurement": "W"},
    )
    await hass.async_block_till_done()
    assert states
    assert {(round(float(state), 3), unit) for state, unit in states} == {
        (734.213, "kWh")
    }

    await async_mock_restore_state_shutdown_restart(hass)
    restored = IntegrationSensorExtraStoredData.from_dict(
        hass_storage[RESTORE_STATE_KEY]["data"][0]["extra_data"]
    )
    assert restored is not None
    assert restored.device_class is SensorDeviceClass.ENERGY

    # The selected unit is not used if the source has a value without a unit
    states.clear()
    hass.states.async_set("sensor.power", "100", {})
    await hass.async_block_till_done()
    assert {(round(float(state), 3), unit) for state, unit in states} == {
        (734213, None)
    }
