"""Tests for the Overkiz sensor platform."""

from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from aiohttp import ServerDisconnectedError
from freezegun.api import FrozenDateTimeFactory
from pyoverkiz.enums import MeasuredValueType, OverkizAttribute, OverkizState
from pyoverkiz.models import Setup
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.overkiz.const import UPDATE_INTERVAL
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    UnitOfEnergy,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import load_setup_fixture
from .conftest import FixtureDevice, MockOverkizClient, SetupOverkizIntegration
from .helpers import (
    async_deliver_events,
    device_state_changed_event,
    device_unavailable_event,
)

TEMPERATURE_SENSOR = FixtureDevice(
    "setup/cloud_nexity_rail_din_europe.json",
    "io://1234-5678-1698/15702199#2",
    "sensor.maple_residence_garden_radiator_bathroom_temperature_sensor_temperature",
)
HEATING_BATTERY = FixtureDevice(
    "setup/cloud_nexity_rail_din_europe.json",
    "io://1234-5678-1698/15702199#1",
    "sensor.maple_residence_garden_radiator_battery_level",
)
TEMPERATURE_SENSOR_LOCAL = FixtureDevice(
    "setup/local_somfy_tahoma_switch_europe_3.json",
    "io://1234-5678--9373/1292684#2",
    "sensor.garden_temperature_sensor_temperature",
)
HOMEKIT_STACK = FixtureDevice(
    "setup/cloud_somfy_tahoma_switch_europe.json",
    "homekit://1234-5678-6867/stack",
    "sensor.tahoma_switch_homekit_setup_code",
)
# Device with core:MeasuredValueType attribute (test for dynamic unit resolution)
COZYTOUCH_DHW = FixtureDevice(
    "setup/cloud_atlantic_cozytouch.json",
    "io://1234-5678-5643/109286#2",
    "sensor.my_home_patio_water_heating_office_energy_meter_electric_energy_consumption",
)
HEATING_DISCRETE_RSSI = FixtureDevice(
    "setup/cloud_nexity_rail_din_europe.json",
    "io://1234-5678-1698/15702199#1",
    "sensor.maple_residence_garden_radiator_discrete_rssi_level",
)
DHW_HEAT_PUMP_OPERATING_TIME = FixtureDevice(
    "setup/cloud_atlantic_cozytouch.json",
    "io://1234-5678-5643/6713703#1",
    "sensor.my_home_water_heater_heat_pump_operating_time",
)
# Atlantic heater exposing core:ErrorCodeState (0 means no fault)
COZYTOUCH_ERROR_CODE = FixtureDevice(
    "setup/cloud_atlantic_cozytouch.json",
    "modbuslink://1234-5678-5643/1#1",
    "sensor.living_room_heater_error_code",
)
# Hitachi Yutaki heat pump exposing energy and temperature sensors
YUTAKI = FixtureDevice(
    "setup/cloud_hi_kumo_europe.json",
    "modbus://1234-5678-2284/5416194/1#1",
    "sensor.my_house_yutaki_outdoor_ambient_temperature",
)
# Atlantic Adélis 2 Digit, without the towel dryer commands
TOWEL_DRYER_BOOST_END = FixtureDevice(
    "setup/cloud_atlantic_adelis_2_digit.json",
    "io://1234-5678-7259/9876543#1",
    "sensor.bathroom_towel_dryer_boost_end",
)
TOWEL_DRYER_CLIMATE_ENTITY_ID = "climate.bathroom_towel_dryer"

OVEN = FixtureDevice(
    "setup/cloud_sauter_sop6615lb.json",
    "ogp://1234-5678-9123/16000211",
    "sensor.oven_end_time",
)
# Daikin Altherma via DaikinCloud, with energy sensors per core:SubType
DAIKIN_ALTHERMA = FixtureDevice(
    "setup/cloud_somfy_tahoma_switch_daikin_europe.json",
    "ogcp://OGCP-S-DAIKIN-1234567890abcdef12345678/00000000-0000-0000-0000-000000000001_climateControl_eh",
    "sensor.my_house_altherma_heating_energy_consumption",
)

SNAPSHOT_FIXTURES = [
    TEMPERATURE_SENSOR,
    TEMPERATURE_SENSOR_LOCAL,
    HOMEKIT_STACK,
    COZYTOUCH_DHW,
    YUTAKI,
    TOWEL_DRYER_BOOST_END,
    OVEN,
    DAIKIN_ALTHERMA,
]


