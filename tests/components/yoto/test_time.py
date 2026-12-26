"""Tests for the Yoto time platform."""

import asyncio
from dataclasses import replace
from datetime import time
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from yoto_api import Alarm, YotoError

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.time import (
    DOMAIN as TIME_DOMAIN,
    TimeService,
    TimeServiceArgument,
)
from homeassistant.components.yoto.const import DOMAIN, SCAN_INTERVAL
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import PLAYER_ID

pytestmark = pytest.mark.usefixtures("setup_credentials")

DAY_MODE_START_ENTITY_ID = "time.nursery_yoto_day_mode_start"
NIGHT_MODE_START_ENTITY_ID = "time.nursery_yoto_night_mode_start"
ALARM_1_SWITCH_ENTITY_ID = "switch.nursery_yoto_alarm_1"
ALARM_2_SWITCH_ENTITY_ID = "switch.nursery_yoto_alarm_2"
ALARM_1_TIME_ENTITY_ID = "time.nursery_yoto_alarm_1_time"
ALARM_2_TIME_ENTITY_ID = "time.nursery_yoto_alarm_2_time"
ALARM_3_TIME_ENTITY_ID = "time.nursery_yoto_alarm_3_time"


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

    state = hass.states.get(DAY_MODE_START_ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    alarm_state = hass.states.get(ALARM_1_TIME_ENTITY_ID)
    assert alarm_state is not None
    assert alarm_state.state != STATE_UNAVAILABLE


async def test_alarm_time_unavailable_when_time_missing(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Alarms with an unparsed time report unavailable on the time platform."""
    player = mock_yoto_client.players[PLAYER_ID]
    player.info.config.alarms[1].time = None

    await _setup(hass, mock_config_entry)

    state_1 = hass.states.get(ALARM_1_TIME_ENTITY_ID)
    assert state_1 is not None
    assert state_1.state == STATE_UNAVAILABLE
    state_2 = hass.states.get(ALARM_2_TIME_ENTITY_ID)
    assert state_2 is not None
    assert state_2.state == "07:30:00"


@pytest.mark.parametrize(
    ("entity_id", "expected_fields"),
    [
        pytest.param(
            DAY_MODE_START_ENTITY_ID,
            {"day_time": time(8, 30)},
            id="day-mode-start",
        ),
        pytest.param(
            NIGHT_MODE_START_ENTITY_ID,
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
                TargetKey.ENTITY_ID: DAY_MODE_START_ENTITY_ID,
                TimeServiceArgument.TIME: time(7, 0),
            },
            blocking=True,
        )


async def test_alarm_set_value(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Setting an alarm time refreshes config first and preserves sibling alarms."""
    await _setup(hass, mock_config_entry)
    original_alarms = list(mock_yoto_client.players[PLAYER_ID].info.config.alarms)

    call_order: list[str] = []
    original_set_alarms = mock_yoto_client.set_alarms.side_effect

    async def _track_refresh(device_id: str) -> None:
        call_order.append("update_player_info")

    async def _track_set_alarms(device_id: str, alarms: list[Alarm]) -> None:
        call_order.append("set_alarms")
        await original_set_alarms(device_id, alarms)

    mock_yoto_client.update_player_info.side_effect = _track_refresh
    mock_yoto_client.set_alarms.side_effect = _track_set_alarms

    await hass.services.async_call(
        TIME_DOMAIN,
        TimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ALARM_1_TIME_ENTITY_ID,
            TimeServiceArgument.TIME: time(6, 45),
        },
        blocking=True,
    )

    assert call_order == ["update_player_info", "set_alarms"]
    mock_yoto_client.update_player_info.assert_awaited_once_with(PLAYER_ID)
    mock_yoto_client.set_alarms.assert_awaited_once_with(
        PLAYER_ID,
        [original_alarms[0], replace(original_alarms[1], time=time(6, 45))],
    )
    assert (updated_state := hass.states.get(ALARM_1_TIME_ENTITY_ID)) is not None
    assert updated_state.state == "06:45:00"


async def test_alarm_set_value_failure(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A failed alarm time write raises a translated Home Assistant error."""
    await _setup(hass, mock_config_entry)
    mock_yoto_client.set_alarms.side_effect = YotoError("API timeout")

    with pytest.raises(
        HomeAssistantError, match="Failed to update Yoto player settings"
    ):
        await hass.services.async_call(
            TIME_DOMAIN,
            TimeService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: ALARM_1_TIME_ENTITY_ID,
                TimeServiceArgument.TIME: time(6, 45),
            },
            blocking=True,
        )


async def test_dynamic_alarm_time_added_and_removed(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Alarm time entities are added and cleaned up dynamically on refresh."""
    await _setup(hass, mock_config_entry)

    assert hass.states.get(ALARM_1_TIME_ENTITY_ID) is not None
    assert hass.states.get(ALARM_2_TIME_ENTITY_ID) is not None
    assert hass.states.get(ALARM_3_TIME_ENTITY_ID) is None

    player = mock_yoto_client.players[PLAYER_ID]
    player.info.config.alarms.append(
        Alarm(
            days_enabled="1111111",
            time=time(8, 15),
            sound_id="card-alarm-3",
            volume=6,
            enabled=True,
        )
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state_3 = hass.states.get(ALARM_3_TIME_ENTITY_ID)
    assert state_3 is not None
    assert state_3.state == "08:15:00"

    del player.info.config.alarms[1:]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ALARM_1_TIME_ENTITY_ID) is not None
    assert hass.states.get(ALARM_2_TIME_ENTITY_ID) is None
    assert hass.states.get(ALARM_3_TIME_ENTITY_ID) is None
    assert (
        entity_registry.async_get_entity_id(
            TIME_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_2_time"
        )
        is None
    )


@pytest.mark.usefixtures("mock_yoto_client")
async def test_stale_alarm_time_removed_on_startup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Orphaned alarm time entities from prior runs are cleaned up on startup."""
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        TIME_DOMAIN,
        DOMAIN,
        f"{PLAYER_ID}_alarm_3_time",
        config_entry=mock_config_entry,
    )

    with patch("homeassistant.components.yoto.PLATFORMS", [Platform.TIME]):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            TIME_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_1_time"
        )
        is not None
    )
    assert (
        entity_registry.async_get_entity_id(
            TIME_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_3_time"
        )
        is None
    )


async def test_cross_platform_alarm_writes_serialized(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Concurrent switch and time writes on the same player do not clobber each other."""
    with patch(
        "homeassistant.components.yoto.PLATFORMS", [Platform.SWITCH, Platform.TIME]
    ):
        await setup_integration(hass, mock_config_entry)

    toggle_started = asyncio.Event()
    release_toggle = asyncio.Event()
    original_set_alarms = mock_yoto_client.set_alarms.side_effect
    first_call = True

    async def _slow_first_set_alarms(device_id: str, alarms: list[Alarm]) -> None:
        nonlocal first_call
        if first_call:
            first_call = False
            toggle_started.set()
            await release_toggle.wait()
        await original_set_alarms(device_id, alarms)

    mock_yoto_client.set_alarms.side_effect = _slow_first_set_alarms

    switch_task = hass.async_create_task(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ALARM_1_SWITCH_ENTITY_ID},
            blocking=True,
        )
    )
    await toggle_started.wait()

    time_task = hass.async_create_task(
        hass.services.async_call(
            TIME_DOMAIN,
            TimeService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: ALARM_1_TIME_ENTITY_ID,
                TimeServiceArgument.TIME: time(6, 45),
            },
            blocking=True,
        )
    )
    await asyncio.sleep(0)
    assert mock_yoto_client.set_alarms.await_count == 1
    assert mock_yoto_client.update_player_info.await_count == 1

    release_toggle.set()
    await asyncio.gather(switch_task, time_task)

    alarm_1 = mock_yoto_client.players[PLAYER_ID].info.config.alarms[1]
    assert alarm_1.enabled is True
    assert alarm_1.time == time(6, 45)
    assert (switch_state := hass.states.get(ALARM_1_SWITCH_ENTITY_ID)) is not None
    assert switch_state.state == STATE_ON
    assert (time_state := hass.states.get(ALARM_1_TIME_ENTITY_ID)) is not None
    assert time_state.state == "06:45:00"


