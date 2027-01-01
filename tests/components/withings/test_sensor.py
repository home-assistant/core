"""Tests for the Withings component."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from aiohttp import ClientError
from aiowithings import (
    Device,
    DeviceModel,
    DeviceType,
    Goals,
    MeasurementGroup,
    MeasurementType,
    NotificationCategory,
    WithingsError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_array_fixture,
    snapshot_platform,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.sensor import (
    SensorEntityCapabilityAttribute,
    SensorStateClass,
    async_unload_entry as async_unload_sensor_entry,
)
from homeassistant.components.withings import DOMAIN
from homeassistant.config_entries import (
    RELOAD_AFTER_UPDATE_DELAY,
    ConfigEntry,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from . import (
    call_webhook,
    load_activity_fixture,
    load_device_fixture,
    load_goals_fixture,
    load_measurements_fixture,
    load_sleep_fixture,
    load_workout_fixture,
    prepare_webhook_setup,
    setup_integration,
)
from .conftest import USER_ID, WEBHOOK_ID

BMR_ENTITY_ID = "sensor.henk_basal_metabolic_rate"


@pytest.mark.freeze_time("2023-10-21 12:00:00")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch("homeassistant.components.withings.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, polling_config_entry)

    await snapshot_platform(
        hass, entity_registry, snapshot, polling_config_entry.entry_id
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("value", "unit", "expected_state"),
    [
        pytest.param(2252, 0, "2252", id="whole-number"),
        pytest.param(22525, -1, "2252.5", id="negative-exponent"),
        pytest.param(225, 1, "2250", id="positive-exponent"),
    ],
)
async def test_basal_metabolic_rate(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    value: int,
    unit: int,
    expected_state: str,
) -> None:
    """Test BMR uses the library-scaled value in kcal per day."""
    measurements = await async_load_json_array_fixture(
        hass, "withings/measurements_bmr.json"
    )
    measurements[0]["measures"][0].update(value=value, unit=unit)
    withings.get_measurement_in_period.return_value = [
        MeasurementGroup.from_dict(group) for group in measurements
    ]

    await setup_integration(hass, polling_config_entry, False)

    state = hass.states.get(BMR_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "kcal/day"
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )


async def test_basal_metabolic_rate_disabled_by_default(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the additional metabolic measurement is disabled by default."""
    withings.get_measurement_in_period.return_value = load_measurements_fixture(
        "withings/measurements_bmr.json"
    )

    await setup_integration(hass, polling_config_entry, False)

    entry = entity_registry.async_get(BMR_ENTITY_ID)
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(BMR_ENTITY_ID) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_basal_metabolic_rate_added_and_updated_on_refresh(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test BMR appears only when returned and then follows new readings."""
    withings.get_measurement_in_period.return_value = load_measurements_fixture(
        "withings/measurements_1.json"
    )
    await setup_integration(hass, polling_config_entry, False)
    assert entity_registry.async_get(BMR_ENTITY_ID) is None
    weight = hass.states.get("sensor.henk_weight")
    assert weight is not None

    withings.get_measurement_since.return_value = load_measurements_fixture(
        "withings/measurements_bmr.json"
    )
    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(BMR_ENTITY_ID)
    assert state is not None
    assert state.state == "2252"
    assert hass.states.get("sensor.henk_weight").state == weight.state

    measurements = await async_load_json_array_fixture(
        hass, "withings/measurements_bmr.json"
    )
    measurements[0]["date"] += 600
    measurements[0]["measures"][0].update(value=21005, unit=-1)
    withings.get_measurement_since.return_value = [
        MeasurementGroup.from_dict(group) for group in measurements
    ]
    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(BMR_ENTITY_ID).state == "2100.5"


async def test_update_failed(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test all entities."""
    await setup_integration(hass, polling_config_entry, False)

    withings.get_measurement_since.side_effect = Exception
    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.henk_weight")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_update_updates_incrementally(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test fetching new data updates since the last valid update."""
    await setup_integration(hass, polling_config_entry, False)

    async def _skip_10_minutes() -> None:
        freezer.tick(timedelta(minutes=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert withings.get_measurement_since.call_args_list == []
    await _skip_10_minutes()
    assert (
        str(withings.get_measurement_since.call_args_list[0].args[0])
        == "2019-08-01 12:00:00+00:00"
    )

    withings.get_measurement_since.return_value = load_measurements_fixture(
        "withings/measurements_1.json"
    )

    await _skip_10_minutes()
    assert (
        str(withings.get_measurement_since.call_args_list[1].args[0])
        == "2019-08-01 12:00:00+00:00"
    )

    await _skip_10_minutes()
    assert (
        str(withings.get_measurement_since.call_args_list[2].args[0])
        == "2021-04-16 20:30:55+00:00"
    )

    state = hass.states.get("sensor.henk_weight")
    assert state is not None
    assert state.state == "71"
    assert len(withings.get_measurement_in_period.call_args_list) == 1


async def test_workout_sensor_keeps_latest_workout_after_webhook_updates(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test webhook updates accept newer/equal workouts and ignore older ones."""
    initial = replace(load_workout_fixture()[0], distance=100)
    newer = replace(
        initial,
        end_date=initial.end_date + timedelta(hours=1),
        distance=200,
    )
    older = replace(
        initial,
        end_date=initial.end_date - timedelta(minutes=1),
        distance=50,
    )
    equal = replace(newer, distance=250)
    withings.get_workouts_in_period.return_value = [initial]
    withings.get_workouts_since.side_effect = [[older, newer], [older], [equal]]

    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)
    client = await hass_client_no_auth()
    sensor = "sensor.henk_distance_travelled_last_workout"
    calendar = "calendar.henk_workouts"

    async def _webhook_update(expected_distance: str) -> None:
        response = await call_webhook(
            hass,
            WEBHOOK_ID,
            {"userid": USER_ID, "appli": NotificationCategory.ACTIVITY},
            client,
        )
        assert response.message_code == 0
        state = hass.states.get(sensor)
        assert state is not None
        assert state.state == expected_distance
        assert hass.states.get(calendar) is not None
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    state = hass.states.get(sensor)
    assert state is not None
    assert state.state == "100"
    assert hass.states.get(calendar) is not None

    await _webhook_update("200")
    await _webhook_update("200")
    await _webhook_update("250")

    assert [call.args[0] for call in withings.get_workouts_since.call_args_list] == [
        initial.end_date,
        newer.end_date,
        newer.end_date,
    ]


async def test_update_new_measurement_creates_new_sensor(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test fetching a new measurement will add a new sensor."""
    withings.get_measurement_in_period.return_value = load_measurements_fixture(
        "withings/measurements_1.json"
    )
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.henk_fat_mass") is None

    withings.get_measurement_in_period.return_value = load_measurements_fixture()

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_fat_mass")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "entity_id", ["sensor.henk_weight", "sensor.henk_fat_mass_in_torso"]
)
async def test_measurement_sensors_created_when_existed(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    entity_id: str,
) -> None:
    """Test measurement sensors are added if they existed before."""
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get(entity_id).state != STATE_UNKNOWN

    withings.get_measurement_in_period.return_value = []

    await hass.config_entries.async_reload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN
    assert not state.attributes.get(EntityStateAttribute.RESTORED)

    withings.get_measurement_in_period.return_value = load_measurements_fixture()

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state != STATE_UNKNOWN
    assert "Platform withings does not generate unique IDs" not in caplog.text


async def test_measurement_sensors_load_older_reading(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors that existed before get their latest older reading."""
    freezer.move_to("2023-10-21 12:00:00")
    await setup_integration(hass, polling_config_entry, False)

    weight = hass.states.get("sensor.henk_weight").state
    assert weight != STATE_UNKNOWN

    withings.get_measurement_in_period.reset_mock()
    withings.get_measurement_in_period.side_effect = [
        [],
        load_measurements_fixture(),
    ]

    await hass.config_entries.async_reload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_weight").state == weight
    assert withings.get_measurement_in_period.call_count == 2
    start, end, measurement_types = withings.get_measurement_in_period.call_args.args
    assert str(start) == "2022-10-07 12:00:00+00:00"
    assert str(end) == "2023-10-07 12:00:00+00:00"
    assert MeasurementType.WEIGHT in measurement_types
    # Disabled sensors are not asked for
    assert MeasurementType.FAT_MASS_FOR_SEGMENTS not in measurement_types


@pytest.mark.parametrize("error", [WithingsError, ClientError])
async def test_measurement_sensors_older_reading_fails(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    error: type[Exception],
) -> None:
    """Test sensors stay unknown when the older readings cannot be loaded."""
    await setup_integration(hass, polling_config_entry, False)

    withings.get_measurement_in_period.side_effect = [[], error]

    await hass.config_entries.async_reload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert polling_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.henk_weight").state == STATE_UNKNOWN


async def test_update_new_goals_creates_new_sensor(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test fetching new goals will add a new sensor."""

    withings.get_goals.return_value = load_goals_fixture("withings/goals_1.json")

    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.henk_step_goal") is None
    assert hass.states.get("sensor.henk_weight_goal")

    withings.get_goals.return_value = load_goals_fixture()

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_step_goal")


async def test_activity_sensors_unknown_next_day(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test activity sensors will return unknown the next day."""
    freezer.move_to("2023-10-21 12:00:00")
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.henk_steps_today")

    withings.get_activities_since.return_value = []

    freezer.tick(timedelta(days=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_steps_today").state == STATE_UNKNOWN


async def test_activity_sensors_same_result_same_day(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test activity sensors will return the same result if old data is updated."""
    freezer.move_to("2023-10-21 12:00:00")
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.henk_steps_today").state == "1155"

    withings.get_activities_since.return_value = []

    freezer.tick(timedelta(hours=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_steps_today").state == "1155"


async def test_activity_sensors_created_when_existed(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test activity sensors will be added if they existed before."""
    freezer.move_to("2023-10-21 12:00:00")
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.henk_steps_today")
    assert hass.states.get("sensor.henk_steps_today").state != STATE_UNKNOWN

    withings.get_activities_in_period.return_value = []

    await hass.config_entries.async_reload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_steps_today").state == STATE_UNKNOWN


async def test_activity_sensors_created_when_receive_activity_data(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test activity sensors will be added if we receive activity data."""
    freezer.move_to("2023-10-21 12:00:00")
    withings.get_activities_in_period.return_value = []
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.henk_steps_today") is None

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_steps_today") is None

    withings.get_activities_in_period.return_value = load_activity_fixture()

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_steps_today")


async def test_activity_sensors_respect_timezone(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test activity sensors use HA timezone instead of system timezone."""
    await hass.config.async_set_time_zone("Asia/Tokyo")
    freezer.move_to("2023-10-20T20:00:00+00:00")
    await setup_integration(hass, polling_config_entry, False)

    state = hass.states.get("sensor.henk_steps_today")
    assert state is not None
    assert state.state == "1155"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sleep_sensors_created_when_existed(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """Test sleep sensors will be added if they existed before."""
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.henk_deep_sleep")
    assert hass.states.get("sensor.henk_deep_sleep").state != STATE_UNKNOWN

    withings.get_sleep_summary_since.return_value = []

    await hass.config_entries.async_reload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_deep_sleep").state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sleep_sensors_created_when_receive_sleep_data(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sleep sensors will be added if we receive sleep data."""
    withings.get_sleep_summary_since.return_value = []
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.henk_deep_sleep") is None

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_deep_sleep") is None

    withings.get_sleep_summary_since.return_value = load_sleep_fixture()

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_deep_sleep")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_apnea_hypopnea_index_no_reading(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """Test a negative apnea-hypopnea index (no reading) is reported as unknown."""
    withings.get_sleep_summary_since.return_value = [
        replace(sleep_summary, apnea_hypopnea_index=-1)
        for sleep_summary in load_sleep_fixture()
    ]
    await setup_integration(hass, polling_config_entry, False)

    state = hass.states.get("sensor.henk_apnea_hypopnea_index")
    assert state is not None
    assert state.state == STATE_UNKNOWN


async def test_workout_sensors_created_when_existed(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """Test workout sensors will be added if they existed before."""
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.henk_last_workout_type")
    assert hass.states.get("sensor.henk_last_workout_type").state != STATE_UNKNOWN

    withings.get_workouts_in_period.return_value = []

    await hass.config_entries.async_reload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_last_workout_type").state == STATE_UNKNOWN


async def test_workout_sensors_created_when_receive_workout_data(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test workout sensors will be added if we receive workout data."""
    withings.get_workouts_in_period.return_value = []
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.henk_last_workout_type") is None

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_last_workout_type") is None

    withings.get_workouts_in_period.return_value = load_workout_fixture()

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.henk_last_workout_type")


async def test_warning_if_no_entities_created(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test we log a warning if no entities are created at startup."""
    withings.get_workouts_in_period.return_value = []
    withings.get_goals.return_value = Goals(None, None, None)
    withings.get_measurement_in_period.return_value = []
    withings.get_sleep_summary_since.return_value = []
    withings.get_activities_since.return_value = []
    await setup_integration(hass, polling_config_entry, False)

    assert "No data found for Withings entry" in caplog.text


async def test_device_sensors_created_when_device_data_received(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device sensors will be added if we receive device data."""
    withings.get_devices.return_value = []
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.body_battery") is None

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.body_battery") is None

    withings.get_devices.return_value = load_device_fixture()

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.body_battery")
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, "f998be4b9ccc9e136fd8cd8e8e344c31ec3b271d"),
        polling_config_entry.entry_id,
    )

    withings.get_devices.return_value = []

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.body_battery") is None
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, "f998be4b9ccc9e136fd8cd8e8e344c31ec3b271d"),
        polling_config_entry.entry_id,
    )


async def test_no_battery_sensor_for_aura_sensor_v2(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the wired Aura Sensor V2 gets a device, but no battery sensor."""
    device = replace(
        load_device_fixture()[0],
        device_type=DeviceType.SLEEP_MONITOR,
        model=DeviceModel.AURA_SENSOR_V2,
        raw_model="Aura Sensor V2",
    )
    withings.get_devices.return_value = [device]
    await setup_integration(hass, polling_config_entry, False)

    assert (
        entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{device.device_id}_battery"
        )
        is None
    )
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, device.device_id), polling_config_entry.entry_id
    )
    assert device_entry
    assert device_entry.name == "Aura Sensor V2"
    assert device_entry.via_device_id == (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, str(polling_config_entry.unique_id)),
            polling_config_entry.entry_id,
        ).id
    )

    withings.get_devices.return_value = []

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, device.device_id), polling_config_entry.entry_id
    )


async def test_device_two_config_entries(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test device sensors will be added for one config entry only at a time."""
    await setup_integration(hass, polling_config_entry, False)

    assert hass.states.get("sensor.body_battery") is not None

    second_polling_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(second_polling_config_entry.entry_id)

    assert hass.states.get("sensor.not_henk_temperature") is not None

    assert "Platform withings does not generate unique IDs" not in caplog.text

    await hass.config_entries.async_unload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.body_battery").state == STATE_UNAVAILABLE

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.body_battery").state != STATE_UNAVAILABLE

    await hass.config_entries.async_setup(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert "Platform withings does not generate unique IDs" not in caplog.text


SHARED_DEVICE_BATTERY = "sensor.body_battery"


async def _setup_shared_device(
    hass: HomeAssistant,
    provider: MockConfigEntry,
    other: MockConfigEntry,
) -> None:
    """Set up config entries that both have a device registry entry for the scale."""
    await setup_integration(hass, other, False)
    await hass.config_entries.async_unload(other.entry_id)
    await setup_integration(hass, provider, False)
    await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


async def _add_config_entry_again(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add a removed config entry again."""
    await setup_integration(
        hass,
        MockConfigEntry(
            domain=DOMAIN,
            title=entry.title,
            unique_id=entry.unique_id,
            data=entry.data,
        ),
        False,
    )


async def _start_device_update(
    hass: HomeAssistant, withings: AsyncMock
) -> Callable[[], Awaitable[None]]:
    """Start an update that finds a new device and return a function to finish it."""
    devices = withings.get_devices.return_value
    refresh_started = asyncio.Event()
    finish_refresh = asyncio.Event()

    async def get_devices() -> list[Device]:
        refresh_started.set()
        await finish_refresh.wait()
        return [*devices, replace(devices[0], device_id="new_device")]

    withings.get_devices.side_effect = get_devices
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    update = hass.async_create_task(
        hass.services.async_call(
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {ATTR_ENTITY_ID: SHARED_DEVICE_BATTERY},
            blocking=True,
        )
    )
    await refresh_started.wait()

    async def finish_update() -> None:
        finish_refresh.set()
        await update

    return finish_update


@pytest.mark.usefixtures("withings")
async def test_shared_device_sensors_after_reload(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
) -> None:
    """Test reloading the config entry that provides the sensors of a shared device."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    await hass.config_entries.async_reload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


@pytest.mark.usefixtures("withings")
async def test_shared_device_sensors_after_config_entry_removal(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the other config entry takes over the sensors of a shared device."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    await hass.config_entries.async_remove(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY) is None

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


async def test_shared_device_sensors_after_device_returns(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensors of a shared device are added again when it returns."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    devices = withings.get_devices.return_value
    withings.get_devices.return_value = []
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY) is None

    withings.get_devices.return_value = devices
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


@pytest.mark.usefixtures("withings")
async def test_shared_device_config_entries_set_up_together(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test config entries sharing a device that are set up at the same time."""
    second_polling_config_entry.add_to_hass(hass)
    await setup_integration(hass, polling_config_entry, False)
    await hass.async_block_till_done()

    assert second_polling_config_entry.state is ConfigEntryState.LOADED
    assert "Platform withings does not generate unique IDs" not in caplog.text

    await hass.config_entries.async_unload(polling_config_entry.entry_id)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


async def test_shared_device_unload_during_refresh(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a manual update that finishes after an unload doesn't add new sensors."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    finish_update = await _start_device_update(hass, withings)
    await hass.config_entries.async_unload(polling_config_entry.entry_id)
    await finish_update()
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.body_battery_2") is None

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"
    assert hass.states.get("sensor.body_battery_2").state == "high"


@pytest.mark.parametrize(
    "failing_platform",
    [
        pytest.param(Platform.CALENDAR, id="sensors_removed"),
        pytest.param(Platform.SENSOR, id="sensors_still_active"),
    ],
)
@pytest.mark.usefixtures("withings")
async def test_shared_device_failed_unload(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    failing_platform: Platform,
) -> None:
    """Test a shared device keeps a single working sensor if an unload fails."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    with patch(
        f"homeassistant.components.{failing_platform}.async_unload_entry",
        side_effect=HomeAssistantError,
    ):
        await hass.config_entries.async_unload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert polling_config_entry.state is ConfigEntryState.FAILED_UNLOAD

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"
    assert "Platform withings does not generate unique IDs" not in caplog.text


@pytest.mark.usefixtures("withings")
async def test_shared_device_sensors_after_registry_removal(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a loaded config entry can provide sensors again that it lost."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    entity_registry.async_remove(SHARED_DEVICE_BATTERY)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"

    # Whichever config entry added the sensor, the first one has to provide it now
    await hass.config_entries.async_unload(second_polling_config_entry.entry_id)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


@pytest.mark.usefixtures("withings")
async def test_shared_device_sensors_after_config_entry_disabled(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the other config entry takes over if the providing one is disabled."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    await hass.config_entries.async_set_disabled_by(
        polling_config_entry.entry_id, ConfigEntryDisabler.USER
    )
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


async def test_shared_device_sensors_after_failed_update(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the other config entry doesn't take over the sensors without new data."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    await hass.config_entries.async_unload(polling_config_entry.entry_id)
    withings.get_devices.side_effect = WithingsError
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    withings.get_devices.side_effect = None
    await hass.config_entries.async_setup(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


@pytest.mark.usefixtures("withings")
async def test_shared_device_disabled_sensor(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the other config entry doesn't take over a sensor the user disabled."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    entity_registry.async_update_entity(
        SHARED_DEVICE_BATTERY, disabled_by=er.RegistryEntryDisabler.USER
    )
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entity = entity_registry.async_get(SHARED_DEVICE_BATTERY)
    assert entity.disabled_by is er.RegistryEntryDisabler.USER
    assert entity.config_entry_id == polling_config_entry.entry_id

    # Enabling it reloads the config entry it belongs to
    entity_registry.async_update_entity(SHARED_DEVICE_BATTERY, disabled_by=None)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


@pytest.mark.usefixtures("withings")
async def test_shared_device_disabled_device(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the sensors of a device the user disabled stay disabled."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    device_id = entity_registry.async_get(SHARED_DEVICE_BATTERY).device_id
    device_registry.async_update_device(
        device_id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await hass.config_entries.async_reload(second_polling_config_entry.entry_id)
    await hass.async_block_till_done()

    entity = entity_registry.async_get(SHARED_DEVICE_BATTERY)
    assert entity.disabled_by is er.RegistryEntryDisabler.DEVICE
    assert entity.device_id == device_id

    device_registry.async_update_device(device_id, disabled_by=None)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


@pytest.mark.usefixtures("withings")
async def test_shared_device_disabled_device_and_config_entry(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disabling the config entry as well doesn't enable the sensors."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    device_id = entity_registry.async_get(SHARED_DEVICE_BATTERY).device_id
    device_registry.async_update_device(
        device_id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.config_entries.async_set_disabled_by(
        polling_config_entry.entry_id, ConfigEntryDisabler.USER
    )
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entity_registry.async_get(SHARED_DEVICE_BATTERY).device_id == device_id

    await hass.config_entries.async_set_disabled_by(polling_config_entry.entry_id, None)
    device_registry.async_update_device(device_id, disabled_by=None)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


@pytest.mark.parametrize("device_returns", [False, True])
async def test_shared_device_disabled_device_of_other_config_entry(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    device_returns: bool,
) -> None:
    """Test the sensors of a shared device don't move to a disabled device."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    unique_id = entity_registry.async_get(SHARED_DEVICE_BATTERY).unique_id
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, unique_id.removesuffix("_battery")),
        second_polling_config_entry.entry_id,
    )
    device_registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.config_entries.async_unload(polling_config_entry.entry_id)
    if device_returns:
        devices = withings.get_devices.return_value
        withings.get_devices.return_value = []
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert device_registry.async_get(device.id) is None

        withings.get_devices.return_value = devices
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    await hass.config_entries.async_setup(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


@pytest.mark.parametrize("remove_config_entry", [False, True])
async def test_shared_device_returns_to_disabled_device(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    remove_config_entry: bool,
) -> None:
    """Test removed sensors of a shared device aren't restored on a disabled device."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    unique_id = entity_registry.async_get(SHARED_DEVICE_BATTERY).unique_id
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, unique_id.removesuffix("_battery")),
        second_polling_config_entry.entry_id,
    )
    device_registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    devices = withings.get_devices.return_value
    withings.get_devices.return_value = []
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entity_registry.async_get(SHARED_DEVICE_BATTERY) is None

    if remove_config_entry:
        await hass.config_entries.async_remove(polling_config_entry.entry_id)
    else:
        await hass.config_entries.async_unload(polling_config_entry.entry_id)
    withings.get_devices.return_value = devices
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert device_registry.async_get(device.id).disabled

    if remove_config_entry:
        await _add_config_entry_again(hass, polling_config_entry)
    else:
        await hass.config_entries.async_setup(polling_config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


@pytest.mark.parametrize("disable_config_entry", [False, True])
@pytest.mark.usefixtures("withings")
async def test_shared_device_config_entry_added_again(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    disable_config_entry: bool,
) -> None:
    """Test sensors return with their config entry if another one's device is disabled."""
    await _setup_shared_device(hass, polling_config_entry, second_polling_config_entry)

    entity_entry = entity_registry.async_get(SHARED_DEVICE_BATTERY)
    other_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entity_entry.unique_id.removesuffix("_battery")),
        second_polling_config_entry.entry_id,
    )
    assert other_device.id != entity_entry.device_id
    device_registry.async_update_device(
        other_device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    if disable_config_entry:
        await hass.config_entries.async_set_disabled_by(
            polling_config_entry.entry_id, ConfigEntryDisabler.USER
        )
    await hass.config_entries.async_remove(polling_config_entry.entry_id)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entity_registry.async_get(SHARED_DEVICE_BATTERY) is None

    await _add_config_entry_again(hass, polling_config_entry)

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"
    new_entity_entry = entity_registry.async_get(SHARED_DEVICE_BATTERY)
    assert new_entity_entry.id == entity_entry.id
    assert new_entity_entry.device_id == entity_entry.device_id
    assert (
        device_registry.async_get(other_device.id).disabled_by
        is dr.DeviceEntryDisabler.USER
    )


@pytest.mark.parametrize("disable_config_entry", [False, True])
@pytest.mark.usefixtures("withings")
async def test_shared_device_disabled_device_after_config_entry_removal(
    hass: HomeAssistant,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    disable_config_entry: bool,
) -> None:
    """Test a disabled device stays disabled if its config entry is added again."""
    await setup_integration(hass, polling_config_entry, False)
    await setup_integration(hass, second_polling_config_entry, False)

    device_id = entity_registry.async_get(SHARED_DEVICE_BATTERY).device_id
    device_registry.async_update_device(
        device_id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    if disable_config_entry:
        await hass.config_entries.async_set_disabled_by(
            polling_config_entry.entry_id, ConfigEntryDisabler.USER
        )
    await hass.config_entries.async_remove(polling_config_entry.entry_id)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    await _add_config_entry_again(hass, polling_config_entry)

    entity_entry = entity_registry.async_get(SHARED_DEVICE_BATTERY)
    assert entity_entry.device_id == device_id
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.DEVICE
    assert hass.states.get(SHARED_DEVICE_BATTERY) is None


async def test_disabled_device_returns(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test enabling a disabled device that returned adds its sensors."""
    await setup_integration(hass, polling_config_entry, False)

    device_id = entity_registry.async_get(SHARED_DEVICE_BATTERY).device_id
    device_registry.async_update_device(
        device_id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    devices = withings.get_devices.return_value
    withings.get_devices.return_value = []
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entity_registry.async_get(SHARED_DEVICE_BATTERY) is None

    withings.get_devices.return_value = devices
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entity_entry = entity_registry.async_get(SHARED_DEVICE_BATTERY)
    assert entity_entry.device_id == device_id
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.DEVICE

    device_registry.async_update_device(device_id, disabled_by=None)
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHARED_DEVICE_BATTERY).state == "high"


async def test_shared_device_without_sensors(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a shared device without sensors is registered by one config entry only."""
    device = replace(
        load_device_fixture()[0],
        device_type=DeviceType.SLEEP_MONITOR,
        model=DeviceModel.AURA_SENSOR_V2,
        raw_model="Aura Sensor V2",
    )
    withings.get_devices.return_value = [device]
    await setup_integration(hass, polling_config_entry, False)
    await setup_integration(hass, second_polling_config_entry, False)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    devices = device_registry.async_get_devices(
        identifiers={(DOMAIN, device.device_id)}
    )
    assert [device.config_entry_id for device in devices] == [
        polling_config_entry.entry_id
    ]


@pytest.mark.parametrize("failing_platform", [Platform.CALENDAR, Platform.SENSOR])
async def test_no_new_device_sensors_after_failed_unload(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    failing_platform: Platform,
) -> None:
    """Test a config entry that failed to unload doesn't add sensors anymore."""
    await setup_integration(hass, polling_config_entry, False)

    with patch(
        f"homeassistant.components.{failing_platform}.async_unload_entry",
        side_effect=HomeAssistantError,
    ):
        await hass.config_entries.async_unload(polling_config_entry.entry_id)

    assert polling_config_entry.state is ConfigEntryState.FAILED_UNLOAD

    devices = withings.get_devices.return_value
    withings.get_devices.return_value = [
        *devices,
        replace(devices[0], device_id="new_device"),
    ]
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.body_battery_2") is None

    # It still removes old devices, so another config entry can provide their sensors
    withings.get_devices.return_value = []
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.body_battery") is None


async def test_no_new_device_sensors_after_reload(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """Test an update that started before a reload doesn't add sensors after it."""
    await setup_integration(hass, polling_config_entry, False)
    finish_update = await _start_device_update(hass, withings)

    withings.get_devices.side_effect = None
    await hass.config_entries.async_reload(polling_config_entry.entry_id)
    await finish_update()
    await hass.async_block_till_done()

    assert hass.states.get("sensor.body_battery").state == "high"
    assert hass.states.get("sensor.body_battery_2") is None


async def test_no_new_device_sensors_during_unload(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """Test an update that finishes between the unload of two platforms."""
    await setup_integration(hass, polling_config_entry, False)
    finish_update = await _start_device_update(hass, withings)

    async def unload_sensor_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
        """Finish the update when the sensors are gone, but the entry isn't yet."""
        result = await async_unload_sensor_entry(hass, entry)
        assert entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS
        await finish_update()
        return result

    with patch(
        "homeassistant.components.sensor.async_unload_entry", unload_sensor_entry
    ):
        await hass.config_entries.async_unload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert polling_config_entry.state is ConfigEntryState.NOT_LOADED
    assert hass.states.get("sensor.body_battery_2") is None


async def test_old_device_removal_only_removes_own_device(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    second_polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Removing an old device only removes the processing entry's own device.

    Two config entries can each own a device registry entry for the same shared sub-device.
    When the sub-device disappears from one entry, it must remove its own device, not
    another entry's device sharing the identifier.
    """
    identifiers = {(DOMAIN, "f998be4b9ccc9e136fd8cd8e8e344c31ec3b271d")}

    def _device_for_entry(entry: MockConfigEntry) -> dr.DeviceEntry | None:
        return next(
            (
                device
                for device in device_registry.async_get_devices(identifiers=identifiers)
                if device.config_entry_id == entry.entry_id
            ),
            None,
        )

    # The first entry creates the sub-device and owns its device registry entry.
    await setup_integration(hass, polling_config_entry, False)
    assert _device_for_entry(polling_config_entry) is not None

    # Unload it, then set up a second entry: with the first entry unloaded it no longer
    # provides the sub-device, so the second entry creates and owns its own device.
    await hass.config_entries.async_unload(polling_config_entry.entry_id)
    await hass.async_block_till_done()

    second_polling_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(second_polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _device_for_entry(polling_config_entry) is not None
    assert _device_for_entry(second_polling_config_entry) is not None

    # The sub-device disappears from the (still loaded) second entry's data.
    withings.get_devices.return_value = []
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Only the second entry's own device was removed; the first entry's remains.
    assert _device_for_entry(second_polling_config_entry) is None
    assert _device_for_entry(polling_config_entry) is not None
