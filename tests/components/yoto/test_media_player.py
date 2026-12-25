"""Tests for the Yoto media player platform."""

from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion
from yoto_api import Chapter, NoTrackPlayingError, Track, YotoError

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
)
from homeassistant.components.yoto.const import DOMAIN
from homeassistant.components.yoto.services import YotoService, YotoServiceArgument
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

ENTITY_ID = "media_player.nursery_yoto"

pytestmark = pytest.mark.usefixtures("setup_credentials")


def _build_chapters(structure: list[tuple[str, int]]) -> dict[str, Chapter]:
    """Build chapters from a list of ``(chapter_title, track_count)`` tuples."""
    chapters = {}
    for index, (title, track_count) in enumerate(structure, start=1):
        chapter_key = f"{index:02d}"
        chapters[chapter_key] = Chapter(
            key=chapter_key,
            title=title,
            icon=f"https://example.test/ch{chapter_key}.png",
            tracks={
                f"{chapter_key}-{track:02d}": Track(
                    key=f"{chapter_key}-{track:02d}",
                    title=f"{title} - Track {track}",
                    duration=60,
                )
                for track in range(1, track_count + 1)
            },
        )
    return chapters


@pytest.mark.usefixtures("mock_token_hex", "mock_yoto_client")
async def test_entity_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Snapshot the media player entity state."""
    freezer.move_to("2026-05-08T12:00:00+00:00")
    with patch("homeassistant.components.yoto.PLATFORMS", [Platform.MEDIA_PLAYER]):
        await setup_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("service", "method"),
    [
        (MediaPlayerService.MEDIA_PLAY, "resume"),
        (MediaPlayerService.MEDIA_PAUSE, "pause"),
        (MediaPlayerService.MEDIA_STOP, "stop"),
        (MediaPlayerService.MEDIA_NEXT_TRACK, "next_track"),
        (MediaPlayerService.MEDIA_PREVIOUS_TRACK, "previous_track"),
    ],
)
async def test_playback_commands(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    method: str,
) -> None:
    """Playback service calls reach the client."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    getattr(mock_yoto_client, method).assert_called_once_with("player-test")


async def test_set_volume(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Volume is forwarded as an integer 0-100."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5},
        blocking=True,
    )

    mock_yoto_client.set_volume.assert_called_once_with("player-test", 50)


async def test_seek(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Seek delegates to the client with the integer position."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_SEEK,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SEEK_POSITION: 30},
        blocking=True,
    )

    mock_yoto_client.seek.assert_called_once_with("player-test", 30)


async def test_state_unavailable_when_offline(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """When the player reports offline the entity is unavailable."""
    player = next(iter(mock_yoto_client.players.values()))
    player.is_online = False

    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_no_card_metadata_when_card_id_missing(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Card metadata properties return None when no card is active."""
    player = next(iter(mock_yoto_client.players.values()))
    player.last_event.card_id = None

    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert "media_album_name" not in state.attributes
    assert "media_artist" not in state.attributes
    assert "entity_picture" not in state.attributes


async def test_state_idle_before_first_event(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A freshly-online player with no playback event yet reports IDLE."""
    player = next(iter(mock_yoto_client.players.values()))
    player.last_event.playback_status = None

    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == MediaPlayerState.IDLE


@pytest.mark.parametrize(
    ("media_content_id", "expected_call"),
    [
        (
            "yoto://card/card-test",
            {"chapter_key": None, "track_key": None, "seconds_in": None},
        ),
        (
            "yoto://card/card-test/01",
            {"chapter_key": "01", "track_key": "01-INT", "seconds_in": 0},
        ),
        (
            "yoto://card/card-test/01/01-INT",
            {"chapter_key": "01", "track_key": "01-INT", "seconds_in": 0},
        ),
    ],
)
async def test_play_media(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    media_content_id: str,
    expected_call: dict[str, Any],
) -> None:
    """play_media routes a yoto:// URI to the right play_card call."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            "media_content_type": "music",
            "media_content_id": media_content_id,
        },
        blocking=True,
    )

    mock_yoto_client.play_card.assert_called_once_with(
        "player-test", "card-test", **expected_call
    )


@pytest.mark.usefixtures("mock_yoto_client")
@pytest.mark.parametrize(
    "media_content_id",
    [
        pytest.param("spotify:track:abc", id="wrong_scheme"),
        pytest.param("yoto://card-test/01", id="missing_card_prefix"),
        pytest.param("yoto://card/", id="missing_card_id"),
        pytest.param("yoto://card/card-test/01/01-INT/extra", id="too_many_segments"),
        pytest.param("yoto://card/card-test//01-INT", id="empty_segment"),
        pytest.param("yoto://group/group-test", id="group_uri_not_playable"),
    ],
)
async def test_play_media_invalid_uri_raises(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    media_content_id: str,
) -> None:
    """A media_id that isn't a complete yoto:// URI is rejected."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                "media_content_type": "music",
                "media_content_id": media_content_id,
            },
            blocking=True,
        )