@pytest.mark.parametrize(
    (
        "initial_alarms",
        "edited_time_entity",
        "edited_switch_entity",
        "step_1_time",
        "step_2_time",
        "step_1_expected_times",
        "step_2_expected_times",
        "expected_switches_after_toggle",
    ),
    [
        pytest.param(
            [
                Alarm(
                    days_enabled="0001110",
                    time=time(6, 35),
                    sound_id="card-alarm-1",
                    volume=8,
                    enabled=False,
                ),
                Alarm(
                    days_enabled="1111100",
                    time=time(6, 35),
                    sound_id="card-alarm-2",
                    volume=11,
                    enabled=True,
                ),
            ],
            ALARM_1_TIME_ENTITY_ID,
            ALARM_1_SWITCH_ENTITY_ID,
            time(7, 35),
            time(7, 0),
            ("07:35:00", "06:35:00"),
            ("07:00:00", "06:35:00"),
            (STATE_ON, STATE_ON),
            id="move-alarm-1-later",
        ),
        pytest.param(
            [
                Alarm(
                    days_enabled="0001110",
                    time=time(6, 30),
                    sound_id="card-alarm-1",
                    volume=8,
                    enabled=True,
                ),
                Alarm(
                    days_enabled="1111100",
                    time=time(7, 0),
                    sound_id="card-alarm-2",
                    volume=11,
                    enabled=False,
                ),
            ],
            ALARM_2_TIME_ENTITY_ID,
            ALARM_2_SWITCH_ENTITY_ID,
            time(6, 0),
            time(6, 15),
            ("06:30:00", "06:00:00"),
            ("06:30:00", "06:15:00"),
            (STATE_ON, STATE_ON),
            id="move-alarm-2-earlier",
        ),
    ],
)
async def test_alarm_slots_preserved_across_server_reorder(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    initial_alarms: list[Alarm],
    edited_time_entity: str,
    edited_switch_entity: str,
    step_1_time: time,
    step_2_time: time,
    step_1_expected_times: tuple[str, str],
    step_2_expected_times: tuple[str, str],
    expected_switches_after_toggle: tuple[str, str],
) -> None:
    """Multi-step edits and subsequent polls preserve HA slots when server re-sorts."""
    player = mock_yoto_client.players[PLAYER_ID]
    player.info.config.alarms = [replace(alarm) for alarm in initial_alarms]

    with patch(
        "homeassistant.components.yoto.PLATFORMS", [Platform.SWITCH, Platform.TIME]
    ):
        await setup_integration(hass, mock_config_entry)

    def _sort_alarms(device_id: str = PLAYER_ID) -> None:
        mock_yoto_client.players[device_id].info.config.alarms.sort(
            key=lambda a: (a.time or time.min, a.days_enabled or "")
        )

    mock_yoto_client.update_player_info.side_effect = _sort_alarms
    mock_yoto_client.refresh.side_effect = _sort_alarms

    await hass.services.async_call(
        TIME_DOMAIN,
        TimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: edited_time_entity,
            TimeServiceArgument.TIME: step_1_time,
        },
        blocking=True,
    )

    assert (state := hass.states.get(ALARM_1_TIME_ENTITY_ID)) is not None
    assert state.state == step_1_expected_times[0]
    assert (state := hass.states.get(ALARM_2_TIME_ENTITY_ID)) is not None
    assert state.state == step_1_expected_times[1]

    await hass.services.async_call(
        TIME_DOMAIN,
        TimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: edited_time_entity,
            TimeServiceArgument.TIME: step_2_time,
        },
        blocking=True,
    )

    # Confirm the server actually swapped the raw alarm order while HA kept slots stable.
    assert [
        alarm.time.isoformat()
        for alarm in player.info.config.alarms
        if alarm.time is not None
    ] == [step_2_expected_times[1], step_2_expected_times[0]]
    assert (state := hass.states.get(ALARM_1_TIME_ENTITY_ID)) is not None
    assert state.state == step_2_expected_times[0]
    assert (state := hass.states.get(ALARM_2_TIME_ENTITY_ID)) is not None
    assert state.state == step_2_expected_times[1]

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TOGGLE,
        {TargetKey.ENTITY_ID: edited_switch_entity},
        blocking=True,
    )

    assert (switch_1 := hass.states.get(ALARM_1_SWITCH_ENTITY_ID)) is not None
    assert switch_1.state == expected_switches_after_toggle[0]
    assert (switch_2 := hass.states.get(ALARM_2_SWITCH_ENTITY_ID)) is not None
    assert switch_2.state == expected_switches_after_toggle[1]

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(ALARM_1_TIME_ENTITY_ID)) is not None
    assert state.state == step_2_expected_times[0]
    assert (state := hass.states.get(ALARM_2_TIME_ENTITY_ID)) is not None
    assert state.state == step_2_expected_times[1]
    assert (switch_1 := hass.states.get(ALARM_1_SWITCH_ENTITY_ID)) is not None
    assert switch_1.state == expected_switches_after_toggle[0]
    assert (switch_2 := hass.states.get(ALARM_2_SWITCH_ENTITY_ID)) is not None
    assert switch_2.state == expected_switches_after_toggle[1]
