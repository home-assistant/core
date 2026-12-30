"""Tests for the Yoto switch platform."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, time
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from yoto_api import (
    Alarm,
    AuthenticationError,
    Device,
    PlayerConfig,
    PlayerInfo,
    YotoAPIError,
    YotoError,
    YotoPlayer,
)

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.yoto.const import DOMAIN, SCAN_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import PLAYER_ID

pytestmark = pytest.mark.usefixtures("setup_credentials")

BLUETOOTH_ENTITY_ID = "switch.nursery_yoto_bluetooth_pairing"
MAX_HEADPHONE_VOLUME_ENTITY_ID = "switch.nursery_yoto_maximum_headphone_volume"
DAY_AUTO_BRIGHTNESS_ENTITY_ID = "switch.nursery_yoto_day_mode_automatic_brightness"
NIGHT_AUTO_BRIGHTNESS_ENTITY_ID = "switch.nursery_yoto_night_mode_automatic_brightness"
ALARM_1_ENTITY_ID = "switch.nursery_yoto_alarm_1"
ALARM_2_ENTITY_ID = "switch.nursery_yoto_alarm_2"
ALARM_3_ENTITY_ID = "switch.nursery_yoto_alarm_3"


async def _setup(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    """Set up the integration with only the switch platform."""
    with patch("homeassistant.components.yoto.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, mock_config_entry)


@pytest.mark.usefixtures("mock_yoto_client")
async def test_all_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot every Yoto switch entity."""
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

    state = hass.states.get(BLUETOOTH_ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    alarm_state = hass.states.get(ALARM_1_ENTITY_ID)
    assert alarm_state is not None
    assert alarm_state.state != STATE_UNAVAILABLE


async def test_alarm_unavailable_when_time_missing(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Alarms with an unparsed time report unavailable to prevent corrupting writes."""
    player = mock_yoto_client.players[PLAYER_ID]
    player.info.config.alarms[1].time = None

    await _setup(hass, mock_config_entry)

    state_1 = hass.states.get(ALARM_1_ENTITY_ID)
    assert state_1 is not None
    assert state_1.state == STATE_UNAVAILABLE
    state_2 = hass.states.get(ALARM_2_ENTITY_ID)
    assert state_2 is not None
    assert state_2.state != STATE_UNAVAILABLE


async def test_auto_brightness_requires_light_sensor(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Auto-brightness switches only exist on devices with a light sensor."""
    player = next(iter(mock_yoto_client.players.values()))
    player.device = replace(player.device, device_family="v2")

    await _setup(hass, mock_config_entry)

    assert hass.states.get(BLUETOOTH_ENTITY_ID) is not None
    assert hass.states.get(DAY_AUTO_BRIGHTNESS_ENTITY_ID) is None
    assert hass.states.get(NIGHT_AUTO_BRIGHTNESS_ENTITY_ID) is None


@pytest.mark.parametrize(
    ("entity_id", "expected_fields"),
    [
        pytest.param(
            BLUETOOTH_ENTITY_ID,
            {"bluetooth_enabled": True},
            id="bluetooth-pairing",
        ),
        pytest.param(
            MAX_HEADPHONE_VOLUME_ENTITY_ID,
            {"headphones_volume_limited": True},
            id="max-headphone-volume",
        ),
        pytest.param(
            DAY_AUTO_BRIGHTNESS_ENTITY_ID,
            {"day_display_brightness_auto": True},
            id="day-auto-brightness",
        ),
        pytest.param(
            NIGHT_AUTO_BRIGHTNESS_ENTITY_ID,
            {"night_display_brightness_auto": True},
            id="night-auto-brightness",
        ),
    ],
)
async def test_turn_on(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    expected_fields: dict[str, bool],
) -> None:
    """Turning a switch on writes the matching player config field."""
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_yoto_client.set_player_config.assert_awaited_once_with(
        PLAYER_ID, **expected_fields
    )
    mock_yoto_client.update_player_info.assert_awaited_once_with(PLAYER_ID)


@pytest.mark.parametrize(
    ("entity_id", "expected_fields"),
    [
        pytest.param(
            BLUETOOTH_ENTITY_ID,
            {"bluetooth_enabled": False},
            id="bluetooth-pairing",
        ),
        pytest.param(
            MAX_HEADPHONE_VOLUME_ENTITY_ID,
            {"headphones_volume_limited": False},
            id="max-headphone-volume",
        ),
        pytest.param(
            DAY_AUTO_BRIGHTNESS_ENTITY_ID,
            {"day_display_brightness_auto": False},
            id="day-auto-brightness",
        ),
        pytest.param(
            NIGHT_AUTO_BRIGHTNESS_ENTITY_ID,
            {"night_display_brightness_auto": False},
            id="night-auto-brightness",
        ),
    ],
)
async def test_turn_off(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    expected_fields: dict[str, bool],
) -> None:
    """Turning a switch off writes the matching player config field."""
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_yoto_client.set_player_config.assert_awaited_once_with(
        PLAYER_ID, **expected_fields
    )
    mock_yoto_client.update_player_info.assert_awaited_once_with(PLAYER_ID)


async def test_turn_on_failure(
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
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: BLUETOOTH_ENTITY_ID},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("service", "entity_id", "index", "expected_enabled", "expected_state"),
    [
        pytest.param(
            SwitchService.TURN_ON,
            ALARM_1_ENTITY_ID,
            1,
            True,
            STATE_ON,
            id="turn-on-alarm",
        ),
        pytest.param(
            SwitchService.TURN_OFF,
            ALARM_2_ENTITY_ID,
            0,
            False,
            STATE_OFF,
            id="turn-off-alarm",
        ),
        pytest.param(
            SwitchService.TOGGLE,
            ALARM_2_ENTITY_ID,
            0,
            False,
            STATE_OFF,
            id="toggle-on-to-off",
        ),
        pytest.param(
            SwitchService.TOGGLE,
            ALARM_1_ENTITY_ID,
            1,
            True,
            STATE_ON,
            id="toggle-off-to-on",
        ),
    ],
)
async def test_alarm_turn_on_off(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: SwitchService,
    entity_id: str,
    index: int,
    expected_enabled: bool,
    expected_state: str,
) -> None:
    """Toggling an alarm switch refreshes config first, then writes via set_alarms."""
    await _setup(hass, mock_config_entry)
    expected_alarms = list(mock_yoto_client.players[PLAYER_ID].info.config.alarms)
    expected_alarms[index] = replace(expected_alarms[index], enabled=expected_enabled)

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
        SWITCH_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert call_order == ["update_player_info", "set_alarms"]
    mock_yoto_client.update_player_info.assert_awaited_once_with(PLAYER_ID)
    mock_yoto_client.set_alarms.assert_awaited_once_with(PLAYER_ID, expected_alarms)
    mock_yoto_client.set_alarm_enabled.assert_not_awaited()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("remove_target"),
    [
        pytest.param("player", id="player-removed"),
        pytest.param("alarms", id="alarms-cleared"),
    ],
)
async def test_alarm_toggle_missing_index(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    remove_target: str,
) -> None:
    """Toggling an alarm removed while queued raises alarm_not_found."""
    await _setup(hass, mock_config_entry)
    first_call_started = asyncio.Event()
    release_first_call = asyncio.Event()

    async def _slow_set_config(*args: object, **kwargs: object) -> None:
        first_call_started.set()
        await release_first_call.wait()

    mock_yoto_client.set_player_config.side_effect = _slow_set_config

    first_task = hass.async_create_task(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: BLUETOOTH_ENTITY_ID},
            blocking=True,
        )
    )
    await first_call_started.wait()

    second_task = hass.async_create_task(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TOGGLE,
            {TargetKey.ENTITY_ID: ALARM_1_ENTITY_ID},
            blocking=True,
        )
    )
    await asyncio.sleep(0)
    targets = {
        "player": mock_yoto_client.players,
        "alarms": mock_yoto_client.players[PLAYER_ID].info.config.alarms,
    }
    targets[remove_target].clear()
    release_first_call.set()
    await first_task

    with pytest.raises(
        HomeAssistantError,
        match="This alarm was modified or removed in the Yoto app",
    ):
        await second_task


