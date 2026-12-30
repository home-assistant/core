"""The tests for the Xiaomi vacuum platform."""

from collections.abc import Generator
from datetime import datetime, time, timedelta
import errno
from unittest import mock
from unittest.mock import MagicMock, patch

from miio import DeviceException
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.components.vacuum import (
    DOMAIN as VACUUM_DOMAIN,
    VacuumActivity,
    VacuumEntityCapabilityAttribute,
    VacuumEntityStateAttribute,
    VacuumService,
)
from homeassistant.components.xiaomi_miio.const import (
    CONF_FLOW_TYPE,
    DOMAIN,
    MODELS_VACUUM,
)
from homeassistant.components.xiaomi_miio.services import XiaomiMiioService
from homeassistant.components.xiaomi_miio.vacuum import ATTR_ERROR, ATTR_TIMERS
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_DEVICE,
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_TOKEN,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
    UnitOfRatio,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from . import TEST_MAC

# calls made when device status is requested
STATUS_CALLS = [
    mock.call.status(),
    mock.call.consumable_status(),
    mock.call.clean_history(),
    mock.call.dnd_status(),
    mock.call.timer(),
]


@pytest.fixture(name="mock_mirobo_is_got_error")
def mirobo_is_got_error_fixture():
    """Mock mock_mirobo."""
    mock_vacuum = MagicMock()
    mock_vacuum.status().data = {"test": "raw"}
    mock_vacuum.status().is_on = False
    mock_vacuum.status().fanspeed = 38
    mock_vacuum.status().got_error = True
    mock_vacuum.status().error = "Error message"
    mock_vacuum.status().battery = 82
    mock_vacuum.status().clean_area = 123.43218
    mock_vacuum.status().clean_time = timedelta(hours=2, minutes=35, seconds=34)
    mock_vacuum.last_clean_details().start = datetime(
        2020, 4, 1, 13, 21, 10, tzinfo=dt_util.UTC
    )
    mock_vacuum.last_clean_details().end = datetime(
        2020, 4, 1, 13, 21, 10, tzinfo=dt_util.UTC
    )
    mock_vacuum.consumable_status().main_brush_left = timedelta(
        hours=12, minutes=35, seconds=34
    )
    mock_vacuum.consumable_status().side_brush_left = timedelta(
        hours=12, minutes=35, seconds=34
    )
    mock_vacuum.consumable_status().filter_left = timedelta(
        hours=12, minutes=35, seconds=34
    )
    mock_vacuum.clean_history().count = "35"
    mock_vacuum.clean_history().total_area = 123.43218
    mock_vacuum.clean_history().total_duration = timedelta(
        hours=11, minutes=35, seconds=34
    )
    mock_vacuum.status().state = "Test Xiaomi Charging"
    mock_vacuum.dnd_status().enabled = True
    mock_vacuum.dnd_status().start = time(hour=22, minute=0)
    mock_vacuum.dnd_status().end = time(hour=6, minute=0)

    mock_timer_1 = MagicMock()
    mock_timer_1.enabled = True
    mock_timer_1.cron = "5 5 1 8 1"
    mock_timer_1.next_schedule = datetime(2020, 5, 23, 13, 21, 10, tzinfo=dt_util.UTC)

    mock_timer_2 = MagicMock()
    mock_timer_2.enabled = False
    mock_timer_2.cron = "5 5 1 8 2"
    mock_timer_2.next_schedule = datetime(2020, 5, 23, 13, 21, 10, tzinfo=dt_util.UTC)

    mock_vacuum.timer.return_value = [mock_timer_1, mock_timer_2]

    with patch(
        "homeassistant.components.xiaomi_miio.RoborockVacuum"
    ) as mock_vacuum_cls:
        mock_vacuum_cls.return_value = mock_vacuum
        yield mock_vacuum


old_fanspeeds = {
    "Silent": 38,
    "Standard": 60,
    "Medium": 77,
    "Turbo": 90,
}
new_fanspeeds = {
    "Silent": 101,
    "Standard": 102,
    "Medium": 103,
    "Turbo": 104,
    "Gentle": 105,
}


