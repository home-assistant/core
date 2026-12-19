"""Tests for the Yoto time platform."""

from dataclasses import replace
from datetime import time
from unittest.mock import MagicMock, call, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from yoto_api import Alarm, YotoError

from homeassistant.components.time import (
    DOMAIN as TIME_DOMAIN,
    TimeService,
    TimeServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import PLAYER_ID

pytestmark = pytest.mark.usefixtures("setup_credentials")


async def _setup(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    """Set up the integration with only the time platform."""
    with patch("homeassistant.components.yoto.PLATFORMS", [Platform.TIME]):
        await setup_integration(hass, mock_config_entry)


@pytest.mark.usefixtures("mock_yoto_client")
async def test_all_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot every Yoto time entity."""
    await _setup(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_available_when_offline(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Config is written over REST, so entities stay available when offline."""
    player = next(iter(mock_yoto_client.players.values()))
    player.is_online = False

    await _setup(hass, mock_config_entry)

    state = hass.states.get("time.nursery_yoto_day_mode_start")
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("entity_id", "expected_fields"),
    [
        pytest.param(
            "time.nursery_yoto_day_mode_start",
            {"day_time": time(8, 30)},
            id="day-mode-start",
        ),
        pytest.param(
            "time.nursery_yoto_night_mode_start",
            {"night_time": time(8, 30)},
            id="night-mode-start",
        ),
    ],
)
async def test_set_value(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    expected_fields: dict[str, time],
) -> None:
    """Setting a time writes the matching player config field."""
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        TIME_DOMAIN,
        TimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: entity_id,
            TimeServiceArgument.TIME: time(8, 30),
        },
        blocking=True,
    )

    mock_yoto_client.set_player_config.assert_awaited_once_with(
        PLAYER_ID, **expected_fields
    )
    mock_yoto_client.update_player_info.assert_awaited_once_with(PLAYER_ID)


async def test_set_value_failure(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A failed config write raises a Home Assistant error."""
    await _setup(hass, mock_config_entry)
    mock_yoto_client.set_player_config.side_effect = YotoError("MQTT timeout")

    with pytest.raises(
        HomeAssistantError, match="Failed to update Yoto player settings"
    ):
        await hass.services.async_call(
            TIME_DOMAIN,
            TimeService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: "time.nursery_yoto_day_mode_start",
                TimeServiceArgument.TIME: time(7, 0),
            },
            blocking=True,
        )


async def test_set_alarm_time(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Setting an alarm time rewrites the full list with only that alarm changed."""
    await _setup(hass, mock_config_entry)
    alarms = mock_yoto_client.players[PLAYER_ID].info.config.alarms

    await hass.services.async_call(
        TIME_DOMAIN,
        TimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: "time.nursery_yoto_alarm_1_time",
            TimeServiceArgument.TIME: time(6, 0),
        },
        blocking=True,
    )

    # Fetched before the write to keep app-side changes, and after it to
    # pick up the order Yoto stored.
    assert mock_yoto_client.update_player_info.await_args_list == [call(PLAYER_ID)] * 2
    mock_yoto_client.set_alarms.assert_awaited_once_with(
        PLAYER_ID, [replace(alarms[0], time=time(6, 0)), alarms[1]]
    )


async def test_alarm_order_read_back_after_write(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Alarm entities show the order Yoto stored, not the order HA wrote."""
    await _setup(hass, mock_config_entry)
    config = mock_yoto_client.players[PLAYER_ID].info.config
    stored = list(config.alarms)

    async def _write(player_id: str, alarms: list[Alarm]) -> None:
        stored[:] = sorted(alarms, key=lambda alarm: alarm.time)

    async def _fetch(player_id: str) -> None:
        config.alarms = list(stored)

    mock_yoto_client.set_alarms.side_effect = _write
    mock_yoto_client.update_player_info.side_effect = _fetch

    await hass.services.async_call(
        TIME_DOMAIN,
        TimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: "time.nursery_yoto_alarm_2_time",
            TimeServiceArgument.TIME: time(6, 0),
        },
        blocking=True,
    )

    # Moving alarm 2 before alarm 1 swaps their slots.
    assert hass.states.get("time.nursery_yoto_alarm_1_time").state == "06:00:00"
    assert hass.states.get("time.nursery_yoto_alarm_2_time").state == "06:45:00"