@pytest.fixture(autouse=True)
def fixture_platforms() -> Generator[None]:
    """Limit platforms to sensor only."""
    with patch("homeassistant.components.overkiz.PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.fixture
def climate_and_sensor_platforms() -> Generator[None]:
    """Load the climate entity that tracks the towel dryer boost."""
    with patch(
        "homeassistant.components.overkiz.PLATFORMS",
        [Platform.CLIMATE, Platform.SENSOR],
    ):
        yield


@pytest.mark.parametrize(
    "device",
    SNAPSHOT_FIXTURES,
    ids=[Path(device.fixture).name for device in SNAPSHOT_FIXTURES],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_entities_snapshot(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    device: FixtureDevice,
) -> None:
    """Test representative real setups via snapshot."""
    config_entry = await setup_overkiz_integration(fixture=device.fixture)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_sensor_temperature_state_update(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test event-driven state update for a float sensor (temperature 24.4 → 22.1)."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)

    state = hass.states.get(TEMPERATURE_SENSOR.entity_id)
    assert state
    assert state.state == "24.4"

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=TEMPERATURE_SENSOR.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_TEMPERATURE.value,
                        "type": 2,
                        "value": 22.1,
                    },
                ],
            )
        ],
    )

    state = hass.states.get(TEMPERATURE_SENSOR.entity_id)
    assert state.state == "22.1"


async def test_sensor_battery_level_state_update(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test event-driven state update for an integer sensor (battery 59 → 42)."""
    await setup_overkiz_integration(fixture=HEATING_BATTERY.fixture)

    state = hass.states.get(HEATING_BATTERY.entity_id)
    assert state
    assert state.state == "59"

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=HEATING_BATTERY.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_BATTERY_LEVEL.value,
                        "type": 2,
                        "value": 42.0,
                    },
                ],
            )
        ],
    )

    state = hass.states.get(HEATING_BATTERY.entity_id)
    assert state.state == "42"


@pytest.mark.parametrize(
    ("device", "state_name", "state_type", "value", "expected"),
    [
        pytest.param(
            TEMPERATURE_SENSOR,
            OverkizState.CORE_TEMPERATURE,
            2,
            0.0,
            "0.0",
            id="measurement",
        ),
        pytest.param(
            COZYTOUCH_DHW,
            OverkizState.CORE_ELECTRIC_ENERGY_CONSUMPTION,
            1,
            0,
            "0",
            id="total_increasing",
        ),
        pytest.param(
            DHW_HEAT_PUMP_OPERATING_TIME,
            OverkizState.IO_HEAT_PUMP_OPERATING_TIME,
            1,
            0,
            "0",
            id="no_state_class",
        ),
        pytest.param(
            HEATING_DISCRETE_RSSI,
            OverkizState.CORE_DISCRETE_RSSI_LEVEL,
            3,
            "",
            STATE_UNKNOWN,
            id="empty_string_enum",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_falsy_state_update(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    device: FixtureDevice,
    state_name: OverkizState,
    state_type: int,
    value: float | str,
    expected: str,
) -> None:
    """Test falsy values: 0 is a valid state, an empty string is unknown."""
    await setup_overkiz_integration(fixture=device.fixture)

    state = hass.states.get(device.entity_id)
    assert state
    assert state.state not in (expected, STATE_UNKNOWN)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=device.device_url,
                device_states=[
                    {"name": state_name.value, "type": state_type, "value": value},
                ],
            )
        ],
    )

    state = hass.states.get(device.entity_id)
    assert state
    assert state.state == expected


async def test_sensor_dynamic_unit_with_zero_value(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the device-reported unit is used when the value is 0."""
    await setup_overkiz_integration(fixture=COZYTOUCH_DHW.fixture)

    state = hass.states.get(COZYTOUCH_DHW.entity_id)
    assert state
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfEnergy.WATT_HOUR
    )

    # The unit is resolved on every state write, so switching the device's
    # reported unit after setup is picked up by the next event
    device = next(
        device
        for device in mock_client.setup.devices
        if device.device_url == COZYTOUCH_DHW.device_url
    )
    device.attributes[
        OverkizAttribute.CORE_MEASURED_VALUE_TYPE
    ].value = MeasuredValueType.ELECTRICAL_ENERGY_IN_KWH

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=COZYTOUCH_DHW.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_ELECTRIC_ENERGY_CONSUMPTION.value,
                        "type": 1,
                        "value": 0,
                    },
                ],
            )
        ],
    )

    state = hass.states.get(COZYTOUCH_DHW.entity_id)
    assert state
    assert state.state == "0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfEnergy.KILO_WATT_HOUR
    )


