"""Tests for the Overkiz number platform."""

from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pyoverkiz.enums import OverkizState
import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FixtureDevice, MockOverkizClient, SetupOverkizIntegration
from .helpers import (
    assert_command_call,
    assert_commands_call,
    async_deliver_events,
    device_state_changed_event,
    device_unavailable_event,
)

MEMORIZED_POSITION = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/12184029",
    "number.office_garden_house_shutter_my_position",
)
OFFICE_BLINDS_MEMORIZED_POSITION = FixtureDevice(
    "setup/local_somfy_tahoma_switch_europe.json",
    "io://1234-5678-6508/4877511",
    "number.office_blinds_my_position",
)
EXPECTED_NUMBER_OF_SHOWER = FixtureDevice(
    "setup/cloud_atlantic_cozytouch.json",
    "io://1234-5678-5643/109286#1",
    "number.my_home_patio_water_heating_expected_number_of_shower",
)
COMFORT_ROOM_TEMPERATURE = FixtureDevice(
    "setup/cloud_nexity_rail_din_europe.json",
    "ovp://1234-5678-1698/374762#1",
    "number.maple_residence_terrace_radiator_comfort_room_temperature",
)
TOWEL_DRYER_BOOST_MODE_DURATION = FixtureDevice(
    "setup/cloud_atlantic_cozytouch.json",
    "io://1234-5678-5643/5237136#1",
    "number.my_home_bathroom_towel_dryer_boost_mode_duration",
)
TOWEL_DRYER_DRYING_DURATION = FixtureDevice(
    "setup/cloud_atlantic_cozytouch.json",
    "io://1234-5678-5643/5237136#1",
    "number.my_home_bathroom_towel_dryer_drying_duration",
)
WATER_HEATER_BOOST_MODE_DURATION = FixtureDevice(
    "setup/cloud_sauter_cozytouch_mbl_water_heater.json",
    "modbuslink://1234-5678-4107/1#1",
    "number.water_heater_boost_mode_duration",
)

SNAPSHOT_FIXTURES = [
    MEMORIZED_POSITION,
    OFFICE_BLINDS_MEMORIZED_POSITION,
    EXPECTED_NUMBER_OF_SHOWER,
    COMFORT_ROOM_TEMPERATURE,
    WATER_HEATER_BOOST_MODE_DURATION,
]


@pytest.fixture(autouse=True)
def fixture_platforms() -> Generator[None]:
    """Limit platforms to number only."""
    with patch("homeassistant.components.overkiz.PLATFORMS", [Platform.NUMBER]):
        yield


@pytest.mark.parametrize(
    "device",
    SNAPSHOT_FIXTURES,
    ids=[Path(device.fixture).name for device in SNAPSHOT_FIXTURES],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_number_entities_snapshot(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    device: FixtureDevice,
) -> None:
    """Test representative real setups via snapshot."""
    config_entry = await setup_overkiz_integration(fixture=device.fixture)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("device", "value", "command_name"),
    [
        pytest.param(
            EXPECTED_NUMBER_OF_SHOWER, 3, "setExpectedNumberOfShower", id="shower"
        ),
        pytest.param(
            TOWEL_DRYER_BOOST_MODE_DURATION,
            45,
            "setTowelDryerBoostModeDuration",
            id="towel_dryer_boost_mode_duration",
        ),
        pytest.param(
            TOWEL_DRYER_DRYING_DURATION,
            90,
            "setDryingDuration",
            id="towel_dryer_drying_duration",
        ),
    ],
)
async def test_number_set_value(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    device: FixtureDevice,
    value: int,
    command_name: str,
) -> None:
    """Test setting a number value sends the correct command."""
    await setup_overkiz_integration(fixture=device.fixture)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: device.entity_id,
            NumberServiceArgument.VALUE: value,
        },
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=device.device_url,
        command_name=command_name,
        parameters=[value],
    )


async def test_number_inverted_memorized_position_set(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
) -> None:
    """Test that setting a cover's "My position" inverts before sending."""
    await setup_overkiz_integration(fixture=OFFICE_BLINDS_MEMORIZED_POSITION.fixture)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: OFFICE_BLINDS_MEMORIZED_POSITION.entity_id,
            NumberServiceArgument.VALUE: 15,
        },
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=OFFICE_BLINDS_MEMORIZED_POSITION.device_url,
        command_name="setMemorized1Position",
        parameters=[85],
    )


async def test_number_dynamic_min_max(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test that min/max values are read from device states when available."""
    await setup_overkiz_integration(fixture=EXPECTED_NUMBER_OF_SHOWER.fixture)

    state = hass.states.get(EXPECTED_NUMBER_OF_SHOWER.entity_id)
    assert state
    assert state.attributes["min"] == 2
    assert state.attributes["max"] == 4


async def test_number_state_update(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test event-driven state update for a number entity."""
    await setup_overkiz_integration(fixture=EXPECTED_NUMBER_OF_SHOWER.fixture)

    state = hass.states.get(EXPECTED_NUMBER_OF_SHOWER.entity_id)
    assert state
    assert state.state == "4"

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=EXPECTED_NUMBER_OF_SHOWER.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_EXPECTED_NUMBER_OF_SHOWER.value,
                        "type": 1,
                        "value": 3,
                    },
                ],
            )
        ],
    )

    state = hass.states.get(EXPECTED_NUMBER_OF_SHOWER.entity_id)
    assert state.state == "3"