@pytest.fixture(name="mock_mirobo_fanspeeds", params=[old_fanspeeds, new_fanspeeds])
def mirobo_old_speeds_fixture(
    request: pytest.FixtureRequest,
) -> Generator[MagicMock]:
    """Fixture for testing both types of fanspeeds."""
    mock_vacuum = MagicMock()
    mock_vacuum.status().battery = 32
    mock_vacuum.fan_speed_presets.return_value = request.param
    mock_vacuum.status().fanspeed = list(request.param.values())[0]
    mock_vacuum.last_clean_details().start = datetime(
        2020, 4, 1, 13, 21, 10, tzinfo=dt_util.UTC
    )
    mock_vacuum.last_clean_details().end = datetime(
        2020, 4, 1, 13, 21, 10, tzinfo=dt_util.UTC
    )

    with patch(
        "homeassistant.components.xiaomi_miio.RoborockVacuum"
    ) as mock_vacuum_cls:
        mock_vacuum_cls.return_value = mock_vacuum
        yield mock_vacuum


@pytest.fixture(name="mock_mirobo_is_on")
def mirobo_is_on_fixture():
    """Mock mock_mirobo."""
    mock_vacuum = MagicMock()
    mock_vacuum.status().data = {"test": "raw"}
    mock_vacuum.status().is_on = True
    mock_vacuum.fan_speed_presets.return_value = new_fanspeeds
    mock_vacuum.status().fanspeed = list(new_fanspeeds.values())[0]
    mock_vacuum.status().got_error = False
    mock_vacuum.status().battery = 32
    mock_vacuum.status().clean_area = 133.43218
    mock_vacuum.status().clean_time = timedelta(hours=2, minutes=55, seconds=34)
    mock_vacuum.consumable_status().main_brush_left = timedelta(
        hours=11, minutes=35, seconds=34
    )
    mock_vacuum.consumable_status().side_brush_left = timedelta(
        hours=11, minutes=35, seconds=34
    )
    mock_vacuum.consumable_status().filter_left = timedelta(
        hours=11, minutes=35, seconds=34
    )
    mock_vacuum.clean_history().count = "41"
    mock_vacuum.clean_history().total_area = 323.43218
    mock_vacuum.clean_history().total_duration = timedelta(
        hours=11, minutes=15, seconds=34
    )
    mock_vacuum.status().state = "Test Xiaomi Cleaning"
    mock_vacuum.status().state_code = 5
    mock_vacuum.dnd_status().enabled = False
    mock_vacuum.last_clean_details().start = datetime(
        2020, 4, 1, 13, 21, 10, tzinfo=dt_util.UTC
    )
    mock_vacuum.last_clean_details().end = datetime(
        2020, 4, 1, 13, 21, 10, tzinfo=dt_util.UTC
    )
    mock_vacuum.last_clean_details().duration = timedelta(
        hours=11, minutes=15, seconds=34
    )
    mock_vacuum.last_clean_details().area = 133.43218
    mock_vacuum.last_clean_details().error_code = 1
    mock_vacuum.last_clean_details().error = "test_error_code"
    mock_vacuum.last_clean_details().complete = True

    mock_timer_1 = MagicMock()
    mock_timer_1.enabled = True
    mock_timer_1.cron = "5 5 1 8 1"
    mock_timer_1.next_schedule = datetime(2020, 5, 23, 13, 21, 10, tzinfo=dt_util.UTC)

    mock_timer_2 = MagicMock()
    mock_timer_2.enabled = False
    mock_timer_2.cron = "5 5 1 8 2"
    mock_timer_2.next_schedule = datetime(2020, 5, 23, 13, 21, 10, tzinfo=dt_util.UTC)

    mock_vacuum.timer.return_value = [mock_timer_1, mock_timer_2]

    with patch(
        "homeassistant.components.xiaomi_miio.RoborockVacuum"
    ) as mock_vacuum_cls:
        mock_vacuum_cls.return_value = mock_vacuum
        yield mock_vacuum


