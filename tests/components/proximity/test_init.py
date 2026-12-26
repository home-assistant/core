"""The tests for the Proximity component."""

import asyncio
from datetime import timedelta
import logging
import math
import random
from typing import Any
from unittest.mock import patch

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.proximity.const import (
    CONF_IGNORED_ZONES,
    CONF_MIN_SPEED,
    CONF_TRACKED_ENTITIES,
    DEFAULT_MIN_SPEED,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import (
    CONF_ZONE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    __version__ as HA_VERSION,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util, slugify


async def async_setup_single_entry(
    hass: HomeAssistant,
    zone: str,
    tracked_entities: list[str],
    ignored_zones: list[str],
    min_speed: float = DEFAULT_MIN_SPEED,
) -> MockConfigEntry:
    """Set up the proximity component with a single entry."""
    mock_config = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        version=3,
        options={
            CONF_ZONE: zone,
            CONF_TRACKED_ENTITIES: tracked_entities,
            CONF_IGNORED_ZONES: ignored_zones,
            CONF_MIN_SPEED: min_speed,
        },
    )
    mock_config.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config.entry_id)
    await hass.async_block_till_done()
    return mock_config


@pytest.mark.parametrize(
    "config",
    [
        {
            CONF_IGNORED_ZONES: ["zone.work"],
            CONF_TRACKED_ENTITIES: ["device_tracker.test1", "device_tracker.test2"],
            CONF_ZONE: "zone.home",
        },
        {
            CONF_IGNORED_ZONES: [],
            CONF_TRACKED_ENTITIES: ["device_tracker.test1"],
            CONF_ZONE: "zone.work",
        },
    ],
)
async def test_proximities(hass: HomeAssistant, config: dict) -> None:
    """Test a list of proximities."""
    title = hass.states.get(config[CONF_ZONE]).name
    mock_config = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        version=3,
        options=config,
    )
    mock_config.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config.entry_id)
    await hass.async_block_till_done()

    zone_name = slugify(title)

    # sensor entities
    state = hass.states.get(f"sensor.{zone_name}_nearest_device")
    assert state.state == STATE_UNKNOWN

    for device in config[CONF_TRACKED_ENTITIES]:
        entity_base_name = f"sensor.{zone_name}_{slugify(device.split('.')[-1])}"
        state = hass.states.get(f"{entity_base_name}_distance")
        assert state.state == STATE_UNAVAILABLE
        state = hass.states.get(f"{entity_base_name}_direction_of_travel")
        assert state.state == STATE_UNAVAILABLE


async def test_device_tracker_test1_in_zone(hass: HomeAssistant) -> None:
    """Test for tracker in zone."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    hass.states.async_set(
        "device_tracker.test1",
        "home",
        {"friendly_name": "test1", "latitude": 2.1, "longitude": 1.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "0"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == "arrived"


async def test_device_tracker_test1_away(hass: HomeAssistant) -> None:
    """Test for tracker state away."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
    )

    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN


async def test_device_tracker_test1_awayfurther(
    hass: HomeAssistant, config_zones, freezer: FrozenDateTimeFactory
) -> None:
    """Test for tracker state away further."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    freezer.tick(timedelta(minutes=1))
    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 40.1, "longitude": 20.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "4625254"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == "away_from"


async def test_device_tracker_test1_awaycloser(
    hass: HomeAssistant, config_zones, freezer: FrozenDateTimeFactory
) -> None:
    """Test for tracker state away closer."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 40.1, "longitude": 20.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "4625254"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    freezer.tick(timedelta(minutes=1))
    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == "towards"


async def test_all_device_trackers_in_ignored_zone(hass: HomeAssistant) -> None:
    """Test for tracker in ignored zone."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    hass.states.async_set("device_tracker.test1", "work", {"friendly_name": "test1"})
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == STATE_UNKNOWN
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN


async def test_device_tracker_test1_no_coordinates(hass: HomeAssistant) -> None:
    """Test for tracker with no coordinates."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    hass.states.async_set(
        "device_tracker.test1", "not_home", {"friendly_name": "test1"}
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == STATE_UNKNOWN
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN


async def test_device_tracker_test1_awayfurther_a_bit(hass: HomeAssistant) -> None:
    """Test for tracker states."""
    await async_setup_single_entry(
        hass, "zone.home", ["device_tracker.test1"], ["zone.work"]
    )

    with freeze_time(dt_util.utcnow()) as freeze_now:
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 20.1000001, "longitude": 10.1000001},
        )
        await hass.async_block_till_done()

        # sensor entities
        state = hass.states.get("sensor.home_nearest_device")
        assert state.state == "test1"

        entity_base_name = "sensor.home_test1"
        state = hass.states.get(f"{entity_base_name}_distance")
        assert state.state == "2218742"
        state = hass.states.get(f"{entity_base_name}_direction_of_travel")
        assert state.state == STATE_UNKNOWN

        freeze_now.tick(timedelta(seconds=5))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 20.1000002, "longitude": 10.1000002},
        )
        await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == "stationary"


def _set_position(
    hass: HomeAssistant,
    entity_id: str,
    x: float,
    y: float,
    noise: random.Random | None = None,
    state: str = "not_home",
) -> None:
    """Put a tracker x metres east and y metres north of zone.home.

    With *noise*, simulate GPS errors: 5 m, and 30 m for one fix in twenty.
    """
    home = hass.states.get("zone.home")
    assert home is not None
    latitude = home.attributes["latitude"]
    longitude = home.attributes["longitude"]
    if noise is not None:
        sigma = 30.0 if noise.random() < 0.05 else 5.0
        x += noise.gauss(0, sigma)
        y += noise.gauss(0, sigma)
    hass.states.async_set(
        entity_id,
        state,
        {
            "friendly_name": entity_id.split(".")[1],
            "latitude": latitude + y / 111_320,
            "longitude": longitude + x / (111_320 * math.cos(math.radians(latitude))),
        },
    )


async def test_device_tracker_test1_decay(hass: HomeAssistant) -> None:
    """Test the speed decays to 0 within 10 minutes once the tracker stops."""
    await async_setup_single_entry(
        hass, "zone.home", ["device_tracker.test1"], ["zone.work"]
    )
    entity_base_name = "sensor.home_test1"

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
        )
        await hass.async_block_till_done()

        # Only one position so far: speed and direction are unknown.
        state = hass.states.get("sensor.home_nearest_device")
        assert state.state == "test1"
        state = hass.states.get(f"{entity_base_name}_distance")
        assert state.state == "2218742"
        state = hass.states.get(f"{entity_base_name}_direction_of_travel")
        assert state.state == STATE_UNKNOWN
        state = hass.states.get(f"{entity_base_name}_speed")
        assert state.state == STATE_UNKNOWN

        # Without a decay timer nothing changes while the tracker is silent.
        freeze_now.tick(timedelta(seconds=180))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        state = hass.states.get(f"{entity_base_name}_speed")
        assert state.state == STATE_UNKNOWN

        # Second position, about 7.6 km further away, 180 s after the first.
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 20.15, "longitude": 10.15},
        )
        await hass.async_block_till_done()

        state = hass.states.get(f"{entity_base_name}_distance")
        assert state.state == "2226060"
        state = hass.states.get(f"{entity_base_name}_direction_of_travel")
        assert state.state == "away_from"
        state = hass.states.get(f"{entity_base_name}_speed")
        assert float(state.state) == pytest.approx(42.3, abs=0.1)

        # The tracker stays silent.  Every 120 s a decay refresh spreads the
        # same path over a longer time.
        for seconds, expected_speed in ((120, 25.4), (240, 18.1), (360, 14.1)):
            freeze_now.tick(timedelta(seconds=120))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done()

            state = hass.states.get(f"{entity_base_name}_direction_of_travel")
            assert state.state == "away_from", seconds
            state = hass.states.get(f"{entity_base_name}_speed")
            assert float(state.state) == pytest.approx(expected_speed, abs=0.1), seconds

        # The first position is now 10 minutes old and leaves the history: the
        # speed is exactly 0, the entity stationary.
        freeze_now.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

        state = hass.states.get(f"{entity_base_name}_direction_of_travel")
        assert state.state == "stationary"
        state = hass.states.get(f"{entity_base_name}_speed")
        assert float(state.state) == 0.0


async def test_speed_uses_state_timestamps(hass: HomeAssistant) -> None:
    """Test the speed is based on when positions were reported, not processed."""
    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        # The tracker already has a position when the integration is set up.
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
        )
        await hass.async_block_till_done()

        freeze_now.tick(timedelta(minutes=5))
        await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 20.15, "longitude": 10.15},
        )
        await hass.async_block_till_done()

        # About 7.6 km travelled in 5 minutes, not in the zero seconds that
        # elapsed between the setup and the second position.
        state = hass.states.get("sensor.home_test1_speed")
        assert float(state.state) == pytest.approx(25.4, abs=0.1)
        state = hass.states.get("sensor.home_test1_direction_of_travel")
        assert state.state == "away_from"


