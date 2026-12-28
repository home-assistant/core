"""Tests for the Starlink sensors."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_restore_state_shutdown_restart,
    snapshot_platform,
)
from starlink_grpc import GrpcError
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import (
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.json import JsonArrayType

from . import STATUS_DATA_FIXTURE, setup_integration

ENTITY_ID = "sensor.starlink_signal_quality"


def _status_with_signal_quality(signal_quality: float | None) -> JsonArrayType:
    """Return status data with the given signal quality."""
    status_data = deepcopy(STATUS_DATA_FIXTURE)
    status_data[0]["signal_quality"] = signal_quality
    return status_data


@pytest.mark.parametrize(
    ("status_data", "expected_state"),
    [
        pytest.param(_status_with_signal_quality(0.7), "70.0", id="reported"),
        pytest.param(_status_with_signal_quality(0.0), "0.0", id="zero"),
        pytest.param(
            _status_with_signal_quality(None), STATE_UNKNOWN, id="not_reported"
        ),
    ],
    indirect=["status_data"],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_signal_quality(hass: HomeAssistant, expected_state: str) -> None:
    """Test the signal quality sensor."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == expected_state
    assert state.attributes["unit_of_measurement"] == PERCENTAGE


def _status_with_obstruction(
    fraction: float | None, duration: float | None, interval: float | None
) -> JsonArrayType:
    """Return status data with the given obstruction statistics."""
    status_data = deepcopy(STATUS_DATA_FIXTURE)
    status_data[0]["fraction_obstructed"] = fraction
    status_data[0]["obstruction_duration"] = duration
    status_data[0]["obstruction_interval"] = interval
    return status_data


@pytest.mark.parametrize(
    ("status_data", "obstruction", "duration", "interval"),
    [
        pytest.param(
            _status_with_obstruction(0.25, 1.5, 14400.0),
            "25.0",
            "1.5",
            "240.0",
            id="obstructed",
        ),
        pytest.param(
            _status_with_obstruction(0.0, None, None),
            "0.0",
            STATE_UNKNOWN,
            STATE_UNKNOWN,
            id="no_prolonged_obstructions",
        ),
        pytest.param(
            _status_with_obstruction(None, None, None),
            STATE_UNKNOWN,
            STATE_UNKNOWN,
            STATE_UNKNOWN,
            id="not_reported",
        ),
    ],
    indirect=["status_data"],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_obstruction_sensors(
    hass: HomeAssistant, obstruction: str, duration: str, interval: str
) -> None:
    """Test the obstruction sensors."""
    state = hass.states.get("sensor.starlink_obstruction")
    assert state is not None
    assert state.state == obstruction
    assert state.attributes["unit_of_measurement"] == PERCENTAGE

    state = hass.states.get("sensor.starlink_obstruction_duration")
    assert state is not None
    assert state.state == duration
    assert state.attributes["unit_of_measurement"] == UnitOfTime.SECONDS

    state = hass.states.get("sensor.starlink_obstruction_interval")
    assert state is not None
    assert state.state == interval
    assert state.attributes["unit_of_measurement"] == UnitOfTime.MINUTES


@pytest.mark.usefixtures("init_integration")
async def test_obstruction_sensors_enabled_by_default(
    entity_registry: er.EntityRegistry,
) -> None:
    """Test only the obstruction percentage is enabled by default."""
    entry = entity_registry.async_get("sensor.starlink_obstruction")
    assert entry is not None
    assert entry.disabled_by is None

    for entity_id in (
        "sensor.starlink_obstruction_duration",
        "sensor.starlink_obstruction_interval",
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.parametrize(
    ("dish_state", "expected_state"),
    [
        pytest.param("CONNECTED", "connected", id="connected"),
        pytest.param("SEARCHING", "searching", id="searching"),
        pytest.param("THERMAL_SHUTDOWN", "thermal_shutdown", id="thermal_shutdown"),
        pytest.param("UNKNOWN", STATE_UNKNOWN, id="unknown"),
        pytest.param("SOMETHING_NEW", STATE_UNKNOWN, id="not_in_options"),
    ],
)
async def test_connection_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    status_data: JsonArrayType,
    dish_state: str,
    expected_state: str,
) -> None:
    """Test the connection state sensor, including states it doesn't know."""
    status_data[0]["state"] = dish_state
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.starlink_connection_state")
    assert state is not None
    assert state.state == expected_state


async def _poll_with_ping(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_status_data: MagicMock,
    ping: float,
) -> None:
    """Poll the dish, with a new ping so the coordinator sees changed data."""
    status_data = deepcopy(STATUS_DATA_FIXTURE)
    status_data[0]["pop_ping_latency_ms"] = ping
    mock_status_data.return_value = status_data
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


ACCUMULATION_SENSORS = pytest.mark.parametrize(
    ("entity_id", "usage_per_poll"),
    [
        pytest.param("sensor.starlink_download", 0.072504227, id="download"),
        pytest.param("sensor.starlink_upload", 0.005719755, id="upload"),
        pytest.param("sensor.starlink_energy", 0.007862313684887356, id="energy"),
    ],
)


@ACCUMULATION_SENSORS
@pytest.mark.usefixtures("init_integration")
async def test_accumulation_not_changed_by_saving_state(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_status_data: MagicMock,
    entity_id: str,
    usage_per_poll: float,
) -> None:
    """Test saving the restore state doesn't count the last usage again."""
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(usage_per_poll)

    await async_mock_restore_state_shutdown_restart(hass)
    await _poll_with_ping(hass, freezer, mock_status_data, 99.0)

    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(2 * usage_per_poll)


@ACCUMULATION_SENSORS
async def test_accumulation_not_changed_by_failed_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_status_data: MagicMock,
    entity_id: str,
    usage_per_poll: float,
) -> None:
    """Test a failed poll doesn't count the last usage again."""
    mock_status_data.side_effect = GrpcError("No response")
    await _poll_with_ping(hass, freezer, mock_status_data, 99.0)

    assert init_integration.runtime_data.last_update_success is False
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    mock_status_data.side_effect = None
    await _poll_with_ping(hass, freezer, mock_status_data, 99.0)

    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(2 * usage_per_poll)


@pytest.mark.freeze_time("2026-06-01 12:00:00+00:00")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all sensor entities."""
    with patch("homeassistant.components.starlink.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
