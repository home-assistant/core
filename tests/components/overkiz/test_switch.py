"""Tests for the Overkiz switch platform."""

from collections.abc import Callable, Generator
from pathlib import Path
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pyoverkiz.enums import OverkizCommand, OverkizState
from pyoverkiz.exceptions import OverkizError
from pyoverkiz.models import CommandDefinitions, Setup
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.overkiz.executor import PLANNED_REFRESH_DELAY
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FixtureDevice, MockOverkizClient, SetupOverkizIntegration
from .helpers import (
    assert_command_call,
    assert_commands_call,
    async_deliver_events,
    device_removed_event,
    device_state_changed_event,
    device_unavailable_event,
    oven_local_control_event,
    oven_remote_control_event,
)

ON_OFF = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/16168460",
    "switch.music_room_pool_pump_on_off",
)
SWIMMING_POOL = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/16580352",
    "switch.pool_house",
)
RTD_OUTDOOR_SIREN = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "rtds://1234-1234-6233/4065441",
    "switch.willow_house_external_siren",
)
MYFOX_CAMERA = FixtureDevice(
    "setup/cloud_somfy_myfox_europe.json",
    "myfox://SOMFY_PROTECT-1234567890ABCDEF/jQ5ul40RVLnipT6JB8b3JK96tUsf14mR",
    "switch.outdoor_camera_camera_shutter",
)
# Sub-device (#7 suffix) whose device has no name set, so it takes the config
# entry title, and the entity id becomes device name + entity name.
DOMESTIC_HOT_WATER_TANK = FixtureDevice(
    "setup/cloud_somfy_myfox_europe.json",
    "io://1234-5678-1202/6019143#7",
    "switch.somfy_tahoma_switch_hot_water_tank",
)
OVEN = FixtureDevice(
    "setup/cloud_sauter_sop6615lb.json",
    "ogp://1234-5678-9123/16000211",
    "switch.oven",
)

# io:AtlanticPassAPCZoneControlZoneComponent
ZONE_HEATING = FixtureDevice(
    "setup/cloud_atlantic_cozytouch_zone_control.json",
    "io://1234-5678-4411/1234567#2",
    "switch.somfy_tahoma_switch_living_room_heating",
)
ZONE_COOLING = FixtureDevice(
    "setup/cloud_atlantic_cozytouch_zone_control.json",
    "io://1234-5678-4411/1234567#2",
    "switch.somfy_tahoma_switch_living_room_cooling",
)
# io:AtlanticPassAPCZoneControlMainComponent, refreshes the states of its zones
ZONE_CONTROL_DEVICE_URL = "io://1234-5678-4411/1234567#1"
ZONE_OVERRIDE = FixtureDevice(
    "setup/cloud_atlantic_cozytouch_zone_control.json",
    "io://1234-5678-4411/1234567#2",
    "switch.somfy_tahoma_switch_living_room_temperature_override",
)


SNAPSHOT_FIXTURES = [
    ON_OFF,
    MYFOX_CAMERA,
    OVEN,
    ZONE_HEATING,
]


@pytest.fixture(autouse=True)
def fixture_platforms() -> Generator[None]:
    """Limit platforms to switch only."""
    with patch("homeassistant.components.overkiz.PLATFORMS", [Platform.SWITCH]):
        yield