async def test_xiaomi_vacuum_battery_sensor(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_mirobo_is_on: MagicMock,
) -> None:
    """Test the Xiaomi vacuum battery sensor."""
    entity_name = "test_vacuum_cleaner"
    vacuum_entity_id = await setup_component(hass, entity_name)
    battery_entity_id = f"sensor.{entity_name}_battery"

    state = hass.states.get(battery_entity_id)
    assert state is not None
    assert state.state == "32"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.BATTERY
    )
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfRatio.PERCENTAGE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    entity_entry = entity_registry.async_get(battery_entity_id)
    assert entity_entry is not None
    assert entity_entry.unique_id == "battery_123456"
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entity_entry.config_entry_id == config_entry.entry_id

    vacuum_entity_entry = entity_registry.async_get(vacuum_entity_id)
    assert vacuum_entity_entry is not None
    assert entity_entry.device_id == vacuum_entity_entry.device_id
    assert entity_entry.device_id is not None
    device_entry = device_registry.async_get(entity_entry.device_id)
    assert device_entry is not None
    assert device_entry.identifiers == {(DOMAIN, "123456")}

    vacuum_state = hass.states.get(vacuum_entity_id)
    assert vacuum_state is not None
    assert "battery_level" not in vacuum_state.attributes
    assert "battery_icon" not in vacuum_state.attributes
    assert vacuum_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 14140

    mock_mirobo_is_on.status().battery = 64
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(battery_entity_id)
    assert state is not None
    assert state.state == "64"


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "mock_mirobo_is_got_error"
)
@pytest.mark.freeze_time("2026-10-10 16:00:00+00:00")
async def test_xiaomi_vacuum_dnd_sensors(hass: HomeAssistant) -> None:
    """Test the DnD sensors use the next occurrence in the configured time zone."""
    await hass.config.async_set_time_zone("America/New_York")
    entity_name = "test_vacuum_cleaner_dnd"
    await setup_component(hass, entity_name)

    # 22:00 is still ahead today, 06:00 has passed and moves to tomorrow
    state = hass.states.get(f"sensor.{entity_name}_dnd_start")
    assert state is not None
    assert state.state == "2026-10-11T02:00:00+00:00"
    state = hass.states.get(f"sensor.{entity_name}_dnd_end")
    assert state is not None
    assert state.state == "2026-10-11T10:00:00+00:00"


