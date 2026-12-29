"""Tests for the Overkiz number platform."""

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pyoverkiz.enums import OverkizState
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.overkiz.executor import PLANNED_REFRESH_DELAY
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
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
# Atlantic Zone Control 2.0 zone (io:AtlanticPassAPCZoneControlZoneComponent)
ZONE_COMFORT_HEATING_TEMPERATURE = FixtureDevice(
    "setup/cloud_atlantic_cozytouch_zone_control.json",
    "io://1234-5678-4411/1234567#2",
    "number.somfy_tahoma_switch_living_room_comfort_heating_temperature",
)
ZONE_ECO_COOLING_TEMPERATURE = FixtureDevice(
    "setup/cloud_atlantic_cozytouch_zone_control.json",
    "io://1234-5678-4411/1234567#2",
    "number.somfy_tahoma_switch_living_room_eco_cooling_temperature",
)
# io:AtlanticPassAPCZoneControlMainComponent, refreshes the states of its zones
ZONE_CONTROL_DEVICE_URL = "io://1234-5678-4411/1234567#1"

SNAPSHOT_FIXTURES = [
    MEMORIZED_POSITION,
    OFFICE_BLINDS_MEMORIZED_POSITION,
    EXPECTED_NUMBER_OF_SHOWER,
    COMFORT_ROOM_TEMPERATURE,
    ZONE_COMFORT_HEATING_TEMPERATURE,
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
        pytest.param(
            ZONE_COMFORT_HEATING_TEMPERATURE,
            21,
            "setComfortHeatingTargetTemperature",
            id="zone_comfort_heating_temperature",
        ),
        pytest.param(
            ZONE_ECO_COOLING_TEMPERATURE,
            26,
            "setEcoCoolingTargetTemperature",
            id="zone_eco_cooling_temperature",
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


async def test_zone_temperature_refreshes_zone_later(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the zone control refreshes the zone once, a while after the last change."""
    await setup_overkiz_integration(fixture=ZONE_COMFORT_HEATING_TEMPERATURE.fixture)

    for value in (20.5, 21):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: ZONE_COMFORT_HEATING_TEMPERATURE.entity_id,
                NumberServiceArgument.VALUE: value,
            },
            blocking=True,
        )
    assert mock_client.execute_action_group.await_count == 2
    mock_client.execute_action_group.reset_mock()

    freezer.tick(PLANNED_REFRESH_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert_commands_call(
        mock_client,
        device_url=ZONE_CONTROL_DEVICE_URL,
        commands=[
            ("refreshZonesTargetTemperature", None),
            ("refreshZonesPassAPCHeatingProfile", None),
            ("refreshZonesPassAPCCoolingProfile", None),
        ],
    )


async def test_zone_refresh_cancelled_on_unload(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a planned zone refresh is not sent after the entry is unloaded."""
    entry = await setup_overkiz_integration(
        fixture=ZONE_COMFORT_HEATING_TEMPERATURE.fixture
    )

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ZONE_COMFORT_HEATING_TEMPERATURE.entity_id,
            NumberServiceArgument.VALUE: 20.5,
        },
        blocking=True,
    )
    mock_client.execute_action_group.reset_mock()

    await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(PLANNED_REFRESH_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.execute_action_group.await_count == 0