@pytest.mark.parametrize(
    "device",
    SNAPSHOT_FIXTURES,
    ids=[Path(device.fixture).name for device in SNAPSHOT_FIXTURES],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_switch_entities_snapshot(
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
    ("device", "service", "expected_command", "expected_parameters"),
    [
        pytest.param(ON_OFF, SwitchService.TURN_ON, "on", None, id="on_off_turn_on"),
        pytest.param(ON_OFF, SwitchService.TURN_OFF, "off", None, id="on_off_turn_off"),
        pytest.param(
            SWIMMING_POOL, SwitchService.TURN_ON, "on", None, id="swimming_pool_turn_on"
        ),
        pytest.param(
            SWIMMING_POOL,
            SwitchService.TURN_OFF,
            "off",
            None,
            id="swimming_pool_turn_off",
        ),
        pytest.param(
            RTD_OUTDOOR_SIREN,
            SwitchService.TURN_ON,
            "on",
            None,
            id="rtd_outdoor_siren_turn_on",
        ),
        pytest.param(
            RTD_OUTDOOR_SIREN,
            SwitchService.TURN_OFF,
            "off",
            None,
            id="rtd_outdoor_siren_turn_off",
        ),
        pytest.param(
            MYFOX_CAMERA, SwitchService.TURN_ON, "open", None, id="myfox_camera_turn_on"
        ),
        pytest.param(
            MYFOX_CAMERA,
            SwitchService.TURN_OFF,
            "close",
            None,
            id="myfox_camera_turn_off",
        ),
        pytest.param(
            DOMESTIC_HOT_WATER_TANK,
            SwitchService.TURN_ON,
            "setForceHeating",
            ["on"],
            id="domestic_hot_water_tank_turn_on",
        ),
        pytest.param(
            DOMESTIC_HOT_WATER_TANK,
            SwitchService.TURN_OFF,
            "setForceHeating",
            ["off"],
            id="domestic_hot_water_tank_turn_off",
        ),
        pytest.param(
            ZONE_HEATING,
            SwitchService.TURN_OFF,
            "setHeatingOnOffState",
            ["off"],
            id="zone_heating_turn_off",
        ),
        pytest.param(
            ZONE_COOLING,
            SwitchService.TURN_ON,
            "setCoolingOnOffState",
            ["on"],
            id="zone_cooling_turn_on",
        ),
        pytest.param(
            ZONE_OVERRIDE,
            SwitchService.TURN_ON,
            "setDerogationOnOffState",
            ["on"],
            id="zone_override_turn_on",
        ),
        pytest.param(
            ZONE_OVERRIDE,
            SwitchService.TURN_OFF,
            "setDerogationOnOffState",
            ["off"],
            id="zone_override_turn_off",
        ),
        pytest.param(OVEN, SwitchService.TURN_ON, "start", None, id="oven_turn_on"),
        pytest.param(OVEN, SwitchService.TURN_OFF, "stop", None, id="oven_turn_off"),
    ],
)
async def test_switch_service_call(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    device: FixtureDevice,
    service: str,
    expected_command: str,
    expected_parameters: list[str] | None,
) -> None:
    """Test switch service calls send the correct commands."""
    await setup_overkiz_integration(fixture=device.fixture)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: device.entity_id},
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=device.device_url,
        command_name=expected_command,
        **({"parameters": expected_parameters} if expected_parameters else {}),
    )


async def test_zone_switch_requires_command(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test a state without its command does not create a switch."""

    def remove_heating_command(setup: Setup) -> None:
        for device in setup.devices:
            device.definition.commands = CommandDefinitions(
                [
                    command
                    for command in device.definition.commands.values()
                    if command.command_name != OverkizCommand.SET_HEATING_ON_OFF
                ]
            )

    await setup_overkiz_integration(
        fixture=ZONE_HEATING.fixture, mutate=remove_heating_command
    )

    assert hass.states.get(ZONE_HEATING.entity_id) is None
    assert hass.states.get(ZONE_COOLING.entity_id) is not None


async def test_zone_switch_refreshes_states_later(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the zone control refreshes the zone's states once, a while later."""
    await setup_overkiz_integration(fixture=ZONE_HEATING.fixture)

    for service in (SwitchService.TURN_OFF, SwitchService.TURN_ON):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ZONE_HEATING.entity_id},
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


