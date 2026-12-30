"""Tests for the LibreSync media player."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from aiolibresync import (
    ConfirmationTimeout,
    NotConnectedError,
    NowPlaying,
    PlayState,
    Source,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.state import async_reproduce_state

from . import setup_integration
from .conftest import STATE, push

ENTITY_ID = "media_player.stereo"


@pytest.fixture(autouse=True)
async def setup(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Set up the integration with the media player alone."""
    with patch("homeassistant.components.libresync.PLATFORMS", [Platform.MEDIA_PLAYER]):
        await setup_integration(hass, mock_config_entry)


async def test_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the media player entity and its state."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("play_state", "audio_state", "expected"),
    [
        # A physical input with nothing connected: the renderer says playing,
        # the audio activity report says idle, and the report is right.
        (PlayState.PLAYING, PlayState.IDLE, MediaPlayerState.IDLE),
        (PlayState.PLAYING, PlayState.PLAYING, MediaPlayerState.PLAYING),
        (PlayState.PAUSED, PlayState.PAUSED, MediaPlayerState.PAUSED),
        (PlayState.LOADING, PlayState.LOADING, MediaPlayerState.BUFFERING),
    ],
)
async def test_state(
    hass: HomeAssistant,
    mock_client: MagicMock,
    play_state: PlayState,
    audio_state: PlayState,
    expected: MediaPlayerState,
) -> None:
    """Test the state follows audio activity rather than the renderer."""
    push(mock_client, STATE.evolve(play_state=play_state, audio_state=audio_state))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == expected


async def test_unavailable(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test the entity follows the connection, not the hub's power."""
    push(mock_client, STATE.evolve(power=False))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE

    push(mock_client, STATE.evolve(available=False))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_select_source(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test a source is selected by the hub's index, not its list position."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "hdmi"},
        blocking=True,
    )
    mock_client.async_select_source.assert_awaited_once_with(6)


async def test_source_without_key(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test a source with no translation key is shown and selected by its name."""
    push(
        mock_client,
        STATE.evolve(
            source=Source(index=6, name="USBDISC"),
            sources=(
                Source(index=0, name="Streaming"),
                Source(index=6, name="USBDISC"),
            ),
        ),
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "USBDISC"
    assert state.attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST] == [
        "streaming",
        "USBDISC",
    ]

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "USBDISC"},
        blocking=True,
    )
    mock_client.async_select_source.assert_awaited_once_with(6)


async def test_select_unknown_source(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test a source the hub does not report is refused."""
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SELECT_SOURCE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.SOURCE: "Phono",
            },
            blocking=True,
        )
    assert raised.value.translation_key == "invalid_source"
    mock_client.async_select_source.assert_not_awaited()


async def test_set_volume(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test the volume is sent in whole percent."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.VOLUME_LEVEL: 0.415,
        },
        blocking=True,
    )
    mock_client.async_set_volume.assert_awaited_once_with(42)


@pytest.mark.parametrize(
    ("service", "method"),
    [
        (MediaPlayerService.MEDIA_PLAY, "async_media_play"),
        (MediaPlayerService.MEDIA_PAUSE, "async_media_pause"),
        (MediaPlayerService.MEDIA_STOP, "async_media_stop"),
        (MediaPlayerService.MEDIA_NEXT_TRACK, "async_media_next_track"),
        (MediaPlayerService.MEDIA_PREVIOUS_TRACK, "async_media_previous_track"),
    ],
)
async def test_transport(
    hass: HomeAssistant, mock_client: MagicMock, service: str, method: str
) -> None:
    """Test the transport actions reach the hub."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )
    getattr(mock_client, method).assert_awaited_once()


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (NotConnectedError("down"), "not_connected"),
        (ConfirmationTimeout("no echo"), "not_confirmed"),
    ],
)
async def test_command_errors(
    hass: HomeAssistant, mock_client: MagicMock, error: Exception, key: str
) -> None:
    """Test a failed command raises a translated error."""
    mock_client.async_media_pause.side_effect = error
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PAUSE,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert raised.value.translation_key == key


async def test_now_playing(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test the track metadata, with the position and duration in seconds."""
    push(
        mock_client,
        STATE.evolve(
            now_playing=NowPlaying(
                title="Track",
                artist="Artist",
                album="Album",
                artwork_url="http://192.168.1.50/art.jpg",
                duration_ms=315000,
                app="TIDAL",
            ),
            position_ms=61500,
        ),
    )
    await hass.async_block_till_done()
    attributes = hass.states.get(ENTITY_ID).attributes
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_TITLE] == "Track"
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_ARTIST] == "Artist"
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_ALBUM_NAME] == "Album"
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_DURATION] == 315
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 61
    assert attributes[MediaPlayerEntityStateAttribute.APP_NAME] == "TIDAL"


