"""Tests for the sensor module."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pyvesync.const import AirQualityLevel
from pyvesync.devices.vesyncpurifier import (
    VeSyncAirEleva,
    VeSyncAirEleva500,
    VeSyncAirSprout,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.components.vesync.const import UPDATE_INTERVAL
from homeassistant.components.vesync.sensor import SENSORS
from homeassistant.const import STATE_UNKNOWN, EntityCategory, UnitOfRatio, UnitOfTime
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .common import ALL_DEVICE_NAMES, ENTITY_HUMIDIFIER_HUMIDITY, mock_devices_response


@pytest.mark.freeze_time("2026-11-16 12:00:00+00:00")
@pytest.mark.parametrize("device_name", ALL_DEVICE_NAMES)
async def test_sensor_state(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    device_name: str,
) -> None:
    """Test the resulting setup state is as expected for the platform."""

    # Configure the API devices call for device_name
    mock_devices_response(aioclient_mock, device_name)

    # setup platform - only including the named device
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # Check device registry
    devices = dr.async_entries_for_config_entry(device_registry, config_entry.entry_id)
    assert devices == snapshot(name="devices")

    # Check entity registry
    entities = [
        entity
        for entity in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        if entity.domain == SENSOR_DOMAIN
    ]
    assert entities == snapshot(name="entities")

    # Check states
    for entity in entities:
        assert hass.states.get(entity.entity_id) == snapshot(name=entity.entity_id)


@pytest.mark.parametrize(
    ("cook_status", "expected_state"),
    [
        pytest.param(None, "unknown", id="missing"),
        pytest.param("appointing", "appointing", id="appointing"),
    ],
)
async def test_cook_status(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    cook_status: str | None,
    expected_state: str,
) -> None:
    """Test cook status values supported by the integration."""
    mock_devices_response(
        aioclient_mock,
        "CS158-AF Air Fryer Cooking",
        details_override={"cookStatus": cook_status},
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.cs158_af_air_fryer_cooking_cooking_status")
    assert state is not None
    assert state.state == expected_state


@pytest.mark.freeze_time("2026-11-16 12:00:00.400+00:00")
@pytest.mark.parametrize(
    ("device_name", "entity_id", "expected_state"),
    [
        pytest.param(
            "Dual Air Fryer",
            "sensor.dual_air_fryer_basket_1_cooking_end",
            "2026-11-16T12:19:00+00:00",
            id="dual_cooking",
        ),
        pytest.param(
            "Dual Air Fryer",
            "sensor.dual_air_fryer_basket_2_cooking_end",
            "unknown",
            id="dual_standby",
        ),
        pytest.param(
            "CS158-AF Air Fryer Cooking",
            "sensor.cs158_af_air_fryer_cooking_cooking_end",
            "2026-11-16T12:10:00+00:00",
            id="single_cooking",
        ),
        pytest.param(
            "CS158-AF Air Fryer Standby",
            "sensor.cs158_af_air_fryer_standby_cooking_end",
            "unknown",
            id="single_standby",
        ),
    ],
)
async def test_cook_end_time(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    device_name: str,
    entity_id: str,
    expected_state: str,
) -> None:
    """Test the cook end time is the last update plus the remaining time."""
    mock_devices_response(aioclient_mock, device_name)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_state


@pytest.mark.freeze_time("2026-11-16 12:00:00.400+00:00")
async def test_cook_end_time_across_updates(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the cook end time across updates: kept, moved, unknown when paused, fresh on resume."""
    device_name = "CS158-AF Air Fryer Cooking"
    entity_id = "sensor.cs158_af_air_fryer_cooking_cooking_end"
    mock_devices_response(aioclient_mock, device_name)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2026-11-16T12:10:00+00:00"
    last_changed = state.last_changed

    async def refresh(minutes_left: int, status: str = "cooking") -> State | None:
        """Poll the fryer 61 s later: a minute less drifts the estimate by 1 s."""
        aioclient_mock.clear_requests()
        mock_devices_response(
            aioclient_mock,
            device_name,
            details_override={"cookLastTime": minutes_left, "cookStatus": status},
        )
        freezer.tick(timedelta(seconds=UPDATE_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        return hass.states.get(entity_id)

    # Each poll a minute less: the drift is ignored, no new state.
    for minutes_left in (9, 8, 7, 6):
        state = await refresh(minutes_left)
        assert state is not None
        assert state.state == "2026-11-16T12:10:00+00:00"
        assert state.last_changed == last_changed

    # The countdown slips by a minute, then by two: the end time moves.
    state = await refresh(6)
    assert state is not None
    assert state.state == "2026-11-16T12:10:00+00:00"
    state = await refresh(6)
    assert state is not None
    assert state.state == "2026-11-16T12:12:06+00:00"

    # Paused: unknown, as the end time keeps moving while paused.
    state = await refresh(6, "cookStop")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    # Resumed: a fresh end time, although within the variance of the last one.
    state = await refresh(5)
    assert state is not None
    assert state.state == "2026-11-16T12:13:08+00:00"


@pytest.mark.parametrize(
    ("aq_level", "expected_state"),
    [
        pytest.param(AirQualityLevel.POOR, "poor", id="poor"),
        pytest.param(AirQualityLevel.UNKNOWN, STATE_UNKNOWN, id="unknown"),
    ],
)
async def test_air_quality(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    aq_level: AirQualityLevel,
    expected_state: str,
) -> None:
    """Test air quality levels, with an unknown level reported as unknown."""
    mock_devices_response(
        aioclient_mock,
        "Air Purifier Vital 200S",
        details_override={"AQLevel": aq_level.value},
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.air_purifier_vital_200s_air_quality")
    assert state is not None
    assert state.state == expected_state


async def test_humidity(
    hass: HomeAssistant, humidifier_config_entry: MockConfigEntry
) -> None:
    """Test the state of humidity sensor entity."""

    assert hass.states.get(ENTITY_HUMIDIFIER_HUMIDITY).state == "35"


@pytest.mark.parametrize(
    ("key", "attribute", "value", "device_class", "unit", "category"),
    [
        ("aqi", "aq_percent", 20, SensorDeviceClass.AQI, None, None),
        (
            "carbon-filter-life",
            "carbon_filter_life",
            95,
            None,
            UnitOfRatio.PERCENTAGE,
            EntityCategory.DIAGNOSTIC,
        ),
        (
            "pre-filter-life",
            "pre_filter_life",
            90,
            None,
            UnitOfRatio.PERCENTAGE,
            EntityCategory.DIAGNOSTIC,
        ),
        (
            "filter-remaining-days",
            "filter_remain_day",
            720,
            SensorDeviceClass.DURATION,
            UnitOfTime.DAYS,
            EntityCategory.DIAGNOSTIC,
        ),
    ],
)
def test_eleva_300x_sensor_descriptions(
    key, attribute, value, device_class, unit, category
) -> None:
    """Test Eleva 300X sensor values and availability."""
    description = next(sensor for sensor in SENSORS if sensor.key == key)

    eleva = Mock(
        spec=VeSyncAirEleva,
        device_type="LAP-C341S-WEU",
        state=SimpleNamespace(**{attribute: value}),
    )
    other = SimpleNamespace(
        device_type="LAP-V102S-AAS",
        state=SimpleNamespace(**{attribute: value}),
    )

    assert description.exists_fn(eleva)
    assert description.value_fn(eleva) == value
    if key == "aqi":
        assert not description.exists_fn(other)
    else:
        assert description.exists_fn(other)
    assert description.device_class == device_class
    assert description.native_unit_of_measurement == unit
    assert description.entity_category == category
    assert description.state_class == SensorStateClass.MEASUREMENT

    missing = Mock(
        spec=VeSyncAirEleva,
        device_type="LAP-C341S-WEU",
        state=SimpleNamespace(**{attribute: None}),
    )
    assert not description.exists_fn(missing)


def test_eleva_500x_aqi_sensor_description() -> None:
    """Test the Eleva 500X inherits the AQI state contract."""
    description = next(sensor for sensor in SENSORS if sensor.key == "aqi")
    eleva = Mock(
        spec=VeSyncAirEleva500,
        device_type="LAP-C511S-WUS",
        state=SimpleNamespace(aq_percent=35),
    )

    assert description.exists_fn(eleva)
    assert description.value_fn(eleva) == 35


async def test_sprout_aqi_entity_registration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    manager,
    fan,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Sprout AQI registration through Home Assistant setup."""
    fan.__class__ = VeSyncAirSprout
    fan.cid = "sprout"
    fan.sub_device_no = 0
    fan.device_name = "Levoit Sprout"
    fan.device_type = "LAP-B851S-WUS"
    fan.fan_levels = [1, 2, 3]
    fan.state = SimpleNamespace(
        connection_status="online",
        device_status="on",
        fan_level=1,
        mode="manual",
        aq_percent=75,
        carbon_filter_life=None,
        pre_filter_life=None,
        filter_remain_day=None,
        filter_life=None,
        air_quality_string=None,
        pm1=None,
        pm10=None,
        pm25=None,
    )

    manager._dev_list["fans"].append(fan)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, "vesync", "sprout0-aqi"
    )
    assert entity_id is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "75"


async def test_eleva_300x_entity_registration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    manager,
    fan,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Eleva 300X sensors are registered through config entry setup."""
    fan.__class__ = VeSyncAirEleva
    fan.cid = "eleva300x"
    fan.sub_device_no = 0
    fan.device_name = "Levoit Eleva 300X"
    fan.device_type = "LAP-C341S-WEU"
    fan.fan_levels = [1, 2, 3]
    fan.state = SimpleNamespace(
        connection_status="online",
        device_status="on",
        fan_level=1,
        mode="manual",
        aq_percent=20,
        carbon_filter_life=95,
        pre_filter_life=90,
        filter_remain_day=720,
        filter_life=None,
        air_quality_string=None,
        pm1=None,
        pm10=None,
        pm25=None,
    )

    manager._dev_list["fans"].append(fan)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    expected = {
        "aqi": ("20", None),
        "carbon-filter-life": ("95", "%"),
        "pre-filter-life": ("90", "%"),
        "filter-remaining-days": ("720", "d"),
    }

    for key, (value, unit) in expected.items():
        entity_id = entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, "vesync", f"eleva300x0-{key}"
        )
        assert entity_id is not None, f"Sensor not registered: {key}"

        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == value
        if unit is not None:
            assert state.attributes["unit_of_measurement"] == unit


async def test_air_quality_sensors_registered_for_other_models(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    manager,
    fan,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test air quality sensors are registered for any device providing values."""
    fan.cid = "otherpurifier"
    fan.sub_device_no = 0
    fan.device_name = "Other Levoit Purifier"
    fan.device_type = "LAP-V102S-AAS"
    fan.fan_levels = [1, 2, 3]
    fan.state = SimpleNamespace(
        connection_status="online",
        device_status="on",
        fan_level=1,
        mode="manual",
        aq_percent=20,
        carbon_filter_life=95,
        pre_filter_life=90,
        filter_remain_day=720,
        filter_life=None,
        air_quality_string=None,
        pm1=None,
        pm10=None,
        pm25=None,
    )

    manager._dev_list["fans"].append(fan)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    for key in (
        "carbon-filter-life",
        "pre-filter-life",
        "filter-remaining-days",
    ):
        assert (
            entity_registry.async_get_entity_id(
                SENSOR_DOMAIN, "vesync", f"otherpurifier0-{key}"
            )
            is not None
        ), f"Sensor not registered for device with supported attributes: {key}"

    assert (
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, "vesync", "otherpurifier0-aqi"
        )
        is None
    )


async def test_optional_air_quality_sensors_absent_when_values_missing(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    manager,
    fan,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test optional sensors are not created when device values are missing."""
    fan.__class__ = VeSyncAirEleva
    fan.cid = "missingvalues"
    fan.sub_device_no = 0
    fan.device_name = "Purifier Without Optional Values"
    fan.device_type = "LAP-C341S-WEU"
    fan.fan_levels = [1, 2, 3]
    fan.state = SimpleNamespace(
        connection_status="online",
        device_status="on",
        fan_level=1,
        mode="manual",
        aq_percent=None,
        carbon_filter_life=None,
        pre_filter_life=None,
        filter_remain_day=None,
        filter_life=None,
        air_quality_string=None,
        pm1=None,
        pm10=None,
        pm25=None,
    )

    manager._dev_list["fans"].append(fan)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    for key in (
        "aqi",
        "carbon-filter-life",
        "pre-filter-life",
        "filter-remaining-days",
    ):
        assert (
            entity_registry.async_get_entity_id(
                SENSOR_DOMAIN, "vesync", f"missingvalues0-{key}"
            )
            is None
        ), f"Sensor unexpectedly registered without a value: {key}"


DRYING_END_ENTITY = "sensor.humidifier_6000s_drying_end_time"


def _mock_drying(
    aioclient_mock: AiohttpClientMocker, drying_state: int, remaining: int
) -> None:
    """Mock a 6000S reporting the given drying state and seconds left."""
    mock_devices_response(
        aioclient_mock,
        "Humidifier 6000s",
        details_override={
            "dryingMode": {
                "dryingLevel": 1,
                "autoDryingSwitch": 1,
                "dryingState": drying_state,
                "dryingRemain": remaining,
            }
        },
    )


@pytest.mark.freeze_time("2026-11-16 12:00:00+00:00")
@pytest.mark.parametrize(
    ("drying_state", "expected"),
    [
        pytest.param(1, "2026-11-16T12:27:44+00:00", id="drying"),
        pytest.param(2, STATE_UNKNOWN, id="paused"),
        pytest.param(0, STATE_UNKNOWN, id="done"),
    ],
)
async def test_drying_end_time(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    drying_state: int,
    expected: str,
) -> None:
    """Test the drying end time is only reported while the device is drying."""
    _mock_drying(aioclient_mock, drying_state, 1664)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(DRYING_END_ENTITY)
    assert state is not None
    assert state.state == expected


@pytest.mark.freeze_time("2026-11-16 12:00:00+00:00")
async def test_drying_end_time_across_updates(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the drying end time holds while the cloud countdown lags behind."""
    _mock_drying(aioclient_mock, 1, 1664)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(DRYING_END_ENTITY)
    assert state is not None
    assert state.state == "2026-11-16T12:27:44+00:00"

    async def refresh(drying_state: int, remaining: int) -> State | None:
        aioclient_mock.clear_requests()
        _mock_drying(aioclient_mock, drying_state, remaining)
        freezer.tick(timedelta(seconds=UPDATE_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        return hass.states.get(DRYING_END_ENTITY)

    # The cloud has not lowered the countdown for a few polls: end time holds.
    for _ in range(3):
        state = await refresh(1, 1664)
        assert state is not None
        assert state.state == "2026-11-16T12:27:44+00:00"

    # Paused, for example when the humidifier is turned back on.
    state = await refresh(2, 1400)
    assert state is not None
    assert state.state == STATE_UNKNOWN