@pytest.mark.parametrize(
    ("min_speed", "expected_direction"),
    [(0.5, "away_from"), (5, "stationary")],
)
async def test_min_speed(
    hass: HomeAssistant, min_speed: float, expected_direction: str
) -> None:
    """Test the minimum speed option decides when a tracker is stationary."""
    await async_setup_single_entry(
        hass, "zone.home", ["device_tracker.test1"], [], min_speed=min_speed
    )

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
        )
        await hass.async_block_till_done()

        freeze_now.tick(timedelta(minutes=5))
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 20.105, "longitude": 10.105},
        )
        await hass.async_block_till_done()

    # The tracker moves at about 2.5 m/s.
    state = hass.states.get("sensor.home_test1_speed")
    assert float(state.state) == pytest.approx(2.5, abs=0.1)
    state = hass.states.get("sensor.home_test1_direction_of_travel")
    assert state.state == expected_direction


async def test_leaving_the_zone_sideways_is_moving_away(hass: HomeAssistant) -> None:
    """Test leaving the zone sideways is reported as moving away, not as 'arrived'."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    home = hass.states.get("zone.home")
    home_lat = home.attributes["latitude"]
    home_lon = home.attributes["longitude"]
    lon_per_lat = 1 / math.cos(math.radians(home_lat))

    # In a local frame (degrees of latitude) with home at the origin, go from
    # A = (-0.2, 0) to home, then to C = (-0.1, 0.1).  C lies on the circle
    # with diameter A-home, so the displacement A -> C is perpendicular to the
    # direction from C to home.  C is reported shortly after home, which makes
    # A the reference of the displacement.
    def position(x: float, y: float) -> dict[str, Any]:
        return {
            "friendly_name": "test1",
            "latitude": home_lat + y,
            "longitude": home_lon + x * lon_per_lat,
        }

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        hass.states.async_set("device_tracker.test1", "not_home", position(-0.2, 0))
        await hass.async_block_till_done()

        freeze_now.tick(timedelta(seconds=60))
        hass.states.async_set("device_tracker.test1", "home", position(0, 0))
        await hass.async_block_till_done()

        state = hass.states.get("sensor.home_test1_direction_of_travel")
        assert state.state == "arrived"

        freeze_now.tick(timedelta(seconds=10))
        hass.states.async_set("device_tracker.test1", "not_home", position(-0.1, 0.1))
        await hass.async_block_till_done()

    # The displacement is perpendicular to the direction of the zone, but the
    # tracker has left the zone: it is moving away, not 'arrived' or unknown.
    state = hass.states.get("sensor.home_test1_direction_of_travel")
    assert state.state == "away_from"


async def test_movement_after_long_silence(hass: HomeAssistant) -> None:
    """Test a tracker moving after a long silence is detected at its first position."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    noise = random.Random(5)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        # A stationary tracker, which then goes silent for 20 minutes.
        for _ in range(3):
            _set_position(hass, "device_tracker.test1", 3000, 0, noise)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(minutes=1))
        freeze_now.tick(timedelta(minutes=20))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

        state = hass.states.get("sensor.home_test1_direction_of_travel")
        assert state.state == "stationary"

        # Its first position afterwards is 2 km closer to the zone: the last
        # known position is the reference, no second position is needed.
        _set_position(hass, "device_tracker.test1", 1000, 0)
        await hass.async_block_till_done()

        state = hass.states.get("sensor.home_test1_direction_of_travel")
        assert state.state == "towards"
        # 2 km in the 21 minutes since the last known position.
        state = hass.states.get("sensor.home_test1_speed")
        assert float(state.state) == pytest.approx(1.6, abs=0.1)

        # It goes silent again: the speed is back to 0 within 10 minutes.
        for _ in range(5):
            freeze_now.tick(timedelta(minutes=2))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done()

        state = hass.states.get("sensor.home_test1_direction_of_travel")
        assert state.state == "stationary"
        state = hass.states.get("sensor.home_test1_speed")
        assert float(state.state) == 0.0


async def test_noisy_stationary_tracker_stays_stationary(hass: HomeAssistant) -> None:
    """Test GPS noise from a tracker reporting every 5 s is not movement."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    noise = random.Random(1)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for second in range(0, 20 * 60, 5):
            _set_position(hass, "device_tracker.test1", 3000, 0, noise)
            await hass.async_block_till_done()
            if second >= 180:
                state = hass.states.get("sensor.home_test1_direction_of_travel")
                assert state.state == "stationary", second
            freeze_now.tick(timedelta(seconds=5))

    state = hass.states.get("sensor.home_test1_speed")
    assert float(state.state) == 0.0


async def test_walking_is_not_stationary(hass: HomeAssistant) -> None:
    """Test a person walking towards the zone is never reported as stationary."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    noise = random.Random(2)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for second in range(0, 8 * 60, 5):
            # 1 m/s towards the zone, which lies to the west.
            _set_position(hass, "device_tracker.test1", 3000 - second, 0, noise)
            await hass.async_block_till_done()
            if second >= 240:
                state = hass.states.get("sensor.home_test1_direction_of_travel")
                assert state.state == "towards", second
            freeze_now.tick(timedelta(seconds=5))

    state = hass.states.get("sensor.home_test1_speed")
    assert float(state.state) > 0.5


async def test_u_turn_is_detected_quickly(hass: HomeAssistant) -> None:
    """Test turning around is noticed within minutes, not after the full history."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    noise = random.Random(3)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        x = 4000.0
        for second in range(0, 15 * 60 + 30, 30):
            # 1.4 m/s towards the zone for 10 minutes, then away from it.
            x += -1.4 * 30 if second < 10 * 60 else 1.4 * 30
            _set_position(hass, "device_tracker.test1", x, 0, noise)
            await hass.async_block_till_done()
            state = hass.states.get("sensor.home_test1_direction_of_travel")
            if 5 * 60 <= second <= 10 * 60:
                assert state.state == "towards", second
            if second >= 10 * 60 + 240:
                assert state.state == "away_from", second
            freeze_now.tick(timedelta(seconds=30))


async def test_stopped_tracker_becomes_stationary_quickly(
    hass: HomeAssistant,
) -> None:
    """Test a tracker that stops but keeps reporting is stationary within minutes."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    noise = random.Random(4)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        x = 12000.0
        for second in range(0, 18 * 60, 30):
            # 15 m/s towards the zone for 10 minutes, then parked.
            if second < 10 * 60:
                x -= 15 * 30
            _set_position(hass, "device_tracker.test1", x, 0, noise)
            await hass.async_block_till_done()
            state = hass.states.get("sensor.home_test1_direction_of_travel")
            if 5 * 60 <= second <= 10 * 60 + 60:
                assert state.state == "towards", second
            if second >= 10 * 60 + 240:
                assert state.state == "stationary", second
                speed = hass.states.get("sensor.home_test1_speed")
                assert float(speed.state) == 0.0, second
            freeze_now.tick(timedelta(seconds=30))


def _use_zone_radius(hass: HomeAssistant, radius: float) -> None:
    """Give zone.home a typical radius (the test default is much smaller)."""
    home = hass.states.get("zone.home")
    hass.states.async_set(
        "zone.home", home.state, {**home.attributes, "radius": radius}
    )


def _direction(hass: HomeAssistant) -> str:
    """Return the direction of travel of test1."""
    return hass.states.get("sensor.home_test1_direction_of_travel").state


def _sequence(states: list[str]) -> list[str]:
    """Collapse consecutive duplicates."""
    return [state for i, state in enumerate(states) if i == 0 or state != states[i - 1]]


async def _leave_the_zone(
    hass: HomeAssistant, speed: float, interval: int, seed: int
) -> list[str]:
    """Stay 10 minutes in zone.home, then walk or drive straight out of it.

    Return the directions of travel reported by every position, and check the
    one reported by the first position outside the zone.
    """
    _use_zone_radius(hass, 100)
    noise = random.Random(seed)
    directions = []

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for _ in range(0, 10 * 60, interval):
            _set_position(hass, "device_tracker.test1", 0, 0, noise, state="home")
            await hass.async_block_till_done()
            directions.append(_direction(hass))
            freeze_now.tick(timedelta(seconds=interval))

        first_outside = None
        for second in range(interval, 5 * 60, interval):
            x = speed * second
            inside = x <= 100
            _set_position(
                hass,
                "device_tracker.test1",
                x,
                0,
                noise if inside else None,
                state="home" if inside else "not_home",
            )
            await hass.async_block_till_done()
            directions.append(_direction(hass))
            if not inside and first_outside is None:
                first_outside = _direction(hass)
            freeze_now.tick(timedelta(seconds=interval))

    # Moving away as soon as the zone is left, whatever the speed history says.
    assert first_outside == "away_from"
    return directions


