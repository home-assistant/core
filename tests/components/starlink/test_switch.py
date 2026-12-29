"""Tests Starlink switches."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from starlink_grpc import GrpcError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.json import JsonArrayType

from . import STATUS_DATA_FIXTURE, setup_integration

ENTITY_ID = "switch.starlink_use_starlink_positioning_exclusively"
SET_GPS_CONFIG_TARGET = "homeassistant.components.starlink.coordinator.set_gps_config"


def _status_with_gps_enabled(gps_enabled: bool | None) -> JsonArrayType:
    """Return status data with the given GPS state."""
    status_data = deepcopy(STATUS_DATA_FIXTURE)
    status_data[0]["gps_enabled"] = gps_enabled
    return status_data


def _status_without_gps_enabled() -> JsonArrayType:
    """Return status data where the dish omits the GPS state."""
    status_data = deepcopy(STATUS_DATA_FIXTURE)
    del status_data[0]["gps_enabled"]
    return status_data


@pytest.mark.parametrize(
    ("status_data", "expected_state"),
    [
        pytest.param(_status_with_gps_enabled(True), STATE_OFF, id="gps_enabled"),
        pytest.param(_status_with_gps_enabled(False), STATE_ON, id="gps_disabled"),
        pytest.param(_status_with_gps_enabled(None), STATE_UNKNOWN, id="gps_unknown"),
    ],
    indirect=["status_data"],
)
@pytest.mark.usefixtures("init_integration")
async def test_starlink_positioning_exclusive_state(
    hass: HomeAssistant, expected_state: str
) -> None:
    """Test the switch is on when the dish does not use GPS."""
    assert hass.states.get(ENTITY_ID).state == expected_state


@pytest.mark.parametrize(
    "status_data",
    [pytest.param(_status_without_gps_enabled(), id="gps_not_reported")],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_starlink_positioning_exclusive_not_reported(hass: HomeAssistant) -> None:
    """Test the switch is unknown when the dish omits the GPS state."""
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("service", "gps_enabled"),
    [
        (SwitchService.TURN_ON, False),
        (SwitchService.TURN_OFF, True),
    ],
)
async def test_starlink_positioning_exclusive_set(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    service: str,
    gps_enabled: bool,
) -> None:
    """Test turning the switch on disables GPS and turning it off enables it."""
    with patch(SET_GPS_CONFIG_TARGET) as mock_set_gps_config:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    mock_set_gps_config.assert_called_once_with(
        gps_enabled, init_integration.runtime_data.channel_context
    )


@pytest.mark.usefixtures("init_integration")
async def test_starlink_positioning_exclusive_error(hass: HomeAssistant) -> None:
    """Test a communication error is raised as HomeAssistantError."""
    with (
        patch(SET_GPS_CONFIG_TARGET, side_effect=GrpcError("error")),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


STOWED_ENTITY_ID = "switch.starlink_stowed"
SLEEP_SCHEDULE_ENTITY_ID = "switch.starlink_sleep_schedule"
SET_STOW_STATE_TARGET = "homeassistant.components.starlink.coordinator.set_stow_state"
SET_SLEEP_CONFIG_TARGET = (
    "homeassistant.components.starlink.coordinator.set_sleep_config"
)


@pytest.mark.parametrize(
    ("service", "unstow"),
    [
        pytest.param(SwitchService.TURN_ON, False, id="turn_on"),
        pytest.param(SwitchService.TURN_OFF, True, id="turn_off"),
    ],
)
async def test_stowed_set(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    service: SwitchService,
    unstow: bool,
) -> None:
    """Test the stowed switch stows and unstows the dish."""
    with patch(SET_STOW_STATE_TARGET) as mock_set_stow_state:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: STOWED_ENTITY_ID},
            blocking=True,
        )

    mock_set_stow_state.assert_called_once_with(
        unstow, init_integration.runtime_data.channel_context
    )


@pytest.mark.parametrize(
    ("service", "enabled"),
    [
        pytest.param(SwitchService.TURN_ON, True, id="turn_on"),
        pytest.param(SwitchService.TURN_OFF, False, id="turn_off"),
    ],
)
async def test_sleep_schedule_set(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    service: SwitchService,
    enabled: bool,
) -> None:
    """Test the sleep schedule switch keeps the schedule and sets enabled."""
    with patch(SET_SLEEP_CONFIG_TARGET) as mock_set_sleep_config:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: SLEEP_SCHEDULE_ENTITY_ID},
            blocking=True,
        )

    # sleep_data_success.json is [start 0, duration 1, disabled].
    mock_set_sleep_config.assert_called_once_with(
        0, 1, enabled, init_integration.runtime_data.channel_context
    )


@pytest.mark.parametrize(
    ("entity_id", "target"),
    [
        pytest.param(STOWED_ENTITY_ID, SET_STOW_STATE_TARGET, id="stowed"),
        pytest.param(
            SLEEP_SCHEDULE_ENTITY_ID, SET_SLEEP_CONFIG_TARGET, id="sleep_schedule"
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_switch_error(hass: HomeAssistant, entity_id: str, target: str) -> None:
    """Test a communication error is raised as HomeAssistantError."""
    with (
        patch(target, side_effect=GrpcError("error")),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


async def test_all_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all switch entities."""
    with patch("homeassistant.components.starlink.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
