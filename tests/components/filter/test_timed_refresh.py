"""Test the timed refresh of filter sensors that set max_sub_interval."""

from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    get_fixture_path,
)

from homeassistant import config as hass_config
from homeassistant.components.filter.const import DOMAIN
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    SERVICE_RELOAD,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, CoreState, HomeAssistant, State
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

SOURCE = "sensor.test_monitored"
FILTERED = "sensor.test"

LOWPASS = {"filter": "lowpass", "time_constant": 2, "precision": 2}
LOWPASS_REFRESHED = {**LOWPASS, "max_sub_interval": "00:00:30"}


async def _setup(hass: HomeAssistant, filters: list[dict[str, Any]]) -> None:
    """Set up a filter sensor."""
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": {
                "platform": "filter",
                "name": "test",
                "entity_id": SOURCE,
                "filters": filters,
            }
        },
    )
    await hass.async_block_till_done()


async def _set_source(
    hass: HomeAssistant, value: str, attributes: dict[str, str] | None = None
) -> None:
    """Set the state of the source sensor."""
    hass.states.async_set(SOURCE, value, attributes)
    await hass.async_block_till_done()


async def _wait(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int
) -> None:
    """Let time pass and fire the timers that are due."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("filter_config", "expected_states"),
    [
        pytest.param(
            {
                "filter": "time_simple_moving_average",
                "window_size": "00:01",
                "precision": 0,
            },
            ["0", "10", "20", "20"],
            id="time_sma",
        ),
        pytest.param(LOWPASS, ["10.0", "15.0", "17.5", "18.75"], id="lowpass"),
        pytest.param(
            {"filter": "time_throttle", "window_size": "00:01"},
            ["0.0", "0.0", "20.0", "20.0"],
            id="time_throttle",
        ),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
async def test_quiet_source(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    filter_config: dict[str, Any],
    expected_states: list[str],
) -> None:
    """Test a filter keeps moving to the value of a source that went quiet."""
    await _setup(hass, [{**filter_config, "max_sub_interval": "00:00:30"}])

    await _set_source(hass, "0")
    freezer.tick(timedelta(seconds=10))
    await _set_source(hass, "20")

    states = [hass.states.get(FILTERED).state]
    for _ in range(3):
        await _wait(hass, freezer, 30)
        states.append(hass.states.get(FILTERED).state)

    assert states == expected_states


@pytest.mark.parametrize(
    "filter_config",
    [
        pytest.param(LOWPASS, id="not_set"),
        pytest.param({**LOWPASS, "max_sub_interval": "00:00:00"}, id="zero"),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
async def test_off(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    filter_config: dict[str, Any],
) -> None:
    """Test a filter is not refreshed unless it sets max_sub_interval."""
    await _setup(hass, [filter_config])

    await _set_source(hass, "0")
    await _set_source(hass, "20")
    await _wait(hass, freezer, 3600)

    assert hass.states.get(FILTERED).state == "10.0"


@pytest.mark.usefixtures("recorder_mock")
async def test_reading_restarts_timer(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a new reading restarts the wait for the next refresh."""
    await _setup(hass, [LOWPASS_REFRESHED])

    await _set_source(hass, "0")
    await _wait(hass, freezer, 20)
    await _set_source(hass, "20")
    assert hass.states.get(FILTERED).state == "10.0"

    # 40 seconds after the first reading, but only 20 after the second
    await _wait(hass, freezer, 20)
    assert hass.states.get(FILTERED).state == "10.0"

    await _wait(hass, freezer, 10)
    assert hass.states.get(FILTERED).state == "15.0"