@pytest.mark.parametrize(
    "media_content_id",
    [
        pytest.param("yoto://card/does-not-exist", id="unknown_card"),
        pytest.param("yoto://card/card-test/does-not-exist", id="unknown_chapter"),
        pytest.param("yoto://card/card-test/01/does-not-exist", id="unknown_track"),
    ],
)
async def test_play_media_unknown_target_raises(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    media_content_id: str,
) -> None:
    """A yoto:// URI pointing at unknown content is rejected."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                "media_content_type": "music",
                "media_content_id": media_content_id,
            },
            blocking=True,
        )

    mock_yoto_client.play_card.assert_not_called()


async def test_play_media_card_detail_failure_raises(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A failure fetching card chapters surfaces as HomeAssistantError."""
    card = mock_yoto_client.library["card-test"]
    card.chapters = {}
    mock_yoto_client.update_card_detail.side_effect = YotoError("offline")

    await setup_integration(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                "media_content_type": "music",
                "media_content_id": "yoto://card/card-test/01",
            },
            blocking=True,
        )

    mock_yoto_client.play_card.assert_not_called()


@pytest.mark.usefixtures("mock_yoto_client")
async def test_browse_media_root_lists_cards_and_groups(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Browsing the root lists every library card followed by every group."""
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {"id": 1, "type": "media_player/browse_media", "entity_id": ENTITY_ID}
    )
    response = await client.receive_json()

    assert response["success"]
    children = response["result"]["children"]
    assert [c["title"] for c in children] == ["Outer Space", "Bedtime"]
    assert children[0]["media_content_id"] == "yoto://card/card-test"
    assert children[0]["can_play"] is True
    assert children[0]["thumbnail"] == "https://example.test/cover.jpg"
    assert children[1]["media_content_id"] == "yoto://group/group-test"
    assert children[1]["thumbnail"] == "https://example.test/group.jpg"
    assert children[1]["can_play"] is False
    assert children[1]["can_expand"] is True


async def test_browse_group_lists_cards(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yoto_client: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Browsing a group lists its member cards."""
    mock_yoto_client.groups["group-test"].image_url = None
    mock_yoto_client.library["card-test"].cover_image_large = None
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "music",
            "media_content_id": "yoto://group/group-test",
        }
    )
    response = await client.receive_json()

    assert response["success"]
    result = response["result"]
    assert result["children_media_class"] == "album"
    assert result["thumbnail"] == "/api/brands/integration/yoto/logo.png"
    children = result["children"]
    assert [c["title"] for c in children] == ["Outer Space"]
    assert children[0]["media_content_id"] == "yoto://card/card-test"
    assert children[0]["thumbnail"] == "/api/brands/integration/yoto/logo.png"


async def test_browse_group_skips_cards_missing_from_library(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yoto_client: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """A group may reference cards absent from the library; those are skipped."""
    mock_yoto_client.groups["group-test"].card_ids = ["card-test", "missing-card"]
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "music",
            "media_content_id": "yoto://group/group-test",
        }
    )
    response = await client.receive_json()

    assert response["success"]
    children = response["result"]["children"]
    assert [c["title"] for c in children] == ["Outer Space"]


@pytest.mark.usefixtures("mock_yoto_client")
async def test_browse_unknown_group_raises(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Browsing a group that's not in the library returns a browse error."""
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "music",
            "media_content_id": "yoto://group/does-not-exist",
        }
    )
    response = await client.receive_json()
    assert response["success"] is False