@pytest.mark.parametrize(("speed", "interval"), [(1.4, 15), (15.0, 30), (15.0, 5)])
async def test_leaving_the_zone_is_moving_away(
    hass: HomeAssistant, speed: float, interval: int
) -> None:
    """Test a tracker leaving the zone goes from arrived to away_from directly."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    directions = await _leave_the_zone(hass, speed, interval, seed=6)

    assert _sequence(directions) == ["arrived", "away_from"]


async def test_outlier_outside_the_zone_is_not_a_departure(
    hass: HomeAssistant,
) -> None:
    """Test a single position outside the zone does not mean leaving it."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    _use_zone_radius(hass, 100)
    noise = random.Random(7)
    directions = []

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for second in range(0, 12 * 60, 15):
            if second == 10 * 60:
                # One position 30 m outside the zone, then back inside.
                _set_position(hass, "device_tracker.test1", 130, 0, state="not_home")
            else:
                _set_position(hass, "device_tracker.test1", 0, 0, noise, state="home")
            await hass.async_block_till_done()
            directions.append(_direction(hass))
            freeze_now.tick(timedelta(seconds=15))

    assert "away_from" not in directions
    assert directions[-1] == "arrived"


async def test_stopping_right_after_leaving_the_zone(hass: HomeAssistant) -> None:
    """Test a tracker that leaves the zone and stops there ends up stationary."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    _use_zone_radius(hass, 100)
    noise = random.Random(9)
    directions = []

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for _ in range(0, 10 * 60, 30):
            _set_position(hass, "device_tracker.test1", 0, 0, noise, state="home")
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(seconds=30))

        # It leaves the zone for a spot 150 m away and stays there.
        for _ in range(0, 8 * 60, 30):
            _set_position(hass, "device_tracker.test1", 150, 0, noise, state="not_home")
            await hass.async_block_till_done()
            directions.append(_direction(hass))
            freeze_now.tick(timedelta(seconds=30))

    assert directions[0] == "away_from"
    assert directions[-1] == "stationary"
    assert float(hass.states.get("sensor.home_test1_speed").state) == 0.0


async def test_silent_tracker_after_leaving_the_zone(hass: HomeAssistant) -> None:
    """Test the departure ends when a tracker that left the zone stops reporting."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    _use_zone_radius(hass, 100)
    noise = random.Random(8)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for _ in range(0, 10 * 60, 30):
            _set_position(hass, "device_tracker.test1", 0, 0, noise, state="home")
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(seconds=30))

        # A single position outside the zone, then the tracker goes silent: its
        # speed is too low to show a direction, but it did leave the zone.
        _set_position(hass, "device_tracker.test1", 150, 0, state="not_home")
        await hass.async_block_till_done()
        assert _direction(hass) == "away_from"

        for seconds in range(120, 481, 120):
            freeze_now.tick(timedelta(seconds=120))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done()
            assert _direction(hass) == "away_from", seconds

        # 10 minutes after its last position the speed is 0 and the departure
        # is over.
        freeze_now.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

    assert _direction(hass) == "stationary"
    assert float(hass.states.get("sensor.home_test1_speed").state) == 0.0


def _set_zone(hass: HomeAssistant, latitude: float, longitude: float) -> None:
    """Move zone.home."""
    home = hass.states.get("zone.home")
    hass.states.async_set(
        "zone.home",
        home.state,
        {**home.attributes, "latitude": latitude, "longitude": longitude},
    )


async def test_exit_takes_priority_over_the_approach(hass: HomeAssistant) -> None:
    """Test leaving the zone after having approached it is moving away."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    _use_zone_radius(hass, 100)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        # Approaching at 15 m/s, arriving, and out again 10 seconds later.
        for x, state in (
            (600, "not_home"),
            (450, "not_home"),
            (300, "not_home"),
            (150, "not_home"),
            (60, "home"),
            (120, "not_home"),
        ):
            _set_position(hass, "device_tracker.test1", x, 0, state=state)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(seconds=10))
            last_direction = _direction(hass)

    assert last_direction == "away_from"


async def test_exit_after_arrival_without_gps(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the first position outside the zone of a tracker that arrived without GPS."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    _use_zone_radius(hass, 100)

    # Arrived through a connection based tracker: no coordinates.
    hass.states.async_set("device_tracker.test1", "home", {"friendly_name": "test1"})
    await hass.async_block_till_done()
    assert _direction(hass) == "arrived"

    _set_position(hass, "device_tracker.test1", 300, 0, state="not_home")
    await hass.async_block_till_done()
    assert _direction(hass) == "away_from"

    # Its speed is still unknown, and the tracker goes silent: the departure
    # does not outlast the 10 minutes of history.
    for seconds in range(120, 481, 120):
        freezer.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        assert _direction(hass) == "away_from", seconds

    freezer.tick(timedelta(seconds=120))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert _direction(hass) == STATE_UNKNOWN


async def test_stop_is_not_reverted_by_another_tracker(hass: HomeAssistant) -> None:
    """Test a tracker that stopped and went silent stays stationary."""
    await async_setup_single_entry(
        hass, "zone.home", ["device_tracker.test1", "device_tracker.test2"], []
    )

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        # test1 drives for 7 minutes, parks for 3 minutes, then goes silent.
        x = 12000.0
        for second in range(0, 10 * 60, 30):
            if second < 7 * 60:
                x -= 15 * 30
            _set_position(hass, "device_tracker.test1", x, 0)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(seconds=30))
        assert _direction(hass) == "stationary"

        # Its recent positions expire while its drive is still in the 10 minute
        # history, and another tracker refreshes everything.
        freeze_now.tick(timedelta(seconds=190))
        _set_position(hass, "device_tracker.test2", 5000, 0)
        await hass.async_block_till_done()

    assert _direction(hass) == "stationary"
    assert float(hass.states.get("sensor.home_test1_speed").state) == 0.0


async def test_zone_removed_resets_the_movement(hass: HomeAssistant) -> None:
    """Test the movement history does not survive the removal of the zone."""
    await async_setup_single_entry(
        hass, "zone.home", ["device_tracker.test1", "device_tracker.test2"], []
    )
    zone = hass.states.get("zone.home")

    def place(entity_id: str, x: float) -> None:
        """Put a tracker x metres east of the zone."""
        hass.states.async_set(
            entity_id,
            "not_home",
            {
                "friendly_name": entity_id.split(".")[1],
                "latitude": zone.attributes["latitude"],
                "longitude": zone.attributes["longitude"]
                + x / (111_320 * math.cos(math.radians(zone.attributes["latitude"]))),
            },
        )

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        # test1 is moving: a decay refresh is pending.
        for x in (3000, 2000):
            place("device_tracker.test1", x)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(minutes=1))
        assert float(hass.states.get("sensor.home_test1_speed").state) > 0

        # The zone disappears when another tracker reports.
        hass.states.async_remove("zone.home")
        place("device_tracker.test2", 1500)
        await hass.async_block_till_done()
        assert hass.states.get("sensor.home_test1_speed").state == STATE_UNAVAILABLE

        hass.states.async_set("zone.home", zone.state, dict(zone.attributes))
        freeze_now.tick(timedelta(minutes=1))
        place("device_tracker.test1", 1000)
        await hass.async_block_till_done()

    # Nothing is known of what happened before the zone came back.
    assert hass.states.get("sensor.home_test1_speed").state == STATE_UNKNOWN


async def test_direction_across_the_antimeridian(hass: HomeAssistant) -> None:
    """Test the direction of travel is right on both sides of the 180th meridian."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    _set_zone(hass, 0, 179.999)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for longitude in (-179.990, -179.995):
            hass.states.async_set(
                "device_tracker.test1",
                "not_home",
                {"friendly_name": "test1", "latitude": 0, "longitude": longitude},
            )
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(minutes=1))
            if longitude == -179.995:
                break

    # About 560 m closer to the zone in one minute.
    assert _direction(hass) == "towards"


async def test_stationary_rule_tolerates_one_old_outlier(hass: HomeAssistant) -> None:
    """Test 4 of 5 recent positions in the area are enough to be stationary."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        # Driving for almost 10 minutes, a fix every 40 seconds, the last one
        # 600 m before the parking spot.
        x = 12000.0
        for _ in range(14):
            x -= 600
            _set_position(hass, "device_tracker.test1", x, 0)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(seconds=40))
        assert x == 3600

        # Parked.  After 160 seconds the last 5 positions are the one on the
        # road and 4 at the parking spot.
        for i in range(4):
            _set_position(hass, "device_tracker.test1", 3000, 0)
            await hass.async_block_till_done()
            if i < 3:
                freeze_now.tick(timedelta(seconds=40))

    assert _direction(hass) == "stationary"
    assert float(hass.states.get("sensor.home_test1_speed").state) == 0.0


async def test_stationary_rule_needs_enough_observation(hass: HomeAssistant) -> None:
    """Test two positions 40 seconds apart are not enough to confirm a stop."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for x, seconds in ((6000, 60), (5100, 40), (5100, 40), (5100, 0)):
            _set_position(hass, "device_tracker.test1", x, 0)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(seconds=seconds))

        # The tracker goes silent.  When the decay refreshes, 160 s after the
        # first parked position, the two parked positions of the last 3
        # minutes cover 40 s only.
        freeze_now.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

    assert _direction(hass) == "towards"
    assert float(hass.states.get("sensor.home_test1_speed").state) > 0


