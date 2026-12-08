"""Tests for the Sony TV RS-232 media player platform."""

from datetime import timedelta
import logging
from pathlib import Path
from unittest.mock import MagicMock, call

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from sony_tv_rs232 import (
    AnswerCode,
    CommandTimeoutError,
    ConnectionLostError,
    InputSource,
    PowerState,
    SonyCommandError,
    SoundMode,
    TVState,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.sony_tv_rs232.const import (
    POWER_ON_REFRESH_DELAY,
    SCAN_INTERVAL,
)
from homeassistant.components.sony_tv_rs232.media_player import (
    INPUT_SOURCE_SONY_TO_HA,
    SOUND_MODE_SONY_TO_HA,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.json import load_json

from . import default_state, mock_state_update, setup_integration

ENTITY_ID = "media_player.sony_tv"
POWER_ON_REFRESH = timedelta(seconds=POWER_ON_REFRESH_DELAY)


def _standby_state() -> TVState:
    state = default_state()
    state.power = PowerState.OFF
    return state


def _records(caplog: pytest.LogCaptureFixture, level: int, text: str) -> int:
    return sum(
        1
        for record in caplog.records
        if record.levelno == level and text in record.getMessage()
    )


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_entities_created(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the media player entity is created through config entry setup."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
    # The connect handshake already queried the TV; the first refresh does not.
    mock_sony_tv.query_power.assert_not_awaited()


async def test_standby_poll_queries_power_only(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a TV in standby is only asked for its power state."""
    mock_sony_tv.state.power = PowerState.OFF
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    await _tick(hass, freezer, SCAN_INTERVAL)

    mock_sony_tv.query_power.assert_awaited_once()
    mock_sony_tv.query_input_source.assert_not_awaited()
    mock_sony_tv.query_volume.assert_not_awaited()
    mock_sony_tv.query_mute.assert_not_awaited()
    mock_sony_tv.query_sound_mode.assert_not_awaited()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_on_poll_queries_everything(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a TV that is on is polled for every attribute the entity shows.

    A query the model does not answer times out and keeps its last value.
    """
    await setup_integration(hass, mock_config_entry)

    mock_sony_tv.query_mute.side_effect = CommandTimeoutError("no answer")
    mock_sony_tv.state.volume = 35
    mock_sony_tv.state.sound_mode = SoundMode.CUSTOM

    await _tick(hass, freezer, SCAN_INTERVAL)

    mock_sony_tv.query_power.assert_awaited_once()
    mock_sony_tv.query_input_source.assert_awaited_once()
    mock_sony_tv.query_volume.assert_awaited_once()
    mock_sony_tv.query_mute.assert_awaited_once()
    mock_sony_tv.query_sound_mode.assert_awaited_once()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.35
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is False
    assert state.attributes[MediaPlayerEntityStateAttribute.SOUND_MODE] == "custom"


async def test_poll_reflects_remote_changes(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a change made with the TV's own remote is picked up on the poll."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_ON

    mock_sony_tv.state.power = PowerState.OFF

    await _tick(hass, freezer, SCAN_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_poll_failure_marks_unavailable_once_and_recovers(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an unanswered power query makes the entity unavailable.

    The outage is logged once across consecutive failing polls, and the
    recovery once.
    """
    await setup_integration(hass, mock_config_entry)

    mock_sony_tv.query_power.side_effect = CommandTimeoutError("no answer")

    await _tick(hass, freezer, SCAN_INTERVAL)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    await _tick(hass, freezer, SCAN_INTERVAL)
    await _tick(hass, freezer, SCAN_INTERVAL)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert _records(caplog, logging.ERROR, "Error fetching sony_tv_rs232 data") == 1

    mock_sony_tv.query_power.side_effect = lambda: mock_sony_tv.state.power

    await _tick(hass, freezer, SCAN_INTERVAL)
    assert hass.states.get(ENTITY_ID).state == STATE_ON
    assert _records(caplog, logging.INFO, "Fetching sony_tv_rs232 data recovered") == 1


async def test_set_only_tv_is_not_polled(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a consumer TV that ignores queries is never asked anything."""
    mock_sony_tv.supports_queries = False
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_ON

    await _tick(hass, freezer, SCAN_INTERVAL)
    await _tick(hass, freezer, SCAN_INTERVAL)

    mock_sony_tv.query_power.assert_not_awaited()
    mock_sony_tv.query_input_source.assert_not_awaited()
    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_link_drop_and_reconnect(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the entity follows the library's link notifications.

    A dropped link is logged once; the state the library pushes after its own
    reconnect restores availability and is logged once.
    """
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_ON

    mock_state_update(mock_sony_tv, None)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_state_update(mock_sony_tv, None)
    await hass.async_block_till_done()
    assert _records(caplog, logging.ERROR, "Serial connection to the TV lost") == 1

    mock_state_update(mock_sony_tv, default_state())
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_ON
    assert _records(caplog, logging.INFO, "Connection to sony_tv_rs232 restored") == 1


async def test_poll_while_disconnected_does_not_query(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a scheduled poll on a dropped link sends nothing and logs nothing new."""
    await setup_integration(hass, mock_config_entry)

    mock_state_update(mock_sony_tv, None)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    await _tick(hass, freezer, SCAN_INTERVAL)

    mock_sony_tv.query_power.assert_not_awaited()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert _records(caplog, logging.ERROR, "sony_tv_rs232") == 1


async def test_push_during_poll_is_ignored(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a notification raised by the poll's own queries is not published.

    Every query reply notifies subscribers; publishing those mid-poll would
    show partial states. The poll's snapshot is what reaches the entity.
    """
    await setup_integration(hass, mock_config_entry)

    seen: list[str] = []

    def push_partial() -> InputSource:
        mock_sony_tv.subscribe.call_args.args[0](TVState())
        seen.append(hass.states.get(ENTITY_ID).state)
        return mock_sony_tv.state.input_source

    mock_sony_tv.query_input_source.side_effect = push_partial

    await _tick(hass, freezer, SCAN_INTERVAL)

    assert seen == [STATE_ON]
    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_poll_round_is_batched(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the poll's queries run inside one library batch.

    The library defers the notification a query reply raises; the batch
    delivers it before the poll ends, where it is ignored as the poll's own.
    Landing after the poll it would be taken for a push.
    """
    await setup_integration(hass, mock_config_entry)

    batch = mock_sony_tv.batch.return_value
    in_batch: list[bool] = []

    def query_sound_mode() -> SoundMode:
        in_batch.append(batch.__enter__.called and not batch.__exit__.called)
        return mock_sony_tv.state.sound_mode

    mock_sony_tv.query_sound_mode.side_effect = query_sound_mode

    await _tick(hass, freezer, SCAN_INTERVAL)

    mock_sony_tv.batch.assert_called_once_with()
    assert in_batch == [True]
    batch.__exit__.assert_called_once()


@pytest.mark.parametrize(
    "error", [ConnectionLostError("link lost"), OSError("write failed")]
)
async def test_link_drop_during_poll_marks_unavailable(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a link failure mid-round is an update failure, not an unexpected error."""
    await setup_integration(hass, mock_config_entry)

    mock_sony_tv.query_volume.side_effect = error

    await _tick(hass, freezer, SCAN_INTERVAL)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert _records(caplog, logging.ERROR, "Not connected to the TV") == 1
    assert "Unexpected error" not in caplog.text


async def test_pushed_state_updates_entity(
    hass: HomeAssistant, mock_sony_tv: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test an acknowledged command's state push reaches the entity."""
    await setup_integration(hass, mock_config_entry)

    state = default_state()
    state.input_source = InputSource.HDMI2
    state.volume = 50
    state.audio_mute = True
    state.sound_mode = SoundMode.CUSTOM
    mock_state_update(mock_sony_tv, state)
    await hass.async_block_till_done()

    attributes = hass.states.get(ENTITY_ID).attributes
    assert attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "hdmi2"
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.5
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is True
    assert attributes[MediaPlayerEntityStateAttribute.SOUND_MODE] == "custom"


async def test_state_unknown_when_nothing_known(
    hass: HomeAssistant, mock_sony_tv: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test attributes are cleared when the TV reports no state."""
    await setup_integration(hass, mock_config_entry)

    mock_state_update(mock_sony_tv, TVState())
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_UNKNOWN
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL) is None
    )
    assert state.attributes.get(MediaPlayerEntityStateAttribute.INPUT_SOURCE) is None
    assert state.attributes.get(MediaPlayerEntityStateAttribute.SOUND_MODE) is None


async def test_power_on_push_schedules_refresh(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an off-to-on transition re-queries the TV once it has booted.

    A second transition before the delay elapses re-arms the timer instead of
    firing twice.
    """
    mock_sony_tv.state.power = PowerState.OFF
    await setup_integration(hass, mock_config_entry)

    mock_state_update(mock_sony_tv, default_state())
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_ON
    mock_sony_tv.query_power.assert_not_awaited()

    await _tick(hass, freezer, timedelta(seconds=2))
    mock_state_update(mock_sony_tv, _standby_state())
    mock_state_update(mock_sony_tv, default_state())
    await hass.async_block_till_done()

    # The first timer would have fired by now; it was cancelled by the re-arm.
    await _tick(hass, freezer, timedelta(seconds=2))
    mock_sony_tv.query_power.assert_not_awaited()

    await _tick(hass, freezer, timedelta(seconds=1))
    mock_sony_tv.query_power.assert_awaited_once()
    mock_sony_tv.query_volume.assert_awaited_once()


async def test_power_on_poll_schedules_refresh(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a power-on found by a poll (the TV's own remote) re-queries it.

    The poll's own attribute queries may land while the set is still booting.
    """
    mock_sony_tv.state.power = PowerState.OFF
    await setup_integration(hass, mock_config_entry)

    mock_sony_tv.state.power = PowerState.ON

    await _tick(hass, freezer, SCAN_INTERVAL)
    assert hass.states.get(ENTITY_ID).state == STATE_ON
    mock_sony_tv.query_power.assert_awaited_once()
    mock_sony_tv.query_volume.assert_awaited_once()

    await _tick(hass, freezer, timedelta(seconds=3))
    assert mock_sony_tv.query_power.await_count == 2
    assert mock_sony_tv.query_volume.await_count == 2

    # Already on: the follow-up poll does not arm another.
    await _tick(hass, freezer, timedelta(seconds=3))
    assert mock_sony_tv.query_power.await_count == 2


async def test_power_on_refresh_cancelled_on_unload(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unloading the entry cancels a pending power-on refresh."""
    mock_sony_tv.state.power = PowerState.OFF
    await setup_integration(hass, mock_config_entry)

    mock_state_update(mock_sony_tv, default_state())
    await hass.async_block_till_done()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await _tick(hass, freezer, POWER_ON_REFRESH)
    mock_sony_tv.query_power.assert_not_awaited()


async def test_power_on_refresh_cancelled_on_link_drop(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a link drop cancels a pending power-on refresh."""
    mock_sony_tv.state.power = PowerState.OFF
    await setup_integration(hass, mock_config_entry)

    mock_state_update(mock_sony_tv, default_state())
    mock_state_update(mock_sony_tv, None)
    await hass.async_block_till_done()

    await _tick(hass, freezer, POWER_ON_REFRESH)
    mock_sony_tv.query_power.assert_not_awaited()


async def test_power_controls(
    hass: HomeAssistant, mock_sony_tv: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test power services call the right methods."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_sony_tv.power_on.assert_awaited_once()

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_sony_tv.power_off.assert_awaited_once()


async def test_volume_controls(
    hass: HomeAssistant, mock_sony_tv: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test volume state and controls."""
    await setup_integration(hass, mock_config_entry)

    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.2
    )

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5},
        blocking=True,
    )
    assert mock_sony_tv.set_volume.await_args == call(50)

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_UP,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_sony_tv.volume_up.assert_awaited_once()

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_DOWN,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_sony_tv.volume_down.assert_awaited_once()


async def test_mute_controls(
    hass: HomeAssistant, mock_sony_tv: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test mute state and controls."""
    await setup_integration(hass, mock_config_entry)

    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        ]
        is False
    )

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: True,
        },
        blocking=True,
    )
    mock_sony_tv.mute_on.assert_awaited_once()

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: False,
        },
        blocking=True,
    )
    mock_sony_tv.mute_off.assert_awaited_once()


async def test_source_and_sound_mode_controls(
    hass: HomeAssistant, mock_sony_tv: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test source and sound mode state and selection."""
    await setup_integration(hass, mock_config_entry)

    attributes = hass.states.get(ENTITY_ID).attributes
    assert attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "hdmi1"
    assert "hdmi1" in attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST]
    assert attributes[MediaPlayerEntityStateAttribute.SOUND_MODE] == "standard"
    assert attributes[MediaPlayerEntityCapabilityAttribute.SOUND_MODE_LIST] == [
        "dynamic",
        "standard",
        "custom",
    ]

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "hdmi3"},
        blocking=True,
    )
    assert mock_sony_tv.select_input_source.await_args == call(InputSource.HDMI3)

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOUND_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.SOUND_MODE: "custom",
        },
        blocking=True,
    )
    assert mock_sony_tv.set_sound_mode.await_args == call(SoundMode.CUSTOM)


@pytest.mark.parametrize(
    ("service", "data", "translation_key"),
    [
        (
            MediaPlayerService.SELECT_SOURCE,
            {MediaPlayerServiceArgument.SOURCE: "hdmi9"},
            "invalid_source",
        ),
        (
            MediaPlayerService.SELECT_SOUND_MODE,
            {MediaPlayerServiceArgument.SOUND_MODE: "cinema"},
            "invalid_sound_mode",
        ),
    ],
)
async def test_invalid_source_or_sound_mode_raises(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    service: str,
    data: dict[str, str],
    translation_key: str,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an unknown source or sound mode is rejected before reaching the TV."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as excinfo:
        await hass.services.async_call(
            MP_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID, **data}, blocking=True
        )
    assert excinfo.value.translation_key == translation_key
    mock_sony_tv.select_input_source.assert_not_awaited()
    mock_sony_tv.set_sound_mode.assert_not_awaited()


@pytest.mark.parametrize(
    "exception",
    [
        SonyCommandError(AnswerCode.CANCELED, 0x00),
        CommandTimeoutError("no answer"),
        ConnectionLostError("link dropped"),
        OSError("write failed"),
    ],
)
async def test_command_error_raises(
    hass: HomeAssistant,
    mock_sony_tv: MagicMock,
    exception: Exception,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test library errors raised during an action surface as HomeAssistantError."""
    await setup_integration(hass, mock_config_entry)

    mock_sony_tv.power_on.side_effect = exception

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


def test_translation_keys_cover_all_enum_members() -> None:
    """Test every selectable source and sound mode has a translation key."""
    # TOGGLE is the remote's INPUT key (cycle), not a source to select.
    assert set(INPUT_SOURCE_SONY_TO_HA) == set(InputSource) - {InputSource.TOGGLE}
    assert set(SOUND_MODE_SONY_TO_HA) == set(SoundMode)

    strings = load_json(Path("homeassistant/components/sony_tv_rs232/strings.json"))
    attributes = strings["entity"]["media_player"]["tv"]["state_attributes"]
    assert set(INPUT_SOURCE_SONY_TO_HA.values()) == set(attributes["source"]["state"])
    assert set(SOUND_MODE_SONY_TO_HA.values()) == set(attributes["sound_mode"]["state"])
