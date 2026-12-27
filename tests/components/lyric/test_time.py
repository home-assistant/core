"""Tests for the Honeywell Lyric time platform."""

from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import ANY, MagicMock, patch

from aiolyric.exceptions import LyricException
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.time import (
    DOMAIN as TIME_DOMAIN,
    TimeService,
    TimeServiceArgument,
)
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

ENTITY_ID = "time.hallway_thermostat_hold_until"
LCC_MAC_ID = "AABBCC000011"


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Only set up the time platform."""
    with patch("homeassistant.components.lyric.PLATFORMS", [Platform.TIME]):
        yield


@pytest.fixture
async def mock_lyric(
    hass: HomeAssistant,
    setup_credentials: None,
    mock_config_entry: MockConfigEntry,
    mock_lyric_thermostats: MagicMock,
) -> MagicMock:
    """Set up the integration and return the mocked Lyric client."""
    await setup_integration(hass, mock_config_entry)
    return mock_lyric_thermostats


def set_changeable_values(lyric: MagicMock, **values: Any) -> None:
    """Change the LCC thermostat's changeable values in the mocked API data."""
    device = lyric.locations[0].devices_dict[LCC_MAC_ID]
    device.attributes["changeableValues"].update(values)


async def async_set_hold_until(hass: HomeAssistant, time: str) -> None:
    """Set the hold until time."""
    await hass.services.async_call(
        TIME_DOMAIN,
        TimeService.SET_VALUE,
        {TargetKey.ENTITY_ID: ENTITY_ID, TimeServiceArgument.TIME: time},
        blocking=True,
    )


@pytest.mark.usefixtures("mock_lyric")
async def test_time(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test only thermostats that support holds get a time entity."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("values", "state"),
    [
        pytest.param(
            {
                "thermostatSetpointStatus": "HoldUntil",
                "holdUntil": "19:30:00",
                "nextPeriodTime": "18:15:00",
            },
            "19:30:00",
            id="hold_until",
        ),
        pytest.param(
            {"thermostatSetpointStatus": "HoldUntil", "nextPeriodTime": "18:15:00"},
            "18:15:00",
            id="only_next_period_time",
        ),
        pytest.param(
            {
                "thermostatSetpointStatus": "HoldUntil",
                "holdUntil": 73,
                "nextPeriodTime": "18:15:00",
            },
            "18:15:00",
            id="hold_until_not_a_time",
        ),
        pytest.param(
            {
                "thermostatSetpointStatus": "TemporaryHold",
                "holdUntil": "19:30:00",
                "nextPeriodTime": "18:15:00",
            },
            STATE_UNKNOWN,
            id="other_status",
        ),
    ],
)
async def test_value(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    freezer: FrozenDateTimeFactory,
    values: dict[str, Any],
    state: str,
) -> None:
    """Test the time is only shown while holding until a time."""
    set_changeable_values(mock_lyric, **values)
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ENTITY_ID).state == state


async def test_set_value(hass: HomeAssistant, mock_lyric: MagicMock) -> None:
    """Test setting a time starts a hold and shows the new time straight away."""
    device = mock_lyric.locations[0].devices_dict[LCC_MAC_ID]
    device.attributes["allowedTimeIncrements"] = 10

    async def update_thermostat(*args: Any, **kwargs: Any) -> None:
        # The API reports the new time in holdUntil before nextPeriodTime
        set_changeable_values(
            mock_lyric,
            thermostatSetpointStatus=kwargs["thermostat_setpoint_status"],
            holdUntil=kwargs["next_period_time"],
            nextPeriodTime="18:00:00",
        )

    mock_lyric.update_thermostat.side_effect = update_thermostat

    await async_set_hold_until(hass, "18:30:00")

    mock_lyric.update_thermostat.assert_awaited_once_with(
        ANY,
        ANY,
        thermostat_setpoint_status="HoldUntil",
        next_period_time="18:30:00",
    )
    assert hass.states.get(ENTITY_ID).state == "18:30:00"


@pytest.mark.parametrize(
    ("increments", "time", "step"),
    [
        pytest.param(10, "18:35:00", "10", id="10_minute_device"),
        pytest.param(15, "18:40:00", "15", id="15_minute_device"),
        pytest.param(None, "18:40:00", "15", id="step_not_reported"),
        pytest.param(10, "18:30:01", "10", id="seconds"),
    ],
)
async def test_set_value_off_step(
    hass: HomeAssistant,
    mock_lyric: MagicMock,
    increments: int | None,
    time: str,
    step: str,
) -> None:
    """Test a time between the thermostat's steps is refused."""
    device = mock_lyric.locations[0].devices_dict[LCC_MAC_ID]
    device.attributes["allowedTimeIncrements"] = increments

    with pytest.raises(ServiceValidationError) as err:
        await async_set_hold_until(hass, time)

    assert err.value.translation_key == "hold_until_invalid_time"
    assert err.value.translation_placeholders == {"step": step}
    mock_lyric.update_thermostat.assert_not_awaited()


async def test_set_value_error(hass: HomeAssistant, mock_lyric: MagicMock) -> None:
    """Test API errors are raised as translated errors and data is still refreshed."""
    mock_lyric.update_thermostat.side_effect = LyricException("error")
    mock_lyric.get_locations.reset_mock()

    with pytest.raises(HomeAssistantError) as err:
        await async_set_hold_until(hass, "18:30:00")

    assert err.value.translation_key == "failed_to_set_hold_time"
    mock_lyric.get_locations.assert_awaited_once()