@pytest.mark.usefixtures("mock_yoto_client")
@pytest.mark.parametrize(
    "media_content_id",
    [
        pytest.param("yoto://group/", id="missing_group_id"),
        pytest.param("yoto://group/group-test/extra", id="too_many_segments"),
    ],
)
async def test_browse_invalid_group_uri_raises(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    media_content_id: str,
) -> None:
    """A malformed yoto://group/ URI returns a browse error."""
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "music",
            "media_content_id": media_content_id,
        }
    )
    response = await client.receive_json()
    assert response["success"] is False


async def test_browse_card_with_multiple_chapters_and_multiple_tracks(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """N-N: multi-chapter card, multi-track chapters: list expandable chapters."""
    card = mock_yoto_client.library["card-test"]
    card.chapters = _build_chapters([("Intro", 2), ("Planets", 3)])

    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "music",
            "media_content_id": "yoto://card/card-test",
        }
    )
    response = await client.receive_json()

    assert response["success"]
    children = response["result"]["children"]
    assert [c["title"] for c in children] == ["Intro", "Planets"]
    assert all(c["can_expand"] for c in children)


async def test_browse_card_with_multiple_chapters_and_single_track(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """N-1: multi-chapter card, single-track chapters: list non-expandable chapters."""
    card = mock_yoto_client.library["card-test"]
    card.chapters = _build_chapters([("Song A", 1), ("Song B", 1), ("Song C", 1)])

    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "music",
            "media_content_id": "yoto://card/card-test",
        }
    )
    response = await client.receive_json()

    assert response["success"]
    children = response["result"]["children"]
    assert [c["title"] for c in children] == ["Song A", "Song B", "Song C"]
    assert not any(c["can_expand"] for c in children)


async def test_browse_card_with_single_chapter_collapses_to_tracks(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """1-N: single-chapter card expands straight to tracks (skips chapter level)."""
    card = mock_yoto_client.library["card-test"]
    card.chapters = _build_chapters([("Only chapter", 3)])

    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "music",
            "media_content_id": "yoto://card/card-test",
        }
    )
    response = await client.receive_json()

    assert response["success"]
    children = response["result"]["children"]
    assert [c["title"] for c in children] == [
        "Only chapter - Track 1",
        "Only chapter - Track 2",
        "Only chapter - Track 3",
    ]
    assert children[0]["media_content_id"] == "yoto://card/card-test/01/01-01"


@pytest.mark.usefixtures("mock_yoto_client")
async def test_browse_media_chapter_shows_tracks(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Browsing a chapter lists its tracks."""
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "playlist",
            "media_content_id": "yoto://card/card-test/01",
        }
    )
    response = await client.receive_json()

    assert response["success"]
    children = response["result"]["children"]
    assert [c["title"] for c in children] == ["Welcome", "The Story Begins"]
    assert children[0]["media_content_id"] == "yoto://card/card-test/01/01-INT"


async def test_browse_media_fetches_card_detail_lazily(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Browsing a card without loaded chapters triggers update_card_detail."""
    card = mock_yoto_client.library["card-test"]
    card.chapters = {}

    async def _populate(card_id: str) -> None:
        card.chapters = {"01": Chapter(key="01", title="Intro", tracks={})}

    mock_yoto_client.update_card_detail.side_effect = _populate

    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "album",
            "media_content_id": "yoto://card/card-test",
        }
    )
    response = await client.receive_json()

    assert response["success"]
    mock_yoto_client.update_card_detail.assert_called_once_with("card-test")


@pytest.mark.usefixtures("mock_yoto_client")
async def test_browse_media_unknown_card_raises(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Browsing a card that's not in the library returns a browse error."""
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "album",
            "media_content_id": "yoto://card/does-not-exist",
        }
    )
    response = await client.receive_json()
    assert response["success"] is False


@pytest.mark.usefixtures("mock_yoto_client")
async def test_browse_media_unknown_chapter_raises(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Browsing a chapter that's not in the card returns a browse error."""
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "playlist",
            "media_content_id": "yoto://card/card-test/does-not-exist",
        }
    )
    response = await client.receive_json()
    assert response["success"] is False


async def test_browse_media_card_detail_failure_raises(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """A failure fetching card chapters bubbles up as a browse error."""
    card = mock_yoto_client.library["card-test"]
    card.chapters = {}
    mock_yoto_client.update_card_detail.side_effect = YotoError("offline")

    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "album",
            "media_content_id": "yoto://card/card-test",
        }
    )
    response = await client.receive_json()
    assert response["success"] is False