async def test_number_unavailability(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test number becomes unavailable when device goes offline."""
    await setup_overkiz_integration(fixture=EXPECTED_NUMBER_OF_SHOWER.fixture)

    state = hass.states.get(EXPECTED_NUMBER_OF_SHOWER.entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_unavailable_event(
                device_url=EXPECTED_NUMBER_OF_SHOWER.device_url,
            )
        ],
    )

    assert (
        hass.states.get(EXPECTED_NUMBER_OF_SHOWER.entity_id).state == STATE_UNAVAILABLE
    )


@pytest.mark.freeze_time("2026-06-21 20:12:01+00:00")
async def test_number_boost_window_days_left(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the days left in the boost window, 0 once boost is off."""
    await setup_overkiz_integration(fixture=WATER_HEATER_BOOST_MODE_DURATION.fixture)

    # The fixture's window ends on 2026-06-22 13:12:01, local time.
    state = hass.states.get(WATER_HEATER_BOOST_MODE_DURATION.entity_id)
    assert state
    assert state.state == "1.0"

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=WATER_HEATER_BOOST_MODE_DURATION.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_BOOST_END_DATE.value,
                        "type": 11,
                        "value": {
                            "year": 2026,
                            "month": "??",
                            "day": 22,
                            "hour": 13,
                            "minute": 12,
                            "second": 1,
                            "weekday": "??",
                        },
                    },
                ],
            )
        ],
    )

    # The month comes from the date nearest to now.
    state = hass.states.get(WATER_HEATER_BOOST_MODE_DURATION.entity_id)
    assert state.state == "1.0"

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=WATER_HEATER_BOOST_MODE_DURATION.device_url,
                device_states=[
                    {
                        "name": OverkizState.MODBUSLINK_DHW_BOOST_MODE.value,
                        "type": 3,
                        "value": "off",
                    },
                ],
            )
        ],
    )

    state = hass.states.get(WATER_HEATER_BOOST_MODE_DURATION.entity_id)
    assert state.state == "0"


@pytest.mark.freeze_time("2026-06-21 20:12:01+00:00")
@pytest.mark.parametrize(
    ("device_states", "expected"),
    [
        pytest.param(
            [
                {
                    "name": OverkizState.CORE_BOOST_END_DATE.value,
                    "type": 11,
                    "value": {
                        "year": 2026,
                        "month": "??",
                        "day": 31,
                        "hour": 13,
                        "minute": 12,
                        "second": 1,
                        "weekday": "??",
                    },
                },
            ],
            # June has no day 31: the nearest candidate is May 31, already past.
            "0",
            id="day_missing_from_this_month",
        ),
        pytest.param(
            [
                {
                    "name": OverkizState.CORE_BOOST_END_DATE.value,
                    "type": 11,
                    "value": {"year": 2026, "month": 6},
                },
            ],
            STATE_UNKNOWN,
            id="incomplete_end_date",
        ),
        pytest.param(
            [
                {
                    "name": OverkizState.MODBUSLINK_DHW_BOOST_MODE.value,
                    "type": 3,
                    "value": None,
                },
            ],
            STATE_UNKNOWN,
            id="boost_mode_not_reported",
        ),
    ],
)
async def test_number_boost_window_missing_data(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    device_states: list[dict[str, Any]],
    expected: str,
) -> None:
    """Test an end date without its month, missing fields or no boost mode."""
    await setup_overkiz_integration(fixture=WATER_HEATER_BOOST_MODE_DURATION.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=WATER_HEATER_BOOST_MODE_DURATION.device_url,
                device_states=device_states,
            )
        ],
    )

    state = hass.states.get(WATER_HEATER_BOOST_MODE_DURATION.entity_id)
    assert state.state == expected


NOW_DATE = {
    "year": 2026,
    "month": 6,
    "day": 21,
    "hour": 13,
    "minute": 12,
    "second": 1,
    "weekday": 6,
}
IN_TWO_DAYS_DATE = {
    "year": 2026,
    "month": 6,
    "day": 23,
    "hour": 13,
    "minute": 12,
    "second": 1,
    "weekday": 1,
}


@pytest.mark.freeze_time("2026-06-21 20:12:01+00:00")
@pytest.mark.parametrize(
    ("absence_mode", "away_mode_off_commands"),
    [
        ("off", []),
        ("prog", [("setAbsenceMode", ["off"])]),
    ],
)
async def test_number_boost_window_set(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    absence_mode: str,
    away_mode_off_commands: list[tuple[str, list[Any]]],
) -> None:
    """Test a boost duration turns away mode off and boost on, then sets the window."""
    await setup_overkiz_integration(fixture=WATER_HEATER_BOOST_MODE_DURATION.fixture)
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=WATER_HEATER_BOOST_MODE_DURATION.device_url,
                device_states=[
                    {
                        "name": OverkizState.MODBUSLINK_DHW_ABSENCE_MODE.value,
                        "type": 3,
                        "value": absence_mode,
                    },
                ],
            )
        ],
    )
    freezer.move_to("2026-06-21 20:12:01+00:00")

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: WATER_HEATER_BOOST_MODE_DURATION.entity_id,
            NumberServiceArgument.VALUE: 2,
        },
        blocking=True,
    )

    assert_commands_call(
        mock_client,
        device_url=WATER_HEATER_BOOST_MODE_DURATION.device_url,
        commands=[
            *away_mode_off_commands,
            ("setDateTime", [NOW_DATE]),
            ("setBoostMode", ["on"]),
            ("setBoostStartDate", [NOW_DATE]),
            ("setBoostEndDate", [IN_TWO_DAYS_DATE]),
        ],
    )


async def test_number_boost_window_cancel(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
) -> None:
    """Test a boost duration of 0 turns boost off."""
    await setup_overkiz_integration(fixture=WATER_HEATER_BOOST_MODE_DURATION.fixture)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: WATER_HEATER_BOOST_MODE_DURATION.entity_id,
            NumberServiceArgument.VALUE: 0,
        },
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=WATER_HEATER_BOOST_MODE_DURATION.device_url,
        command_name="setBoostMode",
        parameters=["off"],
    )