async def test_zone_switch_refreshes_supported_states_only(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a refresh command the device does not have is left out."""

    def remove_cooling_profile_refresh(setup: Setup) -> None:
        for device in setup.devices:
            device.definition.commands = CommandDefinitions(
                [
                    command
                    for command in device.definition.commands.values()
                    if command.command_name
                    != OverkizCommand.REFRESH_ZONES_PASS_APC_COOLING_PROFILE
                ]
            )

    await setup_overkiz_integration(
        fixture=ZONE_HEATING.fixture, mutate=remove_cooling_profile_refresh
    )

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ZONE_HEATING.entity_id},
        blocking=True,
    )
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
        ],
    )


async def test_zone_switch_refresh_cancelled_on_unload(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a planned refresh is not sent after the entry is unloaded."""
    entry = await setup_overkiz_integration(fixture=ZONE_HEATING.fixture)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ZONE_HEATING.entity_id},
        blocking=True,
    )
    mock_client.execute_action_group.reset_mock()

    await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(PLANNED_REFRESH_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.execute_action_group.await_count == 0


async def test_switch_state_update(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test switch reflects state changes from the device."""
    await setup_overkiz_integration(fixture=ON_OFF.fixture)

    assert hass.states.get(ON_OFF.entity_id).state == STATE_OFF

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=ON_OFF.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_ON_OFF.value,
                        "type": 3,
                        "value": "on",
                    },
                ],
            )
        ],
    )

    assert hass.states.get(ON_OFF.entity_id).state == STATE_ON


async def test_switch_unavailability(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test switch becomes unavailable when device goes offline."""
    await setup_overkiz_integration(fixture=ON_OFF.fixture)

    state = hass.states.get(ON_OFF.entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_unavailable_event(
                device_url=ON_OFF.device_url,
            )
        ],
    )

    assert hass.states.get(ON_OFF.entity_id).state == STATE_UNAVAILABLE


async def test_oven_switch_follows_cooking(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the oven switch reflects whether the oven is cooking."""
    await setup_overkiz_integration(fixture=OVEN.fixture)

    assert hass.states.get(OVEN.entity_id).state == STATE_OFF

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=OVEN.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_STARTED_STOPPED.value,
                        "type": 3,
                        "value": "started",
                    },
                ],
            )
        ],
    )

    assert hass.states.get(OVEN.entity_id).state == STATE_ON


def _block_local_control(setup: Setup) -> None:
    """Simulate an oven that has not been switched to its Wi-Fi mode."""
    state = setup.devices[0].states[OverkizState.OGP_UNAVAILABLE_FEATURES]
    state.value = [
        {"feature": "*", "commands": ["*"], "states": ["*"], "cause": "localControl"}
    ]


async def test_oven_switch_unavailable_during_local_control(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test a blanket localControl block makes the oven switch unavailable."""
    await setup_overkiz_integration(fixture=OVEN.fixture, mutate=_block_local_control)

    assert hass.states.get(OVEN.entity_id).state == STATE_UNAVAILABLE


async def test_oven_switch_local_control_transition(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the oven switch follows localControl blocks delivered after setup."""
    await setup_overkiz_integration(fixture=OVEN.fixture)

    assert hass.states.get(OVEN.entity_id).state != STATE_UNAVAILABLE

    await async_deliver_events(
        hass, freezer, mock_client, [oven_local_control_event(OVEN.device_url)]
    )

    assert hass.states.get(OVEN.entity_id).state == STATE_UNAVAILABLE

    await async_deliver_events(
        hass, freezer, mock_client, [oven_remote_control_event(OVEN.device_url)]
    )

    assert hass.states.get(OVEN.entity_id).state != STATE_UNAVAILABLE


async def _turn_off(hass: HomeAssistant, entity_id: str) -> None:
    """Turn a switch off."""
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )


async def test_zone_refresh_once_after_switches_in_two_zones(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test switches of two zones 30 s apart send one refresh, after the last one."""
    await setup_overkiz_integration(fixture=ZONE_HEATING.fixture)

    await _turn_off(hass, ZONE_HEATING.entity_id)
    freezer.tick(PLANNED_REFRESH_DELAY / 2)
    async_fire_time_changed(hass)
    await _turn_off(hass, "switch.somfy_tahoma_switch_bedroom_heating")
    mock_client.execute_action_group.reset_mock()

    # the first switch's deadline passes without a refresh
    freezer.tick(PLANNED_REFRESH_DELAY / 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_client.execute_action_group.await_count == 0

    freezer.tick(PLANNED_REFRESH_DELAY / 2)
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


def _remove_zone_control(setup: Setup) -> None:
    """Leave the zone control out of the setup."""
    setup.devices = [
        device
        for device in setup.devices
        if device.device_url != ZONE_CONTROL_DEVICE_URL
    ]


def _remove_zone_refresh_commands(setup: Setup) -> None:
    """Remove the zone control's zone refresh commands from the setup."""
    for device in setup.devices:
        device.definition.commands = CommandDefinitions(
            [
                command
                for command in device.definition.commands.values()
                if not command.command_name.startswith("refreshZones")
            ]
        )


@pytest.mark.parametrize(
    "mutate",
    [_remove_zone_control, _remove_zone_refresh_commands],
    ids=["no_zone_control", "no_refresh_commands"],
)
async def test_zone_refresh_skipped(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    mutate: Callable[[Setup], None],
) -> None:
    """Test nothing is sent without a zone control or its refresh commands."""
    await setup_overkiz_integration(fixture=ZONE_HEATING.fixture, mutate=mutate)

    await _turn_off(hass, ZONE_HEATING.entity_id)
    mock_client.execute_action_group.reset_mock()

    freezer.tick(PLANNED_REFRESH_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.execute_action_group.await_count == 0


async def test_zone_refresh_failure_is_logged(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failing refresh is only logged."""
    await setup_overkiz_integration(fixture=ZONE_HEATING.fixture)

    await _turn_off(hass, ZONE_HEATING.entity_id)
    mock_client.execute_action_group.side_effect = OverkizError("Server busy")

    with caplog.at_level("DEBUG", logger="homeassistant.components.overkiz"):
        freezer.tick(PLANNED_REFRESH_DELAY)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert "Planned refresh of io://1234-5678-4411/1234567#1 failed" in caplog.text


async def test_zone_refresh_skipped_when_zone_control_removed(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a planned refresh is dropped when its device is removed meanwhile."""
    await setup_overkiz_integration(fixture=ZONE_HEATING.fixture)

    await _turn_off(hass, ZONE_HEATING.entity_id)
    await async_deliver_events(
        hass, freezer, mock_client, [device_removed_event(ZONE_CONTROL_DEVICE_URL)]
    )
    mock_client.execute_action_group.reset_mock()

    freezer.tick(PLANNED_REFRESH_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.execute_action_group.await_count == 0