@pytest.mark.parametrize(
    ("failing_method", "expected_set_alarms_calls"),
    [
        pytest.param("update_player_info", 0, id="refresh-error"),
        pytest.param("set_alarms", 1, id="write-error"),
    ],
)
async def test_alarm_turn_on_failure(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    failing_method: str,
    expected_set_alarms_calls: int,
) -> None:
    """A YotoError during pre-write refresh or set_alarms raises config_update_failed."""
    await _setup(hass, mock_config_entry)
    getattr(mock_yoto_client, failing_method).side_effect = YotoError("API timeout")

    with pytest.raises(
        HomeAssistantError, match="Failed to update Yoto player settings"
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ALARM_2_ENTITY_ID},
            blocking=True,
        )

    assert mock_yoto_client.set_alarms.await_count == expected_set_alarms_calls


@pytest.mark.parametrize(
    ("failing_method", "expected_set_alarms_calls"),
    [
        pytest.param("update_player_info", 0, id="refresh-auth-error"),
        pytest.param("set_alarms", 1, id="write-auth-error"),
    ],
)
async def test_alarm_auth_error_triggers_reauth(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    failing_method: str,
    expected_set_alarms_calls: int,
) -> None:
    """An AuthenticationError on alarm refresh or write starts reauth."""
    await _setup(hass, mock_config_entry)
    getattr(mock_yoto_client, failing_method).side_effect = AuthenticationError(
        "expired"
    )

    with pytest.raises(
        HomeAssistantError, match="Yoto credentials are no longer valid"
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ALARM_2_ENTITY_ID},
            blocking=True,
        )

    await hass.async_block_till_done()
    assert any(
        flow["context"]["source"] == SOURCE_REAUTH
        for flow in hass.config_entries.flow.async_progress()
    )
    assert mock_yoto_client.set_alarms.await_count == expected_set_alarms_calls