async def test_position_is_extrapolated(
    hass: HomeAssistant, mock_client: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test a position that moves as expected is not written every second."""
    playing = STATE.evolve(
        play_state=PlayState.PLAYING, audio_state=PlayState.PLAYING, position_ms=10000
    )
    push(mock_client, playing)
    await hass.async_block_till_done()
    written = hass.states.get(ENTITY_ID)
    assert written.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 10

    freezer.tick(timedelta(seconds=1))
    push(mock_client, playing.evolve(position_ms=11000))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).last_updated == written.last_updated

    # A seek is written, with the time it was read.
    push(mock_client, playing.evolve(position_ms=90000))
    await hass.async_block_till_done()
    attributes = hass.states.get(ENTITY_ID).attributes
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 90
    assert (
        attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
        > (
            written.attributes[
                MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT
            ]
        )
    )


async def test_position_while_paused(
    hass: HomeAssistant, mock_client: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test a position that moves while paused is written."""
    paused = STATE.evolve(position_ms=10000)
    push(mock_client, paused)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=1))
    push(mock_client, paused.evolve(position_ms=11000))
    await hass.async_block_till_done()
    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.MEDIA_POSITION
        ]
        == 11
    )


async def test_position_time_kept_on_other_writes(
    hass: HomeAssistant, mock_client: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test a write for another reason keeps the time the position was read."""
    playing = STATE.evolve(
        play_state=PlayState.PLAYING, audio_state=PlayState.PLAYING, position_ms=10000
    )
    push(mock_client, playing)
    await hass.async_block_till_done()
    read_at = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT
    ]

    freezer.tick(timedelta(milliseconds=900))
    push(mock_client, playing.evolve(volume=30))
    await hass.async_block_till_done()
    attributes = hass.states.get(ENTITY_ID).attributes
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.3
    assert (
        attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT] == read_at
    )

    # Also when the position it carries was pushed but not written.
    freezer.tick(timedelta(milliseconds=100))
    push(mock_client, playing.evolve(volume=30, position_ms=11000))
    freezer.tick(timedelta(milliseconds=900))
    push(mock_client, playing.evolve(volume=40, position_ms=11000))
    await hass.async_block_till_done()
    attributes = hass.states.get(ENTITY_ID).attributes
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.4
    assert (
        attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT] == read_at
    )


async def test_position_time_restamped_on_seek_back(
    hass: HomeAssistant, mock_client: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test a seek back to the written position is written with a new time."""
    playing = STATE.evolve(
        play_state=PlayState.PLAYING, audio_state=PlayState.PLAYING, position_ms=10000
    )
    push(mock_client, playing)
    await hass.async_block_till_done()
    read_at = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT
    ]

    # Positions as extrapolated are not written.
    freezer.tick(timedelta(seconds=1))
    push(mock_client, playing.evolve(position_ms=11000))
    freezer.tick(timedelta(seconds=1))
    push(mock_client, playing.evolve(position_ms=12000))

    freezer.tick(timedelta(seconds=1))
    push(mock_client, playing)
    await hass.async_block_till_done()
    attributes = hass.states.get(ENTITY_ID).attributes
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 10
    assert attributes[
        MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT
    ] - read_at == timedelta(seconds=3)


