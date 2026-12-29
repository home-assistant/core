"""Tests for the Overkiz select platform."""

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pyoverkiz.enums import UIClass
from pyoverkiz.models import Setup
import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FixtureDevice, MockOverkizClient, SetupOverkizIntegration
from .helpers import (
    assert_command_call,
    async_deliver_events,
    device_state_changed_event,
    device_unavailable_event,
    oven_local_control_event,
    oven_remote_control_event,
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
OVEN_MODE = FixtureDevice(
    "setup/cloud_sauter_sop6615lb.json",
    "ogp://1234-5678-9123/16000211",
    "select.oven_mode",
)

# One representative setup per fixture file; each exposes select entities.
SNAPSHOT_FIXTURES = [
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "setup/local_somfy_tahoma_v2_europe.json",
    "setup/cloud_sauter_sop6615lb.json",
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
            OVEN_MODE,
            "fan_cooking",
            "setMode",
            ["fanCooking"],
            id="oven_mode",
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


async def test_oven_mode_options_from_state(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test the oven mode options are read live from core:AvailableModesState."""
    await setup_overkiz_integration(fixture=OVEN_MODE.fixture)

    state = hass.states.get(OVEN_MODE.entity_id)
    assert state
    assert state.state == "defrost"
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "defrost",
        "bottom_heat",
        "bottom_fan",
        "conventional",
        "conventional_fan",
        "fanned_grill",
        "keeping_warm",
        "fan_cooking",
        "combined_heat",
        "bread",
        "drying",
        "pizza",
        "eco",
        "auto",
    ]


async def test_oven_mode_options_update_on_event(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the oven mode options follow core:AvailableModesState device events."""
    await setup_overkiz_integration(fixture=OVEN_MODE.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=OVEN_MODE.device_url,
                device_states=[
                    {
                        "name": "core:AvailableModesState",
                        "type": 10,
                        "value": ["eco", "fannedGrill", "auto"],
                    },
                    {"name": "core:ModeState", "type": 3, "value": "fannedGrill"},
                ],
            )
        ],
    )

    state = hass.states.get(OVEN_MODE.entity_id)
    assert state.state == "fanned_grill"
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "eco",
        "fanned_grill",
        "auto",
    ]


async def test_oven_mode_unknown_value(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unknown oven modes are left out of the options and the state."""
    await setup_overkiz_integration(fixture=OVEN_MODE.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=OVEN_MODE.device_url,
                device_states=[
                    {
                        "name": "core:AvailableModesState",
                        "type": 10,
                        "value": ["eco", "futureMode"],
                    },
                    {"name": "core:ModeState", "type": 3, "value": "futureMode"},
                ],
            )
        ],
    )

    state = hass.states.get(OVEN_MODE.entity_id)
    assert state.state == STATE_UNKNOWN
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == ["eco"]


async def test_oven_select_local_control_transition(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the oven mode select follows localControl blocks delivered after setup."""
    await setup_overkiz_integration(fixture=OVEN_MODE.fixture)

    assert hass.states.get(OVEN_MODE.entity_id).state != STATE_UNAVAILABLE

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [oven_local_control_event(OVEN_MODE.device_url)],
    )

    assert hass.states.get(OVEN_MODE.entity_id).state == STATE_UNAVAILABLE

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [oven_remote_control_event(OVEN_MODE.device_url)],
    )

    assert hass.states.get(OVEN_MODE.entity_id).state != STATE_UNAVAILABLE


def _as_heating_system(setup: Setup) -> None:
    """Present the oven as a heating system exposing the same mode states."""
    setup.devices[0].ui_class = UIClass.HEATING_SYSTEM


async def test_oven_mode_not_created_for_other_devices(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the oven mode select is not created for other devices exposing modes."""
    await setup_overkiz_integration(
        fixture=OVEN_MODE.fixture, mutate=_as_heating_system
    )

    assert entity_registry.async_get(OVEN_MODE.entity_id) is None