async def test_alarm_unparsable_sibling_fails_without_writing(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An unparsable sibling alarm prevents writing a broken payload."""
    player = mock_yoto_client.players[PLAYER_ID]
    player.info.config.alarms[0].time = None
    await _setup(hass, mock_config_entry)

    with pytest.raises(
        HomeAssistantError,
        match="another alarm on this player has an invalid time",
    ) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ALARM_1_ENTITY_ID},
            blocking=True,
        )

    assert err.value.translation_key == "alarm_invalid_time"
    mock_yoto_client.set_alarms.assert_not_awaited()


async def test_alarm_write_preserves_app_edit_and_addition(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Pre-write refresh preserves app-side alarm edits and additions."""
    await _setup(hass, mock_config_entry)
    player = mock_yoto_client.players[PLAYER_ID]
    original_alarm_1 = player.info.config.alarms[1]
    edited_alarm_2 = replace(player.info.config.alarms[0], time=time(9, 45))
    added_alarm_3 = Alarm(
        days_enabled="0010000",
        time=time(10, 0),
        sound_id="card-alarm-3",
        volume=6,
        enabled=True,
    )

    async def _simulate_app_changes(device_id: str) -> None:
        mock_yoto_client.players[device_id].info.config.alarms = [
            edited_alarm_2,
            original_alarm_1,
            added_alarm_3,
        ]

    mock_yoto_client.update_player_info.side_effect = _simulate_app_changes

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: ALARM_1_ENTITY_ID},
        blocking=True,
    )

    mock_yoto_client.set_alarms.assert_awaited_once_with(
        PLAYER_ID,
        [edited_alarm_2, replace(original_alarm_1, enabled=True), added_alarm_3],
    )
    assert (state_3 := hass.states.get(ALARM_3_ENTITY_ID)) is not None
    assert state_3.state == STATE_ON


