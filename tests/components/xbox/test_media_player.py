"""Test the Xbox media_player platform."""

from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from httpx2 import HTTPStatusError, RequestError, TimeoutException
import pytest
from pytest_homeassistant.common import (
    AsyncMock,
    Mock,
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
    snapshot_platform,
)
from pytest_homeassistant.typing import MagicMock, WebSocketGenerator
from pythonxbox.api.provider.catalog.models import CatalogResponse
from pythonxbox.api.provider.smartglass.models import (
    CommandResponse,
    SmartglassConsoleList,
    SmartglassConsoleStatus,
    VolumeDirection,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
    MediaType,
)
from homeassistant.components.media_player.const import MediaPlayerEntityStateAttribute
from homeassistant.components.xbox import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er


@pytest.fixture(autouse=True)
def media_player_only() -> Generator[None]:
    """Enable only the media_player platform."""
    with patch(
        "homeassistant.components.xbox.PLATFORMS",
        [Platform.MEDIA_PLAYER],
    ):
        yield


@pytest.fixture(autouse=True)
def mock_token() -> Generator[MagicMock]:
    """Mock token generator."""
    with patch(
        "secrets.token_hex", return_value="mock_token_0123456789abcdef01234"
    ) as token:
        yield token


@pytest.mark.parametrize(
    ("fixture_status", "fixture_catalog"),
    [
        ("smartglass_console_status.json", "catalog_product_lookup.json"),
        ("smartglass_console_status_idle.json", "catalog_product_lookup.json"),
        ("smartglass_console_status_livetv.json", "catalog_product_lookup_livetv.json"),
    ],
    ids=["app", "idle", "livetvapp"],
)
async def test_media_players(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    xbox_live_client: AsyncMock,
    fixture_status: str,
    fixture_catalog: str | None,
) -> None:
    """Test setup of the Xbox media player platform."""

    xbox_live_client.smartglass.get_console_status.return_value = (
        SmartglassConsoleStatus(
            **await async_load_json_object_fixture(hass, fixture_status, DOMAIN)  # pyright: ignore[reportArgumentType]
        )
    )
    xbox_live_client.catalog.get_product_from_alternate_id.return_value = (
        CatalogResponse(
            **await async_load_json_object_fixture(hass, fixture_catalog, DOMAIN)  # pyright: ignore[reportArgumentType]
        )
    )

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    "focus_app_aumid",
    [
        pytest.param("", id="no-focused-app"),
        pytest.param("Unknown.Package!App", id="catalog-miss"),
    ],
)
async def test_app_id_without_catalog_metadata(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    xbox_live_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    focus_app_aumid: str,
) -> None:
    """Expose focus changes even when catalog metadata is unavailable."""
    status = SmartglassConsoleStatus.model_validate(
        await async_load_json_object_fixture(
            hass, "smartglass_console_status.json", DOMAIN
        )
    )
    status.focus_app_aumid = focus_app_aumid
    xbox_live_client.smartglass.get_console_status.return_value = status
    catalog = CatalogResponse.model_validate(
        await async_load_json_object_fixture(
            hass, "catalog_product_lookup.json", DOMAIN
        )
    )
    catalog.products = []
    xbox_live_client.catalog.get_product_from_alternate_id.return_value = catalog

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get("media_player.xone")) is not None
    assert state.state == MediaPlayerState.ON
    assert state.attributes[MediaPlayerEntityStateAttribute.APP_ID] == focus_app_aumid
    assert MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID not in state.attributes
    assert MediaPlayerEntityStateAttribute.MEDIA_TITLE not in state.attributes

    xbox_live_client.smartglass.get_console_status.return_value = status.model_copy(
        update={"focus_app_aumid": "Another.Package!App"}
    )
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get("media_player.xone")) is not None
    assert state.state == MediaPlayerState.ON
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.APP_ID]
        == "Another.Package!App"
    )
    assert MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID not in state.attributes
    assert MediaPlayerEntityStateAttribute.MEDIA_TITLE not in state.attributes