async def test_unchanged_reports_are_positions(hass: HomeAssistant) -> None:
    """Test a stationary tracker writing the same position is not unknown."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for _ in range(2):
            # The same state and attributes: only a state report is emitted.
            _set_position(hass, "device_tracker.test1", 3000, 0)
            await hass.async_block_till_done()
            if _ == 0:
                assert _direction(hass) == STATE_UNKNOWN
            freeze_now.tick(timedelta(minutes=1))

    assert _direction(hass) == "stationary"
    assert float(hass.states.get("sensor.home_test1_speed").state) == 0.0


async def test_initial_position_dated_by_its_last_report(
    hass: HomeAssistant,
) -> None:
    """Test the position found at startup is as old as its last report."""
    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        # The same position is reported for an hour: its state last changed an
        # hour ago, but it was reported a moment ago.
        _set_position(hass, "device_tracker.test1", 3000, 0)
        await hass.async_block_till_done()
        freeze_now.tick(timedelta(hours=1))
        _set_position(hass, "device_tracker.test1", 3000, 0)
        await hass.async_block_till_done()

        freeze_now.tick(timedelta(seconds=10))
        await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
        freeze_now.tick(timedelta(seconds=60))
        _set_position(hass, "device_tracker.test1", 3400, 0)
        await hass.async_block_till_done()

    # 400 m in the 70 seconds since the position was last reported.
    assert float(hass.states.get("sensor.home_test1_speed").state) == pytest.approx(
        5.7, abs=0.3
    )


async def test_fast_reporting_tracker_stops(hass: HomeAssistant) -> None:
    """Test the stop of a tracker reporting every second is confirmed."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    noise = random.Random(10)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        x = 12000.0
        for second in range(7 * 60):
            if second < 3 * 60:
                x -= 15
            _set_position(hass, "device_tracker.test1", x, 0, noise)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(seconds=1))

    assert _direction(hass) == "stationary"
    assert float(hass.states.get("sensor.home_test1_speed").state) == 0.0


async def test_first_positions_in_the_same_minute(hass: HomeAssistant) -> None:
    """Test the first position stays the reference of a fast first movement."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        _set_position(hass, "device_tracker.test1", 3000, 0)
        await hass.async_block_till_done()
        freeze_now.tick(timedelta(seconds=10))
        _set_position(hass, "device_tracker.test1", 3300, 0)
        await hass.async_block_till_done()

    # 300 m in 10 s.
    assert float(hass.states.get("sensor.home_test1_speed").state) == pytest.approx(
        30, abs=1
    )


async def test_no_decay_timer_after_unload(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a decay refresh finishing after the unload does not start a timer."""
    entry = await async_setup_single_entry(
        hass, "zone.home", ["device_tracker.test1"], []
    )
    freezer.move_to(dt_util.utcnow().replace(second=0, microsecond=0))
    for x in (6000, 5000):
        _set_position(hass, "device_tracker.test1", x, 0)
        await hass.async_block_till_done()
        freezer.tick(timedelta(minutes=1))

    coordinator = entry.runtime_data
    update_data = coordinator._async_update_data
    release = asyncio.Event()

    async def blocked_update_data():
        await release.wait()
        return await update_data()

    with (
        patch.object(coordinator, "_async_update_data", blocked_update_data),
        patch(
            "homeassistant.components.proximity.coordinator.async_call_later",
            wraps=async_call_later,
        ) as call_later,
    ):
        # The decay refresh starts and waits.
        freezer.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, dt_util.utcnow())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not release.is_set()

        await hass.config_entries.async_unload(entry.entry_id)
        call_later.reset_mock()

        # It resumes after the unload.
        release.set()
        await hass.async_block_till_done()

        call_later.assert_not_called()


async def test_no_speed_without_coordinates(hass: HomeAssistant) -> None:
    """Test the speed is unknown while the tracker has no coordinates."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for x in (3000, 2000):
            _set_position(hass, "device_tracker.test1", x, 0)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(minutes=1))
        assert float(hass.states.get("sensor.home_test1_speed").state) > 0

        # A report without latitude and longitude.
        hass.states.async_set(
            "device_tracker.test1", "not_home", {"friendly_name": "test1"}
        )
        await hass.async_block_till_done()
        assert hass.states.get("sensor.home_test1_speed").state == STATE_UNKNOWN
        assert _direction(hass) == STATE_UNKNOWN

        freeze_now.tick(timedelta(minutes=1))
        _set_position(hass, "device_tracker.test1", 1500, 0)
        await hass.async_block_till_done()

    assert float(hass.states.get("sensor.home_test1_speed").state) > 0


async def test_report_at_the_same_time_is_ignored(hass: HomeAssistant) -> None:
    """Test a position reported twice counts once."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)):
        _set_position(hass, "device_tracker.test1", 3000, 0)
        await hass.async_block_till_done()
        state = hass.states.get("device_tracker.test1")
        hass.states.async_set(
            "device_tracker.test1",
            state.state,
            dict(state.attributes),
            force_update=True,
        )
        await hass.async_block_till_done()

    # Still a single position: nothing to compute a speed from.
    assert hass.states.get("sensor.home_test1_speed").state == STATE_UNKNOWN


async def test_direction_far_from_the_zone(hass: HomeAssistant) -> None:
    """Test the direction is right for a zone on the other side of the world."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    _set_zone(hass, 60, 0)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for latitude in (59.999, 60):
            hass.states.async_set(
                "device_tracker.test1",
                "not_home",
                {"friendly_name": "test1", "latitude": latitude, "longitude": 180},
            )
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(minutes=1))

    # 111 m closer to the zone, over the pole.
    assert _direction(hass) == "towards"


async def test_direction_when_the_distance_is_unknown(hass: HomeAssistant) -> None:
    """Test no direction is made up when a distance to the zone is unknown."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    _set_zone(hass, 0, 0)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 0, "longitude": 0.5},
        )
        await hass.async_block_till_done()

        # The zone moves to the other side of the world: the first position is
        # now nearly antipodal to it, and its distance cannot be computed.
        _set_zone(hass, 0, 180)
        freeze_now.tick(timedelta(minutes=1))
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 0.5, "longitude": 150},
        )
        await hass.async_block_till_done()

    assert float(hass.states.get("sensor.home_test1_speed").state) > 0
    assert _direction(hass) == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("approach", "arrival"),
    [
        pytest.param(((3000, 0), (2000, 0), (1000, 0)), (0, 1000), id="east_to_north"),
        pytest.param(((0, 3000), (0, 2000), (0, 1000)), (1000, 0), id="north_to_east"),
    ],
)
async def test_going_around_the_zone_with_sparse_reports(
    hass: HomeAssistant,
    approach: tuple[tuple[float, float], ...],
    arrival: tuple[float, float],
) -> None:
    """Test a move between two points at the same distance keeps the direction."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])
    _use_zone_radius(hass, 100)

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        # Approaching along a road, a position every 5 minutes.
        for x, y in approach:
            _set_position(hass, "device_tracker.test1", x, y)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(minutes=5))
        assert _direction(hass) == "towards"

        # Around the zone, 1 km from it before and after.  The distances are
        # not exactly equal (the Earth is not a sphere): the sign of their
        # difference does not matter.
        _set_position(hass, "device_tracker.test1", *arrival)
        await hass.async_block_till_done()

    assert _direction(hass) == "towards"


async def test_speed_is_the_average_over_the_silence(hass: HomeAssistant) -> None:
    """Test the speed is the real average, which decays with the silence."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        _set_position(hass, "device_tracker.test1", 12000, 0)
        await hass.async_block_till_done()
        freeze_now.tick(timedelta(minutes=30))
        _set_position(hass, "device_tracker.test1", 3000, 0)
        await hass.async_block_till_done()

        # 9 km in 30 minutes, which is clearly a movement.
        assert float(hass.states.get("sensor.home_test1_speed").state) == (
            pytest.approx(5.0, abs=0.05)
        )
        assert _direction(hass) == "towards"

        freeze_now.tick(timedelta(seconds=120))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        assert float(hass.states.get("sensor.home_test1_speed").state) == (
            pytest.approx(4.7, abs=0.05)
        )

        for _ in range(4):
            freeze_now.tick(timedelta(seconds=120))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done()

    assert float(hass.states.get("sensor.home_test1_speed").state) == 0.0
    assert _direction(hass) == "stationary"