async def test_alarm_write_after_shifted_app_addition(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An app-side addition sorting ahead of the target aborts and reconciles UI."""
    player = mock_yoto_client.players[PLAYER_ID]
    existing_alarm = player.info.config.alarms[0]
    player.info.config.alarms = [existing_alarm]
    await _setup(hass, mock_config_entry)

    earlier_added_alarm = Alarm(
        days_enabled="0000001",
        time=time(8, 0),
        sound_id="card-alarm-new",
        volume=5,
        enabled=False,
    )

    async def _simulate_shifted_addition(device_id: str) -> None:
        mock_yoto_client.players[device_id].info.config.alarms = [
            existing_alarm,
            earlier_added_alarm,
        ]

    mock_yoto_client.update_player_info.side_effect = _simulate_shifted_addition

    with pytest.raises(
        HomeAssistantError,
        match="This alarm was modified or removed in the Yoto app",
    ) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: ALARM_1_ENTITY_ID},
            blocking=True,
        )

    assert err.value.translation_key == "alarm_not_found"
    mock_yoto_client.set_alarms.assert_not_awaited()
    assert (state_1 := hass.states.get(ALARM_1_ENTITY_ID)) is not None
    assert state_1.state == STATE_OFF
    assert (state_2 := hass.states.get(ALARM_2_ENTITY_ID)) is not None
    assert state_2.state == STATE_ON


async def test_alarm_write_failure_notifies_pre_write_refresh(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Fresh app changes fetched before a failed set_alarms are still reflected."""
    await _setup(hass, mock_config_entry)
    player = mock_yoto_client.players[PLAYER_ID]
    original_alarm_1 = player.info.config.alarms[1]
    toggled_alarm_2 = replace(player.info.config.alarms[0], enabled=False)
    added_alarm_3 = Alarm(
        days_enabled="1111111",
        time=time(10, 0),
        sound_id="card-alarm-3",
        volume=6,
        enabled=True,
    )

    async def _simulate_app_changes(device_id: str) -> None:
        mock_yoto_client.players[device_id].info.config.alarms = [
            toggled_alarm_2,
            original_alarm_1,
            added_alarm_3,
        ]

    mock_yoto_client.update_player_info.side_effect = _simulate_app_changes
    mock_yoto_client.set_alarms.side_effect = YotoAPIError("API timeout")

    with pytest.raises(
        HomeAssistantError, match="Failed to update Yoto player settings"
    ) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ALARM_1_ENTITY_ID},
            blocking=True,
        )

    assert err.value.translation_key == "config_update_failed"
    assert (state_2 := hass.states.get(ALARM_2_ENTITY_ID)) is not None
    assert state_2.state == STATE_OFF
    assert (state_3 := hass.states.get(ALARM_3_ENTITY_ID)) is not None
    assert state_3.state == STATE_ON


async def test_alarm_write_after_single_alarm_deleted_in_app(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Mutating a sole alarm deleted in the Yoto app reconciles UI without writing."""
    player = mock_yoto_client.players[PLAYER_ID]
    player.info.config.alarms = [player.info.config.alarms[0]]
    await _setup(hass, mock_config_entry)

    async def _simulate_delete(device_id: str) -> None:
        mock_yoto_client.players[device_id].info.config.alarms = []

    mock_yoto_client.update_player_info.side_effect = _simulate_delete

    with pytest.raises(
        HomeAssistantError,
        match="This alarm was modified or removed in the Yoto app",
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: ALARM_1_ENTITY_ID},
            blocking=True,
        )

    mock_yoto_client.set_alarms.assert_not_awaited()
    assert hass.states.get(ALARM_1_ENTITY_ID) is None
    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_1"
        )
        is None
    )


async def test_alarm_write_after_target_alarm_deleted_in_app(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Mutating Alarm 1 after it was deleted in the app aborts and reconciles UI."""
    await _setup(hass, mock_config_entry)
    surviving_alarm = mock_yoto_client.players[PLAYER_ID].info.config.alarms[0]

    async def _simulate_delete_first(device_id: str) -> None:
        mock_yoto_client.players[device_id].info.config.alarms = [surviving_alarm]

    mock_yoto_client.update_player_info.side_effect = _simulate_delete_first

    with pytest.raises(
        HomeAssistantError,
        match="This alarm was modified or removed in the Yoto app",
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ALARM_1_ENTITY_ID},
            blocking=True,
        )

    mock_yoto_client.set_alarms.assert_not_awaited()
    assert (state_1 := hass.states.get(ALARM_1_ENTITY_ID)) is not None
    assert state_1.state == STATE_ON
    assert hass.states.get(ALARM_2_ENTITY_ID) is None
    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_2"
        )
        is None
    )


