"""The sensor tests for the griddy platform."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pydexcom import GlucoseReading
from pydexcom.errors import SessionError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.util import dt as dt_util

from . import GLUCOSE_READING, init_integration

GLUCOSE_VALUE_ENTITY_ID = "sensor.test_username_glucose_value"
READING_TIME = datetime.fromisoformat("2025-04-19T16:58:33+00:00")


async def test_sensors(hass: HomeAssistant) -> None:
    """Test we get sensor data."""
    await init_integration(hass)

    test_username_glucose_value = hass.states.get("sensor.test_username_glucose_value")
    assert test_username_glucose_value.state == str(GLUCOSE_READING.value)
    test_username_glucose_trend = hass.states.get("sensor.test_username_glucose_trend")
    assert test_username_glucose_trend.state == GLUCOSE_READING.trend_description
    test_username_glucose_reading_time = hass.states.get(
        "sensor.test_username_glucose_reading_time"
    )
    assert test_username_glucose_reading_time.state == "2025-04-19T16:58:33+00:00"


async def test_sensors_unknown(hass: HomeAssistant) -> None:
    """Test we handle sensor state unknown."""
    await init_integration(hass)

    with patch(
        "homeassistant.components.dexcom.Dexcom.get_current_glucose_reading",
        return_value=None,
    ):
        await async_update_entity(hass, "sensor.test_username_glucose_value")
        await async_update_entity(hass, "sensor.test_username_glucose_trend")
        await async_update_entity(hass, "sensor.test_username_glucose_reading_time")

    test_username_glucose_value = hass.states.get("sensor.test_username_glucose_value")
    assert test_username_glucose_value.state == STATE_UNKNOWN
    test_username_glucose_trend = hass.states.get("sensor.test_username_glucose_trend")
    assert test_username_glucose_trend.state == STATE_UNKNOWN
    test_username_glucose_reading_time = hass.states.get(
        "sensor.test_username_glucose_reading_time"
    )
    assert test_username_glucose_reading_time.state == STATE_UNKNOWN


async def test_sensors_update_failed(hass: HomeAssistant) -> None:
    """Test we handle sensor update failed."""
    await init_integration(hass)

    with patch(
        "homeassistant.components.dexcom.Dexcom.get_current_glucose_reading",
        side_effect=SessionError,
    ):
        await async_update_entity(hass, "sensor.test_username_glucose_value")
        await async_update_entity(hass, "sensor.test_username_glucose_trend")
        await async_update_entity(hass, "sensor.test_username_glucose_reading_time")

    test_username_glucose_value = hass.states.get("sensor.test_username_glucose_value")
    assert test_username_glucose_value.state == STATE_UNAVAILABLE
    test_username_glucose_trend = hass.states.get("sensor.test_username_glucose_trend")
    assert test_username_glucose_trend.state == STATE_UNAVAILABLE
    test_username_glucose_reading_time = hass.states.get(
        "sensor.test_username_glucose_reading_time"
    )
    assert test_username_glucose_reading_time.state == STATE_UNAVAILABLE


def _reading(reading_time: datetime, value: int) -> GlucoseReading:
    """Return a glucose reading recorded at the given time."""
    timestamp = int(reading_time.timestamp() * 1000)
    return GlucoseReading(
        {
            "WT": f"Date({timestamp})",
            "ST": f"Date({timestamp})",
            "DT": f"Date({timestamp}+0000)",
            "Value": value,
            "Trend": "Flat",
        }
    )


FIRST_READING = _reading(READING_TIME, 100)
SECOND_READING = _reading(READING_TIME + timedelta(minutes=5), 120)
THIRD_READING = _reading(READING_TIME + timedelta(minutes=10), 140)


async def _setup_at(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entry: MockConfigEntry,
    seconds_after_reading: float,
) -> None:
    """Set up the integration at a given time after the first reading."""
    freezer.move_to(READING_TIME + timedelta(seconds=seconds_after_reading))
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Move time forward and run due refreshes."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _assert_updates_after(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    seconds: int,
    old_state: str,
    new_state: str,
) -> None:
    """Assert the glucose value changes after the given delay, and not sooner."""
    await _advance(hass, freezer, seconds - 1)
    assert hass.states.get(GLUCOSE_VALUE_ENTITY_ID).state == old_state
    await _advance(hass, freezer, 1)
    assert hass.states.get(GLUCOSE_VALUE_ENTITY_ID).state == new_state


@pytest.mark.parametrize(
    ("setup_delay", "update_delay"),
    [
        pytest.param(60, 260, id="aligned_with_next_reading"),
        pytest.param(310, 30, id="minimum_interval"),
    ],
)
async def test_update_after_fresh_reading(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_dexcom: MagicMock,
    setup_delay: int,
    update_delay: int,
) -> None:
    """Test the sensor updates 20 s after the next reading, but not within 30 s."""
    mock_dexcom.get_current_glucose_reading.return_value = FIRST_READING
    await _setup_at(hass, freezer, mock_config_entry, setup_delay)

    mock_dexcom.get_current_glucose_reading.return_value = SECOND_READING
    await _assert_updates_after(hass, freezer, update_delay, "100", "120")


@pytest.mark.parametrize(
    ("unchanged_delays", "update_delay"),
    [
        pytest.param([], 30, id="first_retry"),
        pytest.param([30], 180, id="second_retry"),
        pytest.param([30, 180], 180, id="third_retry"),
    ],
)
async def test_update_after_late_reading(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_dexcom: MagicMock,
    unchanged_delays: list[int],
    update_delay: int,
) -> None:
    """Test a late reading is retried after 30 s, then at the default interval."""
    mock_dexcom.get_current_glucose_reading.return_value = FIRST_READING
    await _setup_at(hass, freezer, mock_config_entry, 10)
    for delay in (310, *unchanged_delays):
        await _advance(hass, freezer, delay)

    mock_dexcom.get_current_glucose_reading.return_value = SECOND_READING
    await _assert_updates_after(hass, freezer, update_delay, "100", "120")


async def test_new_reading_resets_backoff(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_dexcom: MagicMock,
) -> None:
    """Test the schedule follows the reading time again after a late reading."""
    mock_dexcom.get_current_glucose_reading.return_value = FIRST_READING
    await _setup_at(hass, freezer, mock_config_entry, 10)
    for delay in (310, 30, 180):
        await _advance(hass, freezer, delay)

    mock_dexcom.get_current_glucose_reading.return_value = SECOND_READING
    await _assert_updates_after(hass, freezer, 180, "100", "120")

    # The third reading is already due, so only the 30 s minimum applies
    mock_dexcom.get_current_glucose_reading.return_value = THIRD_READING
    await _assert_updates_after(hass, freezer, 30, "120", "140")


async def test_early_refresh_keeps_schedule(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_dexcom: MagicMock,
) -> None:
    """Test a manual refresh before the next reading is due keeps the schedule."""
    mock_dexcom.get_current_glucose_reading.return_value = FIRST_READING
    await _setup_at(hass, freezer, mock_config_entry, 60)

    await _advance(hass, freezer, 60)
    await async_update_entity(hass, GLUCOSE_VALUE_ENTITY_ID)
    await hass.async_block_till_done()
    state = hass.states.get(GLUCOSE_VALUE_ENTITY_ID)
    assert state.last_reported == dt_util.utcnow()

    mock_dexcom.get_current_glucose_reading.return_value = SECOND_READING
    await _assert_updates_after(hass, freezer, 200, "100", "120")


async def test_refresh_just_before_expected_reading(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_dexcom: MagicMock,
) -> None:
    """Test a poll that fires a fraction of a second early counts as aligned."""
    mock_dexcom.get_current_glucose_reading.return_value = FIRST_READING
    await _setup_at(hass, freezer, mock_config_entry, 60.5)

    # The aligned poll fires 0.5 s early, followed by the single 30 s retry
    await _advance(hass, freezer, 259)
    await _advance(hass, freezer, 30)

    mock_dexcom.get_current_glucose_reading.return_value = SECOND_READING
    await _assert_updates_after(hass, freezer, 180, "100", "120")


async def test_default_interval_after_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_dexcom: MagicMock,
) -> None:
    """Test a failed poll falls back to the default interval, not the 30 s retry."""
    mock_dexcom.get_current_glucose_reading.return_value = FIRST_READING
    await _setup_at(hass, freezer, mock_config_entry, 10)
    await _advance(hass, freezer, 310)

    mock_dexcom.get_current_glucose_reading.side_effect = ConnectionError
    await _assert_updates_after(hass, freezer, 30, "100", STATE_UNAVAILABLE)

    mock_dexcom.get_current_glucose_reading.side_effect = None
    mock_dexcom.get_current_glucose_reading.return_value = SECOND_READING
    await _assert_updates_after(hass, freezer, 180, STATE_UNAVAILABLE, "120")


async def test_default_interval_without_reading(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_dexcom: MagicMock,
) -> None:
    """Test the default interval is used when no reading is returned."""
    mock_dexcom.get_current_glucose_reading.return_value = None
    await _setup_at(hass, freezer, mock_config_entry, 0)

    mock_dexcom.get_current_glucose_reading.return_value = FIRST_READING
    await _assert_updates_after(hass, freezer, 180, STATE_UNKNOWN, "100")