@pytest.mark.parametrize(
    ("metres", "expected_direction", "expected_speed"),
    [
        # A real movement, diluted by hours of silence in the average speed.
        pytest.param(5000, "towards", 0.23, id="movement"),
        # GPS drift: no movement, whatever the time elapsed.
        pytest.param(60, "stationary", 0.0, id="drift"),
    ],
)
async def test_first_position_after_hours_of_silence(
    hass: HomeAssistant,
    metres: float,
    expected_direction: str,
    expected_speed: float,
) -> None:
    """Test a movement is told from GPS drift after a very long silence."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        _set_position(hass, "device_tracker.test1", 8000, 0)
        await hass.async_block_till_done()
        freeze_now.tick(timedelta(hours=6))
        _set_position(hass, "device_tracker.test1", 8000 - metres, 0)
        await hass.async_block_till_done()

    assert _direction(hass) == expected_direction
    assert float(hass.states.get("sensor.home_test1_speed").state) == pytest.approx(
        expected_speed, abs=0.01
    )


async def test_parked_across_the_antimeridian(hass: HomeAssistant) -> None:
    """Test a tracker parked on both sides of the 180th meridian is stationary."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    def place(longitude: float) -> None:
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 0, "longitude": longitude},
        )

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        # Driving east towards the meridian, a position every 40 seconds.
        for i in range(12):
            place(179.88 + i * 0.01)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(seconds=40))

        # Parked on the meridian: the positions are 11 m apart, but with
        # longitudes that are 360 degrees apart.
        for i in range(6):
            place(179.99995 if i % 2 else -179.99995)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(seconds=40))

    assert _direction(hass) == "stationary"
    assert float(hass.states.get("sensor.home_test1_speed").state) == 0.0


async def test_person_changes_source_tracker(hass: HomeAssistant) -> None:
    """Test the unchanged reports of the new source tracker of a person are used."""
    assert await async_setup_component(
        hass,
        "person",
        {
            "person": [
                {
                    "id": "jane",
                    "name": "Jane",
                    "device_trackers": ["device_tracker.test1", "device_tracker.test2"],
                }
            ]
        },
    )

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        _set_position(hass, "device_tracker.test1", 3000, 0)
        await hass.async_block_till_done()
        await async_setup_single_entry(hass, "zone.home", ["person.jane"], [])
        assert hass.states.get("person.jane").attributes["source"] == (
            "device_tracker.test1"
        )

        # The most recent tracker becomes the source of the person, 600 m away.
        freeze_now.tick(timedelta(minutes=1))
        _set_position(hass, "device_tracker.test2", 3600, 0)
        await hass.async_block_till_done()
        assert hass.states.get("person.jane").attributes["source"] == (
            "device_tracker.test2"
        )
        assert float(hass.states.get("sensor.home_jane_speed").state) > 0

        # It now repeats its position, which the person does not notice.  Only
        # these reports can confirm that the person stopped: the stationary
        # rule needs 150 seconds of positions.
        for _ in range(3):
            freeze_now.tick(timedelta(minutes=1))
            _set_position(hass, "device_tracker.test2", 3600, 0)
            await hass.async_block_till_done()

    assert float(hass.states.get("sensor.home_jane_speed").state) == 0.0
    assert hass.states.get("sensor.home_jane_direction_of_travel").state == (
        "stationary"
    )


async def test_unchanged_data_does_not_notify_the_sensors(hass: HomeAssistant) -> None:
    """Test an unchanged report does not update the sensors."""
    entry = await async_setup_single_entry(
        hass, "zone.home", ["device_tracker.test1"], []
    )

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        for _ in range(4):
            _set_position(hass, "device_tracker.test1", 3000, 0)
            await hass.async_block_till_done()
            freeze_now.tick(timedelta(minutes=1))
        assert _direction(hass) == "stationary"

        with patch.object(entry.runtime_data, "async_update_listeners") as update:
            _set_position(hass, "device_tracker.test1", 3000, 0)
            await hass.async_block_till_done()

    update.assert_not_called()


async def test_person_unchanged_source_reports(hass: HomeAssistant) -> None:
    """Test a person is followed when its tracker repeats the same position."""
    assert await async_setup_component(
        hass,
        "person",
        {
            "person": [
                {
                    "id": "jane",
                    "name": "Jane",
                    "device_trackers": ["device_tracker.test1"],
                }
            ]
        },
    )

    with freeze_time(dt_util.utcnow().replace(second=0, microsecond=0)) as freeze_now:
        _set_position(hass, "device_tracker.test1", 3000, 0)
        await hass.async_block_till_done()
        assert hass.states.get("person.jane").attributes["source"] == (
            "device_tracker.test1"
        )
        await async_setup_single_entry(hass, "zone.home", ["person.jane"], [])

        for _ in range(3):
            freeze_now.tick(timedelta(minutes=1))
            # The same position: the tracker only reports it, and the person,
            # which follows the changes of its trackers, does not notice.
            _set_position(hass, "device_tracker.test1", 3000, 0)
            await hass.async_block_till_done()

    assert hass.states.get("sensor.home_jane_direction_of_travel").state == (
        "stationary"
    )
    assert float(hass.states.get("sensor.home_jane_speed").state) == 0.0


async def test_debug_logging_with_unknown_speed(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test debug logging works while the speed is still unknown."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.proximity")
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
    )
    await hass.async_block_till_done()

    assert "speed=None" in caplog.text


