"""Test the Tractive sensor platform."""

from unittest.mock import AsyncMock, patch

from aiotractive import PetStatus
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.tractive.const import DOMAIN
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import init_integration
from .conftest import PET_ID


async def test_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_tractive_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test states of the sensor."""
    with patch("homeassistant.components.tractive.PLATFORMS", [Platform.SENSOR]):
        await init_integration(hass, mock_config_entry)

        mock_tractive_client.set_tracker_status(
            battery_level=88,
            tracker_state="operational",
            power_saving=True,
            battery_charging=True,
        )
        mock_tractive_client.set_pet_status(
            daily_goal=200,
            minutes_active=150,
            minutes_day_sleep=100,
            minutes_night_sleep=300,
            minutes_rest=122,
            weight=23700,
            resting_heart_rate_status="normal",
            resting_respiratory_rate_status="elevated",
            scratch_status="normal",
        )
        await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_sensor_device_assignment(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_tractive_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that hardware sensors are on the tracker device and health sensors on the pet device."""
    with patch("homeassistant.components.tractive.PLATFORMS", [Platform.SENSOR]):
        await init_integration(hass, mock_config_entry)

    tracker_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "device_id_123"), mock_config_entry.entry_id
    )
    assert tracker_device is not None

    pet_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "pet_id_123"), mock_config_entry.entry_id
    )
    assert pet_device is not None
    assert pet_device.via_device_id == tracker_device.id

    for entity_id in (
        "sensor.tracker_device_id_123_battery",
        "sensor.tracker_device_id_123_status",
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.device_id == tracker_device.id

    for entity_id in (
        "sensor.test_pet_activity_time",
        "sensor.test_pet_rest_time",
        "sensor.test_pet_daily_goal",
        "sensor.test_pet_day_sleep",
        "sensor.test_pet_night_sleep",
        "sensor.test_pet_weight",
        "sensor.test_pet_resting_heart_rate_status",
        "sensor.test_pet_resting_respiratory_rate_status",
        "sensor.test_pet_scratch_status",
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.device_id == pet_device.id


async def test_sensor_weight_update(
    hass: HomeAssistant,
    mock_tractive_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the weight sensor follows pet status updates and becomes unknown without a value."""
    with patch("homeassistant.components.tractive.PLATFORMS", [Platform.SENSOR]):
        await init_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.test_pet_weight")
    assert state is not None
    assert state.state == "23.7"

    mock_tractive_client.set_pet_status(weight=24100)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_pet_weight")
    assert state is not None
    assert state.state == "24.1"

    mock_tractive_client.set_pet_status(weight=None)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_pet_weight")
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "status", ["calculating_baseline", "not_enough_data_today", "not_synced_yet"]
)
async def test_sensor_health_status_without_value(
    hass: HomeAssistant,
    mock_tractive_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    status: str,
) -> None:
    """Test a health status sensor is unknown while Tractive has no value for it."""
    with patch("homeassistant.components.tractive.PLATFORMS", [Platform.SENSOR]):
        await init_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.test_pet_resting_heart_rate_status")
    assert state is not None
    assert state.state == "elevated"

    mock_tractive_client.set_pet_status(resting_heart_rate_status=status)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_pet_resting_heart_rate_status")
    assert state is not None
    assert state.state == STATE_UNKNOWN


async def test_sensor_resting_status_lower(
    hass: HomeAssistant,
    mock_tractive_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test resting status sensors accept the lower status from Tractive."""
    with patch("homeassistant.components.tractive.PLATFORMS", [Platform.SENSOR]):
        await init_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.test_pet_resting_heart_rate_status")
    assert state is not None
    assert state.state == "elevated"

    state = hass.states.get("sensor.test_pet_resting_respiratory_rate_status")
    assert state is not None
    assert state.state == "normal"

    mock_tractive_client.set_pet_status(
        resting_heart_rate_status="lower",
        resting_respiratory_rate_status="lower",
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_pet_resting_heart_rate_status")
    assert state is not None
    assert state.state == "lower"

    state = hass.states.get("sensor.test_pet_resting_respiratory_rate_status")
    assert state is not None
    assert state.state == "lower"


async def test_sensor_without_health_data(
    hass: HomeAssistant,
    mock_tractive_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test health sensors are not created for a pet without health data."""
    mock_tractive_client.async_fetch_trackables.return_value[0].health_available = False
    mock_tractive_client.status.pets[PET_ID] = PetStatus(weight=23700)

    with patch("homeassistant.components.tractive.PLATFORMS", [Platform.SENSOR]):
        await init_integration(hass, mock_config_entry)

    for entity_id in (
        "sensor.test_pet_activity_time",
        "sensor.test_pet_rest_time",
        "sensor.test_pet_daily_goal",
        "sensor.test_pet_day_sleep",
        "sensor.test_pet_night_sleep",
        "sensor.test_pet_resting_heart_rate_status",
        "sensor.test_pet_resting_respiratory_rate_status",
        "sensor.test_pet_scratch_status",
    ):
        assert hass.states.get(entity_id) is None

    for entity_id in (
        "sensor.test_pet_weight",
        "sensor.tracker_device_id_123_battery",
        "sensor.tracker_device_id_123_status",
    ):
        assert hass.states.get(entity_id) is not None