async def test_position_time_restamped_on_resume(
    hass: HomeAssistant, mock_client: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test resuming at the same position does not reuse the time of the pause."""
    playing = STATE.evolve(
        play_state=PlayState.PLAYING, audio_state=PlayState.PLAYING, position_ms=10000
    )
    paused = playing.evolve(play_state=PlayState.PAUSED, audio_state=PlayState.PAUSED)
    push(mock_client, paused)
    await hass.async_block_till_done()
    paused_at = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT
    ]

    freezer.tick(timedelta(minutes=5))
    push(mock_client, playing)
    await hass.async_block_till_done()
    attributes = hass.states.get(ENTITY_ID).attributes
    assert attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 10
    assert attributes[
        MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT
    ] - paused_at >= timedelta(minutes=5)


@pytest.fixture
def hub_volume(mock_client: MagicMock) -> None:
    """Make the hub report each new volume before the set returns.

    Like the library, a volume the hub already has is confirmed without a push.
    """

    async def set_volume(level: int) -> None:
        if level != mock_client.state.volume:
            push(mock_client, mock_client.state.evolve(volume=level))

    mock_client.async_set_volume.side_effect = set_volume


async def mute(hass: HomeAssistant, muted: bool) -> None:
    """Call the mute action."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: muted,
        },
        blocking=True,
    )


def muted_shown(hass: HomeAssistant) -> bool:
    """Return whether the media player shows the hub muted."""
    attributes = hass.states.get(ENTITY_ID).attributes
    return attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED]


async def set_volume_level(hass: HomeAssistant, level: float) -> None:
    """Call the volume set action."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.VOLUME_LEVEL: level,
        },
        blocking=True,
    )


@pytest.mark.usefixtures("hub_volume")
async def test_mute_simulated(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test mute sets the volume to zero and unmute restores it."""
    await mute(hass, True)
    mock_client.async_set_volume.assert_awaited_once_with(0)
    assert muted_shown(hass) is True

    # Muting again sends nothing, and keeps the volume saved the first time.
    await mute(hass, True)
    mock_client.async_set_volume.assert_awaited_once_with(0)
    mock_client.async_set_volume.reset_mock()
    await mute(hass, False)
    mock_client.async_set_volume.assert_awaited_once_with(STATE.volume)
    assert muted_shown(hass) is False


@pytest.mark.usefixtures("hub_volume")
@pytest.mark.parametrize("level", [0, 0.15])
@pytest.mark.parametrize("volume", [0, STATE.volume])
async def test_mute_cancelled_by_volume_set(
    hass: HomeAssistant, mock_client: MagicMock, volume: int, level: float
) -> None:
    """Test a volume set from Home Assistant cancels the mute, also at zero."""
    push(mock_client, STATE.evolve(volume=volume))
    await mute(hass, True)
    mock_client.async_set_volume.reset_mock()
    await set_volume_level(hass, level)
    mock_client.async_set_volume.assert_awaited_once_with(round(level * 100))
    assert muted_shown(hass) is False

    mock_client.async_set_volume.reset_mock()
    await mute(hass, False)
    mock_client.async_set_volume.assert_not_awaited()


