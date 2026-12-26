"""Test the Škoda sensor platform."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
    snapshot_platform,
)
from skoda_public_api.models.common import VehicleError
from skoda_public_api.models.enums import ChargingState
from skoda_public_api.models.vehicle import VehicleResponse
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.skoda.const import DOMAIN
from homeassistant.components.skoda.coordinator import UPDATE_INTERVAL
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration

STATUS_REPORT = "sensor.superb_last_vehicle_status_report"
CHARGING_REPORT = "sensor.superb_last_charging_report"
AIR_CONDITIONING_REPORT = "sensor.superb_last_air_conditioning_report"


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Only set up the sensor platform."""
    with patch("homeassistant.components.skoda._PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "vehicle_fixture",
    [
        "vehicle_electric.json",
        "vehicle_hybrid.json",
        "vehicle_combustion.json",
        "vehicle_incomplete.json",
        "vehicle_unavailable.json",
    ],
)
async def test_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Škoda sensor entities against a snapshot."""
    freezer.move_to("2024-01-10T12:00:00+00:00")

    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize("vehicle_fixture", ["vehicle_hybrid.json"])
async def test_sensor_unknown_when_data_becomes_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a sensor reports unknown when a later update lacks its data."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get("sensor.superb_fuel_level"))
    assert state.state == "42"

    mock_skoda_client.get_vehicle.return_value = VehicleResponse.model_validate(
        await async_load_json_object_fixture(hass, "vehicle_unavailable.json", DOMAIN)
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.superb_fuel_level"))
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("charging_state", "expected_state"),
    [
        (ChargingState.CHARGING, "charging"),
        (ChargingState.CHARGING_ERROR, "charging_error"),
        (ChargingState.UNKNOWN, STATE_UNKNOWN),
    ],
)
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_hybrid.json"])
async def test_charging_state_follows_vehicle(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    charging_state: ChargingState,
    expected_state: str,
) -> None:
    """Test the charging state sensor follows the state reported by the vehicle."""
    await setup_integration(hass, mock_config_entry)

    vehicle = mock_skoda_client.get_vehicle.return_value.vehicle
    vehicle.charging.status.state = charging_state
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.superb_charging_state"))
    assert state.state == expected_state


async def _async_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: AsyncMock,
    response: VehicleResponse,
) -> None:
    """Let the coordinator fetch a new response object, as the real client returns."""
    client.get_vehicle.return_value = response.model_copy(deep=True)
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _states(hass: HomeAssistant, *entity_ids: str) -> list[str | None]:
    """Return the states of the entities, None for one that does not exist."""
    return [
        state.state if (state := hass.states.get(entity_id)) else None
        for entity_id in entity_ids
    ]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_hybrid.json"])
async def test_last_reports_follow_their_own_section(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test each last report sensor follows only its own part of the vehicle data."""
    response = mock_skoda_client.get_vehicle.return_value.model_copy(deep=True)
    vehicle = response.vehicle
    vehicle.status.car_captured_timestamp = "2024-01-10T09:00:00Z"
    vehicle.charging.car_captured_timestamp = "2024-01-10T10:00:00Z"
    vehicle.air_conditioning.car_captured_timestamp = "2024-01-10T13:00:00+02:00"
    mock_skoda_client.get_vehicle.return_value = response.model_copy(deep=True)
    reports = (STATUS_REPORT, CHARGING_REPORT, AIR_CONDITIONING_REPORT)

    await setup_integration(hass, mock_config_entry)

    status_at = "2024-01-10T09:00:00+00:00"
    charging_at = "2024-01-10T10:00:00+00:00"
    air_conditioning_at = "2024-01-10T11:00:00+00:00"
    assert _states(hass, *reports) == [status_at, charging_at, air_conditioning_at]

    vehicle.status.car_captured_timestamp = "2024-01-10T12:00:00Z"
    vehicle.charging.car_captured_timestamp = "2024-01-10T12:01:00Z"
    vehicle.air_conditioning.car_captured_timestamp = "2024-01-10T12:02:00Z"
    await _async_poll(hass, freezer, mock_skoda_client, response)

    status_at = "2024-01-10T12:00:00+00:00"
    charging_at = "2024-01-10T12:01:00+00:00"
    air_conditioning_at = "2024-01-10T12:02:00+00:00"
    assert _states(hass, *reports) == [status_at, charging_at, air_conditioning_at]

    vehicle.status = None
    await _async_poll(hass, freezer, mock_skoda_client, response)

    assert _states(hass, *reports) == [STATE_UNKNOWN, charging_at, air_conditioning_at]

    vehicle.charging = None
    await _async_poll(hass, freezer, mock_skoda_client, response)

    assert _states(hass, *reports) == [
        STATE_UNKNOWN,
        STATE_UNKNOWN,
        air_conditioning_at,
    ]

    vehicle.air_conditioning = None
    await _async_poll(hass, freezer, mock_skoda_client, response)

    assert _states(hass, *reports) == [STATE_UNKNOWN] * 3


@pytest.mark.parametrize(
    "timestamp",
    [
        pytest.param(None, id="missing"),
        pytest.param("not-a-timestamp", id="malformed"),
        pytest.param("2024-13-10T11:55:00Z", id="impossible_month"),
        pytest.param("9999-12-31T24:00:00Z", id="out_of_range"),
        pytest.param("0001-01-01T00:00:00+01:00", id="out_of_range_in_utc"),
        pytest.param("2024-01-10T11:55:00", id="no_utc_offset"),
    ],
)
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_hybrid.json"])
async def test_last_report_unknown_for_unusable_timestamp(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    timestamp: str | None,
) -> None:
    """Test a timestamp that cannot be trusted is reported as unknown."""
    vehicle = mock_skoda_client.get_vehicle.return_value.vehicle
    vehicle.status.car_captured_timestamp = timestamp

    await setup_integration(hass, mock_config_entry)

    assert _states(hass, STATUS_REPORT) == [STATE_UNKNOWN]


@pytest.mark.parametrize("vehicle_fixture", ["vehicle_hybrid.json"])
async def test_last_status_report_created_when_status_unavailable_at_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a temporary status failure at setup does not leave out the sensor."""
    response = mock_skoda_client.get_vehicle.return_value
    working_response = response.model_copy(deep=True)
    response.vehicle.status = None
    response.errors = [
        VehicleError(
            type="VEHICLE_STATUS_UNAVAILABLE",
            description="Vehicle status is temporarily unavailable.",
        )
    ]

    await setup_integration(hass, mock_config_entry)

    assert _states(hass, STATUS_REPORT) == [STATE_UNKNOWN]

    await _async_poll(hass, freezer, mock_skoda_client, working_response)

    assert _states(hass, STATUS_REPORT) == ["2024-01-10T11:55:00+00:00"]