async def test_media_player_added_before_console_status(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    xbox_live_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a console that appears before it has been polled for status.

    The status coordinator only polls consoles an entity has registered for, so
    a console added at runtime has no status data when its entity is created.
    """

    xbox_live_client.smartglass.get_console_list.return_value = SmartglassConsoleList(
        **await async_load_json_object_fixture(
            hass, "smartglass_console_list_empty.json", DOMAIN
        )  # pyright: ignore[reportArgumentType]
    )

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert not config_entry.runtime_data.status.data

    xbox_live_client.smartglass.get_console_list.return_value = SmartglassConsoleList(
        **await async_load_json_object_fixture(
            hass, "smartglass_console_list.json", DOMAIN
        )  # pyright: ignore[reportArgumentType]
    )

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert "Error adding entity" not in caplog.text
    assert entity_registry.async_get("media_player.xonex") is not None
    assert (state := hass.states.get("media_player.xonex")) is not None
    assert state.state == STATE_UNAVAILABLE

    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get("media_player.xonex")) is not None
    assert state.state != STATE_UNAVAILABLE


async def test_media_player_unavailable_on_failed_update(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    xbox_live_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the media player becomes unavailable when a status update fails."""

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get("media_player.xonex")) is not None
    assert state.state != STATE_UNAVAILABLE

    xbox_live_client.smartglass.get_console_status.side_effect = TimeoutException(
        "timeout"
    )
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get("media_player.xonex")) is not None
    assert state.state == STATE_UNAVAILABLE

    xbox_live_client.smartglass.get_console_status.side_effect = None
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get("media_player.xonex")) is not None
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("xbox_live_client")
async def test_browse_media(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test async_browse_media."""

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.xone",
        }
    )

    response = await client.receive_json()
    assert response["success"]

    assert response["result"] == snapshot(name="library")

    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.xone",
            "media_content_id": "App",
            "media_content_type": "app",
        }
    )

    response = await client.receive_json()
    assert response["success"]

    assert response["result"] == snapshot(name="apps")

    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.xone",
            "media_content_id": "Game",
            "media_content_type": "game",
        }
    )

    response = await client.receive_json()
    assert response["success"]

    assert response["result"] == snapshot(name="games")


@pytest.mark.parametrize(
    ("service", "service_args", "call_method", "call_args"),
    [
        (MediaPlayerService.TURN_ON, {}, "wake_up", ()),
        (MediaPlayerService.TURN_OFF, {}, "turn_off", ()),
        (
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: False},
            "unmute",
            (),
        ),
        (
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
            "mute",
            (),
        ),
        (MediaPlayerService.VOLUME_UP, {}, "volume", (VolumeDirection.Up,)),
        (MediaPlayerService.VOLUME_DOWN, {}, "volume", (VolumeDirection.Down,)),
        (MediaPlayerService.MEDIA_PLAY, {}, "play", ()),
        (MediaPlayerService.MEDIA_PAUSE, {}, "pause", ()),
        (MediaPlayerService.MEDIA_PREVIOUS_TRACK, {}, "previous", ()),
        (MediaPlayerService.MEDIA_NEXT_TRACK, {}, "next", ()),
        (
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.APP,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "Home",
            },
            "go_home",
            (),
        ),
        (
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.APP,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "327370029",
            },
            "launch_app",
            ("327370029",),
        ),
    ],
)
async def test_media_player_actions(
    hass: HomeAssistant,
    xbox_live_client: AsyncMock,
    config_entry: MockConfigEntry,
    service: str,
    service_args: dict[str, Any],
    call_method: str,
    call_args: set[Any],
) -> None:
    """Test media player actions."""

    xbox_live_client.smartglass.get_console_status.return_value = (
        SmartglassConsoleStatus(
            **await async_load_json_object_fixture(
                hass, "smartglass_console_status_playing.json", DOMAIN
            )  # pyright: ignore[reportArgumentType]
        )
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        target={TargetKey.ENTITY_ID: "media_player.xone", **service_args},
        blocking=True,
    )

    getattr(xbox_live_client.smartglass, call_method).assert_called_once_with(
        "HIJKLMN", *call_args
    )


@pytest.mark.parametrize(
    ("service", "service_args", "call_method"),
    [
        (MediaPlayerService.TURN_ON, {}, "wake_up"),
        (MediaPlayerService.TURN_OFF, {}, "turn_off"),
        (
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: False},
            "unmute",
        ),
        (
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
            "mute",
        ),
        (MediaPlayerService.VOLUME_UP, {}, "volume"),
        (MediaPlayerService.VOLUME_DOWN, {}, "volume"),
        (MediaPlayerService.MEDIA_PLAY, {}, "play"),
        (MediaPlayerService.MEDIA_PAUSE, {}, "pause"),
        (MediaPlayerService.MEDIA_PREVIOUS_TRACK, {}, "previous"),
        (MediaPlayerService.MEDIA_NEXT_TRACK, {}, "next"),
        (
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.APP,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "Home",
            },
            "go_home",
        ),
        (
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.APP,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "327370029",
            },
            "launch_app",
        ),
    ],
)
@pytest.mark.parametrize(
    ("exception", "translation_key"),
    [
        (TimeoutException(""), "timeout_exception"),
        (RequestError("", request=Mock()), "request_exception"),
        (HTTPStatusError("", request=Mock(), response=Mock()), "request_exception"),
    ],
)
async def test_media_player_action_exceptions(
    hass: HomeAssistant,
    xbox_live_client: AsyncMock,
    config_entry: MockConfigEntry,
    service: str,
    service_args: dict[str, Any],
    call_method: str,
    exception: Exception,
    translation_key: str,
) -> None:
    """Test media player action exceptions."""

    xbox_live_client.smartglass.get_console_status.return_value = (
        SmartglassConsoleStatus(
            **await async_load_json_object_fixture(
                hass, "smartglass_console_status_playing.json", DOMAIN
            )  # pyright: ignore[reportArgumentType]
        )
    )

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    getattr(xbox_live_client.smartglass, call_method).side_effect = exception

    with pytest.raises(HomeAssistantError) as e:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            target={TargetKey.ENTITY_ID: "media_player.xone", **service_args},
            blocking=True,
        )
    assert e.value.translation_key == translation_key


async def test_media_player_turn_on_failed(
    hass: HomeAssistant,
    xbox_live_client: AsyncMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test media player turn on failed."""

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    xbox_live_client.smartglass.wake_up.return_value = CommandResponse(
        **await async_load_json_object_fixture(
            hass, "smartglass_command_response_error.json", DOMAIN
        )  # type: ignore[reportArgumentType]
    )

    with pytest.raises(HomeAssistantError) as e:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.TURN_ON,
            target={TargetKey.ENTITY_ID: "media_player.xone"},
            blocking=True,
        )
    assert e.value.translation_key == "turn_on_failed"