@pytest.mark.parametrize(
    ("client_method", "service", "service_data"),
    [
        pytest.param("pause", MediaPlayerService.MEDIA_PAUSE, {}, id="playback"),
        pytest.param(
            "play_card",
            MediaPlayerService.PLAY_MEDIA,
            {
                "media_content_type": "music",
                "media_content_id": "yoto://card/card-test",
            },
            id="play_media",
        ),
    ],
)
async def test_command_error_raises(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    client_method: str,
    service: str,
    service_data: dict[str, Any],
) -> None:
    """Yoto command failures surface as HomeAssistantError."""
    await setup_integration(hass, mock_config_entry)
    getattr(mock_yoto_client, client_method).side_effect = YotoError("nope")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
            blocking=True,
        )


@pytest.mark.parametrize(
    "service_data",
    [
        pytest.param({YotoServiceArgument.DURATION: {"minutes": 30}}, id="duration"),
        pytest.param(
            {
                YotoServiceArgument.MODE: "duration",
                YotoServiceArgument.DURATION: {"minutes": 30},
            },
            id="duration_mode",
        ),
    ],
)
async def test_set_sleep_timer_duration(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    service_data: dict[str, Any],
) -> None:
    """Duration mode sends the duration in seconds."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        DOMAIN,
        YotoService.SET_SLEEP_TIMER,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    mock_yoto_client.set_sleep_timer.assert_called_once_with("player-test", 1800)


async def test_clear_sleep_timer(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Clearing the sleep timer reaches the client."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        DOMAIN,
        YotoService.CLEAR_SLEEP_TIMER,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_yoto_client.clear_sleep_timer.assert_called_once_with("player-test")


async def test_set_sleep_timer_end_of_track(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """End of track mode lets the library time the current track."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        DOMAIN,
        YotoService.SET_SLEEP_TIMER,
        {TargetKey.ENTITY_ID: ENTITY_ID, YotoServiceArgument.MODE: "end_of_track"},
        blocking=True,
    )

    mock_yoto_client.set_sleep_timer_end_of_track.assert_called_once_with("player-test")
    mock_yoto_client.set_sleep_timer.assert_not_called()


@pytest.mark.parametrize(
    ("side_effect", "expected_error"),
    [
        pytest.param(
            NoTrackPlayingError("no track"), ServiceValidationError, id="no_track"
        ),
        pytest.param(YotoError("nope"), HomeAssistantError, id="sleep_timer_failed"),
    ],
)
async def test_set_sleep_timer_end_of_track_error(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
    expected_error: type[Exception],
) -> None:
    """End of track errors surface as Home Assistant errors."""
    await setup_integration(hass, mock_config_entry)
    mock_yoto_client.set_sleep_timer_end_of_track.side_effect = side_effect

    with pytest.raises(expected_error):
        await hass.services.async_call(
            DOMAIN,
            YotoService.SET_SLEEP_TIMER,
            {TargetKey.ENTITY_ID: ENTITY_ID, YotoServiceArgument.MODE: "end_of_track"},
            blocking=True,
        )


@pytest.mark.parametrize(
    "service_data",
    [
        pytest.param({}, id="missing_duration"),
        pytest.param(
            {YotoServiceArgument.MODE: "duration"}, id="duration_mode_without_duration"
        ),
        pytest.param(
            {YotoServiceArgument.DURATION: {"seconds": 0}}, id="zero_duration"
        ),
        pytest.param(
            {
                YotoServiceArgument.MODE: "end_of_track",
                YotoServiceArgument.DURATION: {"minutes": 5},
            },
            id="end_of_track_with_duration",
        ),
        pytest.param({YotoServiceArgument.MODE: "unknown"}, id="unknown_mode"),
    ],
)
async def test_set_sleep_timer_invalid(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    service_data: dict[str, Any],
) -> None:
    """Invalid sleep timer requests are rejected."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            YotoService.SET_SLEEP_TIMER,
            {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
            blocking=True,
        )

    mock_yoto_client.set_sleep_timer.assert_not_called()


async def test_sleep_timer_command_error(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A failing sleep timer command surfaces as HomeAssistantError."""
    await setup_integration(hass, mock_config_entry)
    mock_yoto_client.set_sleep_timer.side_effect = YotoError("nope")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            YotoService.SET_SLEEP_TIMER,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                YotoServiceArgument.DURATION: {"minutes": 5},
            },
            blocking=True,
        )