async def test_alarm_write_after_sibling_alarm_deleted_in_app(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Mutating Alarm 1 after Alarm 2 was deleted succeeds and drops Alarm 2."""
    await _setup(hass, mock_config_entry)
    remaining_alarm = mock_yoto_client.players[PLAYER_ID].info.config.alarms[1]

    async def _simulate_delete_second(device_id: str) -> None:
        mock_yoto_client.players[device_id].info.config.alarms = [remaining_alarm]

    mock_yoto_client.update_player_info.side_effect = _simulate_delete_second

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: ALARM_1_ENTITY_ID},
        blocking=True,
    )

    mock_yoto_client.set_alarms.assert_awaited_once_with(
        PLAYER_ID, [replace(remaining_alarm, enabled=True)]
    )
    assert (state_1 := hass.states.get(ALARM_1_ENTITY_ID)) is not None
    assert state_1.state == STATE_ON
    assert hass.states.get(ALARM_2_ENTITY_ID) is None
    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_2"
        )
        is None
    )


async def test_alarm_write_after_identical_sibling_deleted_in_app(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Deleting one of two same-time/same-metadata alarms is detected via enabled."""
    player = mock_yoto_client.players[PLAYER_ID]
    alarm_1 = Alarm(
        days_enabled="1111100",
        time=time(6, 35),
        sound_id="card-same",
        volume=8,
        enabled=True,
    )
    alarm_2 = Alarm(
        days_enabled="1111100",
        time=time(6, 35),
        sound_id="card-same",
        volume=8,
        enabled=False,
    )
    player.info.config.alarms = [alarm_1, alarm_2]
    await _setup(hass, mock_config_entry)

    async def _simulate_delete_enabled(device_id: str) -> None:
        mock_yoto_client.players[device_id].info.config.alarms = [alarm_2]

    mock_yoto_client.update_player_info.side_effect = _simulate_delete_enabled

    with pytest.raises(
        HomeAssistantError,
        match="This alarm was modified or removed in the Yoto app",
    ) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TOGGLE,
            {TargetKey.ENTITY_ID: ALARM_1_ENTITY_ID},
            blocking=True,
        )

    assert err.value.translation_key == "alarm_not_found"
    mock_yoto_client.set_alarms.assert_not_awaited()
    assert (state_1 := hass.states.get(ALARM_1_ENTITY_ID)) is not None
    assert state_1.state == STATE_OFF
    assert hass.states.get(ALARM_2_ENTITY_ID) is None
    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_2"
        )
        is None
    )


async def test_dynamic_alarm_added_and_removed(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Alarms created or deleted in the Yoto app are synced dynamically."""
    await _setup(hass, mock_config_entry)
    assert hass.states.get(ALARM_1_ENTITY_ID) is not None
    assert hass.states.get(ALARM_2_ENTITY_ID) is not None
    assert hass.states.get(ALARM_3_ENTITY_ID) is None

    player = mock_yoto_client.players[PLAYER_ID]
    player.info.config.alarms.append(
        Alarm(
            days_enabled="1111111",
            time=time(8, 0),
            sound_id="card-alarm-3",
            volume=6,
            enabled=True,
        )
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ALARM_3_ENTITY_ID) is not None

    del player.info.config.alarms[1:]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ALARM_1_ENTITY_ID) is not None
    assert hass.states.get(ALARM_2_ENTITY_ID) is None
    assert hass.states.get(ALARM_3_ENTITY_ID) is None
    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_2"
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_3"
        )
        is None
    )

    player.info.config.alarms.append(
        Alarm(
            days_enabled="1111100",
            time=time(7, 15),
            sound_id="card-alarm-2-new",
            volume=5,
            enabled=True,
        )
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (readded_state := hass.states.get(ALARM_2_ENTITY_ID)) is not None
    assert readded_state.state == STATE_ON


async def test_dynamic_alarm_toggled_in_app(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Toggling an alarm in the app updates its switch without shifting slots."""
    await _setup(hass, mock_config_entry)
    player = mock_yoto_client.players[PLAYER_ID]
    player.info.config.alarms[1] = replace(player.info.config.alarms[1], enabled=True)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state_1 := hass.states.get(ALARM_1_ENTITY_ID)) is not None
    assert state_1.state == STATE_ON
    assert (state_2 := hass.states.get(ALARM_2_ENTITY_ID)) is not None
    assert state_2.state == STATE_ON