async def test_device_trackers_in_zone(hass: HomeAssistant) -> None:
    """Test for trackers in zone."""
    await async_setup_single_entry(
        hass,
        "zone.home",
        ["device_tracker.test1", "device_tracker.test2"],
        ["zone.work"],
    )

    hass.states.async_set(
        "device_tracker.test1",
        "home",
        {"friendly_name": "test1", "latitude": 2.1, "longitude": 1.1},
    )
    await hass.async_block_till_done()
    hass.states.async_set(
        "device_tracker.test2",
        "home",
        {"friendly_name": "test2", "latitude": 2.1, "longitude": 1.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1, test2"

    for device in ("test1", "test2"):
        entity_base_name = f"sensor.home_{device}"
        state = hass.states.get(f"{entity_base_name}_distance")
        assert state.state == "0"
        state = hass.states.get(f"{entity_base_name}_direction_of_travel")
        assert state.state == "arrived"


@pytest.mark.parametrize(
    "tracker_attributes",
    [
        pytest.param({"in_zones": ["zone.work_office"]}, id="in_zones_attribute"),
        pytest.param({"in_zones": []}, id="empty_in_zones_fallback"),
        pytest.param({}, id="friendly_name_fallback"),
    ],
)
async def test_device_tracker_in_non_home_zone(
    hass: HomeAssistant,
    tracker_attributes: dict[str, Any],
) -> None:
    """Test that a tracker in a non-home zone reports arrived.

    Regression test for zones whose friendly name (which the tracker reports as
    its state) differs from the zone entity id slug, e.g. names with spaces or
    mixed case. The tracker is placed far from the zone centre so that only the
    zone-membership check, not the distance calculation, can yield "arrived".
    """
    hass.states.async_set(
        "zone.work_office",
        "zoning",
        {
            "friendly_name": "Work Office",
            "latitude": 2.3,
            "longitude": 1.3,
            "radius": 10,
        },
    )

    await async_setup_single_entry(
        hass, "zone.work_office", ["device_tracker.test1"], []
    )

    hass.states.async_set(
        "device_tracker.test1",
        "Work Office",
        {
            "friendly_name": "test1",
            "latitude": 20.1,
            "longitude": 10.1,
            **tracker_attributes,
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "0"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == "arrived"


async def test_overlapping_zones_in_zones_reports_arrived(
    hass: HomeAssistant,
) -> None:
    """Test overlapping proximity zones both report arrived via in_zones.

    Regression test for trackers that report membership in multiple overlapping
    zones via the in_zones attribute while their state only reflects one zone.
    """
    hass.states.async_set(
        "zone.backyard",
        "zoning",
        {
            "friendly_name": "Backyard",
            "latitude": 2.1,
            "longitude": 1.1,
            "radius": 10,
        },
    )

    home_config = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        version=3,
        options={
            CONF_ZONE: "zone.home",
            CONF_TRACKED_ENTITIES: ["device_tracker.test1"],
            CONF_IGNORED_ZONES: [],
        },
    )
    backyard_config = MockConfigEntry(
        domain=DOMAIN,
        title="Backyard",
        version=3,
        options={
            CONF_ZONE: "zone.backyard",
            CONF_TRACKED_ENTITIES: ["device_tracker.test1"],
            CONF_IGNORED_ZONES: [],
        },
    )
    home_config.add_to_hass(hass)
    assert await hass.config_entries.async_setup(home_config.entry_id)
    backyard_config.add_to_hass(hass)
    assert await hass.config_entries.async_setup(backyard_config.entry_id)
    await hass.async_block_till_done()

    hass.states.async_set(
        "device_tracker.test1",
        "home",
        {
            "friendly_name": "test1",
            "latitude": 20.1,
            "longitude": 10.1,
            "in_zones": ["zone.home", "zone.backyard"],
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.home_test1_direction_of_travel")
    assert state.state == "arrived"
    state = hass.states.get("sensor.backyard_test1_direction_of_travel")
    assert state.state == "arrived"


async def test_legacy_device_tracker_home_with_empty_in_zones(
    hass: HomeAssistant,
) -> None:
    """Test legacy tracker with empty in_zones and home state reports arrived.

    Regression test for legacy device trackers that do not populate in_zones
    but still report their state as home when inside the home zone.
    """
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    hass.states.async_set(
        "device_tracker.test1",
        "home",
        {
            "friendly_name": "test1",
            "latitude": 20.1,
            "longitude": 10.1,
            "in_zones": [],
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.home_test1_direction_of_travel")
    assert state.state == "arrived"


async def test_device_tracker_test1_awayfurther_than_test2_first_test1(
    hass: HomeAssistant, config_zones
) -> None:
    """Test for tracker ordering."""
    hass.states.async_set(
        "device_tracker.test1", "not_home", {"friendly_name": "test1"}
    )
    hass.states.async_set(
        "device_tracker.test2", "not_home", {"friendly_name": "test2"}
    )
    await async_setup_single_entry(
        hass,
        "zone.home",
        ["device_tracker.test1", "device_tracker.test2"],
        ["zone.work"],
    )

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test2"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == STATE_UNKNOWN
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    hass.states.async_set(
        "device_tracker.test2",
        "not_home",
        {"friendly_name": "test2", "latitude": 40.1, "longitude": 20.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test2"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "4625254"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN


async def test_device_tracker_test1_awayfurther_than_test2_first_test2(
    hass: HomeAssistant, config_zones
) -> None:
    """Test for tracker ordering."""
    hass.states.async_set(
        "device_tracker.test1", "not_home", {"friendly_name": "test1"}
    )
    hass.states.async_set(
        "device_tracker.test2", "not_home", {"friendly_name": "test2"}
    )

    await async_setup_single_entry(
        hass,
        "zone.home",
        ["device_tracker.test1", "device_tracker.test2"],
        ["zone.work"],
    )

    hass.states.async_set(
        "device_tracker.test2",
        "not_home",
        {"friendly_name": "test2", "latitude": 40.1, "longitude": 20.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test2"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == STATE_UNKNOWN
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test2"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "4625254"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test2"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "4625254"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN


async def test_device_tracker_test1_awayfurther_test2_in_ignored_zone(
    hass: HomeAssistant,
) -> None:
    """Test for tracker states."""
    hass.states.async_set(
        "device_tracker.test1", "not_home", {"friendly_name": "test1"}
    )
    hass.states.async_set("device_tracker.test2", "work", {"friendly_name": "test2"})

    await async_setup_single_entry(
        hass,
        "zone.home",
        ["device_tracker.test1", "device_tracker.test2"],
        ["zone.work"],
    )
    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test2"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == STATE_UNKNOWN
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN


async def test_device_tracker_test1_awayfurther_test2_first(
    hass: HomeAssistant, config_zones
) -> None:
    """Test for tracker state."""
    hass.states.async_set(
        "device_tracker.test1", "not_home", {"friendly_name": "test1"}
    )
    hass.states.async_set(
        "device_tracker.test2", "not_home", {"friendly_name": "test2"}
    )

    await async_setup_single_entry(
        hass,
        "zone.home",
        ["device_tracker.test1", "device_tracker.test2"],
        ["zone.work"],
    )

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 10.1, "longitude": 5.1},
    )
    await hass.async_block_till_done()

    hass.states.async_set(
        "device_tracker.test2",
        "not_home",
        {"friendly_name": "test2", "latitude": 20.1, "longitude": 10.1},
    )
    await hass.async_block_till_done()

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 40.1, "longitude": 20.1},
    )
    await hass.async_block_till_done()

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 35.1, "longitude": 15.1},
    )
    await hass.async_block_till_done()

    hass.states.async_set("device_tracker.test1", "work", {"friendly_name": "test1"})
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test2"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == STATE_UNKNOWN
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test2"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN


async def test_device_tracker_test1_nearest_after_test2_in_ignored_zone(
    hass: HomeAssistant, config_zones, freezer: FrozenDateTimeFactory
) -> None:
    """Test for tracker states."""
    await hass.async_block_till_done()
    hass.states.async_set(
        "device_tracker.test1", "not_home", {"friendly_name": "test1"}
    )
    await hass.async_block_till_done()
    hass.states.async_set(
        "device_tracker.test2", "not_home", {"friendly_name": "test2"}
    )
    await hass.async_block_till_done()

    await async_setup_single_entry(
        hass,
        "zone.home",
        ["device_tracker.test1", "device_tracker.test2"],
        ["zone.work"],
    )

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test2"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == STATE_UNKNOWN
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    hass.states.async_set(
        "device_tracker.test2",
        "not_home",
        {"friendly_name": "test2", "latitude": 10.1, "longitude": 5.1},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test2"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test2"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "989146"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    freezer.tick(timedelta(minutes=1))
    hass.states.async_set(
        "device_tracker.test2",
        "work",
        {"friendly_name": "test2", "latitude": 12.6, "longitude": 7.6},
    )
    await hass.async_block_till_done()

    # sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test2"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "1364557"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == "away_from"


async def test_nearest_sensors(hass: HomeAssistant, config_zones) -> None:
    """Test for nearest sensors."""
    await async_setup_single_entry(
        hass, "zone.home", ["device_tracker.test1", "device_tracker.test2"], []
    )

    with freeze_time(dt_util.utcnow()) as freeze_now:
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 20, "longitude": 10},
        )
        hass.states.async_set(
            "device_tracker.test2",
            "not_home",
            {"friendly_name": "test2", "latitude": 40, "longitude": 20},
        )
        await hass.async_block_till_done()

        freeze_now.tick(timedelta(minutes=1))
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 15, "longitude": 8},
        )
        hass.states.async_set(
            "device_tracker.test2",
            "not_home",
            {"friendly_name": "test2", "latitude": 45, "longitude": 22},
        )
        await hass.async_block_till_done()

        # sensor entities
        state = hass.states.get("sensor.home_nearest_device")
        assert state.state == "test1"
        state = hass.states.get("sensor.home_nearest_distance")
        assert state.state == "1615580"
        state = hass.states.get("sensor.home_nearest_direction_of_travel")
        assert state.state == "towards"
        state = hass.states.get("sensor.home_test1_distance")
        assert state.state == "1615580"
        state = hass.states.get("sensor.home_test1_direction_of_travel")
        assert state.state == "towards"
        state = hass.states.get("sensor.home_test2_distance")
        assert state.state == "5176048"
        state = hass.states.get("sensor.home_test2_direction_of_travel")
        assert state.state == "away_from"

        # let the movement decay to stationary
        for _ in range(1, 30):
            freeze_now.tick(timedelta(minutes=1))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done()
        state = hass.states.get("sensor.home_nearest_device")
        assert state.state == "test1"
        state = hass.states.get("sensor.home_nearest_distance")
        assert state.state == "1615580"
        state = hass.states.get("sensor.home_nearest_direction_of_travel")
        assert state.state == "stationary"
        state = hass.states.get("sensor.home_test1_distance")
        assert state.state == "1615580"
        state = hass.states.get("sensor.home_test1_direction_of_travel")
        assert state.state == "stationary"
        state = hass.states.get("sensor.home_test2_distance")
        assert state.state == "5176048"
        state = hass.states.get("sensor.home_test2_direction_of_travel")
        assert state.state == "stationary"

        # move the far tracker
        freeze_now.tick(timedelta(minutes=1))
        hass.states.async_set(
            "device_tracker.test2",
            "not_home",
            {"friendly_name": "test2", "latitude": 40, "longitude": 20},
        )
        await hass.async_block_till_done()
        state = hass.states.get("sensor.home_nearest_device")
        assert state.state == "test1"
        state = hass.states.get("sensor.home_nearest_distance")
        assert state.state == "1615580"
        state = hass.states.get("sensor.home_nearest_direction_of_travel")
        assert state.state == "stationary"
        state = hass.states.get("sensor.home_test1_distance")
        assert state.state == "1615580"
        state = hass.states.get("sensor.home_test1_direction_of_travel")
        assert state.state == "stationary"
        state = hass.states.get("sensor.home_test2_distance")
        assert state.state == "4611394"
        state = hass.states.get("sensor.home_test2_direction_of_travel")
        assert state.state == "towards"

        # move the near tracker
        freeze_now.tick(timedelta(minutes=1))
        hass.states.async_set(
            "device_tracker.test1",
            "not_home",
            {"friendly_name": "test1", "latitude": 20, "longitude": 10},
        )
        await hass.async_block_till_done()
        state = hass.states.get("sensor.home_nearest_device")
        assert state.state == "test1"
        state = hass.states.get("sensor.home_nearest_distance")
        assert state.state == "2204112"
        state = hass.states.get("sensor.home_nearest_direction_of_travel")
        assert state.state == "away_from"
        state = hass.states.get("sensor.home_test1_distance")
        assert state.state == "2204112"
        state = hass.states.get("sensor.home_test1_direction_of_travel")
        assert state.state == "away_from"
        state = hass.states.get("sensor.home_test2_distance")
        assert state.state == "4611394"
        state = hass.states.get("sensor.home_test2_direction_of_travel")
        assert state.state == "towards"

        # get unknown distance and direction
        freeze_now.tick(timedelta(minutes=1))
        hass.states.async_set(
            "device_tracker.test1", "not_home", {"friendly_name": "test1"}
        )
        hass.states.async_set(
            "device_tracker.test2", "not_home", {"friendly_name": "test2"}
        )
        await hass.async_block_till_done()
        state = hass.states.get("sensor.home_nearest_device")
        assert state.state == STATE_UNKNOWN
        state = hass.states.get("sensor.home_nearest_distance")
        assert state.state == STATE_UNKNOWN
        state = hass.states.get("sensor.home_nearest_direction_of_travel")
        assert state.state == STATE_UNKNOWN
        state = hass.states.get("sensor.home_test1_distance")
        assert state.state == STATE_UNKNOWN
        state = hass.states.get("sensor.home_test1_direction_of_travel")
        assert state.state == STATE_UNKNOWN
        state = hass.states.get("sensor.home_test2_distance")
        assert state.state == STATE_UNKNOWN
        state = hass.states.get("sensor.home_test2_direction_of_travel")
        assert state.state == STATE_UNKNOWN


async def test_create_removed_tracked_entity_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    entity_registry: er.EntityRegistry,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test we create an issue for removed tracked entities."""
    t1 = entity_registry.async_get_or_create(
        "device_tracker", "device_tracker", "test1"
    )
    t2 = entity_registry.async_get_or_create(
        "device_tracker", "device_tracker", "test2"
    )

    hass.states.async_set(t1.entity_id, "not_home")
    hass.states.async_set(t2.entity_id, "not_home")

    assert await async_setup_component(hass, "repairs", {})
    mock_config = await async_setup_single_entry(
        hass, "zone.home", [t1.entity_id, t2.entity_id], []
    )

    sensor_t1 = f"sensor.home_{t1.entity_id.split('.')[-1]}_distance"
    sensor_t2 = f"sensor.home_{t2.entity_id.split('.')[-1]}_distance"

    state = hass.states.get(sensor_t1)
    assert state.state == STATE_UNKNOWN
    state = hass.states.get(sensor_t2)
    assert state.state == STATE_UNKNOWN

    hass.states.async_remove(t2.entity_id)
    entity_registry.async_remove(t2.entity_id)
    await hass.async_block_till_done()

    state = hass.states.get(sensor_t1)
    assert state.state == STATE_UNKNOWN
    state = hass.states.get(sensor_t2)
    assert state.state == STATE_UNAVAILABLE

    issue_id = f"tracked_entity_removed_{mock_config.entry_id}_{t2.entity_id}"
    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.config_entry_id == mock_config.entry_id
    assert issue.is_persistent
    assert issue.translation_placeholders == {
        "entity_id": t2.entity_id,
        "name": "Home",
    }

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {
        "entity_id": t2.entity_id,
        "name": "Home",
    }
    result = await process_repair_fix_flow(client, result["flow_id"])
    assert result["type"] == "create_entry"

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


def _mock_proximity_entry(
    hass: HomeAssistant,
    title: str,
    zone: str,
    tracked_entities: list[str],
    *,
    version: int = 3,
    disabled_by: ConfigEntryDisabler | None = None,
) -> MockConfigEntry:
    """Add a proximity config entry to hass without setting it up."""
    settings = {
        CONF_ZONE: zone,
        CONF_TRACKED_ENTITIES: tracked_entities,
        CONF_IGNORED_ZONES: [],
    }
    # Version 1 entries store their settings in data
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        version=version,
        data=settings if version == 1 else {},
        options=settings if version > 1 else {},
        disabled_by=disabled_by,
    )
    entry.add_to_hass(hass)
    return entry


async def test_removed_tracked_entity_issue_per_config_entry(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test proximities tracking the same removed entity get separate issues."""
    t1 = entity_registry.async_get_or_create(
        "device_tracker", "device_tracker", "test1"
    )
    hass.states.async_set(t1.entity_id, "not_home")
    home_entry = _mock_proximity_entry(hass, "Home", "zone.home", [t1.entity_id])
    work_entry = _mock_proximity_entry(hass, "Work", "zone.work", [t1.entity_id])
    # Sets up both entries
    assert await hass.config_entries.async_setup(home_entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_remove(t1.entity_id)
    entity_registry.async_remove(t1.entity_id)
    await hass.async_block_till_done()

    home_issue_id = f"tracked_entity_removed_{home_entry.entry_id}_{t1.entity_id}"
    work_issue_id = f"tracked_entity_removed_{work_entry.entry_id}_{t1.entity_id}"
    assert (home_issue := issue_registry.async_get_issue(DOMAIN, home_issue_id))
    assert home_issue.config_entry_id == home_entry.entry_id
    assert home_issue.translation_placeholders == {
        "entity_id": t1.entity_id,
        "name": "Home",
    }
    assert (work_issue := issue_registry.async_get_issue(DOMAIN, work_issue_id))
    assert work_issue.config_entry_id == work_entry.entry_id
    assert work_issue.translation_placeholders == {
        "entity_id": t1.entity_id,
        "name": "Work",
    }

    assert await hass.config_entries.async_remove(home_entry.entry_id)
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(DOMAIN, home_issue_id)
    assert issue_registry.async_get_issue(DOMAIN, work_issue_id)


async def test_removed_tracked_entity_issue_deleted_when_untracked(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the issue is deleted once the removed entity is no longer tracked."""
    t1 = entity_registry.async_get_or_create(
        "device_tracker", "device_tracker", "test1"
    )
    t2 = entity_registry.async_get_or_create(
        "device_tracker", "device_tracker", "test2"
    )
    hass.states.async_set(t1.entity_id, "not_home")
    hass.states.async_set(t2.entity_id, "not_home")
    home_entry = _mock_proximity_entry(
        hass, "Home", "zone.home", [t1.entity_id, t2.entity_id]
    )
    work_entry = _mock_proximity_entry(hass, "Work", "zone.work", [t2.entity_id])
    assert await hass.config_entries.async_setup(home_entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_remove(t2.entity_id)
    entity_registry.async_remove(t2.entity_id)
    await hass.async_block_till_done()

    home_issue_id = f"tracked_entity_removed_{home_entry.entry_id}_{t2.entity_id}"
    work_issue_id = f"tracked_entity_removed_{work_entry.entry_id}_{t2.entity_id}"
    assert issue_registry.async_get_issue(DOMAIN, home_issue_id)
    assert issue_registry.async_get_issue(DOMAIN, work_issue_id)

    result = await hass.config_entries.options.async_init(home_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_TRACKED_ENTITIES: [t1.entity_id],
            CONF_IGNORED_ZONES: [],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(DOMAIN, home_issue_id)
    assert issue_registry.async_get_issue(DOMAIN, work_issue_id)


@pytest.mark.parametrize(
    ("legacy_dismissed_version", "expected_dismissed_version"),
    [
        pytest.param(None, None, id="not_ignored"),
        pytest.param("2025.1.0", HA_VERSION, id="ignored"),
    ],
)
@pytest.mark.parametrize(
    "entry_version",
    [
        pytest.param(1, id="settings_in_data"),
        pytest.param(2, id="settings_in_options"),
    ],
)
async def test_migrate_legacy_removed_tracked_entity_issue(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
    legacy_dismissed_version: str | None,
    expected_dismissed_version: str | None,
    entry_version: int,
) -> None:
    """Test a legacy removed tracked entity issue is migrated per config entry."""
    tracked_entity_id = "device_tracker.test1"
    untracked_entity_id = "device_tracker.test2"
    home_entry = _mock_proximity_entry(
        hass, "Home", "zone.home", [tracked_entity_id], version=entry_version
    )
    work_entry = _mock_proximity_entry(
        hass, "Work", "zone.work", [tracked_entity_id], version=entry_version
    )
    other_entry = _mock_proximity_entry(
        hass, "Other", "zone.home", [], version=entry_version
    )
    # Disabled entries are not set up, so they are never migrated
    disabled_entry = _mock_proximity_entry(
        hass,
        "Disabled",
        "zone.work",
        [tracked_entity_id],
        version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    hass_storage[ir.STORAGE_KEY] = {
        "version": ir.STORAGE_VERSION_MAJOR,
        "minor_version": ir.STORAGE_VERSION_MINOR,
        "data": {
            "issues": [
                {
                    "breaks_in_ha_version": None,
                    "config_entry_id": None,
                    "config_subentry_id": None,
                    "created": "2026-01-01T00:00:00+00:00",
                    "data": None,
                    "dismissed_version": legacy_dismissed_version,
                    "domain": DOMAIN,
                    "is_fixable": True,
                    "is_persistent": True,
                    "issue_domain": None,
                    "issue_id": f"tracked_entity_removed_{entity_id}",
                    "learn_more_url": None,
                    "severity": "warning",
                    "translation_key": "tracked_entity_removed",
                    "translation_placeholders": {
                        "entity_id": entity_id,
                        "name": "Work",
                    },
                }
                for entity_id in (tracked_entity_id, untracked_entity_id)
            ]
        },
    }
    await issue_registry.async_load()

    assert await hass.config_entries.async_setup(home_entry.entry_id)
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        DOMAIN, f"tracked_entity_removed_{tracked_entity_id}"
    )
    assert not issue_registry.async_get_issue(
        DOMAIN, f"tracked_entity_removed_{untracked_entity_id}"
    )
    assert {
        issue_id: (
            issue.config_entry_id,
            issue.is_persistent,
            issue.translation_placeholders,
            issue.dismissed_version,
        )
        for (domain, issue_id), issue in issue_registry.issues.items()
        if domain == DOMAIN
    } == {
        f"tracked_entity_removed_{entry.entry_id}_{tracked_entity_id}": (
            entry.entry_id,
            True,
            {"entity_id": tracked_entity_id, "name": entry.title},
            expected_dismissed_version,
        )
        for entry in (home_entry, work_entry, disabled_entry)
    }
    assert home_entry.state is ConfigEntryState.LOADED
    assert work_entry.state is ConfigEntryState.LOADED
    assert other_entry.state is ConfigEntryState.LOADED


async def test_track_renamed_tracked_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that when tracked entity is renamed."""
    t1 = entity_registry.async_get_or_create(
        "device_tracker", "device_tracker", "test1"
    )

    hass.states.async_set(t1.entity_id, "not_home")

    mock_config = await async_setup_single_entry(
        hass, "zone.home", [t1.entity_id], ["zone.work"]
    )

    sensor_t1 = f"sensor.home_{t1.entity_id.split('.')[-1]}_distance"

    entity = entity_registry.async_get(sensor_t1)
    assert entity
    assert entity.unique_id == f"{mock_config.entry_id}_{t1.id}_dist_to_zone"

    entity_registry.async_update_entity(
        t1.entity_id, new_entity_id=f"{t1.entity_id}_renamed"
    )
    await hass.async_block_till_done()

    entity = entity_registry.async_get(sensor_t1)
    assert entity
    assert entity.unique_id == f"{mock_config.entry_id}_{t1.id}_dist_to_zone"

    entry = hass.config_entries.async_get_entry(mock_config.entry_id)
    assert entry
    assert entry.options[CONF_TRACKED_ENTITIES] == [f"{t1.entity_id}_renamed"]


async def test_sensor_unique_ids(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that when tracked entity is renamed."""
    t1 = entity_registry.async_get_or_create(
        "device_tracker", "device_tracker", "test1", original_name="Test tracker 1"
    )
    hass.states.async_set(t1.entity_id, "not_home")

    hass.states.async_set("device_tracker.test2", "not_home")

    mock_config = await async_setup_single_entry(
        hass, "zone.home", [t1.entity_id, "device_tracker.test2"], ["zone.work"]
    )

    sensor_t1 = "sensor.home_test_tracker_1_distance"
    entity = entity_registry.async_get(sensor_t1)
    assert entity
    assert entity.unique_id == f"{mock_config.entry_id}_{t1.id}_dist_to_zone"
    state = hass.states.get(sensor_t1)
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "Home Test tracker 1 distance"
    )

    entity = entity_registry.async_get("sensor.home_test2_distance")
    assert entity
    assert (
        entity.unique_id == f"{mock_config.entry_id}_device_tracker.test2_dist_to_zone"
    )


async def test_tracked_zone_is_removed(hass: HomeAssistant) -> None:
    """Test that tracked zone is removed."""
    await async_setup_single_entry(hass, "zone.home", ["device_tracker.test1"], [])

    hass.states.async_set(
        "device_tracker.test1",
        "home",
        {"friendly_name": "test1", "latitude": 2.1, "longitude": 1.1},
    )
    await hass.async_block_till_done()

    # check sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "0"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == "arrived"

    # remove tracked zone and move tracked entity
    assert hass.states.async_remove("zone.home")
    hass.states.async_set(
        "device_tracker.test1",
        "home",
        {"friendly_name": "test1", "latitude": 2.2, "longitude": 1.2},
    )
    await hass.async_block_till_done()

    # check sensor entities
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == STATE_UNKNOWN

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == STATE_UNAVAILABLE
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNAVAILABLE


async def test_tracked_zone_radius_is_changed(hass: HomeAssistant) -> None:
    """Test that radius of the tracked zone is changed."""
    entry = await async_setup_single_entry(
        hass, "zone.home", ["device_tracker.test1"], []
    )

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 20.10000001, "longitude": 10.1},
    )
    await hass.async_block_till_done()

    # check sensor entities before radius change
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    # change radius of tracked zone
    hass.states.async_set(
        "zone.home",
        "zoning",
        {"name": "Home", "latitude": 2.1, "longitude": 1.1, "radius": 110},
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    radius = hass.states.get("zone.home").attributes["radius"]
    assert radius == 110

    # check sensor entities after radius change
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218642"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN


async def test_tracked_zone_location_is_changed(hass: HomeAssistant) -> None:
    """Test that gps location of the tracked zone is changed."""
    entry = await async_setup_single_entry(
        hass, "zone.home", ["device_tracker.test1"], []
    )

    hass.states.async_set(
        "device_tracker.test1",
        "not_home",
        {"friendly_name": "test1", "latitude": 20.1, "longitude": 10.1},
    )
    await hass.async_block_till_done()

    # check sensor entities before location change
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "2218742"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN

    # change location of tracked zone
    hass.states.async_set(
        "zone.home",
        "zoning",
        {"name": "Home", "latitude": 10, "longitude": 5, "radius": 10},
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    latitude = hass.states.get("zone.home").attributes["latitude"]
    assert latitude == 10
    longitude = hass.states.get("zone.home").attributes["longitude"]
    assert longitude == 5

    # check sensor entities after location change
    state = hass.states.get("sensor.home_nearest_device")
    assert state.state == "test1"

    entity_base_name = "sensor.home_test1"
    state = hass.states.get(f"{entity_base_name}_distance")
    assert state.state == "1244478"
    state = hass.states.get(f"{entity_base_name}_direction_of_travel")
    assert state.state == STATE_UNKNOWN


async def test_migrate_data_to_options(hass: HomeAssistant) -> None:
    """Test a version 1 entry moves its settings from data to options."""
    config = {
        CONF_ZONE: "zone.home",
        CONF_TRACKED_ENTITIES: ["device_tracker.test1"],
        CONF_IGNORED_ZONES: ["zone.work"],
    }
    mock_config = MockConfigEntry(
        domain=DOMAIN, title="Home", version=1, data={**config, "tolerance": 1}
    )
    mock_config.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config.entry_id)
    await hass.async_block_till_done()

    assert mock_config.state is ConfigEntryState.LOADED
    assert mock_config.version == 3
    assert mock_config.data == {}
    # The unused tolerance option is dropped on the way.
    assert mock_config.options == config
    assert hass.states.get("sensor.home_nearest_device") is not None


async def test_migrate_removes_tolerance_option(hass: HomeAssistant) -> None:
    """Test a version 2 entry loses its unused tolerance option."""
    config = {
        CONF_ZONE: "zone.home",
        CONF_TRACKED_ENTITIES: ["device_tracker.test1"],
        CONF_IGNORED_ZONES: ["zone.work"],
    }
    mock_config = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        version=2,
        options={**config, "tolerance": 10},
    )
    mock_config.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config.entry_id)
    await hass.async_block_till_done()

    assert mock_config.state is ConfigEntryState.LOADED
    assert mock_config.version == 3
    assert mock_config.options == config