async def test_xiaomi_vacuum_battery_sensor_unknown(
    hass: HomeAssistant, mock_mirobo_is_on: MagicMock
) -> None:
    """Test the battery sensor becomes unknown for an invalid value."""
    mock_mirobo_is_on.status().battery = None
    entity_name = "test_vacuum_cleaner_battery_unknown"
    await setup_component(hass, entity_name)
    battery_entity_id = f"sensor.{entity_name}_battery"

    state = hass.states.get(battery_entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN

    future = dt_util.utcnow() + timedelta(seconds=60)
    mock_mirobo_is_on.status().battery = 48
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(battery_entity_id)
    assert state is not None
    assert state.state == "48"

    mock_mirobo_is_on.status().battery = None
    async_fire_time_changed(hass, future + timedelta(seconds=60))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(battery_entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN


async def test_xiaomi_vacuum_battery_sensor_missing(
    hass: HomeAssistant, mock_mirobo_is_on: MagicMock
) -> None:
    """Test the battery sensor handles a missing battery value."""
    status = mock_mirobo_is_on.status.return_value
    with patch.object(
        type(status), "battery", new_callable=mock.PropertyMock, create=True
    ) as battery_property:
        battery_property.side_effect = KeyError("battery")
        entity_name = "test_vacuum_cleaner_battery_missing"
        await setup_component(hass, entity_name)

    state = hass.states.get(f"sensor.{entity_name}_battery")
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("side_effect", "message"),
    [
        pytest.param(
            DeviceException("dummy exception"),
            "Error fetching test_vacuum_cleaner_error data: dummy exception",
            id="device_exception",
        ),
        pytest.param(
            OSError(errno.ENETUNREACH, "Network is unreachable"),
            "Error fetching test_vacuum_cleaner_error data: "
            "[Errno 101] Network is unreachable",
            id="network_unreachable",
        ),
        pytest.param(
            TimeoutError,
            "Timeout fetching test_vacuum_cleaner_error data",
            id="timeout",
        ),
    ],
)
async def test_xiaomi_exceptions(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_mirobo_is_on: MagicMock,
    side_effect: Exception | type[Exception],
    message: str,
) -> None:
    """Test error logging on exceptions."""
    entity_name = "test_vacuum_cleaner_error"
    vacuum_entity_id = await setup_component(hass, entity_name)
    battery_entity_id = f"sensor.{entity_name}_battery"

    def assert_availability(expected: bool) -> None:
        for entity_id in (vacuum_entity_id, battery_entity_id):
            state = hass.states.get(entity_id)
            assert state is not None
            assert (state.state != STATE_UNAVAILABLE) is expected

    # The initial setup has to be done successfully
    assert_availability(True)

    # Second update causes an exception, which should be logged
    mock_mirobo_is_on.status.side_effect = side_effect
    future = dt_util.utcnow() + timedelta(seconds=60)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert_availability(False)

    # Third update does not get logged as the device is already unavailable,
    # so we clear the log and reset the status to test that
    mock_mirobo_is_on.status.reset_mock()
    future += timedelta(seconds=60)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert_availability(False)
    assert mock_mirobo_is_on.status.call_count == 1
    assert caplog.text.count(message) == 1
    assert "Unexpected error" not in caplog.text


async def test_xiaomi_vacuum_services(
    hass: HomeAssistant, mock_mirobo_is_got_error
) -> None:
    """Test vacuum supported features."""
    entity_name = "test_vacuum_cleaner_1"
    entity_id = await setup_component(hass, entity_name)

    # Check state attributes
    state = hass.states.get(entity_id)

    assert state.state == VacuumActivity.ERROR
    assert state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES) == 14140
    assert state.attributes.get(ATTR_ERROR) == "Error message"
    assert state.attributes.get(ATTR_TIMERS) == [
        {
            "enabled": True,
            "cron": "5 5 1 8 1",
            "next_schedule": datetime(2020, 5, 23, 13, 21, 10, tzinfo=dt_util.UTC),
        },
        {
            "enabled": False,
            "cron": "5 5 1 8 2",
            "next_schedule": datetime(2020, 5, 23, 13, 21, 10, tzinfo=dt_util.UTC),
        },
    ]

    # Call services
    await hass.services.async_call(
        VACUUM_DOMAIN, VacuumService.START, {"entity_id": entity_id}, blocking=True
    )
    mock_mirobo_is_got_error.assert_has_calls(
        [mock.call.resume_or_start()], any_order=True
    )
    mock_mirobo_is_got_error.assert_has_calls(STATUS_CALLS, any_order=True)
    mock_mirobo_is_got_error.reset_mock()

    await hass.services.async_call(
        VACUUM_DOMAIN, VacuumService.PAUSE, {"entity_id": entity_id}, blocking=True
    )
    mock_mirobo_is_got_error.assert_has_calls([mock.call.pause()], any_order=True)
    mock_mirobo_is_got_error.assert_has_calls(STATUS_CALLS, any_order=True)
    mock_mirobo_is_got_error.reset_mock()

    await hass.services.async_call(
        VACUUM_DOMAIN, VacuumService.STOP, {"entity_id": entity_id}, blocking=True
    )
    mock_mirobo_is_got_error.assert_has_calls([mock.call.stop()], any_order=True)
    mock_mirobo_is_got_error.assert_has_calls(STATUS_CALLS, any_order=True)
    mock_mirobo_is_got_error.reset_mock()

    await hass.services.async_call(
        VACUUM_DOMAIN,
        VacuumService.RETURN_TO_BASE,
        {"entity_id": entity_id},
        blocking=True,
    )
    mock_mirobo_is_got_error.assert_has_calls([mock.call.home()], any_order=True)
    mock_mirobo_is_got_error.assert_has_calls(STATUS_CALLS, any_order=True)
    mock_mirobo_is_got_error.reset_mock()

    await hass.services.async_call(
        VACUUM_DOMAIN, VacuumService.LOCATE, {"entity_id": entity_id}, blocking=True
    )
    mock_mirobo_is_got_error.assert_has_calls([mock.call.find()], any_order=True)
    mock_mirobo_is_got_error.assert_has_calls(STATUS_CALLS, any_order=True)
    mock_mirobo_is_got_error.reset_mock()

    await hass.services.async_call(
        VACUUM_DOMAIN, VacuumService.CLEAN_SPOT, {"entity_id": entity_id}, blocking=True
    )
    mock_mirobo_is_got_error.assert_has_calls([mock.call.spot()], any_order=True)
    mock_mirobo_is_got_error.assert_has_calls(STATUS_CALLS, any_order=True)
    mock_mirobo_is_got_error.reset_mock()

    await hass.services.async_call(
        VACUUM_DOMAIN,
        VacuumService.SEND_COMMAND,
        {"entity_id": entity_id, "command": "raw"},
        blocking=True,
    )
    mock_mirobo_is_got_error.assert_has_calls(
        [mock.call.raw_command("raw", None)], any_order=True
    )
    mock_mirobo_is_got_error.assert_has_calls(STATUS_CALLS, any_order=True)
    mock_mirobo_is_got_error.reset_mock()

    await hass.services.async_call(
        VACUUM_DOMAIN,
        VacuumService.SEND_COMMAND,
        {"entity_id": entity_id, "command": "raw", "params": {"k1": 2}},
        blocking=True,
    )
    mock_mirobo_is_got_error.assert_has_calls(
        [mock.call.raw_command("raw", {"k1": 2})], any_order=True
    )
    mock_mirobo_is_got_error.assert_has_calls(STATUS_CALLS, any_order=True)
    mock_mirobo_is_got_error.reset_mock()


