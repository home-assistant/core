"""Tests for the Overkiz select platform."""

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.overkiz.entity import ZONE_REFRESH_DELAY
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FixtureDevice, MockOverkizClient, SetupOverkizIntegration
from .helpers import (
    assert_command_call,
    assert_commands_call,
    async_deliver_events,
    device_unavailable_event,
)

OPEN_CLOSED_PEDESTRIAN = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/877679",
    "select.living_room_garden_gate_position",
)
OPEN_CLOSED_PARTIAL = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/7433515",
    "select.living_room_partial_garage_door_position",
)
MEMORIZED_SIMPLE_VOLUME = FixtureDevice(
    "setup/local_somfy_tahoma_v2_europe.json",
    "io://1234-5678-3293/2733989",
    "select.siren_memorized_simple_volume",
)
ACTIVE_ZONES = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/2155276",
    "select.willow_house_protexiom_active_zones",
)
# Atlantic Zone Control 2.0 zone (io:AtlanticPassAPCZoneControlZoneComponent)
ZONE_HEATING_TIME_PROGRAM = FixtureDevice(
    "setup/cloud_atlantic_cozytouch_zone_control.json",
    "io://1234-5678-4411/1234567#2",
    "select.somfy_tahoma_switch_living_room_heating_time_program",
)
ZONE_COOLING_TIME_PROGRAM = FixtureDevice(
    "setup/cloud_atlantic_cozytouch_zone_control.json",
    "io://1234-5678-4411/1234567#2",
    "select.somfy_tahoma_switch_living_room_cooling_time_program",
)

# io:AtlanticPassAPCZoneControlMainComponent, refreshes the states of its zones
ZONE_CONTROL_DEVICE_URL = "io://1234-5678-4411/1234567#1"

# One representative setup per fixture file; all expose select entities.
SNAPSHOT_FIXTURES = [
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "setup/local_somfy_tahoma_v2_europe.json",
    "setup/cloud_atlantic_cozytouch_zone_control.json",
]


@pytest.fixture(autouse=True)
def fixture_platforms() -> Generator[None]:
    """Limit platforms to select only."""
    with patch("homeassistant.components.overkiz.PLATFORMS", [Platform.SELECT]):
        yield


@pytest.mark.parametrize(
    "fixture",
    SNAPSHOT_FIXTURES,
    ids=[Path(fixture).name for fixture in SNAPSHOT_FIXTURES],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_select_entities_snapshot(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    fixture: str,
) -> None:
    """Test representative real setups via snapshot."""
    config_entry = await setup_overkiz_integration(fixture=fixture)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("device", "option", "command_name", "parameters"),
    [
        pytest.param(
            OPEN_CLOSED_PEDESTRIAN,
            "pedestrian",
            "setPedestrianPosition",
            None,
            id="pedestrian",
        ),
        pytest.param(
            OPEN_CLOSED_PARTIAL,
            "partial",
            "partialPosition",
            None,
            id="partial",
        ),
        pytest.param(
            MEMORIZED_SIMPLE_VOLUME,
            "highest",
            "setMemorizedSimpleVolume",
            ["highest"],
            id="memorized_simple_volume",
        ),
        pytest.param(
            ACTIVE_ZONES,
            "A,B",
            "alarmZoneOn",
            ["A,B"],
            id="active_zones",
        ),
        pytest.param(
            ACTIVE_ZONES,
            "",
            "alarmOff",
            None,
            id="active_zones_off",
        ),
        pytest.param(
            ZONE_HEATING_TIME_PROGRAM,
            "2",
            "setActiveHeatingTimeProgram",
            ["2"],
            id="zone_heating_time_program",
        ),
        pytest.param(
            ZONE_COOLING_TIME_PROGRAM,
            "3",
            "setActiveCoolingTimeProgram",
            ["3"],
            id="zone_cooling_time_program",
        ),
    ],
)
async def test_select_option(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    device: FixtureDevice,
    option: str,
    command_name: str,
    parameters: list[str] | None,
) -> None:
    """Test selecting an option sends the expected command."""
    await setup_overkiz_integration(fixture=device.fixture)

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: device.entity_id,
            SelectServiceArgument.OPTION: option,
        },
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=device.device_url,
        command_name=command_name,
        parameters=parameters,
    )


async def test_select_unavailability(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test select becomes unavailable when device goes offline."""
    await setup_overkiz_integration(fixture=OPEN_CLOSED_PEDESTRIAN.fixture)

    state = hass.states.get(OPEN_CLOSED_PEDESTRIAN.entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_unavailable_event(
                device_url=OPEN_CLOSED_PEDESTRIAN.device_url,
            )
        ],
    )

    assert hass.states.get(OPEN_CLOSED_PEDESTRIAN.entity_id).state == STATE_UNAVAILABLE


async def test_zone_time_program_refreshes_zone_later(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the zone control refreshes the zone once, a while after the last change."""
    await setup_overkiz_integration(fixture=ZONE_HEATING_TIME_PROGRAM.fixture)

    for option in ("2", "3"):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: ZONE_HEATING_TIME_PROGRAM.entity_id,
                SelectServiceArgument.OPTION: option,
            },
            blocking=True,
        )
    assert mock_client.execute_action_group.await_count == 2
    mock_client.execute_action_group.reset_mock()

    freezer.tick(ZONE_REFRESH_DELAY)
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


async def test_select_without_zone_refresh(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a select of another device sends no refresh."""
    await setup_overkiz_integration(fixture=MEMORIZED_SIMPLE_VOLUME.fixture)

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: MEMORIZED_SIMPLE_VOLUME.entity_id,
            SelectServiceArgument.OPTION: "highest",
        },
        blocking=True,
    )
    mock_client.execute_action_group.reset_mock()

    freezer.tick(ZONE_REFRESH_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.execute_action_group.await_count == 0