async def test_sensor_error_code_state_update(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test error code reports a fault and its clearing (0 → 370 → 0)."""
    await setup_overkiz_integration(fixture=COZYTOUCH_ERROR_CODE.fixture)

    state = hass.states.get(COZYTOUCH_ERROR_CODE.entity_id)
    assert state
    assert state.state == "0"

    for value in (370, 0):
        await async_deliver_events(
            hass,
            freezer,
            mock_client,
            [
                device_state_changed_event(
                    device_url=COZYTOUCH_ERROR_CODE.device_url,
                    device_states=[
                        {
                            "name": OverkizState.CORE_ERROR_CODE.value,
                            "type": 1,
                            "value": value,
                        },
                    ],
                )
            ],
        )

        state = hass.states.get(COZYTOUCH_ERROR_CODE.entity_id)
        assert state.state == str(value)


async def test_sensor_unavailability(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensor becomes unavailable when device goes offline."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)

    state = hass.states.get(TEMPERATURE_SENSOR.entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_unavailable_event(
                device_url=TEMPERATURE_SENSOR.device_url,
            )
        ],
    )

    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("climate_and_sensor_platforms")
async def test_towel_dryer_boost_end(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test the boost end follows the boost started from the climate entity."""
    freezer.move_to("2026-11-24T10:00:00+00:00")
    await setup_overkiz_integration(fixture=TOWEL_DRYER_BOOST_END.fixture)
    state = hass.states.get(TOWEL_DRYER_BOOST_END.entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN

    await hass.services.async_call(
        "climate",
        "set_preset_mode",
        {"entity_id": TOWEL_DRYER_CLIMATE_ENTITY_ID, "preset_mode": "boost"},
        blocking=True,
    )
    state = hass.states.get(TOWEL_DRYER_BOOST_END.entity_id)
    assert state is not None
    assert state.state == "2026-11-24T11:00:00+00:00"

    freezer.tick(timedelta(minutes=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(TOWEL_DRYER_BOOST_END.entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("climate_and_sensor_platforms", "no_cancel_settle_delay")
async def test_towel_dryer_boost_end_cancelled(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test the boost end is cleared when another level is set."""
    await setup_overkiz_integration(fixture=TOWEL_DRYER_BOOST_END.fixture)
    await hass.services.async_call(
        "climate",
        "set_preset_mode",
        {"entity_id": TOWEL_DRYER_CLIMATE_ENTITY_ID, "preset_mode": "boost"},
        blocking=True,
    )
    await hass.services.async_call(
        "climate",
        "set_preset_mode",
        {"entity_id": TOWEL_DRYER_CLIMATE_ENTITY_ID, "preset_mode": "eco"},
        blocking=True,
    )

    state = hass.states.get(TOWEL_DRYER_BOOST_END.entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("climate_and_sensor_platforms")
async def test_towel_dryer_boost_end_restored(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test the boost end of a boost running across a restart."""
    boost_until = dt_util.utcnow().replace(microsecond=0) + timedelta(minutes=30)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(TOWEL_DRYER_CLIMATE_ENTITY_ID, "heat"),
                {
                    "assumed_level": "eco",
                    "boost_until": boost_until.isoformat(),
                    "override_pending": True,
                    "boost_timer_seen": False,
                },
            )
        ],
    )
    await setup_overkiz_integration(fixture=TOWEL_DRYER_BOOST_END.fixture)

    state = hass.states.get(TOWEL_DRYER_BOOST_END.entity_id)
    assert state is not None
    assert state.state == boost_until.isoformat()


async def test_oven_end_time(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the oven end time follows the pushed remaining time."""
    await setup_overkiz_integration(fixture=OVEN.fixture)

    assert hass.states.get(OVEN.entity_id).state == STATE_UNKNOWN

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                OVEN.device_url,
                [
                    {
                        "name": OverkizState.CORE_RUNNING_TIMER.value,
                        "type": 6,
                        "value": True,
                    },
                    {
                        "name": OverkizState.CORE_REMAINING_TIME.value,
                        "type": 1,
                        "value": 300,
                    },
                ],
            )
        ],
    )

    end_time = dt_util.utcnow().replace(microsecond=0) + timedelta(seconds=300)
    assert hass.states.get(OVEN.entity_id).state == end_time.isoformat()

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                OVEN.device_url,
                [
                    {
                        "name": OverkizState.CORE_RUNNING_TIMER.value,
                        "type": 6,
                        "value": False,
                    }
                ],
            )
        ],
    )

    assert hass.states.get(OVEN.entity_id).state == STATE_UNKNOWN


def _timer_running(setup: Setup) -> None:
    """Start the oven timer before Home Assistant sets up."""
    setup.devices[0].states[OverkizState.CORE_RUNNING_TIMER.value].value = True


async def test_oven_end_time_unknown_when_set_up_while_running(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test the end time stays unknown when the timer was already running."""
    await setup_overkiz_integration(fixture=OVEN.fixture, mutate=_timer_running)

    assert hass.states.get(OVEN.entity_id).state == STATE_UNKNOWN


def _timer_event(running: bool, remaining: int | None = None):
    """Build an oven timer event."""
    states = [
        {"name": OverkizState.CORE_RUNNING_TIMER.value, "type": 6, "value": running}
    ]
    if remaining is not None:
        states.append(
            {
                "name": OverkizState.CORE_REMAINING_TIME.value,
                "type": 1,
                "value": remaining,
            }
        )
    return device_state_changed_event(OVEN.device_url, states)


async def test_oven_end_time_restart_in_one_batch(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a timer restarted with the same duration within one poll is followed."""
    await setup_overkiz_integration(fixture=OVEN.fixture)

    await async_deliver_events(hass, freezer, mock_client, [_timer_event(True, 300)])
    first_end = hass.states.get(OVEN.entity_id).state

    freezer.tick(timedelta(minutes=2))
    await async_deliver_events(
        hass, freezer, mock_client, [_timer_event(False), _timer_event(True, 300)]
    )

    end_time = dt_util.utcnow().replace(microsecond=0) + timedelta(seconds=300)
    assert hass.states.get(OVEN.entity_id).state == end_time.isoformat()
    assert end_time.isoformat() != first_end


@pytest.mark.parametrize(
    ("refreshed_remaining", "kept"),
    [(300, True), (600, False)],
    ids=["same_duration", "new_duration"],
)
async def test_oven_end_time_after_device_refresh(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    refreshed_remaining: int,
    kept: bool,
) -> None:
    """Test a device refresh keeps the end time only while the duration is unchanged."""
    await setup_overkiz_integration(fixture=OVEN.fixture)
    await async_deliver_events(hass, freezer, mock_client, [_timer_event(True, 300)])
    end_time = hass.states.get(OVEN.entity_id).state

    refreshed = load_setup_fixture(OVEN.fixture)
    oven = refreshed.devices[0]
    oven.states[OverkizState.CORE_RUNNING_TIMER.value].value = True
    oven.states[OverkizState.CORE_REMAINING_TIME.value].value = refreshed_remaining
    mock_client.get_devices.side_effect = None
    mock_client.get_devices.return_value = refreshed.devices
    mock_client.fetch_events.side_effect = ServerDisconnectedError()

    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.get_devices.await_count >= 1
    expected = end_time if kept else STATE_UNKNOWN
    assert hass.states.get(OVEN.entity_id).state == expected


async def test_energy_consumption_named_after_sub_type(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test energy sensors of one appliance are named after what they measure."""
    await setup_overkiz_integration(fixture=DAIKIN_ALTHERMA.fixture)

    names = {
        state.attributes["friendly_name"]
        for state in hass.states.async_all("sensor")
        if state.attributes.get("device_class") == SensorDeviceClass.ENERGY
        and state.attributes["friendly_name"].startswith("Altherma")
    }
    assert names == {
        "Altherma Cooling energy consumption",
        "Altherma Domestic hot water energy consumption",
        "Altherma Heating energy consumption",
    }