@pytest.mark.parametrize(
    ("error", "status_calls"),
    [(None, STATUS_CALLS), (DeviceException("dummy exception"), [])],
)
@pytest.mark.parametrize(
    ("service", "service_data", "device_method", "device_method_call"),
    [
        (
            XiaomiMiioService.VACUUM_REMOTE_CONTROL_START,
            {ATTR_ENTITY_ID: "vacuum.test_vacuum_cleaner_2"},
            "manual_start",
            mock.call(),
        ),
        (
            XiaomiMiioService.VACUUM_REMOTE_CONTROL_MOVE,
            {
                ATTR_ENTITY_ID: "vacuum.test_vacuum_cleaner_2",
                "duration": 1000,
                "rotation": -40,
                "velocity": -0.1,
            },
            "manual_control",
            mock.call(duration=1000, rotation=-40, velocity=-0.1),
        ),
        (
            XiaomiMiioService.VACUUM_REMOTE_CONTROL_STOP,
            {
                ATTR_ENTITY_ID: "vacuum.test_vacuum_cleaner_2",
            },
            "manual_stop",
            mock.call(),
        ),
        (
            XiaomiMiioService.VACUUM_REMOTE_CONTROL_MOVE_STEP,
            {
                ATTR_ENTITY_ID: "vacuum.test_vacuum_cleaner_2",
                "duration": 2000,
                "rotation": 120,
                "velocity": 0.1,
            },
            "manual_control_once",
            mock.call(duration=2000, rotation=120, velocity=0.1),
        ),
        (
            XiaomiMiioService.VACUUM_CLEAN_ZONE,
            {
                ATTR_ENTITY_ID: "vacuum.test_vacuum_cleaner_2",
                "zone": [[123, 123, 123, 123]],
                "repeats": 2,
            },
            "zoned_clean",
            mock.call([[123, 123, 123, 123, 2]]),
        ),
        (
            XiaomiMiioService.VACUUM_GOTO,
            {
                ATTR_ENTITY_ID: "vacuum.test_vacuum_cleaner_2",
                "x_coord": 25500,
                "y_coord": 26500,
            },
            "goto",
            mock.call(x_coord=25500, y_coord=26500),
        ),
        (
            XiaomiMiioService.VACUUM_CLEAN_SEGMENT,
            {
                ATTR_ENTITY_ID: "vacuum.test_vacuum_cleaner_2",
                "segments": ["1", "2"],
            },
            "segment_clean",
            mock.call(segments=[int(i) for i in ("1", "2")]),
        ),
        (
            XiaomiMiioService.VACUUM_CLEAN_SEGMENT,
            {
                ATTR_ENTITY_ID: "vacuum.test_vacuum_cleaner_2",
                "segments": 1,
            },
            "segment_clean",
            mock.call(segments=[1]),
        ),
    ],
)
async def test_xiaomi_specific_services(
    hass: HomeAssistant,
    mock_mirobo_is_on,
    service,
    service_data,
    device_method,
    device_method_call,
    error,
    status_calls,
) -> None:
    """Test vacuum supported features."""
    entity_name = "test_vacuum_cleaner_2"
    entity_id = await setup_component(hass, entity_name)

    # Check state attributes
    state = hass.states.get(entity_id)
    assert state.state == VacuumActivity.CLEANING
    assert state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES) == 14140
    assert state.attributes.get(ATTR_ERROR) is None
    assert state.attributes.get(ATTR_TIMERS) == [
        {
            "enabled": True,
            "cron": "5 5 1 8 1",
            "next_schedule": datetime(2020, 5, 23, 13, 21, 10, tzinfo=dt_util.UTC),
        },
        {
            "enabled": False,
            "cron": "5 5 1 8 2",
            "next_schedule": datetime(2020, 5, 23, 13, 21, 10, tzinfo=dt_util.UTC),
        },
    ]

    # Xiaomi vacuum specific services:
    device_method_attr = getattr(mock_mirobo_is_on, device_method)
    device_method_attr.side_effect = error

    await hass.services.async_call(
        DOMAIN,
        service,
        service_data,
        blocking=True,
    )

    device_method_attr.assert_has_calls([device_method_call], any_order=True)
    mock_mirobo_is_on.assert_has_calls(status_calls, any_order=True)
    mock_mirobo_is_on.reset_mock()