@pytest.mark.parametrize(
    ("source_state", "expected_state"),
    [
        pytest.param(STATE_UNKNOWN, STATE_UNKNOWN, id="unknown"),
        pytest.param(STATE_UNAVAILABLE, STATE_UNAVAILABLE, id="unavailable"),
        pytest.param("not a number", "10.0", id="invalid"),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
async def test_unusable_source_stops_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    source_state: str,
    expected_state: str,
) -> None:
    """Test an old reading is not repeated while the source has no valid one."""
    await _setup(hass, [LOWPASS_REFRESHED])

    await _set_source(hass, "0")
    await _set_source(hass, "20")
    await _set_source(hass, source_state)
    await _wait(hass, freezer, 60)
    assert hass.states.get(FILTERED).state == expected_state

    # The next valid reading starts the refresh again
    await _set_source(hass, "20")
    assert hass.states.get(FILTERED).state == "15.0"
    await _wait(hass, freezer, 30)
    assert hass.states.get(FILTERED).state == "17.5"


@pytest.mark.usefixtures("recorder_mock")
async def test_removed_source_stops_refresh(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the refresh stops when the source is removed."""
    await _setup(hass, [LOWPASS_REFRESHED])

    await _set_source(hass, "0")
    await _set_source(hass, "20")
    await _wait(hass, freezer, 10)
    hass.states.async_remove(SOURCE)
    await hass.async_block_till_done()
    await _wait(hass, freezer, 60)
    assert hass.states.get(FILTERED).state == STATE_UNKNOWN

    # The source comes back and starts a new interval
    await _set_source(hass, "20")
    assert hass.states.get(FILTERED).state == "15.0"
    await _wait(hass, freezer, 20)
    assert hass.states.get(FILTERED).state == "15.0"
    await _wait(hass, freezer, 10)
    assert hass.states.get(FILTERED).state == "17.5"


@pytest.mark.usefixtures("recorder_mock")
async def test_time_throttle_skipped_refresh_rearms(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a refresh held back by the throttle still schedules the next one."""
    await _setup(
        hass,
        [
            {
                "filter": "time_throttle",
                "window_size": "00:02",
                "max_sub_interval": "00:00:30",
            }
        ],
    )

    await _set_source(hass, "first")
    freezer.tick(timedelta(seconds=10))
    await _set_source(hass, "second")
    assert hass.states.get(FILTERED).state == "first"

    await _wait(hass, freezer, 31)
    assert hass.states.get(FILTERED).state == "first"

    await _wait(hass, freezer, 80)
    assert hass.states.get(FILTERED).state == "second"


@pytest.mark.usefixtures("recorder_mock")
async def test_yaml_reload_cancels_refresh(hass: HomeAssistant) -> None:
    """Test reloading YAML cancels the timer of the removed filter sensor."""
    await _setup(hass, [LOWPASS_REFRESHED])

    with patch(
        "homeassistant.components.filter.sensor.async_call_later", autospec=True
    ) as schedule:
        await _set_source(hass, "10")
        schedule.assert_called_once()
        cancel = schedule.return_value
        cancel.assert_not_called()

        yaml_path = get_fixture_path("configuration.yaml", DOMAIN)
        with patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path):
            await hass.services.async_call(DOMAIN, SERVICE_RELOAD, {}, blocking=True)
            await hass.async_block_till_done()

    cancel.assert_called_once_with()
    assert hass.states.get(FILTERED) is None
    assert hass.states.get("sensor.filtered_realistic_humidity") is not None


@pytest.mark.usefixtures("recorder_mock")
async def test_config_entry_reload_uses_new_interval(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a reload replaces the timer and does not repeat a replayed reading."""
    now = dt_util.utcnow()
    hass.states.async_set(SOURCE, "20")
    history = {
        SOURCE: [
            State(SOURCE, "10", last_updated=now - timedelta(minutes=1)),
            hass.states.get(SOURCE),
        ]
    }
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            "name": "test",
            "entity_id": SOURCE,
            "filter": "lowpass",
            "window_size": 2,
            "time_constant": 10,
            "precision": 2,
            "max_sub_interval": {"minutes": 1},
        },
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.recorder.history.get_last_state_changes",
        return_value=history,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get(FILTERED).state == "11.0"

        freezer.tick(timedelta(seconds=30))
        hass.config_entries.async_update_entry(
            config_entry,
            options={**config_entry.options, "max_sub_interval": {"minutes": 2}},
        )
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(FILTERED).state == "11.0"

    # The old 1 minute timer is gone
    await _wait(hass, freezer, 31)
    assert hass.states.get(FILTERED).state == "11.0"

    await _wait(hass, freezer, 90)
    assert hass.states.get(FILTERED).state == "11.9"


@pytest.mark.usefixtures("recorder_mock")
async def test_unit_change_stops_refresh(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a value in the old unit is not repeated after the unit changed."""
    await _setup(
        hass, [{"filter": "time_throttle", "window_size": "01:00"}, LOWPASS_REFRESHED]
    )

    await _set_source(hass, "10", {ATTR_UNIT_OF_MEASUREMENT: "W"})
    # The throttle holds this reading back, so the lowpass does not get it
    await _set_source(hass, "20", {ATTR_UNIT_OF_MEASUREMENT: "kW"})
    await _wait(hass, freezer, 60)

    state = hass.states.get(FILTERED)
    assert state.state == "10.0"
    assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == "W"


@pytest.mark.usefixtures("recorder_mock")
async def test_filters_before_refreshed_one_do_not_run(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a refresh does not count as a reading for an earlier filter."""
    await _setup(hass, [{"filter": "throttle", "window_size": 3}, LOWPASS_REFRESHED])

    await _set_source(hass, "0")
    await _wait(hass, freezer, 30)
    await _wait(hass, freezer, 30)

    # Only the first of every three readings passes the throttle
    states = []
    for value in ("20", "21", "22"):
        await _set_source(hass, value)
        states.append(hass.states.get(FILTERED).state)

    assert states == ["0.0", "0.0", "11.0"]


@pytest.mark.usefixtures("recorder_mock")
async def test_filters_after_refreshed_one_run(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a refreshed value is passed on to the filters that follow."""
    await _setup(hass, [LOWPASS_REFRESHED, {"filter": "range", "upper_bound": 16}])

    await _set_source(hass, "0")
    await _set_source(hass, "20")

    states = []
    for _ in range(2):
        await _wait(hass, freezer, 30)
        states.append(hass.states.get(FILTERED).state)

    assert states == ["15.0", "16.0"]


@pytest.mark.usefixtures("recorder_mock")
async def test_chain_is_refreshed_once(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a filter is not refreshed again when an earlier one just was."""
    await _setup(hass, [LOWPASS_REFRESHED, LOWPASS_REFRESHED])

    await _set_source(hass, "0")
    await _set_source(hass, "20")
    assert hass.states.get(FILTERED).state == "5.0"

    states = []
    for _ in range(2):
        await _wait(hass, freezer, 30)
        states.append(hass.states.get(FILTERED).state)

    assert states == ["10.0", "13.75"]


class _ManualTimers:
    """Stand-in for async_call_later whose timers a test fires itself."""

    def __init__(self) -> None:
        self.jobs: list[Callable[[datetime], None]] = []
        self._cancelled: set[int] = set()

    def call_later(
        self, hass: HomeAssistant, delay: timedelta, job: Callable[[datetime], None]
    ) -> CALLBACK_TYPE:
        self.jobs.append(job)
        return partial(self._cancelled.add, len(self.jobs) - 1)

    def fire(self, numbers: list[int], now: datetime) -> None:
        """Run the timers in the given order, skipping cancelled ones like the loop."""
        for number in numbers:
            if number not in self._cancelled:
                self.jobs[number](now)


@pytest.mark.parametrize(
    "order",
    [
        pytest.param([2, 3], id="chain_order"),
        pytest.param([3, 2], id="reverse_order"),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
async def test_timers_due_together_refresh_chain_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    order: list[int],
) -> None:
    """Test filters due at the same time refresh once in whichever order they fire."""
    timers = _ManualTimers()
    with patch(
        "homeassistant.components.filter.sensor.async_call_later", timers.call_later
    ):
        await _setup(hass, [LOWPASS_REFRESHED, LOWPASS_REFRESHED])
        await _set_source(hass, "0")
        await _set_source(hass, "20")
        # Timers 2 and 3 are the ones the second reading armed
        assert len(timers.jobs) == 4

        freezer.tick(timedelta(seconds=30))
        timers.fire(order, dt_util.utcnow())
        await hass.async_block_till_done()

    assert hass.states.get(FILTERED).state == "10.0"


@pytest.mark.parametrize(
    ("source_state", "expected_state"),
    [
        pytest.param("20", "15.0", id="steady"),
        pytest.param(STATE_UNAVAILABLE, "10.0", id="unavailable"),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
async def test_refresh_starts_after_history_replay(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    source_state: str,
    expected_state: str,
) -> None:
    """Test a source that is steady since before a restart is refreshed."""
    hass.set_state(CoreState.not_running)
    hass.states.async_set(SOURCE, "0")
    first = hass.states.get(SOURCE)
    freezer.tick(timedelta(seconds=10))
    hass.states.async_set(SOURCE, "20")
    second = hass.states.get(SOURCE)
    hass.states.async_set(SOURCE, source_state)

    with patch(
        "homeassistant.components.recorder.history.get_last_state_changes",
        return_value={SOURCE: [first, second]},
    ):
        await _setup(hass, [LOWPASS_REFRESHED])

    # No refresh before Home Assistant has started
    await _wait(hass, freezer, 60)
    assert hass.states.get(FILTERED).state == "10.0"

    await hass.async_start()
    await hass.async_block_till_done()
    await _wait(hass, freezer, 30)
    assert hass.states.get(FILTERED).state == expected_state


@pytest.mark.usefixtures("recorder_mock")
async def test_unload_stops_refresh(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a config entry is refreshed until it is unloaded."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            "name": "test",
            "entity_id": SOURCE,
            "filter": "lowpass",
            "window_size": 1,
            "time_constant": 2,
            "precision": 2,
            "max_sub_interval": {"hours": 0, "minutes": 0, "seconds": 30},
        },
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await _set_source(hass, "0")
    await _set_source(hass, "20")
    await _wait(hass, freezer, 30)
    assert hass.states.get(FILTERED).state == "15.0"

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    unloaded_state = hass.states.get(FILTERED)
    await _wait(hass, freezer, 60)

    assert hass.states.get(FILTERED) is unloaded_state
    assert unloaded_state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("recorder_mock")
async def test_issue_scenario_time_sma_reaches_steady_value(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the 1 hour average reaches a value the source has kept."""
    await _setup(
        hass,
        [
            {
                "filter": "time_simple_moving_average",
                "window_size": "01:00",
                "precision": 2,
                "max_sub_interval": "00:05",
            }
        ],
    )

    await _set_source(hass, "20")
    await _wait(hass, freezer, 10 * 60)
    await _set_source(hass, "25")

    # Half the window is 20 and half is 25; without refreshes it stays at 20
    await _wait(hass, freezer, 30 * 60)
    assert hass.states.get(FILTERED).state == "22.5"

    for _ in range(12):
        await _wait(hass, freezer, 5 * 60)
    assert hass.states.get(FILTERED).state == "25.0"


@pytest.mark.usefixtures("recorder_mock")
async def test_refresh_after_outlier_filter_reaches_steady_value(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a refreshed time SMA after an outlier filter reaches the new value."""
    await _setup(
        hass,
        [
            {"filter": "outlier", "window_size": 3, "radius": 10.0},
            {
                "filter": "time_simple_moving_average",
                "window_size": "00:01",
                "precision": 2,
                "max_sub_interval": "00:00:30",
            },
        ],
    )

    for value in ("20", "21", "25"):
        await _set_source(hass, value)

    for _ in range(4):
        await _wait(hass, freezer, 30)
    assert hass.states.get(FILTERED).state == "25.0"


@pytest.mark.usefixtures("recorder_mock")
async def test_time_throttle_refresh_stops_once_emitted(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test repeating an emitted reading does not hold back the next real one."""
    await _setup(
        hass,
        [
            {
                "filter": "time_throttle",
                "window_size": "00:01",
                "max_sub_interval": "00:05",
            }
        ],
    )

    await _set_source(hass, "10")
    await _wait(hass, freezer, 300)
    await _wait(hass, freezer, 30)
    await _set_source(hass, "50")

    assert hass.states.get(FILTERED).state == "50.0"


@pytest.mark.usefixtures("recorder_mock")
async def test_skipped_invalid_reading_stops_numeric_refresh(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test an invalid reading held back by a throttle still stops the refresh."""
    await _setup(hass, [{"filter": "throttle", "window_size": 2}, LOWPASS_REFRESHED])

    await _set_source(hass, "0")
    await _set_source(hass, "10")
    await _set_source(hass, "20")
    assert hass.states.get(FILTERED).state == "10.0"

    # The throttle holds this reading back, so the lowpass never sees it
    await _set_source(hass, "not a number")
    await _wait(hass, freezer, 60)

    assert hass.states.get(FILTERED).state == "10.0"


@pytest.mark.usefixtures("recorder_mock")
async def test_refresh_uses_attributes_of_its_reading(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a held back reading is shown with its own attributes."""
    await _setup(
        hass,
        [
            {
                "filter": "time_throttle",
                "window_size": "00:01",
                "max_sub_interval": "00:00:30",
            }
        ],
    )

    await _set_source(hass, "10", {ATTR_DEVICE_CLASS: "temperature"})
    await _set_source(hass, "20", {ATTR_DEVICE_CLASS: "humidity"})
    assert hass.states.get(FILTERED).attributes[ATTR_DEVICE_CLASS] == "temperature"

    await _wait(hass, freezer, 30)
    await _wait(hass, freezer, 31)

    state = hass.states.get(FILTERED)
    assert state.state == "20.0"
    assert state.attributes[ATTR_DEVICE_CLASS] == "humidity"


@pytest.mark.usefixtures("recorder_mock")
async def test_history_replay_forgets_inputs_before_unavailable(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a reading from before an unavailable state is not repeated."""
    hass.set_state(CoreState.not_running)
    history = []
    for value in ("0", "10", "20", STATE_UNAVAILABLE, "30"):
        freezer.tick(timedelta(seconds=10))
        hass.states.async_set(SOURCE, value)
        history.append(hass.states.get(SOURCE))

    with patch(
        "homeassistant.components.recorder.history.get_last_state_changes",
        return_value={SOURCE: history},
    ):
        await _setup(
            hass, [{"filter": "throttle", "window_size": 2}, LOWPASS_REFRESHED]
        )
    await hass.async_start()
    await hass.async_block_till_done()
    assert hass.states.get(FILTERED).state == "10.0"

    # The throttle held 30 back, so the lowpass has no input to repeat
    await _wait(hass, freezer, 60)
    assert hass.states.get(FILTERED).state == "10.0"


@pytest.mark.usefixtures("recorder_mock")
async def test_lowpass_refresh_not_stopped_by_rounding(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a lowpass rounded to whole numbers still reaches a steady value."""
    await _setup(
        hass,
        [
            {
                "filter": "lowpass",
                "time_constant": 10,
                "precision": 0,
                "max_sub_interval": "00:00:30",
            }
        ],
    )

    await _set_source(hass, "20")
    await _set_source(hass, "24")
    assert hass.states.get(FILTERED).state == "20"

    for _ in range(40):
        await _wait(hass, freezer, 30)
    assert hass.states.get(FILTERED).state == "24"