@pytest.mark.usefixtures("hub_volume")
async def test_mute_kept_when_volume_set_fails(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test a volume that could not be set keeps the mute and the saved volume."""
    await mute(hass, True)
    set_volume = mock_client.async_set_volume.side_effect
    mock_client.async_set_volume.side_effect = NotConnectedError("down")
    with pytest.raises(HomeAssistantError):
        await set_volume_level(hass, 0)
    assert muted_shown(hass) is True

    mock_client.async_set_volume.side_effect = set_volume
    await mute(hass, False)
    assert mock_client.state.volume == STATE.volume


@pytest.mark.usefixtures("hub_volume")
async def test_unmuted_scene_at_zero(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test a scene saved at zero, not muted, leaves a muted hub at zero."""
    push(mock_client, STATE.evolve(volume=0))
    await hass.async_block_till_done()
    scene = hass.states.get(ENTITY_ID)
    await set_volume_level(hass, 0.28)
    await mute(hass, True)

    await async_reproduce_state(hass, scene)
    assert mock_client.state.volume == 0
    assert muted_shown(hass) is False


@pytest.mark.usefixtures("hub_volume")
@pytest.mark.parametrize("volume", [15, STATE.volume])
async def test_mute_cancelled_by_volume_change(
    hass: HomeAssistant, mock_client: MagicMock, volume: int
) -> None:
    """Test a volume set elsewhere while muted is not overwritten on unmute."""
    await mute(hass, True)
    push(mock_client, STATE.evolve(volume=volume))
    await hass.async_block_till_done()
    assert muted_shown(hass) is False

    mock_client.async_set_volume.reset_mock()
    await mute(hass, False)
    mock_client.async_set_volume.assert_not_awaited()


async def test_mute_at_zero_shown(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test mute and unmute are shown when the volume is already zero."""
    push(mock_client, STATE.evolve(volume=0))
    await hass.async_block_till_done()
    for muted in (True, False):
        await mute(hass, muted)
        assert muted_shown(hass) is muted


async def test_mute_kept_through_push_before_zero(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test a push with the old volume, before the hub reports zero, keeps mute."""

    async def set_volume(level: int) -> None:
        push(mock_client, STATE.evolve(room_correction=not STATE.room_correction))
        push(mock_client, STATE.evolve(volume=level))

    mock_client.async_set_volume.side_effect = set_volume
    await mute(hass, True)
    assert muted_shown(hass) is True

    mock_client.async_set_volume.reset_mock()
    await mute(hass, False)
    mock_client.async_set_volume.assert_awaited_once_with(STATE.volume)


@pytest.mark.usefixtures("hub_volume")
async def test_mute_failure_changes_nothing(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test a failed mute or unmute leaves the mute as it was, and can be retried."""
    set_volume = mock_client.async_set_volume.side_effect
    mock_client.async_set_volume.side_effect = NotConnectedError("down")
    with pytest.raises(HomeAssistantError):
        await mute(hass, True)
    assert muted_shown(hass) is False

    mock_client.async_set_volume.side_effect = set_volume
    await mute(hass, True)
    mock_client.async_set_volume.side_effect = NotConnectedError("down")
    with pytest.raises(HomeAssistantError):
        await mute(hass, False)
    assert muted_shown(hass) is True

    mock_client.async_set_volume.side_effect = set_volume
    mock_client.async_set_volume.reset_mock()
    await mute(hass, False)
    mock_client.async_set_volume.assert_awaited_once_with(STATE.volume)
    assert muted_shown(hass) is False


async def test_unmute_when_muted_by_device(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test unmuting a hub muted only by its remote does nothing."""
    push(mock_client, STATE.evolve(muted=True))
    await hass.async_block_till_done()
    await mute(hass, False)
    mock_client.async_set_volume.assert_not_awaited()
    assert muted_shown(hass) is True


@pytest.mark.usefixtures("hub_volume")
async def test_unmuted_scene_when_muted_by_device(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test a scene saved while not muted is restored in full on a muted hub."""
    push(
        mock_client,
        STATE.evolve(play_state=PlayState.PLAYING, audio_state=PlayState.PLAYING),
    )
    await hass.async_block_till_done()
    scene = hass.states.get(ENTITY_ID)
    push(
        mock_client,
        STATE.evolve(
            play_state=PlayState.PAUSED, audio_state=PlayState.PAUSED, muted=True
        ),
    )
    await hass.async_block_till_done()

    await async_reproduce_state(hass, scene)
    mock_client.async_media_play.assert_awaited_once_with()


async def test_mute_when_muted_by_device(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test muting a hub muted by its remote leaves its volume alone."""
    push(mock_client, STATE.evolve(muted=True))
    await hass.async_block_till_done()
    await mute(hass, True)
    mock_client.async_set_volume.assert_not_awaited()

    push(mock_client, STATE)
    await hass.async_block_till_done()
    assert muted_shown(hass) is False


async def test_mute_refused_while_volume_unknown(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test mute is refused before the hub has reported its volume."""
    push(mock_client, STATE.evolve(volume=None))
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError) as err:
        await mute(hass, True)
    assert err.value.translation_key == "volume_unknown"
    mock_client.async_set_volume.assert_not_awaited()


async def test_mute_not_recorded_after_a_volume_change(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test a volume set elsewhere right after zero is confirmed cancels the mute."""

    async def set_volume(level: int) -> None:
        push(mock_client, STATE.evolve(volume=level))
        push(mock_client, STATE.evolve(volume=15))

    mock_client.async_set_volume.side_effect = set_volume
    await mute(hass, True)
    assert muted_shown(hass) is False

    mock_client.async_set_volume.reset_mock()
    await mute(hass, False)
    mock_client.async_set_volume.assert_not_awaited()


@pytest.mark.usefixtures("hub_volume")
async def test_unmute_refused_when_also_muted_by_device(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test a hub also muted by its remote keeps the saved volume for later."""
    await mute(hass, True)
    push(mock_client, mock_client.state.evolve(muted=True))
    await hass.async_block_till_done()
    mock_client.async_set_volume.reset_mock()
    with pytest.raises(ServiceValidationError) as err:
        await mute(hass, False)
    assert err.value.translation_key == "muted_by_device"
    mock_client.async_set_volume.assert_not_awaited()

    push(mock_client, mock_client.state.evolve(muted=False))
    await hass.async_block_till_done()
    await mute(hass, False)
    mock_client.async_set_volume.assert_awaited_once_with(STATE.volume)


@pytest.mark.usefixtures("hub_volume")
async def test_mute_kept_across_reload(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test a simulated mute survives a reload while the hub stays at zero."""
    await mute(hass, True)
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert muted_shown(hass) is True

    mock_client.async_set_volume.reset_mock()
    await mute(hass, False)
    mock_client.async_set_volume.assert_awaited_once_with(STATE.volume)


@pytest.mark.usefixtures("hub_volume")
async def test_mute_dropped_across_reload_after_a_volume_change(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test a saved volume is not taken back if the hub is no longer at zero."""
    await mute(hass, True)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    mock_client.state = STATE.evolve(volume=15)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert muted_shown(hass) is False

    mock_client.async_set_volume.reset_mock()
    await mute(hass, False)
    mock_client.async_set_volume.assert_not_awaited()


@pytest.mark.parametrize(("reported", "muted"), [(0, True), (15, False)])
@pytest.mark.usefixtures("hub_volume")
async def test_mute_decided_on_first_volume_report_after_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    reported: int,
    muted: bool,
) -> None:
    """Test the hub's first volume report decides whether a saved mute is kept.

    The hub is available a few milliseconds before it reports its volume.
    """
    await mute(hass, True)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    mock_client.state = STATE.evolve(volume=None)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert muted_shown(hass) is False

    push(mock_client, STATE.evolve(volume=reported))
    await hass.async_block_till_done()
    assert muted_shown(hass) is muted


@pytest.mark.usefixtures("hub_volume")
async def test_mute_kept_across_reload_before_volume_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test a saved volume survives a second reload before the hub reports one."""
    await mute(hass, True)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    mock_client.state = STATE.evolve(volume=None)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    push(mock_client, STATE.evolve(volume=0))
    await hass.async_block_till_done()
    mock_client.async_set_volume.reset_mock()
    await mute(hass, False)
    mock_client.async_set_volume.assert_awaited_once_with(STATE.volume)


@pytest.mark.usefixtures("hub_volume")
async def test_unmute_refused_until_restored_mute_is_decided(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test unmute waits for the hub's first volume report after a reload."""
    await mute(hass, True)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    mock_client.state = STATE.evolve(volume=None)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_client.async_set_volume.reset_mock()
    with pytest.raises(ServiceValidationError) as err:
        await mute(hass, False)
    assert err.value.translation_key == "volume_unknown"
    mock_client.async_set_volume.assert_not_awaited()

    push(mock_client, STATE.evolve(volume=0))
    await hass.async_block_till_done()
    await mute(hass, False)
    mock_client.async_set_volume.assert_awaited_once_with(STATE.volume)