async def test_xiaomi_vacuum_fanspeeds(
    hass: HomeAssistant, mock_mirobo_fanspeeds: MagicMock
) -> None:
    """Test Xiaomi vacuum fanspeeds."""
    entity_name = "test_vacuum_cleaner_2"
    entity_id = await setup_component(hass, entity_name)

    state = hass.states.get(entity_id)
    assert state.attributes.get(VacuumEntityStateAttribute.FAN_SPEED) == "Silent"
    fanspeeds = state.attributes.get(VacuumEntityCapabilityAttribute.FAN_SPEED_LIST)
    for speed in ("Silent", "Standard", "Medium", "Turbo"):
        assert speed in fanspeeds

    # Set speed service:
    await hass.services.async_call(
        VACUUM_DOMAIN,
        VacuumService.SET_FAN_SPEED,
        {"entity_id": entity_id, "fan_speed": 60},
        blocking=True,
    )
    mock_mirobo_fanspeeds.assert_has_calls(
        [mock.call.set_fan_speed(60)], any_order=True
    )
    mock_mirobo_fanspeeds.assert_has_calls(STATUS_CALLS, any_order=True)
    mock_mirobo_fanspeeds.reset_mock()

    fan_speed_dict = mock_mirobo_fanspeeds.fan_speed_presets()

    await hass.services.async_call(
        VACUUM_DOMAIN,
        VacuumService.SET_FAN_SPEED,
        {"entity_id": entity_id, "fan_speed": "Medium"},
        blocking=True,
    )
    mock_mirobo_fanspeeds.assert_has_calls(
        [mock.call.set_fan_speed(fan_speed_dict["Medium"])], any_order=True
    )
    mock_mirobo_fanspeeds.assert_has_calls(STATUS_CALLS, any_order=True)
    mock_mirobo_fanspeeds.reset_mock()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.SET_FAN_SPEED,
            {"entity_id": entity_id, "fan_speed": "invent"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "invalid_fan_speed"
    mock_mirobo_fanspeeds.set_fan_speed.assert_not_called()


async def test_reconnect_uses_new_message_ids(
    hass: HomeAssistant, mock_mirobo_is_on: MagicMock
) -> None:
    """Test a new connection does not start with already used message IDs."""
    with (
        patch(
            "homeassistant.components.xiaomi_miio.RoborockVacuum",
            return_value=mock_mirobo_is_on,
        ) as mock_vacuum,
        patch(
            "homeassistant.components.xiaomi_miio.device.random",
            mock.Mock(randrange=mock.Mock(side_effect=[100, 2000])),
        ),
    ):
        await setup_component(hass, "test_vacuum")
        entry = hass.config_entries.async_entries(DOMAIN)[0]
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert [call.kwargs["start_id"] for call in mock_vacuum.call_args_list] == [
        100,
        2000,
    ]


async def setup_component(hass: HomeAssistant, entity_name: str) -> str:
    """Set up vacuum component."""
    entity_id = f"{VACUUM_DOMAIN}.{entity_name}"

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        title=entity_name,
        data={
            CONF_FLOW_TYPE: CONF_DEVICE,
            CONF_HOST: "192.168.1.100",
            CONF_TOKEN: "12345678901234567890123456789012",
            CONF_MODEL: MODELS_VACUUM[0],
            CONF_MAC: TEST_MAC,
        },
    )

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    return entity_id