async def test_dynamic_alarm_metadata_changed_in_app(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Changing an alarm's days in the app deterministically updates stateless order."""
    await _setup(hass, mock_config_entry)
    player = mock_yoto_client.players[PLAYER_ID]

    # Replace Alarm 1 (raw index 1, "0000011") with "1111111" (> "1111100"),
    # so stateless sorting puts "1111100" (ON) first and "1111111" (OFF) second.
    player.info.config.alarms[1] = Alarm(
        days_enabled="1111111",
        time=time(8, 15),
        sound_id="card-replaced",
        volume=10,
        enabled=False,
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state_1 := hass.states.get(ALARM_1_ENTITY_ID)) is not None
    assert state_1.state == STATE_ON
    assert (state_2 := hass.states.get(ALARM_2_ENTITY_ID)) is not None
    assert state_2.state == STATE_OFF


async def test_dynamic_player_alarm_added_and_removed(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Alarm entities are added and removed when a player joins or leaves."""
    await _setup(hass, mock_config_entry)
    second_player = YotoPlayer(
        device=Device(device_id="player-2", name="Bedroom Yoto", device_family="v3"),
        is_online=True,
        info_refreshed_at=datetime(2026, 5, 8, 12, 10, tzinfo=UTC),
    )
    second_player.info = PlayerInfo(
        config=PlayerConfig(
            alarms=[
                Alarm(
                    days_enabled="1111111",
                    time=time(6, 30),
                    sound_id="card-p2",
                    volume=7,
                    enabled=False,
                )
            ]
        )
    )
    mock_yoto_client.players["player-2"] = second_player
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("switch.bedroom_yoto_alarm_1") is not None

    del mock_yoto_client.players["player-2"]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("switch.bedroom_yoto_alarm_1") is None


@pytest.mark.usefixtures("mock_yoto_client")
async def test_stale_alarm_removed_on_startup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Orphaned alarm entities from prior runs are cleaned up on startup."""
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"{PLAYER_ID}_alarm_3",
        config_entry=mock_config_entry,
    )
    for non_alarm_unique_id in (
        f"{PLAYER_ID}_alarm_0",
        f"{PLAYER_ID}_alarm_mode",
        "_alarm_1",
    ):
        entity_registry.async_get_or_create(
            SWITCH_DOMAIN,
            DOMAIN,
            non_alarm_unique_id,
            config_entry=mock_config_entry,
        )

    with patch("homeassistant.components.yoto.PLATFORMS", [Platform.SWITCH]):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_1"
        )
        is not None
    )
    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_3"
        )
        is None
    )
    for non_alarm_unique_id in (
        f"{PLAYER_ID}_alarm_0",
        f"{PLAYER_ID}_alarm_mode",
        "_alarm_1",
    ):
        assert (
            entity_registry.async_get_entity_id(
                SWITCH_DOMAIN, DOMAIN, non_alarm_unique_id
            )
            is not None
        )


async def test_stale_alarm_preserved_until_info_loaded(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Cold-start /config failures do not wipe pre-existing alarm registry entries."""
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"{PLAYER_ID}_alarm_3",
        config_entry=mock_config_entry,
    )

    player = mock_yoto_client.players[PLAYER_ID]
    player.info_refreshed_at = None
    player.info.config.alarms = []

    with patch("homeassistant.components.yoto.PLATFORMS", [Platform.SWITCH]):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_3"
        )
        is not None
    )

    player.info_refreshed_at = datetime(2026, 5, 8, 12, 5, tzinfo=UTC)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{PLAYER_ID}_alarm_3"
        )
        is None
    )
