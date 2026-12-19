"""Test Prusalink sensors."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    REVOLUTIONS_PER_MINUTE,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
    UnitOfLength,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.fixture(autouse=True)
def setup_sensor_platform_only():
    """Only setup sensor platform."""
    with patch("homeassistant.components.prusalink.PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_no_job(
    hass: HomeAssistant,
    mock_config_entry,
    mock_api,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test sensors while no job active."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_idle_job_mk3(
    hass: HomeAssistant,
    mock_config_entry,
    mock_api,
    mock_job_api_idle_mk3,
) -> None:
    """Test sensors while job state is idle (MK3)."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    state = hass.states.get("sensor.workshop_mock_title")
    assert state is not None
    assert state.state == "idle"
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == [
        "idle",
        "busy",
        "printing",
        "paused",
        "finished",
        "stopped",
        "error",
        "attention",
        "ready",
    ]

    state = hass.states.get("sensor.workshop_mock_title_heatbed_temperature")
    assert state is not None
    assert state.state == "41.9"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    state = hass.states.get("sensor.workshop_mock_title_nozzle_temperature")
    assert state is not None
    assert state.state == "47.8"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    state = hass.states.get("sensor.workshop_mock_title_heatbed_target_temperature")
    assert state is not None
    assert state.state == "60.5"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    state = hass.states.get("sensor.workshop_mock_title_nozzle_target_temperature")
    assert state is not None
    assert state.state == "210.1"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    state = hass.states.get("sensor.workshop_mock_title_z_height")
    assert state is not None
    assert state.state == "1.8"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfLength.MILLIMETERS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.DISTANCE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    state = hass.states.get("sensor.workshop_mock_title_print_speed")
    assert state is not None
    assert state.state == "100"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE

    state = hass.states.get("sensor.workshop_mock_title_material")
    assert state is not None
    assert state.state == "PLA"

    state = hass.states.get("sensor.workshop_mock_title_nozzle_diameter")
    assert state is not None
    assert state.state == "0.4"

    state = hass.states.get("sensor.workshop_mock_title_print_flow")
    assert state is not None
    assert state.state == "100"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE

    state = hass.states.get("sensor.workshop_mock_title_progress")
    assert state is not None
    assert state.state == "unavailable"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "%"

    state = hass.states.get("sensor.workshop_mock_title_filename")
    assert state is not None
    assert state.state == "unavailable"

    state = hass.states.get("sensor.workshop_mock_title_print_start")
    assert state is not None
    assert state.state == "unavailable"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TIMESTAMP
    )

    state = hass.states.get("sensor.workshop_mock_title_print_finish")
    assert state is not None
    assert state.state == "unavailable"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TIMESTAMP
    )

    state = hass.states.get("sensor.workshop_mock_title_hotend_fan")
    assert state is not None
    assert state.state == "100"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == REVOLUTIONS_PER_MINUTE
    )

    state = hass.states.get("sensor.workshop_mock_title_print_fan")
    assert state is not None
    assert state.state == "75"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == REVOLUTIONS_PER_MINUTE
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_active_job(
    hass: HomeAssistant,
    mock_config_entry,
    mock_api,
    mock_get_status_printing,
    mock_job_api_printing,
) -> None:
    """Test sensors while active job."""
    with patch(
        "homeassistant.components.prusalink.sensor.utcnow",
        return_value=datetime(2022, 8, 27, 14, 0, 0, tzinfo=UTC),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    state = hass.states.get("sensor.workshop_mock_title")
    assert state is not None
    assert state.state == "printing"

    state = hass.states.get("sensor.workshop_mock_title_progress")
    assert state is not None
    assert state.state == "37.0"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "%"

    state = hass.states.get("sensor.workshop_mock_title_filename")
    assert state is not None
    assert state.state == "TabletStand3.bgcode"

    state = hass.states.get("sensor.workshop_mock_title_print_start")
    assert state is not None
    assert state.state == "2022-08-27T01:46:53+00:00"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TIMESTAMP
    )

    state = hass.states.get("sensor.workshop_mock_title_print_finish")
    assert state is not None
    assert state.state == "2022-08-28T10:17:00+00:00"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TIMESTAMP
    )

    state = hass.states.get("sensor.workshop_mock_title_hotend_fan")
    assert state is not None
    assert state.state == "5000"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == REVOLUTIONS_PER_MINUTE
    )

    state = hass.states.get("sensor.workshop_mock_title_print_fan")
    assert state is not None
    assert state.state == "2500"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == REVOLUTIONS_PER_MINUTE
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_axis_x_y_sensors(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_api: None
) -> None:
    """Test X and Y axis position sensors."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    state = hass.states.get("sensor.workshop_mock_title_x_position")
    assert state is not None
    assert state.state == "7.9"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfLength.MILLIMETERS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.DISTANCE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    state = hass.states.get("sensor.workshop_mock_title_y_position")
    assert state is not None
    assert state.state == "8.4"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfLength.MILLIMETERS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.DISTANCE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_axis_x_y_not_created_when_absent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: None,
    mock_get_status_idle: dict[str, Any],
) -> None:
    """X and Y sensors are not created when axis fields are absent from the response."""
    del mock_get_status_idle["printer"]["axis_x"]
    del mock_get_status_idle["printer"]["axis_y"]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert hass.states.get("sensor.workshop_mock_title_x_position") is None
    assert hass.states.get("sensor.workshop_mock_title_y_position") is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_min_extrusion_temp_sensor(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_api: None
) -> None:
    """Test minimum extrusion temperature sensor from info endpoint."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    state = hass.states.get("sensor.workshop_mock_title_minimum_extrusion_temperature")
    assert state is not None
    assert state.state == "170"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_min_extrusion_temp_not_created_when_absent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: None,
    mock_info_api: dict[str, Any],
) -> None:
    """Min extrusion temp sensor is not created when the info field is absent."""
    del mock_info_api["min_extrusion_temp"]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert (
        hass.states.get("sensor.workshop_mock_title_minimum_extrusion_temperature")
        is None
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_job_timestamps_not_derived_after_the_print(
    hass: HomeAssistant,
    mock_config_entry,
    mock_api,
    mock_get_status_printing,
    mock_job_api_printing,
    mock_job_api_attention,
) -> None:
    """Test the job timestamps stop being derived once the print has ended."""
    # A finished print keeps reporting the job while the printer waits for the
    # part to be removed, with the printing time frozen and nothing remaining.
    mock_job_api_printing["time_remaining"] = 0

    with patch(
        "homeassistant.components.prusalink.sensor.utcnow",
        return_value=datetime(2022, 8, 27, 14, 0, 0, tzinfo=UTC),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    state = hass.states.get("sensor.workshop_mock_title")
    assert state is not None
    assert state.state == "attention"

    # Deriving these from the wall clock now only produces a drifting start and
    # a finish that is forever "just now".
    state = hass.states.get("sensor.workshop_mock_title_print_start")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    state = hass.states.get("sensor.workshop_mock_title_print_finish")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_job_timestamps_kept_while_paused(
    hass: HomeAssistant,
    mock_config_entry,
    mock_api,
    mock_get_status_printing,
    mock_job_api_paused,
) -> None:
    """Test the job timestamps stay available while the job is paused."""
    with patch(
        "homeassistant.components.prusalink.sensor.utcnow",
        return_value=datetime(2022, 8, 27, 14, 0, 0, tzinfo=UTC),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    state = hass.states.get("sensor.workshop_mock_title_print_start")
    assert state is not None
    assert state.state == "2022-08-27T01:46:53+00:00"

    state = hass.states.get("sensor.workshop_mock_title_print_finish")
    assert state is not None
    assert state.state == "2022-08-28T10:17:00+00:00"


@pytest.mark.parametrize(
    ("printing_delta", "remaining_delta", "expected_start", "expected_finish"),
    [
        pytest.param(
            90,
            -90,
            "2022-08-27T01:46:53+00:00",
            "2022-08-28T10:17:00+00:00",
            id="jitter_held",
        ),
        pytest.param(
            180,
            300,
            "2022-08-27T01:43:53+00:00",
            "2022-08-28T10:22:00+00:00",
            id="change_shown",
        ),
    ],
)
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "mock_api", "mock_get_status_printing"
)
async def test_job_timestamps_ignore_variance(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_job_api_printing: dict[str, Any],
    printing_delta: int,
    remaining_delta: int,
    expected_start: str,
    expected_finish: str,
) -> None:
    """Test the job timestamps ignore small changes from polling jitter."""
    freezer.move_to(datetime(2022, 8, 27, 14, 0, 0, tzinfo=UTC))
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    state = hass.states.get("sensor.workshop_mock_title_print_start")
    assert state is not None
    assert state.state == "2022-08-27T01:46:53+00:00"

    state = hass.states.get("sensor.workshop_mock_title_print_finish")
    assert state is not None
    assert state.state == "2022-08-28T10:17:00+00:00"

    mock_job_api_printing["time_printing"] += 30 + printing_delta
    mock_job_api_printing["time_remaining"] += -30 + remaining_delta
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.workshop_mock_title_print_start")
    assert state is not None
    assert state.state == expected_start

    state = hass.states.get("sensor.workshop_mock_title_print_finish")
    assert state is not None
    assert state.state == expected_finish
