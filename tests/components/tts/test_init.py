"""The tests for the TTS component."""

import asyncio
from collections.abc import AsyncGenerator, Callable
import errno
from http import HTTPStatus
import io
import os
from pathlib import Path
import tempfile
import time
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch
import wave

from freezegun.api import FrozenDateTimeFactory
import mutagen
from mutagen.id3 import TIT2, TPE1, Encoding
import pytest
from pytest_homeassistant.common import (
    MockModule,
    async_fire_time_changed,
    async_mock_service,
    import_and_test_deprecated_constant_enum,
    load_fixture_bytes,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.components import ffmpeg, tts
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
)
from homeassistant.components.tts import (
    DOMAIN,
    TextToSpeechCommonOption,
    TextToSpeechService,
)
from homeassistant.components.tts.const import (
    DEFAULT_TIME_MEMORY,
    TextToSpeechServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNKNOWN, CommonServiceArgument, TargetKey
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.async_ import run_callback_threadsafe

from .common import (
    DEFAULT_LANG,
    MOCK_DATA,
    TEST_DOMAIN,
    MockResultStream,
    MockTTS,
    MockTTSEntity,
    MockTTSProvider,
    get_media_source_url,
    mock_config_entry_setup,
    mock_setup,
    retrieve_media,
)

ORIG_WRITE_TAGS = tts.SpeechManager.write_tags


async def get_stream_data(stream: tts.ResultStream) -> bytes:
    """Get all data of a result stream."""
    return b"".join([chunk async for chunk in stream.async_stream_result()])


async def test_config_entry_unload(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_tts_entity: MockTTSEntity,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test we can unload config entry."""
    entity_id = f"{tts.DOMAIN}.{TEST_DOMAIN}"
    state = hass.states.get(entity_id)
    assert state is None

    config_entry = await mock_config_entry_setup(hass, mock_tts_entity)
    assert config_entry.state is ConfigEntryState.LOADED
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN

    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    now = dt_util.utcnow()
    freezer.move_to(now)
    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        {
            TargetKey.ENTITY_ID: entity_id,
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
        },
        blocking=True,
    )
    assert len(calls) == 1

    assert (
        await retrieve_media(
            hass,
            hass_client,
            calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID],
        )
        == HTTPStatus.OK
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == now.isoformat()

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    state = hass.states.get(entity_id)
    assert state is None


@pytest.mark.parametrize(
    "setup", ["mock_setup", "mock_config_entry_setup"], indirect=True
)
async def test_setup_component(hass: HomeAssistant, setup: str) -> None:
    """Set up a TTS platform with defaults."""
    assert hass.services.has_service(tts.DOMAIN, "clear_cache")
    assert f"test.{tts.DOMAIN}" in hass.config.components


@pytest.mark.parametrize("init_tts_cache_dir_side_effect", [OSError(2, "No access")])
@pytest.mark.parametrize(
    "setup", ["mock_setup", "mock_config_entry_setup"], indirect=True
)
async def test_setup_component_no_access_cache_folder(
    hass: HomeAssistant, mock_tts_init_cache_dir: MagicMock, setup: str
) -> None:
    """Set up a TTS platform with defaults."""
    assert not hass.services.has_service(tts.DOMAIN, "test_say")
    assert not hass.services.has_service(tts.DOMAIN, "clear_cache")


@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and call service."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )

    with patch(
        "homeassistant.components.tts.secrets.token_urlsafe", return_value="test_token"
    ):
        assert len(calls) == 1
        assert calls[0].data[MediaPlayerServiceArgument.ANNOUNCE] is True
        assert (
            calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE]
            == MediaType.MUSIC
        )
        assert await get_media_source_url(
            hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
        ) == ("/api/tts_proxy/test_token.mp3")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert (
            mock_tts_cache_dir
            / (
                "42f18378fd4393d18c8dd11d03fa9563c1e54491"
                f"_en-us_-_{expected_url_suffix}.mp3"
            )
        ).is_file()


@pytest.mark.parametrize(
    ("mock_provider", "mock_tts_entity"),
    [(MockTTSProvider("de_DE"), MockTTSEntity("de_DE"))],
)
@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_default_language(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform with default language and call service."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    assert len(calls) == 1
    assert (
        calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE] == MediaType.MUSIC
    )

    with patch(
        "homeassistant.components.tts.secrets.token_urlsafe", return_value="test_token"
    ):
        assert await get_media_source_url(
            hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
        ) == ("/api/tts_proxy/test_token.mp3")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert (
            mock_tts_cache_dir
            / (
                f"42f18378fd4393d18c8dd11d03fa9563c1e54491_de-de_-_{expected_url_suffix}.mp3"
            )
        ).is_file()


@pytest.mark.parametrize(
    ("mock_provider", "mock_tts_entity"),
    [(MockTTSProvider("en_US"), MockTTSEntity("en_US"))],
)
@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_default_special_language(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform with default special language and call service."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    assert len(calls) == 1
    assert (
        calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE] == MediaType.MUSIC
    )

    with patch(
        "homeassistant.components.tts.secrets.token_urlsafe", return_value="test_token"
    ):
        assert await get_media_source_url(
            hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
        ) == ("/api/tts_proxy/test_token.mp3")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert (
            mock_tts_cache_dir
            / (
                "42f18378fd4393d18c8dd11d03fa9563c1e54491"
                f"_en-us_-_{expected_url_suffix}.mp3"
            )
        ).is_file()


@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "de_DE",
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "de_DE",
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_language(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and call service with language."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    assert len(calls) == 1
    assert (
        calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE] == MediaType.MUSIC
    )

    with patch(
        "homeassistant.components.tts.secrets.token_urlsafe", return_value="test_token"
    ):
        assert await get_media_source_url(
            hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
        ) == ("/api/tts_proxy/test_token.mp3")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert (
            mock_tts_cache_dir
            / (
                "42f18378fd4393d18c8dd11d03fa9563c1e54491"
                f"_de-de_-_{expected_url_suffix}.mp3"
            )
        ).is_file()


@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "lang",
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "lang",
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_wrong_language(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and call service."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    with pytest.raises(ServiceValidationError, match="Language lang is not supported"):
        await hass.services.async_call(
            tts.DOMAIN,
            tts_service,
            service_data,
            blocking=True,
        )
    assert len(calls) == 0
    assert not (
        mock_tts_cache_dir
        / f"42f18378fd4393d18c8dd11d03fa9563c1e54491_lang_-_{expected_url_suffix}.mp3"
    ).is_file()


@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "de_DE",
                TextToSpeechServiceArgument.OPTIONS: {"voice": "alex", "age": 5},
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "de_DE",
                TextToSpeechServiceArgument.OPTIONS: {"voice": "alex", "age": 5},
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_options(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and call service with options."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    opt_hash = tts._hash_options({"voice": "alex", "age": 5})

    assert len(calls) == 1
    assert (
        calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE] == MediaType.MUSIC
    )

    with patch(
        "homeassistant.components.tts.secrets.token_urlsafe", return_value="test_token"
    ):
        assert await get_media_source_url(
            hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
        ) == ("/api/tts_proxy/test_token.mp3")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert (
            mock_tts_cache_dir
            / (
                "42f18378fd4393d18c8dd11d03fa9563c1e54491"
                f"_de-de_{opt_hash}_{expected_url_suffix}.mp3"
            )
        ).is_file()


class MockProviderWithDefaults(MockTTSProvider):
    """Mock provider with default options."""

    @property
    def default_options(self):
        """Return a mapping with the default options."""
        return {"voice": "alex"}


class MockEntityWithDefaults(MockTTSEntity):
    """Mock entity with default options."""

    _attr_default_options = {"voice": "alex"}


@pytest.mark.parametrize(
    ("mock_provider", "mock_tts_entity"),
    [(MockProviderWithDefaults(DEFAULT_LANG), MockEntityWithDefaults(DEFAULT_LANG))],
)
@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "de_DE",
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "de_DE",
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_default_options(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and call service with default options."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    opt_hash = tts._hash_options({"voice": "alex"})

    assert len(calls) == 1
    assert (
        calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE] == MediaType.MUSIC
    )

    with patch(
        "homeassistant.components.tts.secrets.token_urlsafe", return_value="test_token"
    ):
        assert await get_media_source_url(
            hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
        ) == ("/api/tts_proxy/test_token.mp3")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert (
            mock_tts_cache_dir
            / (
                "42f18378fd4393d18c8dd11d03fa9563c1e54491"
                f"_de-de_{opt_hash}_{expected_url_suffix}.mp3"
            )
        ).is_file()


@pytest.mark.parametrize(
    ("mock_provider", "mock_tts_entity"),
    [(MockProviderWithDefaults(DEFAULT_LANG), MockEntityWithDefaults(DEFAULT_LANG))],
)
@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "de_DE",
                TextToSpeechServiceArgument.OPTIONS: {"age": 5},
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "de_DE",
                TextToSpeechServiceArgument.OPTIONS: {"age": 5},
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_merge_default_service_options(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and call service with default options.

    This tests merging default and user provided options.
    """
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    opt_hash = tts._hash_options({"voice": "alex", "age": 5})

    assert len(calls) == 1
    assert (
        calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE] == MediaType.MUSIC
    )

    with patch(
        "homeassistant.components.tts.secrets.token_urlsafe", return_value="test_token"
    ):
        assert await get_media_source_url(
            hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
        ) == ("/api/tts_proxy/test_token.mp3")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert (
            mock_tts_cache_dir
            / (
                "42f18378fd4393d18c8dd11d03fa9563c1e54491"
                f"_de-de_{opt_hash}_{expected_url_suffix}.mp3"
            )
        ).is_file()


@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "de_DE",
                TextToSpeechServiceArgument.OPTIONS: {"speed": 1},
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.LANGUAGE: "de_DE",
                TextToSpeechServiceArgument.OPTIONS: {"speed": 1},
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_wrong_options(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and call service with wrong options."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    with pytest.raises(ServiceValidationError, match="Unsupported options: "):
        await hass.services.async_call(
            tts.DOMAIN,
            tts_service,
            service_data,
            blocking=True,
        )
    opt_hash = tts._hash_options({"speed": 1})

    assert len(calls) == 0
    await hass.async_block_till_done()
    assert not (
        mock_tts_cache_dir
        / (
            "42f18378fd4393d18c8dd11d03fa9563c1e54491"
            f"_de-de_{opt_hash}_{expected_url_suffix}.mp3"
        )
    ).is_file()


@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_clear_cache(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and call service clear cache."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    # To make sure the file is persisted
    assert len(calls) == 1
    await get_media_source_url(
        hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        mock_tts_cache_dir
        / f"42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_{expected_url_suffix}.mp3"
    ).is_file()

    await hass.services.async_call(
        tts.DOMAIN, TextToSpeechService.CLEAR_CACHE, {}, blocking=True
    )

    assert not (
        mock_tts_cache_dir
        / f"42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_{expected_url_suffix}.mp3"
    ).is_file()


def _cache_file_name(key: int) -> str:
    """Return a file name that matches the TTS cache file pattern."""
    return f"{key:040x}_en-us_-_tts.test.mp3"


OLD_CACHE_FILE = _cache_file_name(1)
RECENT_CACHE_FILE = _cache_file_name(2)
DOORBELL_CACHE_FILE = "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_tts.test.mp3"


def _write_cache_file(path: Path, days_unused: int = 0) -> None:
    """Write a cache file that was last used days_unused days ago."""
    path.write_bytes(MOCK_DATA)
    last_used = time.time() - days_unused * 86400
    os.utime(path, (last_used, last_used))


async def _async_speak_from_cache(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Speak the doorbell message and wait until its audio is loaded."""
    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        {
            TargetKey.ENTITY_ID: "tts.test",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
        },
        blocking=True,
    )
    await get_media_source_url(
        hass, calls[-1].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_service_clear_cache_days(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test clear cache only removes files not used for the given days."""
    await hass.async_add_executor_job(
        _write_cache_file, mock_tts_cache_dir / OLD_CACHE_FILE, 31
    )
    await hass.async_add_executor_job(
        _write_cache_file, mock_tts_cache_dir / RECENT_CACHE_FILE, 29
    )
    await mock_config_entry_setup(hass, mock_tts_entity)

    await hass.services.async_call(
        tts.DOMAIN,
        TextToSpeechService.CLEAR_CACHE,
        {TextToSpeechServiceArgument.DAYS: 30},
        blocking=True,
    )

    assert not (mock_tts_cache_dir / OLD_CACHE_FILE).is_file()
    assert (mock_tts_cache_dir / RECENT_CACHE_FILE).is_file()
    assert list(hass.data[tts.DATA_TTS_MANAGER].file_cache.values()) == [
        RECENT_CACHE_FILE
    ]


async def test_service_clear_cache_days_missing_file(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test clear cache drops files that were already removed from disk."""
    await hass.async_add_executor_job(
        _write_cache_file, mock_tts_cache_dir / OLD_CACHE_FILE, 31
    )
    await mock_config_entry_setup(hass, mock_tts_entity)
    await hass.async_add_executor_job((mock_tts_cache_dir / OLD_CACHE_FILE).unlink)

    await hass.services.async_call(
        tts.DOMAIN,
        TextToSpeechService.CLEAR_CACHE,
        {TextToSpeechServiceArgument.DAYS: 30},
        blocking=True,
    )

    assert hass.data[tts.DATA_TTS_MANAGER].file_cache == {}


@pytest.mark.parametrize(
    ("failing_call", "expected_log"),
    [
        pytest.param("stat", "Can't check", id="stat"),
        pytest.param("remove", "Can't remove", id="remove"),
    ],
)
async def test_service_clear_cache_days_file_error(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_tts_entity: MockTTSEntity,
    caplog: pytest.LogCaptureFixture,
    failing_call: str,
    expected_log: str,
) -> None:
    """Test clear cache keeps files it can't check or remove for a later call."""
    await hass.async_add_executor_job(
        _write_cache_file, mock_tts_cache_dir / OLD_CACHE_FILE, 31
    )
    await mock_config_entry_setup(hass, mock_tts_entity)

    with patch(
        f"homeassistant.components.tts.os.{failing_call}",
        side_effect=OSError("No access"),
    ):
        await hass.services.async_call(
            tts.DOMAIN,
            TextToSpeechService.CLEAR_CACHE,
            {TextToSpeechServiceArgument.DAYS: 30},
            blocking=True,
        )

    assert list(hass.data[tts.DATA_TTS_MANAGER].file_cache.values()) == [OLD_CACHE_FILE]
    assert (mock_tts_cache_dir / OLD_CACHE_FILE).is_file()
    assert f"{expected_log} cache file '{OLD_CACHE_FILE}': No access" in caplog.text

    await hass.services.async_call(
        tts.DOMAIN,
        TextToSpeechService.CLEAR_CACHE,
        {TextToSpeechServiceArgument.DAYS: 30},
        blocking=True,
    )

    assert hass.data[tts.DATA_TTS_MANAGER].file_cache == {}
    assert not (mock_tts_cache_dir / OLD_CACHE_FILE).is_file()


@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_receive_voice(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and call service and receive voice."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    assert len(calls) == 1

    url = await get_media_source_url(
        hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
    )
    await hass.async_block_till_done()
    client = await hass_client()
    req = await client.get(url)
    tts_data = MOCK_DATA
    tts_data = tts.SpeechManager.write_tags(
        f"42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_{expected_url_suffix}.mp3",
        tts_data,
        "Test",
        service_data[TextToSpeechServiceArgument.MESSAGE],
        "en",
        None,
    )
    assert req.status == HTTPStatus.OK
    assert await req.read() == tts_data

    stream = tts.async_get_stream(hass, url.rsplit("/", 1)[-1])
    assert stream is not None
    assert stream.extension == "mp3"
    assert tts_data == b"".join([chunk async for chunk in stream.async_stream_result()])


@pytest.mark.parametrize(
    ("mock_provider", "mock_tts_entity"),
    [(MockTTSProvider("de_DE"), MockTTSEntity("de_DE"))],
)
@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_receive_voice_german(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and call service and receive voice."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    assert len(calls) == 1
    url = await get_media_source_url(
        hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
    )
    await hass.async_block_till_done()
    client = await hass_client()
    req = await client.get(url)
    tts_data = MOCK_DATA
    tts_data = tts.SpeechManager.write_tags(
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_de-de_-_{expected_url_suffix}.mp3",
        tts_data,
        "Test",
        "There is someone at the door.",
        "de",
        None,
    )
    assert req.status == HTTPStatus.OK
    assert await req.read() == tts_data


@pytest.mark.parametrize(
    ("setup", "expected_url_suffix"),
    [("mock_setup", "test"), ("mock_config_entry_setup", "tts.test")],
    indirect=["setup"],
)
async def test_web_view_wrong_file(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    setup: str,
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and receive wrong file from web."""
    client = await hass_client()

    url = (
        "/api/tts_proxy/42f18378fd4393d18c8dd11d03fa9563c1e54491"
        f"_en-us_-_{expected_url_suffix}.mp3"
    )

    req = await client.get(url)
    assert req.status == HTTPStatus.NOT_FOUND


@pytest.mark.parametrize(
    ("setup", "expected_url_suffix"),
    [("mock_setup", "test"), ("mock_config_entry_setup", "tts.test")],
    indirect=["setup"],
)
async def test_web_view_wrong_file_with_head_request(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    setup: str,
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and receive wrong file from web."""
    client = await hass_client()

    url = (
        "/api/tts_proxy/42f18378fd4393d18c8dd11d03fa9563c1e54491"
        f"_en-us_-_{expected_url_suffix}.mp3"
    )

    req = await client.head(url)
    assert req.status == HTTPStatus.NOT_FOUND


@pytest.mark.parametrize(
    ("setup", "expected_url_suffix"),
    [("mock_setup", "test"), ("mock_config_entry_setup", "tts.test")],
    indirect=["setup"],
)
async def test_web_view_wrong_filename(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    setup: str,
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform and receive wrong filename from web."""
    client = await hass_client()

    url = (
        "/api/tts_proxy/265944dsk32c1b2a621be5930510bb2cd"
        f"_en-us_-_{expected_url_suffix}.mp3"
    )

    req = await client.get(url)
    assert req.status == HTTPStatus.NOT_FOUND


@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data", "expected_url_suffix"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.CACHE: False,
            },
            "test",
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
                TextToSpeechServiceArgument.CACHE: False,
            },
            "tts.test",
        ),
    ],
    indirect=["setup"],
)
async def test_service_without_cache(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
    expected_url_suffix: str,
) -> None:
    """Set up a TTS platform with cache and call service without cache."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert not (
        mock_tts_cache_dir
        / f"42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_{expected_url_suffix}.mp3"
    ).is_file()


class MockProviderBoom(MockTTSProvider):
    """Mock provider that blows up."""

    def get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> tts.TtsAudioType:
        """Load TTS dat."""
        # This should not be called, data should be fetched from cache
        raise Exception("Boom!")  # noqa: TRY002


class MockEntityBoom(MockTTSEntity):
    """Mock entity that blows up."""

    def get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> tts.TtsAudioType:
        """Load TTS dat."""
        # This should not be called, data should be fetched from cache
        raise Exception("Boom!")  # noqa: TRY002


@pytest.mark.parametrize("mock_provider", [MockProviderBoom(DEFAULT_LANG)])
async def test_setup_legacy_cache_dir(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_provider: MockTTSProvider,
) -> None:
    """Set up a TTS platform with cache and call service without cache."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    tts_data = MOCK_DATA
    cache_file = (
        mock_tts_cache_dir / "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_test.mp3"
    )

    await hass.async_add_executor_job(Path(cache_file).write_bytes, tts_data)
    await mock_setup(hass, mock_provider)

    await hass.services.async_call(
        tts.DOMAIN,
        "test_say",
        {
            CommonServiceArgument.ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
        },
        blocking=True,
    )

    assert len(calls) == 1

    with patch(
        "homeassistant.components.tts.secrets.token_urlsafe", return_value="test_token"
    ):
        assert await get_media_source_url(
            hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
        ) == ("/api/tts_proxy/test_token.mp3")
        await hass.async_block_till_done()


@pytest.mark.parametrize("mock_tts_entity", [MockEntityBoom(DEFAULT_LANG)])
async def test_setup_cache_dir(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Set up a TTS platform with cache and call service without cache."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    tts_data = MOCK_DATA
    cache_file = mock_tts_cache_dir / (
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_tts.test.mp3"
    )

    await hass.async_add_executor_job(Path(cache_file).write_bytes, tts_data)
    await mock_config_entry_setup(hass, mock_tts_entity)

    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        {
            TargetKey.ENTITY_ID: "tts.test",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
        },
        blocking=True,
    )

    assert len(calls) == 1
    with patch(
        "homeassistant.components.tts.secrets.token_urlsafe", return_value="test_token"
    ):
        assert await get_media_source_url(
            hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
        ) == ("/api/tts_proxy/test_token.mp3")
        await hass.async_block_till_done()


@pytest.mark.parametrize("mock_tts_entity", [MockEntityBoom(DEFAULT_LANG)])
async def test_cache_file_use_updates_access_time(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test playing a message from the file cache marks the file as used."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)
    cache_file = mock_tts_cache_dir / DOORBELL_CACHE_FILE
    await hass.async_add_executor_job(_write_cache_file, cache_file, 31)
    mtime = (await hass.async_add_executor_job(cache_file.stat)).st_mtime_ns
    await mock_config_entry_setup(hass, mock_tts_entity)

    # Mounts with noatime or relatime don't update atime on every read
    with patch("homeassistant.components.tts.os.utime", wraps=os.utime) as mock_utime:
        await _async_speak_from_cache(hass, calls)

    mock_utime.assert_called_once()
    stat = await hass.async_add_executor_job(cache_file.stat)
    assert stat.st_atime > time.time() - 60
    assert stat.st_mtime_ns == mtime


@pytest.mark.parametrize("mock_tts_entity", [MockEntityBoom(DEFAULT_LANG)])
async def test_cache_file_use_updates_access_time_windows_utime(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test playing a message from the file cache marks the file as used on Windows.

    Windows' os.utime() does not accept a file descriptor, so the cache file
    must be marked as used by path (see #196905).
    """
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)
    cache_file = mock_tts_cache_dir / DOORBELL_CACHE_FILE
    await hass.async_add_executor_job(_write_cache_file, cache_file, 31)
    mtime = (await hass.async_add_executor_job(cache_file.stat)).st_mtime_ns
    await mock_config_entry_setup(hass, mock_tts_entity)

    def _windows_utime(path: str | int, *args: Any, **kwargs: Any) -> None:
        """Mimic Windows' os.utime(), which rejects file descriptors."""
        if isinstance(path, int):
            raise TypeError(
                "utime: path should be string, bytes or os.PathLike, not int"
            )
        os.utime(path, *args, **kwargs)

    # Mounts with noatime or relatime don't update atime on every read
    with patch(
        "homeassistant.components.tts.os.utime", side_effect=_windows_utime
    ) as mock_utime:
        await _async_speak_from_cache(hass, calls)

    mock_utime.assert_called_once()
    # The file must be marked as used by path, not by file descriptor
    assert isinstance(mock_utime.call_args.args[0], str)
    stat = await hass.async_add_executor_job(cache_file.stat)
    assert stat.st_atime > time.time() - 60
    assert stat.st_mtime_ns == mtime


@pytest.mark.parametrize("mock_tts_entity", [MockEntityBoom(DEFAULT_LANG)])
async def test_service_clear_cache_days_keeps_memory_cached(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test clear cache keeps files of messages still in the memory cache."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)
    cache_file = mock_tts_cache_dir / DOORBELL_CACHE_FILE
    await hass.async_add_executor_job(_write_cache_file, cache_file)
    await mock_config_entry_setup(hass, mock_tts_entity)
    await _async_speak_from_cache(hass, calls)
    # Age the file while its message is still in the memory cache
    await hass.async_add_executor_job(_write_cache_file, cache_file, 31)

    await hass.services.async_call(
        tts.DOMAIN,
        TextToSpeechService.CLEAR_CACHE,
        {TextToSpeechServiceArgument.DAYS: 30},
        blocking=True,
    )

    assert cache_file.is_file()


@pytest.mark.parametrize("mock_tts_entity", [MockEntityBoom(DEFAULT_LANG)])
async def test_memory_cache_use_updates_access_time(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test replaying a message from the memory cache marks its file as used."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)
    cache_file = mock_tts_cache_dir / DOORBELL_CACHE_FILE
    await hass.async_add_executor_job(_write_cache_file, cache_file)
    await mock_config_entry_setup(hass, mock_tts_entity)
    await _async_speak_from_cache(hass, calls)
    await hass.async_add_executor_job(_write_cache_file, cache_file, 31)
    mtime = (await hass.async_add_executor_job(cache_file.stat)).st_mtime_ns

    await _async_speak_from_cache(hass, calls)

    stat = await hass.async_add_executor_job(cache_file.stat)
    assert stat.st_atime > time.time() - 60
    assert stat.st_mtime_ns == mtime


@pytest.mark.parametrize("mock_tts_entity", [MockEntityBoom(DEFAULT_LANG)])
async def test_service_clear_cache_days_concurrent_load(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test clear cache keeps a file that a request starts loading meanwhile."""
    cache_file = mock_tts_cache_dir / DOORBELL_CACHE_FILE
    await hass.async_add_executor_job(_write_cache_file, cache_file, 31)
    await mock_config_entry_setup(hass, mock_tts_entity)
    manager = hass.data[tts.DATA_TTS_MANAGER]
    caches: list[tts.TTSCache] = []
    add_executor_job = hass.async_add_executor_job

    @callback
    def request_message() -> None:
        caches.append(
            manager.async_cache_message_in_memory(
                "tts.test", "There is someone at the door.", True, "en_US", {}
            )
        )

    def find_and_request(
        find_unused_files: Callable[[dict[str, str]], list[str]],
        files: dict[str, str],
    ) -> list[str]:
        unused = find_unused_files(files)
        run_callback_threadsafe(hass.loop, request_message).result()
        return unused

    def add_job(target: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
        if target.__name__ == "find_unused_files":
            return add_executor_job(find_and_request, target, *args)
        return add_executor_job(target, *args)

    with patch.object(hass, "async_add_executor_job", side_effect=add_job):
        await hass.services.async_call(
            tts.DOMAIN,
            TextToSpeechService.CLEAR_CACHE,
            {TextToSpeechServiceArgument.DAYS: 30},
            blocking=True,
        )

    assert b"".join([chunk async for chunk in caches[0].async_stream_data()]) == (
        MOCK_DATA
    )

    assert cache_file.is_file()


async def test_service_clear_cache_days_concurrent_regenerate(
    hass: HomeAssistant,
    mock_tts_cache_dir: Path,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test a message regenerated during clear cache isn't indexed without a file."""
    cache_file = mock_tts_cache_dir / DOORBELL_CACHE_FILE
    await hass.async_add_executor_job(_write_cache_file, cache_file, 31)
    await mock_config_entry_setup(hass, mock_tts_entity)
    manager = hass.data[tts.DATA_TTS_MANAGER]
    caches: list[tts.TTSCache] = []
    add_executor_job = hass.async_add_executor_job

    async def regenerate_and_remove(
        remove_files: Callable[[dict[str, str]], dict[str, str]],
        files: dict[str, str],
    ) -> dict[str, str]:
        caches.append(
            manager.async_cache_message_in_memory(
                "tts.test", "There is someone at the door.", True, "en_US", {}
            )
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        return await add_executor_job(remove_files, files)

    def add_job(target: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
        if getattr(target, "__name__", None) == "remove_files":
            return asyncio.ensure_future(regenerate_and_remove(target, *args))
        return add_executor_job(target, *args)

    with patch.object(hass, "async_add_executor_job", side_effect=add_job):
        await hass.services.async_call(
            tts.DOMAIN,
            TextToSpeechService.CLEAR_CACHE,
            {TextToSpeechServiceArgument.DAYS: 30},
            blocking=True,
        )

    assert b"".join([chunk async for chunk in caches[0].async_stream_data()]) == (
        MOCK_DATA
    )
    assert manager.file_cache == {}
    assert not cache_file.is_file()


class MockProviderEmpty(MockTTSProvider):
    """Mock provider with empty get_tts_audio."""

    def get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> tts.TtsAudioType:
        """Load TTS dat."""
        return (None, None)


class MockEntityEmpty(MockTTSEntity):
    """Mock entity with empty get_tts_audio."""

    def get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> tts.TtsAudioType:
        """Load TTS dat."""
        return (None, None)


@pytest.mark.parametrize(
    ("mock_provider", "mock_tts_entity"),
    [(MockProviderEmpty(DEFAULT_LANG), MockEntityEmpty(DEFAULT_LANG))],
)
@pytest.mark.parametrize(
    ("setup", "tts_service", "service_data"),
    [
        (
            "mock_setup",
            "test_say",
            {
                CommonServiceArgument.ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
        ),
        (
            "mock_config_entry_setup",
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.test",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "There is someone at the door.",
            },
        ),
    ],
    indirect=["setup"],
)
async def test_service_get_tts_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    setup: str,
    tts_service: str,
    service_data: dict[str, Any],
) -> None:
    """Set up a TTS platform with wrong get_tts_audio."""
    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)

    await hass.services.async_call(
        tts.DOMAIN,
        tts_service,
        service_data,
        blocking=True,
    )
    assert len(calls) == 1
    assert (
        await retrieve_media(
            hass,
            hass_client,
            calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID],
        )
        == HTTPStatus.INTERNAL_SERVER_ERROR
    )


async def test_legacy_cannot_retrieve_without_token(
    hass: HomeAssistant,
    mock_provider: MockTTSProvider,
    mock_tts_cache_dir: Path,
    hass_client: ClientSessionGenerator,
) -> None:
    """Verify that a TTS cannot be retrieved by filename directly."""
    tts_data = MOCK_DATA
    cache_file = (
        mock_tts_cache_dir / "42f18378fd4393d18c8dd11d03fa9563c1e54491_en_-_test.mp3"
    )

    await hass.async_add_executor_job(Path(cache_file).write_bytes, tts_data)
    await mock_setup(hass, mock_provider)

    client = await hass_client()

    url = "/api/tts_proxy/42f18378fd4393d18c8dd11d03fa9563c1e54491_en_-_test.mp3"

    req = await client.get(url)
    assert req.status == HTTPStatus.NOT_FOUND


async def test_cannot_retrieve_without_token(
    hass: HomeAssistant,
    mock_tts_entity: MockTTSEntity,
    mock_tts_cache_dir: Path,
    hass_client: ClientSessionGenerator,
) -> None:
    """Verify that a TTS cannot be retrieved by filename directly."""
    tts_data = MOCK_DATA
    cache_file = mock_tts_cache_dir / (
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_tts.test.mp3"
    )

    await hass.async_add_executor_job(Path(cache_file).write_bytes, tts_data)
    await mock_config_entry_setup(hass, mock_tts_entity)

    client = await hass_client()

    url = "/api/tts_proxy/42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_tts.test.mp3"

    req = await client.get(url)
    assert req.status == HTTPStatus.NOT_FOUND


@pytest.mark.parametrize(
    ("setup", "data"),
    [
        ("mock_setup", {"platform": "test"}),
        ("mock_setup", {"engine_id": "test"}),
        ("mock_config_entry_setup", {"engine_id": "tts.test"}),
    ],
    indirect=["setup"],
)
async def test_web_get_url(
    hass_client: ClientSessionGenerator, setup: str, data: dict[str, Any]
) -> None:
    """Set up a TTS platform and receive file from web."""
    client = await hass_client()

    with patch(
        "homeassistant.components.tts.secrets.token_urlsafe", return_value="test_token"
    ):
        url = "/api/tts_get_url"
        data |= {"message": "There is someone at the door."}

        req = await client.post(url, json=data)
        assert req.status == HTTPStatus.OK
        response = await req.json()
        assert response == {
            "url": ("http://example.local:8123/api/tts_proxy/test_token.mp3"),
            "path": ("/api/tts_proxy/test_token.mp3"),
        }


@pytest.mark.parametrize(
    ("setup", "data"),
    [
        ("mock_setup", {"platform": "test"}),
        ("mock_setup", {"engine_id": "test"}),
        ("mock_setup", {"message": "There is someone at the door."}),
        ("mock_config_entry_setup", {"engine_id": "tts.test"}),
        ("mock_config_entry_setup", {"message": "There is someone at the door."}),
    ],
    indirect=["setup"],
)
async def test_web_get_url_missing_data(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    setup: str,
    data: dict[str, Any],
) -> None:
    """Set up a TTS platform and receive wrong file from web."""
    client = await hass_client()
    url = "/api/tts_get_url"

    req = await client.post(url, json=data)
    assert req.status == HTTPStatus.BAD_REQUEST


async def test_tags_with_wave() -> None:
    """Set up a TTS platform and call service and receive voice."""

    # below data represents an empty wav file
    tts_data = bytes.fromhex(
        "52 49 46 46 24 00 00 00 57 41 56 45 66 6d 74 20 10 00 00 00 01 00 02 00"
        "22 56 00 00 88 58 01 00 04 00 10 00 64 61 74 61 00 00 00 00"
    )

    tagged_data = ORIG_WRITE_TAGS(
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_en_-_test.wav",
        tts_data,
        "Test",
        "AI person is in front of your door.",
        "en",
        None,
    )

    assert tagged_data != tts_data


@pytest.mark.parametrize(
    ("setup", "result_engine"),
    [
        ("mock_setup", "test"),
        ("mock_config_entry_setup", "tts.test"),
    ],
    indirect=["setup"],
)
@pytest.mark.parametrize(
    ("engine", "language", "options", "cache", "result_query"),
    [
        (None, None, None, None, "&tts_options=null"),
        (None, "de_DE", None, None, "&language=de_DE&tts_options=null"),
        (
            None,
            "de_DE",
            {"voice": "henk"},
            None,
            "&language=de_DE&tts_options=%7B%22voice%22:%22henk%22%7D",
        ),
        (None, "de_DE", None, True, "&cache=true&language=de_DE&tts_options=null"),
    ],
)
async def test_generate_media_source_id(
    hass: HomeAssistant,
    setup: str,
    result_engine: str,
    engine: str | None,
    language: str | None,
    options: dict[str, Any] | None,
    cache: bool | None,
    result_query: str,
) -> None:
    """Test generating a media source ID."""
    media_source_id = tts.generate_media_source_id(
        hass, "msg", engine, language, options, cache
    )

    assert media_source_id.startswith("media-source://tts/")
    _, _, engine_query = media_source_id.rpartition("/")
    engine, _, query = engine_query.partition("?")
    assert engine == result_engine
    query_prefix = "message=msg"
    assert query.startswith(query_prefix)
    assert query[len(query_prefix) :] == result_query


@pytest.mark.parametrize(
    "setup",
    [
        "mock_setup",
        "mock_config_entry_setup",
    ],
    indirect=["setup"],
)
@pytest.mark.parametrize(
    ("engine", "language", "options", "message"),
    [
        (
            "not-loaded-engine",
            None,
            None,
            "The selected text-to-speech provider is not available",
        ),
        (
            None,
            "unsupported-language",
            None,
            "Language unsupported-language is not supported",
        ),
        (None, None, {"option": "not-supported"}, "Unsupported options: option"),
    ],
)
async def test_generate_media_source_id_invalid_options(
    hass: HomeAssistant,
    setup: str,
    engine: str | None,
    language: str | None,
    options: dict[str, Any] | None,
    message: str,
) -> None:
    """Test generating a media source ID."""
    with pytest.raises(ServiceValidationError, match=message):
        tts.generate_media_source_id(hass, "msg", engine, language, options, None)


@pytest.mark.parametrize(
    ("setup", "engine_id"),
    [
        ("mock_setup", "test"),
        ("mock_config_entry_setup", "tts.test"),
    ],
    indirect=["setup"],
)
def test_resolve_engine(hass: HomeAssistant, setup: str, engine_id: str) -> None:
    """Test resolving engine."""
    assert tts.async_resolve_engine(hass, None) == engine_id
    assert tts.async_resolve_engine(hass, engine_id) == engine_id
    assert tts.async_resolve_engine(hass, "non-existing") is None

    with (
        patch.dict(hass.data[tts.DATA_TTS_MANAGER].providers, {}, clear=True),
        patch.dict(hass.data[tts.DOMAIN]._platforms, {}, clear=True),
        patch.dict(hass.data[tts.DOMAIN]._entities, {}, clear=True),
    ):
        assert tts.async_resolve_engine(hass, None) is None


async def test_legacy_fetching_in_async(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test async fetching of data for a legacy provider."""
    tts_audio: asyncio.Future[bytes] = asyncio.Future()

    class ProviderWithAsyncFetching(MockTTSProvider):
        """Provider that supports audio output option."""

        @property
        def supported_options(self) -> list[str]:
            """Return list of supported options like voice, emotions."""
            return [TextToSpeechCommonOption.AUDIO_OUTPUT]

        @property
        def default_options(self) -> dict[str, str]:
            """Return a dict including the default options."""
            return {TextToSpeechCommonOption.AUDIO_OUTPUT: "mp3"}

        async def async_get_tts_audio(
            self, message: str, language: str, options: dict[str, Any]
        ) -> tts.TtsAudioType:
            return ("mp3", await tts_audio)

    await mock_setup(hass, ProviderWithAsyncFetching(DEFAULT_LANG))

    def create_stream(message: str) -> tts.ResultStream:
        stream = tts.async_create_stream(hass, "test", "en_US")
        stream.async_set_message(message)
        return stream

    # Streams for the same message share a single fetch
    stream = create_stream("test message")
    stream2 = create_stream("test message")
    stream3 = create_stream("test message")

    task = hass.async_create_task(get_stream_data(stream))
    task2 = hass.async_create_task(get_stream_data(stream2))

    client = await hass_client()
    client_get_task = hass.async_create_task(client.get(stream3.url))

    # Make sure that tasks are waiting for our future to resolve
    done, pending = await asyncio.wait((task, task2, client_get_task), timeout=0.1)
    assert len(done) == 0
    assert len(pending) == 3

    tts_audio.set_result(b"test")

    assert stream.extension == "mp3"
    assert await task == b"test"
    assert await task2 == b"test"

    req = await client_get_task
    assert req.status == HTTPStatus.OK
    assert await req.read() == b"test"

    # Test error is not cached
    tts_audio = asyncio.Future()
    tts_audio.set_exception(HomeAssistantError("test error"))
    with pytest.raises(HomeAssistantError):
        await get_stream_data(create_stream("test message 2"))

    tts_audio = asyncio.Future()
    tts_audio.set_result(b"test 2")
    assert await get_stream_data(create_stream("test message 2")) == b"test 2"


async def test_fetching_in_async(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test async fetching of data."""
    tts_audio: asyncio.Future[bytes] = asyncio.Future()

    class EntityWithAsyncFetching(MockTTSEntity):
        """Entity that supports audio output option."""

        async def async_get_tts_audio(
            self, message: str, language: str, options: dict[str, Any]
        ) -> tts.TtsAudioType:
            return ("mp3", await tts_audio)

    await mock_config_entry_setup(hass, EntityWithAsyncFetching(DEFAULT_LANG))

    def create_stream(message: str) -> tts.ResultStream:
        stream = tts.async_create_stream(hass, "tts.test", "en_US")
        stream.async_set_message(message)
        return stream

    # Streams for the same message share a single fetch
    stream = create_stream("test message")
    stream2 = create_stream("test message")
    stream3 = create_stream("test message")

    task = hass.async_create_task(get_stream_data(stream))
    task2 = hass.async_create_task(get_stream_data(stream2))

    client = await hass_client()
    client_get_task = hass.async_create_task(client.get(stream3.url))

    # Make sure that tasks are waiting for our future to resolve
    done, pending = await asyncio.wait((task, task2, client_get_task), timeout=0.1)
    assert len(done) == 0
    assert len(pending) == 3

    tts_audio.set_result(b"test")

    assert stream.extension == "mp3"
    assert await task == b"test"
    assert await task2 == b"test"

    req = await client_get_task
    assert req.status == HTTPStatus.OK
    assert await req.read() == b"test"

    # Test error is not cached
    tts_audio = asyncio.Future()
    tts_audio.set_exception(HomeAssistantError("test error"))
    with pytest.raises(HomeAssistantError):
        await get_stream_data(create_stream("test message 2"))

    tts_audio = asyncio.Future()
    tts_audio.set_result(b"test 2")
    assert await get_stream_data(create_stream("test message 2")) == b"test 2"


@pytest.mark.parametrize(
    ("setup", "engine_id"),
    [
        ("mock_setup", "test"),
    ],
    indirect=["setup"],
)
async def test_ws_list_engines_filter_deprecated(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    setup: str,
    engine_id: str,
) -> None:
    """Test listing tts engines and supported languages."""
    client = await hass_ws_client()

    await client.send_json_auto_id({"type": "tts/engine/list"})

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "providers": [
            {
                "name": "Test",
                "engine_id": engine_id,
                "supported_languages": ["de_CH", "de_DE", "en_GB", "en_US"],
            }
        ]
    }

    hass.data[tts.DATA_TTS_MANAGER].providers[engine_id].has_entity = True

    await client.send_json_auto_id({"type": "tts/engine/list"})

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"providers": []}


@pytest.mark.parametrize(
    ("setup", "engine_id", "extra_data"),
    [
        ("mock_setup", "test", {"name": "Test"}),
        ("mock_config_entry_setup", "tts.test", {}),
    ],
    indirect=["setup"],
)
async def test_ws_list_engines(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    setup: str,
    engine_id: str,
    extra_data: dict[str, str],
) -> None:
    """Test listing tts engines and supported languages."""
    client = await hass_ws_client()

    await client.send_json_auto_id({"type": "tts/engine/list"})

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "providers": [
            {
                "engine_id": engine_id,
                "supported_languages": ["de_CH", "de_DE", "en_GB", "en_US"],
            }
            | extra_data
        ]
    }

    await client.send_json_auto_id({"type": "tts/engine/list", "language": "smurfish"})

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "providers": [{"engine_id": engine_id, "supported_languages": []} | extra_data]
    }

    await client.send_json_auto_id({"type": "tts/engine/list", "language": "en"})

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "providers": [
            {"engine_id": engine_id, "supported_languages": ["en_US", "en_GB"]}
            | extra_data
        ]
    }

    await client.send_json_auto_id({"type": "tts/engine/list", "language": "en-UK"})

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "providers": [
            {"engine_id": engine_id, "supported_languages": ["en_GB", "en_US"]}
            | extra_data
        ]
    }

    await client.send_json_auto_id({"type": "tts/engine/list", "language": "de"})
    msg = await client.receive_json()
    assert msg["type"] == "result"
    assert msg["success"]
    assert msg["result"] == {
        "providers": [
            {"engine_id": engine_id, "supported_languages": ["de_DE", "de_CH"]}
            | extra_data
        ]
    }

    await client.send_json_auto_id(
        {"type": "tts/engine/list", "language": "de", "country": "ch"}
    )
    msg = await client.receive_json()
    assert msg["type"] == "result"
    assert msg["success"]
    assert msg["result"] == {
        "providers": [
            {"engine_id": engine_id, "supported_languages": ["de_CH", "de_DE"]}
            | extra_data
        ]
    }


async def test_ws_list_engines_deprecated(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test listing tts engines.

    This test asserts the deprecated flag is set on a legacy engine whose integration
    also provides tts entities.
    """

    mock_provider = MockTTSProvider(DEFAULT_LANG)
    mock_provider_2 = MockTTSProvider(DEFAULT_LANG)
    mock_integration(hass, MockModule(domain="test"))
    mock_platform(hass, "test.tts", MockTTS(mock_provider))
    mock_integration(hass, MockModule(domain="test_2"))
    mock_platform(hass, "test_2.tts", MockTTS(mock_provider_2))
    await async_setup_component(
        hass, DOMAIN, {"tts": [{"platform": "test"}, {"platform": "test_2"}]}
    )
    await mock_config_entry_setup(hass, mock_tts_entity)

    client = await hass_ws_client()

    await client.send_json_auto_id({"type": "tts/engine/list"})

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "providers": [
            {
                "engine_id": "tts.test",
                "supported_languages": ["de_CH", "de_DE", "en_GB", "en_US"],
            },
            {
                "deprecated": True,
                "engine_id": "test",
                "name": "Test",
                "supported_languages": ["de_CH", "de_DE", "en_GB", "en_US"],
            },
            {
                "engine_id": "test_2",
                "name": "Test",
                "supported_languages": ["de_CH", "de_DE", "en_GB", "en_US"],
            },
        ]
    }


@pytest.mark.parametrize(
    ("setup", "engine_id", "extra_data"),
    [
        ("mock_setup", "test", {"name": "Test"}),
        ("mock_config_entry_setup", "tts.test", {}),
    ],
    indirect=["setup"],
)
async def test_ws_get_engine(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    setup: str,
    engine_id: str,
    extra_data: dict[str, str],
) -> None:
    """Test getting an tts engine."""
    client = await hass_ws_client()

    await client.send_json_auto_id({"type": "tts/engine/get", "engine_id": engine_id})

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "provider": {
            "engine_id": engine_id,
            "supported_languages": ["de_CH", "de_DE", "en_GB", "en_US"],
        }
        | extra_data
    }


@pytest.mark.parametrize(
    ("setup", "engine_id"),
    [("mock_setup", "not_existing"), ("mock_config_entry_setup", "tts.not_existing")],
    indirect=["setup"],
)
async def test_ws_get_engine_none_existing(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, setup: str, engine_id: str
) -> None:
    """Test getting a non existing tts engine."""
    client = await hass_ws_client()

    await client.send_json_auto_id({"type": "tts/engine/get", "engine_id": engine_id})

    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "not_found"


@pytest.mark.parametrize(
    ("setup", "engine_id"),
    [
        ("mock_setup", "test"),
        ("mock_config_entry_setup", "tts.test"),
    ],
    indirect=["setup"],
)
async def test_ws_list_voices(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, setup: str, engine_id: str
) -> None:
    """Test listing supported voices for a tts engine and language."""
    client = await hass_ws_client()

    await client.send_json_auto_id(
        {
            "type": "tts/engine/voices",
            "engine_id": "smurf_tts",
            "language": "smurfish",
        }
    )

    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "not_found",
        "message": "tts engine smurf_tts not found",
    }

    await client.send_json_auto_id(
        {
            "type": "tts/engine/voices",
            "engine_id": engine_id,
            "language": "smurfish",
        }
    )

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"voices": None}

    await client.send_json_auto_id(
        {
            "type": "tts/engine/voices",
            "engine_id": engine_id,
            "language": "en-US",
        }
    )

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "voices": [
            {"voice_id": "james_earl_jones", "name": "James Earl Jones"},
            {"voice_id": "fran_drescher", "name": "Fran Drescher"},
        ]
    }


async def test_async_convert_audio_error(hass: HomeAssistant) -> None:
    """Test that ffmpeg failing during audio conversion will raise an error."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    async def bad_data_gen():
        yield bytes(0)

    with pytest.raises(HomeAssistantError):
        # Simulate a bad WAV file
        async for _chunk in tts._async_convert_audio(
            hass, "wav", bad_data_gen(), "mp3"
        ):
            pass


def _streaming_wav_header(
    sample_rate: int = 22050,
    sample_width: int = 2,
    sample_channels: int = 1,
) -> bytes:
    """Create a WAV header like a streaming TTS source does, with no frames."""
    with io.BytesIO() as wav_io:
        wav_writer: wave.Wave_write = wave.open(wav_io, "wb")
        with wav_writer:
            wav_writer.setframerate(sample_rate)
            wav_writer.setsampwidth(sample_width)
            wav_writer.setnchannels(sample_channels)

        return wav_io.getvalue()


async def _async_chunks(*chunks: bytes) -> AsyncGenerator[bytes]:
    """Yield audio chunks."""
    for chunk in chunks:
        yield chunk


@pytest.mark.parametrize(
    ("chunks", "expected_input_args", "expected_stdin"),
    [
        pytest.param(
            [_streaming_wav_header(), b"chunk1", b"chunk2"],
            ["-f", "s16le", "-ar", "22050", "-ac", "1", "-probesize", "32"],
            b"chunk1chunk2",
            id="header_in_first_chunk",
        ),
        pytest.param(
            [_streaming_wav_header()[:20], _streaming_wav_header()[20:] + b"chunk1"],
            ["-f", "s16le", "-ar", "22050", "-ac", "1", "-probesize", "32"],
            b"chunk1",
            id="header_split_across_chunks",
        ),
        pytest.param(
            [
                _streaming_wav_header(
                    sample_rate=48000, sample_channels=2, sample_width=4
                )
            ],
            ["-f", "s32le", "-ar", "48000", "-ac", "2", "-probesize", "32"],
            b"",
            id="header_48khz_stereo_32bit",
        ),
    ],
)
async def test_async_convert_audio_streaming_wav_is_unwrapped(
    hass: HomeAssistant,
    chunks: list[bytes],
    expected_input_args: list[str],
    expected_stdin: bytes,
) -> None:
    """Test that a streaming WAV source is fed to ffmpeg as raw samples."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in tts._async_convert_audio(
            hass, "wav", _async_chunks(*chunks), "flac"
        ):
            pass

    command = list(mock_create_subprocess_exec.call_args.args)
    assert command[4 : command.index("-i")] == expected_input_args

    written = b"".join(call.args[0] for call in mock_process.stdin.write.call_args_list)
    assert written == expected_stdin


@pytest.mark.parametrize(
    "chunks",
    [
        pytest.param([b"NOTRIFF" + bytes(64)], id="not_a_wav_file"),
        pytest.param([b""], id="empty"),
        # A known data size means other chunks may follow the audio
        pytest.param(
            [_streaming_wav_header()[:40] + (100).to_bytes(4, "little"), bytes(100)],
            id="complete_wav_file",
        ),
        # 3 == WAVE_FORMAT_IEEE_FLOAT
        pytest.param(
            [
                _streaming_wav_header()[:20]
                + (3).to_bytes(2, "little")
                + _streaming_wav_header()[22:]
            ],
            id="not_pcm",
        ),
    ],
)
async def test_async_convert_audio_wav_fallback(
    hass: HomeAssistant, chunks: list[bytes]
) -> None:
    """Test that audio which cannot be unwrapped is passed to ffmpeg as a WAV file."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in tts._async_convert_audio(
            hass, "wav", _async_chunks(*chunks), "flac"
        ):
            pass

    command = list(mock_create_subprocess_exec.call_args.args)
    assert command[4 : command.index("-i")] == ["-f", "wav", "-probesize", "32"]

    written = b"".join(call.args[0] for call in mock_process.stdin.write.call_args_list)
    assert written == b"".join(chunks)


async def test_async_convert_audio_streaming_wav_roundtrip(hass: HomeAssistant) -> None:
    """Test that unwrapped audio is converted correctly by ffmpeg."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    # 0.1 seconds of silence at 22050 Hz
    audio = bytes(2 * 2205)

    converted = b"".join(
        [
            chunk
            async for chunk in tts._async_convert_audio(
                hass,
                "wav",
                _async_chunks(_streaming_wav_header(), audio),
                "wav",
                to_sample_rate=16000,
                to_sample_channels=1,
                to_sample_bytes=2,
            )
        ]
    )

    with (
        io.BytesIO(converted) as converted_io,
        wave.open(converted_io, "rb") as wav_file,
    ):
        assert wav_file.getframerate() == 16000
        assert wav_file.getnchannels() == 1
        assert wav_file.getsampwidth() == 2

    # ffmpeg cannot rewind a pipe to fill in the size, so measure the audio that
    # follows the 44 byte header. 0.1 seconds at 16Khz is 1600 16-bit samples.
    assert (len(converted) - 44) == pytest.approx(1600 * 2, abs=200)


@pytest.mark.parametrize(
    ("sample_channels", "to_sample_rate", "to_sample_channels", "expected_header"),
    [
        # Headers as written by ffmpeg to a pipe
        pytest.param(
            1,
            22050,
            1,
            b"RIFF\xff\xff\xff\xffWAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00"
            b"\x22\x56\x00\x00\x44\xac\x00\x00\x02\x00\x10\x00"
            b"data\xff\xff\xff\xff",
            id="mono",
        ),
        pytest.param(
            2,
            None,
            None,
            b"RIFF\xff\xff\xff\xffWAVEfmt \x10\x00\x00\x00\x01\x00\x02\x00"
            b"\x22\x56\x00\x00\x88\x58\x01\x00\x04\x00\x10\x00"
            b"data\xff\xff\xff\xff",
            id="stereo_any_rate",
        ),
    ],
)
async def test_async_convert_audio_streaming_wav_passthrough(
    hass: HomeAssistant,
    sample_channels: int,
    to_sample_rate: int | None,
    to_sample_channels: int | None,
    expected_header: bytes,
) -> None:
    """Test that WAV audio already in the requested format skips ffmpeg."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    with patch("asyncio.create_subprocess_exec") as mock_create_subprocess_exec:
        converted = b"".join(
            [
                chunk
                async for chunk in tts._async_convert_audio(
                    hass,
                    "wav",
                    _async_chunks(
                        _streaming_wav_header(sample_channels=sample_channels)
                        + b"chunk1",
                        b"chunk2",
                    ),
                    "wav",
                    to_sample_rate=to_sample_rate,
                    to_sample_channels=to_sample_channels,
                    to_sample_bytes=2,
                )
            ]
        )

    mock_create_subprocess_exec.assert_not_called()
    assert converted == expected_header + b"chunk1chunk2"


@pytest.mark.parametrize(
    ("header", "to_extension", "to_sample_rate", "to_sample_channels"),
    [
        pytest.param(_streaming_wav_header(), "flac", 22050, 1, id="other_format"),
        pytest.param(_streaming_wav_header(), "wav", 16000, 1, id="other_rate"),
        pytest.param(_streaming_wav_header(), "wav", 22050, 2, id="other_channels"),
        pytest.param(
            _streaming_wav_header(sample_width=4), "wav", 22050, 1, id="32bit"
        ),
        # ffmpeg writes a different header for more than 2 channels
        pytest.param(
            _streaming_wav_header(sample_channels=3), "wav", 22050, 3, id="3_channels"
        ),
    ],
)
async def test_async_convert_audio_streaming_wav_needs_ffmpeg(
    hass: HomeAssistant,
    header: bytes,
    to_extension: str,
    to_sample_rate: int,
    to_sample_channels: int,
) -> None:
    """Test that WAV audio in a different format is converted by ffmpeg."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in tts._async_convert_audio(
            hass,
            "wav",
            _async_chunks(header, b"chunk1"),
            to_extension,
            to_sample_rate=to_sample_rate,
            to_sample_channels=to_sample_channels,
            to_sample_bytes=2,
        ):
            pass

    mock_create_subprocess_exec.assert_called_once()


async def _audio_data_gen() -> AsyncGenerator[bytes]:
    """Yield test audio data."""
    yield b"audio"


@pytest.mark.parametrize(
    ("from_extension", "audio_input", "expected_input"),
    [
        pytest.param(
            "wav",
            _audio_data_gen(),
            ["-f", "wav", "-probesize", "32", "-i", "pipe:0"],
            id="streaming_wav",
        ),
        pytest.param(
            "wav",
            Path("input.wav"),
            ["-f", "wav", "-i", "input.wav"],
            id="static_wav",
        ),
        pytest.param(
            "mp3",
            _audio_data_gen(),
            ["-f", "mp3", "-i", "pipe:0"],
            id="streaming_mp3",
        ),
    ],
)
async def test_async_convert_audio_probe_size(
    hass: HomeAssistant,
    from_extension: str,
    audio_input: AsyncGenerator[bytes] | Path,
    expected_input: list[str],
) -> None:
    """Test probe size is limited for streaming WAV conversion only."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in tts._async_convert_audio(
            hass,
            from_extension,
            audio_input,
            "flac",
            to_sample_rate=48000,
            to_sample_channels=1,
            to_sample_bytes=2,
        ):
            pass

    command = list(mock_create_subprocess_exec.call_args.args)
    input_index = command.index("-i")
    # FFmpeg input options are positional.
    assert command[4 : input_index + 2] == expected_input
    assert command[input_index + 2 :] == [
        "-f",
        "flac",
        "-ar",
        "48000",
        "-ac",
        "1",
        "-sample_fmt",
        "s16",
        "-fflags",
        "+bitexact",
        "pipe:1",
    ]


@pytest.mark.parametrize(
    ("to_bitrate", "expected_encoder_args"),
    [
        pytest.param(None, ["-q:a", "0"], id="default_vbr"),
        pytest.param(48, ["-b:a", "48k"], id="cbr_48k"),
    ],
)
async def test_async_convert_audio_mp3_bitrate(
    hass: HomeAssistant,
    to_bitrate: int | None,
    expected_encoder_args: list[str],
) -> None:
    """Test that a preferred bitrate produces a constant bitrate MP3."""
    assert await async_setup_component(hass, ffmpeg.DOMAIN, {})

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(return_value=b"")
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        async for _chunk in tts._async_convert_audio(
            hass,
            "wav",
            _audio_data_gen(),
            "mp3",
            to_sample_rate=24000,
            to_sample_channels=1,
            to_bitrate=to_bitrate,
        ):
            pass

    command = list(mock_create_subprocess_exec.call_args.args)
    input_index = command.index("-i")
    assert command[input_index + 2 :] == [
        "-f",
        "mp3",
        "-ar",
        "24000",
        "-ac",
        "1",
        *expected_encoder_args,
        "-fflags",
        "+bitexact",
        "pipe:1",
    ]


async def test_default_engine_prefer_entity(
    hass: HomeAssistant,
    mock_tts_entity: MockTTSEntity,
    mock_provider: MockTTSProvider,
) -> None:
    """Test async_default_engine.

    In this tests there's an entity and a legacy provider.
    The test asserts async_default_engine returns the entity.
    """
    mock_tts_entity._attr_name = "New test"

    await mock_setup(hass, mock_provider)
    await mock_config_entry_setup(hass, mock_tts_entity)
    await hass.async_block_till_done()

    entity_engine = tts.async_resolve_engine(hass, "tts.new_test")
    assert entity_engine == "tts.new_test"
    provider_engine = tts.async_resolve_engine(hass, "test")
    assert provider_engine == "test"
    assert tts.async_default_engine(hass) == "tts.new_test"


@pytest.mark.parametrize(
    "config_flow_test_domains",
    [
        # Test different setup order to ensure the default is not influenced
        # by setup order.
        ("cloud", "new_test"),
        ("new_test", "cloud"),
    ],
)
async def test_default_engine_prefer_cloud_entity(
    hass: HomeAssistant,
    mock_provider: MockTTSProvider,
    config_flow_test_domains: str,
) -> None:
    """Test async_default_engine.

    In this tests there's an entity from domain cloud, an entity from domain new_test
    and a legacy provider.
    The test asserts async_default_engine returns the entity from domain cloud.
    """
    await mock_setup(hass, mock_provider)
    for domain in config_flow_test_domains:
        entity = MockTTSEntity(DEFAULT_LANG)
        entity._attr_name = f"{domain} TTS entity"
        await mock_config_entry_setup(hass, entity, test_domain=domain)
    await hass.async_block_till_done()

    for domain in config_flow_test_domains:
        entity_engine = tts.async_resolve_engine(hass, f"tts.{domain}_tts_entity")
        assert entity_engine == f"tts.{domain}_tts_entity"
    provider_engine = tts.async_resolve_engine(hass, "test")
    assert provider_engine == "test"
    assert tts.async_default_engine(hass) == "tts.cloud_tts_entity"


async def test_stream(hass: HomeAssistant, mock_tts_entity: MockTTSEntity) -> None:
    """Test creating streams."""
    await mock_config_entry_setup(hass, mock_tts_entity)

    stream = tts.async_create_stream(hass, mock_tts_entity.entity_id)
    assert stream.language == mock_tts_entity.default_language
    assert stream.options == (mock_tts_entity.default_options or {})
    assert stream.supports_streaming_input is False
    assert tts.async_get_stream(hass, stream.token) is stream
    stream.async_set_message("beer")
    result_data = b"".join([chunk async for chunk in stream.async_stream_result()])
    assert result_data == MOCK_DATA

    async def async_stream_tts_audio(
        request: tts.TTSAudioRequest,
    ) -> tts.TTSAudioResponse:
        """Mock stream TTS audio."""

        async def gen_data():
            async for msg in request.message_gen:
                yield msg.encode()

        return tts.TTSAudioResponse(
            extension="mp3",
            data_gen=gen_data(),
        )

    mock_tts_entity.async_stream_tts_audio = async_stream_tts_audio
    mock_tts_entity.async_supports_streaming_input = Mock(return_value=True)

    async def stream_message():
        """Mock stream message."""
        yield "he"
        yield "ll"
        yield "o"

    stream = tts.async_create_stream(hass, mock_tts_entity.entity_id)
    assert stream.supports_streaming_input is True
    stream.async_set_message_stream(stream_message())
    result_data = b"".join([chunk async for chunk in stream.async_stream_result()])
    assert result_data == b"hello"

    data = b"beer"
    stream2 = MockResultStream(hass, "wav", data)
    assert tts.async_get_stream(hass, stream2.token) is stream2
    assert stream2.extension == "wav"
    result_data = b"".join([chunk async for chunk in stream2.async_stream_result()])
    assert result_data == data


async def _message_stream() -> AsyncGenerator[str]:
    """Stream a message."""
    yield "beer"


@pytest.mark.parametrize(
    "set_message",
    [
        pytest.param(lambda stream: stream.async_set_message("beer"), id="message"),
        pytest.param(
            lambda stream: stream.async_set_message_stream(_message_stream()),
            id="message_stream",
        ),
    ],
)
async def test_stream_set_message_after_memory_cache_age(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_tts_entity: MockTTSEntity,
    set_message: Callable[[tts.ResultStream], None],
) -> None:
    """Test a stream created long before its message is set can still be fetched.

    A pipeline creates its stream when the run starts, for example before
    waiting for the wake word, which can be long before the message is known.
    """
    await mock_config_entry_setup(hass, mock_tts_entity)
    stream = tts.async_create_stream(hass, mock_tts_entity.entity_id)

    freezer.tick(DEFAULT_TIME_MEMORY + 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    set_message(stream)

    assert tts.async_get_stream(hass, stream.token) is stream
    result_data = b"".join([chunk async for chunk in stream.async_stream_result()])
    assert result_data


async def test_stream_override_result_after_memory_cache_age(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_tts_entity: MockTTSEntity,
    tmp_path: Path,
) -> None:
    """Test a stream overridden long after it was created can still be fetched."""
    await mock_config_entry_setup(hass, mock_tts_entity)
    stream = tts.async_create_stream(hass, mock_tts_entity.entity_id)

    freezer.tick(DEFAULT_TIME_MEMORY + 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # The Assist pipeline overrides the result for its local acknowledgment
    stream.async_override_result(tmp_path / "acknowledge.mp3")

    assert tts.async_get_stream(hass, stream.token) is stream


async def test_result_stream_message_set_idempotent(
    hass: HomeAssistant, mock_tts_entity: MockTTSEntity
) -> None:
    """Test setting a result stream message more than once."""
    await mock_config_entry_setup(hass, mock_tts_entity)

    stream = tts.async_create_stream(hass, mock_tts_entity.entity_id)
    stream.async_set_message("hello")
    cache_first = stream._result_cache.result()
    stream.async_set_message("world")
    assert stream._result_cache.result() is cache_first

    async def async_stream_tts_audio(
        request: tts.TTSAudioRequest,
    ) -> tts.TTSAudioResponse:
        """Mock stream TTS audio."""

        async def gen_data():
            async for msg in request.message_gen:
                yield msg.encode()

        return tts.TTSAudioResponse(
            extension="mp3",
            data_gen=gen_data(),
        )

    mock_tts_entity.async_stream_tts_audio = async_stream_tts_audio
    mock_tts_entity.async_supports_streaming_input = Mock(return_value=True)

    async def stream_message():
        """Mock stream message."""
        yield "h"

    stream2 = tts.async_create_stream(hass, mock_tts_entity.entity_id)
    stream2.async_set_message_stream(stream_message())
    cache_first = stream2._result_cache.result()
    stream2.async_set_message_stream(stream_message())
    assert stream2._result_cache.result() is cache_first


_PCM_WAV_OPTIONS = {
    TextToSpeechCommonOption.PREFERRED_FORMAT: "wav",
    TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 16000,
    TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 1,
    TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: 2,
}


def _read_wav(data: bytes) -> tuple[int, int, int, bytes]:
    """Return the sample rate, width, channels and frames of WAV data."""
    with io.BytesIO(data) as wav_io, wave.open(wav_io, "rb") as wav_reader:
        return (
            wav_reader.getframerate(),
            wav_reader.getsampwidth(),
            wav_reader.getnchannels(),
            wav_reader.readframes(wav_reader.getnframes()),
        )


async def test_audio_stream(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test a stream of audio that is not generated by a TTS engine."""
    assert await async_setup_component(hass, DOMAIN, {})

    stream = tts.async_create_audio_stream(hass, options=_PCM_WAV_OPTIONS)
    assert stream.engine is None
    assert stream.language is None
    assert stream.extension == "wav"
    assert stream.supports_streaming_input is False
    assert tts.async_get_stream(hass, stream.token) is stream

    with patch("asyncio.create_subprocess_exec") as mock_create_subprocess_exec:
        stream.async_set_audio_stream(
            tts.PcmFormat(sample_rate=16000, sample_width=2, channels=1),
            _async_chunks(b"\x01\x02", b"\x03\x04"),
        )

        client = await hass_client()
        response = await client.get(stream.url)
        assert response.status == HTTPStatus.OK
        assert response.content_type == stream.content_type
        result_data = await response.read()

    # PCM audio already in the preferred format only gets a WAV header
    mock_create_subprocess_exec.assert_not_called()
    assert _read_wav(result_data) == (16000, 2, 1, b"\x01\x02\x03\x04")

    # Audio streams are never stored in the file cache
    assert stream.async_get_media_path() is None


async def test_audio_stream_with_conversion(hass: HomeAssistant) -> None:
    """Test a stream of audio that is converted to the preferred format."""
    assert await async_setup_component(hass, DOMAIN, {})

    stream = tts.async_create_audio_stream(hass, options=_PCM_WAV_OPTIONS)

    # Like the 24Khz audio of a speech-to-speech model
    stream.async_set_audio_stream(
        tts.PcmFormat(sample_rate=24000, sample_width=2, channels=1),
        _async_chunks(bytes(24000 * 2)),  # 1 second @ 24Khz/mono
    )
    result_data = b"".join([chunk async for chunk in stream.async_stream_result()])

    assert _read_wav(result_data) == (16000, 2, 1, bytes(16000 * 2))


@pytest.mark.parametrize(
    ("pcm_format", "expected_input"),
    [
        pytest.param(
            tts.PcmFormat(sample_rate=24000, sample_width=2, channels=1),
            "-f s16le -ar 24000 -ac 1 -probesize 32 -i pipe:0",
            id="16bit",
        ),
        pytest.param(
            tts.PcmFormat(sample_rate=8000, sample_width=1, channels=1),
            "-f u8 -ar 8000 -ac 1 -probesize 32 -i pipe:0",
            id="8bit",
        ),
        pytest.param(
            tts.PcmFormat(sample_rate=48000, sample_width=4, channels=2),
            "-f s32le -ar 48000 -ac 2 -probesize 32 -i pipe:0",
            id="32bit_stereo",
        ),
    ],
)
async def test_audio_stream_ffmpeg_input(
    hass: HomeAssistant, pcm_format: tts.PcmFormat, expected_input: str
) -> None:
    """Test ffmpeg is told the format of the raw PCM audio."""
    assert await async_setup_component(hass, DOMAIN, {})

    stream = tts.async_create_audio_stream(hass)
    assert stream.extension == "mp3"

    mock_process = MagicMock()
    mock_process.stdin.drain = AsyncMock()
    mock_process.stdout.read = AsyncMock(side_effect=[b"mp3 audio", b""])
    mock_process.wait = AsyncMock(return_value=0)

    with patch(
        "asyncio.create_subprocess_exec", return_value=mock_process
    ) as mock_create_subprocess_exec:
        stream.async_set_audio_stream(pcm_format, _async_chunks(b"audio"))
        result_data = b"".join([chunk async for chunk in stream.async_stream_result()])

    assert result_data == b"mp3 audio"
    command = " ".join(mock_create_subprocess_exec.call_args.args)
    assert expected_input in command
    assert "-f mp3" in command


@pytest.mark.parametrize(
    ("sample_rate", "sample_width", "channels"),
    [
        pytest.param(16000, 5, 1, id="sample_width"),
        pytest.param(0, 2, 1, id="sample_rate"),
        pytest.param(16000, 2, 0, id="channels"),
    ],
)
def test_pcm_format_invalid(sample_rate: int, sample_width: int, channels: int) -> None:
    """Test a PCM format that cannot be converted is rejected."""
    with pytest.raises(ValueError):
        tts.PcmFormat(
            sample_rate=sample_rate, sample_width=sample_width, channels=channels
        )


async def test_audio_stream_unsupported_options(hass: HomeAssistant) -> None:
    """Test a stream of audio only supports the preferred format options."""
    assert await async_setup_component(hass, DOMAIN, {})

    with pytest.raises(ServiceValidationError, match="voice"):
        tts.async_create_audio_stream(
            hass,
            options={
                TextToSpeechCommonOption.PREFERRED_FORMAT: "wav",
                TextToSpeechCommonOption.VOICE: "alice",
            },
        )


@pytest.mark.parametrize(
    "set_message",
    [
        pytest.param(lambda stream: stream.async_set_message("beer"), id="message"),
        pytest.param(
            lambda stream: stream.async_set_message_stream(_message_stream()),
            id="message_stream",
        ),
    ],
)
async def test_audio_stream_set_message(
    hass: HomeAssistant, set_message: Callable[[tts.ResultStream], None]
) -> None:
    """Test a stream of audio cannot generate speech from a message."""
    assert await async_setup_component(hass, DOMAIN, {})

    stream = tts.async_create_audio_stream(hass)

    with pytest.raises(HomeAssistantError) as exc_info:
        set_message(stream)

    assert exc_info.value.translation_key == "no_engine"


async def test_audio_stream_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test an error in a stream of audio is raised to its consumers."""
    assert await async_setup_component(hass, DOMAIN, {})

    async def failing_audio_stream() -> AsyncGenerator[bytes]:
        yield b"\x01\x02"
        raise ValueError("Boom!")

    stream = tts.async_create_audio_stream(hass, options=_PCM_WAV_OPTIONS)
    stream.async_set_audio_stream(
        tts.PcmFormat(sample_rate=16000, sample_width=2, channels=1),
        failing_audio_stream(),
    )

    with pytest.raises(ValueError, match="Boom!"):
        async for _chunk in stream.async_stream_result():
            pass

    await hass.async_block_till_done()
    assert "Error getting audio from stream: Boom!" in caplog.text
    assert not hass.data[tts.DATA_TTS_MANAGER].mem_cache


async def test_set_audio_stream_on_engine_stream(
    hass: HomeAssistant, mock_tts_entity: MockTTSEntity
) -> None:
    """Test audio can replace generated speech on a stream with a TTS engine."""
    await mock_config_entry_setup(hass, mock_tts_entity)

    stream = tts.async_create_stream(
        hass,
        mock_tts_entity.entity_id,
        options={TextToSpeechCommonOption.PREFERRED_FORMAT: "wav"},
    )
    pcm_format = tts.PcmFormat(sample_rate=22050, sample_width=2, channels=1)
    stream.async_set_audio_stream(pcm_format, _async_chunks(b"\x01\x02"))

    # Whatever sets the result first is used
    stream.async_set_message("beer")
    stream.async_set_audio_stream(pcm_format, _async_chunks(b"\x03\x04"))

    result_data = b"".join([chunk async for chunk in stream.async_stream_result()])
    assert _read_wav(result_data) == (22050, 2, 1, b"\x01\x02")


async def test_tts_cache() -> None:
    """Test TTSCache."""

    async def data_gen(queue: asyncio.Queue[bytes | Exception | None]):
        while chunk := await queue.get():
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    queue = asyncio.Queue()
    cache = tts.TTSCache("test-key", "mp3", data_gen(queue))
    assert cache.cache_key == "test-key"
    assert cache.extension == "mp3"

    for i in range(10):
        queue.put_nowait(f"{i}".encode())
    queue.put_nowait(None)

    assert await cache.async_load_data() == b"0123456789"

    with pytest.raises(RuntimeError):
        await cache.async_load_data()

    # When data is loaded, we get it all in 1 chunk
    cur = 0
    async for chunk in cache.async_stream_data():
        assert chunk == b"0123456789"
        cur += 1
    assert cur == 1

    # Show we can stream the data while it's still being generated
    async def consume_cache(cache: tts.TTSCache):
        return b"".join([chunk async for chunk in cache.async_stream_data()])

    queue = asyncio.Queue()
    cache = tts.TTSCache("test-key", "mp3", data_gen(queue))

    load_data_task = asyncio.create_task(cache.async_load_data())
    consume_pre_data_loaded_task = asyncio.create_task(consume_cache(cache))
    queue.put_nowait(b"0")
    await asyncio.sleep(0)
    queue.put_nowait(b"1")
    await asyncio.sleep(0)
    consume_mid_data_task = asyncio.create_task(consume_cache(cache))
    queue.put_nowait(b"2")
    await asyncio.sleep(0)
    queue.put_nowait(None)
    consume_post_data_loaded_task = asyncio.create_task(consume_cache(cache))
    await asyncio.sleep(0)
    assert await load_data_task == b"012"
    assert await consume_post_data_loaded_task == b"012"
    assert await consume_mid_data_task == b"012"
    assert await consume_pre_data_loaded_task == b"012"

    # Now with errors
    async def consume_cache(cache: tts.TTSCache):
        return b"".join([chunk async for chunk in cache.async_stream_data()])

    queue = asyncio.Queue()
    cache = tts.TTSCache("test-key", "mp3", data_gen(queue))

    load_data_task = asyncio.create_task(cache.async_load_data())
    consume_pre_data_loaded_task = asyncio.create_task(consume_cache(cache))
    queue.put_nowait(b"0")
    await asyncio.sleep(0)
    queue.put_nowait(b"1")
    await asyncio.sleep(0)
    consume_mid_data_task = asyncio.create_task(consume_cache(cache))
    queue.put_nowait(ValueError("Boom!"))
    await asyncio.sleep(0)
    queue.put_nowait(None)
    consume_post_data_loaded_task = asyncio.create_task(consume_cache(cache))
    await asyncio.sleep(0)
    with pytest.raises(ValueError):
        assert await load_data_task == b"012"
    with pytest.raises(ValueError):
        assert await consume_post_data_loaded_task == b"012"
    with pytest.raises(ValueError):
        assert await consume_mid_data_task == b"012"
    with pytest.raises(ValueError):
        assert await consume_pre_data_loaded_task == b"012"


async def test_async_internal_get_tts_audio_called(
    hass: HomeAssistant,
    mock_tts_entity: MockTTSEntity,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test non-streaming entity calls async_internal_get_tts_audio."""

    await mock_config_entry_setup(hass, mock_tts_entity)

    # Non-streaming
    assert mock_tts_entity.async_supports_streaming_input() is False

    with patch(
        "homeassistant.components.tts.entity.TextToSpeechEntity.async_internal_get_tts_audio"
    ) as internal_get_tts_audio:
        media_source_id = tts.generate_media_source_id(
            hass,
            "test message",
            "tts.test",
            "en_US",
            cache=None,
        )

        url = await get_media_source_url(hass, media_source_id)
        client = await hass_client()
        await client.get(url)

        # async_internal_get_tts_audio is called
        internal_get_tts_audio.assert_called_once_with("test message", "en_US", {})


async def test_stream_preferred_options_handled_by_engine(
    hass: HomeAssistant, mock_tts_entity: MockTTSEntity
) -> None:
    """Test that options the engine handles itself do not trigger ffmpeg."""
    preferred_options = {
        TextToSpeechCommonOption.PREFERRED_FORMAT: "mp3",
        TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 24000,
        TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 1,
        TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: 2,
        TextToSpeechCommonOption.PREFERRED_BITRATE: 48,
    }
    mock_tts_entity._supported_options = list(preferred_options)
    mock_tts_entity.get_tts_audio = Mock(return_value=("mp3", MOCK_DATA))
    await mock_config_entry_setup(hass, mock_tts_entity)

    stream = tts.async_create_stream(
        hass, mock_tts_entity.entity_id, options=preferred_options
    )
    stream.async_set_message("beer")

    with patch("asyncio.create_subprocess_exec") as mock_create_subprocess_exec:
        result_data = b"".join([chunk async for chunk in stream.async_stream_result()])

    mock_create_subprocess_exec.assert_not_called()
    assert result_data == MOCK_DATA
    assert (
        mock_tts_entity.get_tts_audio.call_args.kwargs["options"] == preferred_options
    )


async def test_stream_conversion_keeps_options_handled_by_engine(
    hass: HomeAssistant, mock_tts_entity: MockTTSEntity
) -> None:
    """Test that a conversion for one option keeps the ones the engine handled."""
    mock_tts_entity._supported_options = [
        TextToSpeechCommonOption.PREFERRED_FORMAT,
        TextToSpeechCommonOption.PREFERRED_BITRATE,
    ]
    mock_tts_entity.get_tts_audio = Mock(return_value=("mp3", MOCK_DATA))
    await mock_config_entry_setup(hass, mock_tts_entity)

    stream = tts.async_create_stream(
        hass,
        mock_tts_entity.entity_id,
        options={
            TextToSpeechCommonOption.PREFERRED_FORMAT: "mp3",
            TextToSpeechCommonOption.PREFERRED_BITRATE: 48,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 16000,
        },
    )

    async def converted_audio() -> AsyncGenerator[bytes]:
        yield MOCK_DATA

    with patch(
        "homeassistant.components.tts._async_convert_audio",
        return_value=converted_audio(),
    ) as mock_convert_audio:
        stream.async_set_message("beer")
        result_data = b"".join([chunk async for chunk in stream.async_stream_result()])

    assert result_data == MOCK_DATA
    # The engine cannot set the sample rate, so ffmpeg must keep its bitrate
    assert mock_convert_audio.call_args.kwargs["to_sample_rate"] == 16000
    assert mock_convert_audio.call_args.kwargs["to_bitrate"] == 48


async def test_stream_override(
    hass: HomeAssistant, mock_tts_entity: MockTTSEntity
) -> None:
    """Test overriding streams with a media path."""
    await mock_config_entry_setup(hass, mock_tts_entity)

    stream = tts.async_create_stream(hass, mock_tts_entity.entity_id)

    with tempfile.NamedTemporaryFile(mode="wb+", suffix=".wav") as wav_file:
        with wave.open(wav_file, "wb") as wav_writer:
            wav_writer.setframerate(16000)
            wav_writer.setsampwidth(2)
            wav_writer.setnchannels(1)
            wav_writer.writeframes(bytes(16000 * 2))  # 1 second @ 16Khz/mono

        wav_file.seek(0)

        stream.async_override_result(wav_file.name)

        # An override without conversion is available directly on disk.
        assert stream.async_get_media_path() == Path(wav_file.name)

        result_data = b"".join([chunk async for chunk in stream.async_stream_result()])

    # Verify the result
    with io.BytesIO(result_data) as wav_io, wave.open(wav_io, "rb") as wav_reader:
        assert wav_reader.getframerate() == 16000
        assert wav_reader.getsampwidth() == 2
        assert wav_reader.getnchannels() == 1
        assert wav_reader.readframes(wav_reader.getnframes()) == bytes(
            16000 * 2
        )  # 1 second @ 16Khz/mono


async def test_stream_override_with_conversion(
    hass: HomeAssistant, mock_tts_entity: MockTTSEntity
) -> None:
    """Test overriding streams with a media path that requires conversion."""
    await mock_config_entry_setup(hass, mock_tts_entity)

    stream = tts.async_create_stream(
        hass,
        mock_tts_entity.entity_id,
        options={
            TextToSpeechCommonOption.PREFERRED_FORMAT: "wav",
            TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 22050,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: 2,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 2,
        },
    )

    # Use a temp file here since ffmpeg will read it directly
    with tempfile.NamedTemporaryFile(mode="wb+", suffix=".wav") as wav_file:
        with wave.open(wav_file, "wb") as wav_writer:
            wav_writer.setframerate(16000)
            wav_writer.setsampwidth(2)
            wav_writer.setnchannels(1)
            wav_writer.writeframes(bytes(16000 * 2))  # 1 second @ 16Khz/mono

        wav_file.seek(0)
        stream.async_override_result(wav_file.name)

        # An override that needs conversion no longer matches the file on disk,
        # so no path is exposed.
        assert stream.async_get_media_path() is None

        result_data = b"".join([chunk async for chunk in stream.async_stream_result()])

    # Verify the result has the preferred format
    with io.BytesIO(result_data) as wav_io, wave.open(wav_io, "rb") as wav_reader:
        assert wav_reader.getframerate() == 22050
        assert wav_reader.getsampwidth() == 2
        assert wav_reader.getnchannels() == 2
        assert wav_reader.readframes(wav_reader.getnframes()) == bytes(
            22050 * 2 * 2
        )  # 1 second @ 22.5Khz/stereo


async def test_stream_override_conversion_is_cached(
    hass: HomeAssistant, mock_tts_entity: MockTTSEntity
) -> None:
    """Test that a converted override is reused for the same format."""
    await mock_config_entry_setup(hass, mock_tts_entity)

    def create_stream(sample_rate: int) -> tts.ResultStream:
        return tts.async_create_stream(
            hass,
            mock_tts_entity.entity_id,
            options={
                TextToSpeechCommonOption.PREFERRED_FORMAT: "wav",
                TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: sample_rate,
            },
        )

    # Use a temp file here since ffmpeg will read it directly
    with (
        tempfile.NamedTemporaryFile(mode="wb+", suffix=".wav") as wav_file,
        patch(
            "asyncio.create_subprocess_exec", wraps=asyncio.create_subprocess_exec
        ) as mock_create_subprocess_exec,
    ):
        with wave.open(wav_file, "wb") as wav_writer:
            wav_writer.setframerate(16000)
            wav_writer.setsampwidth(2)
            wav_writer.setnchannels(1)
            wav_writer.writeframes(bytes(16000 * 2))  # 1 second @ 16Khz/mono

        wav_file.seek(0)

        results = []
        for sample_rate in (22050, 22050, 48000):
            stream = create_stream(sample_rate)
            stream.async_override_result(wav_file.name)
            results.append(
                b"".join([chunk async for chunk in stream.async_stream_result()])
            )

    # ffmpeg only runs again for a different format
    assert mock_create_subprocess_exec.call_count == 2
    assert results[0] == results[1]
    assert results[0] != results[2]


def test_write_tags_keeps_single_id3_tag() -> None:
    """Test tagging audio that already carries an ID3 tag does not add a second one."""
    data = load_fixture_bytes("tagged.mp3", DOMAIN)
    assert data.startswith(b"ID3")
    assert data.count(b"ID3") == 1

    tagged = ORIG_WRITE_TAGS(
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_test.mp3",
        data,
        "Test",
        "There is someone at the door.",
        "en",
        None,
    )

    assert tagged.startswith(b"ID3")
    assert tagged.count(b"ID3") == 1


def test_write_tags_sets_standard_id3_frames() -> None:
    """Test tagging audio carrying only the encoder frame sets standard frames."""
    data = load_fixture_bytes("tagged.mp3", DOMAIN)
    assert list(mutagen.File(io.BytesIO(data)).tags) == ["TSSE"]

    tagged = ORIG_WRITE_TAGS(
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_test.mp3",
        data,
        "Test",
        "There is someone at the door.",
        "en",
        None,
    )

    tags = mutagen.File(io.BytesIO(tagged)).tags
    assert tags["TPE1"].text == ["en"]
    assert tags["TALB"].text == ["Test"]
    assert tags["TIT2"].text == ["There is someone at the door."]
    assert "TSSE" in tags


def test_write_tags_adds_tag_to_untagged_audio() -> None:
    """Test audio arriving without an ID3 tag gets one holding the frames."""
    data = load_fixture_bytes("untagged.mp3", DOMAIN)
    assert not data.startswith(b"ID3")

    tagged = ORIG_WRITE_TAGS(
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_test.mp3",
        data,
        "Test",
        "There is someone at the door.",
        "en",
        None,
    )

    assert tagged.startswith(b"ID3")
    assert tagged.count(b"ID3") == 1
    tags = mutagen.File(io.BytesIO(tagged)).tags
    assert tags["TPE1"].text == ["en"]
    assert tags["TALB"].text == ["Test"]
    assert tags["TIT2"].text == ["There is someone at the door."]


def test_write_tags_fills_empty_id3_tag() -> None:
    """Test audio arriving with an ID3 tag holding no frames gets the frames."""
    data = b"ID3\x04\x00\x00\x00\x00\x00\x00" + load_fixture_bytes(
        "untagged.mp3", DOMAIN
    )
    assert not mutagen.File(io.BytesIO(data)).tags

    tagged = ORIG_WRITE_TAGS(
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_test.mp3",
        data,
        "Test",
        "There is someone at the door.",
        "en",
        None,
    )

    assert tagged.count(b"ID3") == 1
    tags = mutagen.File(io.BytesIO(tagged)).tags
    assert tags["TPE1"].text == ["en"]
    assert tags["TALB"].text == ["Test"]
    assert tags["TIT2"].text == ["There is someone at the door."]


def test_write_tags_overwrites_id3v1_metadata() -> None:
    """Test audio arriving with only an ID3v1 trailer gets the frames rewritten."""
    data = load_fixture_bytes("id3v1.mp3", DOMAIN)
    assert not data.startswith(b"ID3")
    assert data[-128:-125] == b"TAG"

    tagged = ORIG_WRITE_TAGS(
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_test.mp3",
        data,
        "Test",
        "There is someone at the door.",
        "en",
        None,
    )

    assert tagged.startswith(b"ID3")
    tags = mutagen.File(io.BytesIO(tagged)).tags
    assert tags["TPE1"].text == ["en"]
    assert tags["TALB"].text == ["Test"]
    assert tags["TIT2"].text == ["There is someone at the door."]


def test_write_tags_replaces_existing_frames() -> None:
    """Test frames carried through conversion from the provider are replaced."""
    data = load_fixture_bytes("untagged.mp3", DOMAIN)
    source = io.BytesIO(data)
    source.name = "source.mp3"
    source_file = mutagen.File(source)
    source_file.add_tags()
    source_file.tags.add(TIT2(encoding=Encoding.UTF8, text="Provider title"))
    source_file.tags.add(TPE1(encoding=Encoding.UTF8, text="Provider artist"))
    source.seek(0)
    source_file.save(source)

    tagged = ORIG_WRITE_TAGS(
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_test.mp3",
        source.getvalue(),
        "Test",
        "There is someone at the door.",
        "en",
        None,
    )

    tags = mutagen.File(io.BytesIO(tagged)).tags
    assert tags["TIT2"].text == ["There is someone at the door."]
    assert tags["TPE1"].text == ["en"]


def test_write_tags_uses_voice_as_artist() -> None:
    """Test the voice option replaces the language as the artist frame."""
    data = load_fixture_bytes("tagged.mp3", DOMAIN)

    tagged = ORIG_WRITE_TAGS(
        "42f18378fd4393d18c8dd11d03fa9563c1e54491_en-us_-_test.mp3",
        data,
        "Test",
        "There is someone at the door.",
        "en",
        {"voice": "JennyNeural"},
    )

    tags = mutagen.File(io.BytesIO(tagged)).tags
    assert tags["TPE1"].text == ["JennyNeural"]


@pytest.mark.parametrize("setup", ["mock_config_entry_setup"], indirect=True)
@pytest.mark.usefixtures("setup")
async def test_cache_message_unknown_provider(hass: HomeAssistant) -> None:
    """Test caching a message for an unknown provider raises a translated error."""
    manager = hass.data[tts.DATA_TTS_MANAGER]

    async def message_gen() -> AsyncGenerator[str]:
        yield "hello"

    with pytest.raises(HomeAssistantError) as exc_info:
        manager.async_cache_message_in_memory("non-existing", "hello", False, "en", {})
    assert exc_info.value.translation_domain == tts.DOMAIN
    assert exc_info.value.translation_key == "provider_not_found"
    assert exc_info.value.translation_placeholders == {"engine": "non-existing"}

    with pytest.raises(HomeAssistantError) as exc_info:
        manager.async_cache_message_stream_in_memory(
            "non-existing", message_gen(), "en", {}
        )
    assert exc_info.value.translation_domain == tts.DOMAIN
    assert exc_info.value.translation_key == "provider_not_found"
    assert exc_info.value.translation_placeholders == {"engine": "non-existing"}


@pytest.mark.parametrize(
    ("error_no", "translation_key"),
    [
        (errno.EACCES, "os_write_permission_denied"),
        (errno.ENOSPC, "os_write_no_space"),
        (errno.EROFS, "os_write_read_only"),
        (errno.ENOENT, "os_write_dir_not_found"),
        (errno.EIO, "os_write_error"),
    ],
)
async def test_init_cache_dir_error(
    hass: HomeAssistant, error_no: int, translation_key: str
) -> None:
    """Test a failure to create the cache folder raises a translated error."""
    manager = tts.SpeechManager(hass, True, "tts", DEFAULT_TIME_MEMORY)

    with (
        patch(
            "homeassistant.components.tts._init_tts_cache_dir",
            side_effect=OSError(error_no, "error"),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        manager._init_cache()
    assert exc_info.value.translation_domain == "homeassistant"
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"path": hass.config.path("tts")}


@pytest.mark.parametrize(
    ("error_no", "translation_key", "error_type"),
    [
        (errno.ENOENT, "os_read_not_found", ServiceValidationError),
        (errno.EACCES, "os_read_permission_denied", HomeAssistantError),
        (errno.EISDIR, "os_read_is_directory", HomeAssistantError),
        (errno.EIO, "os_read_error", HomeAssistantError),
    ],
)
async def test_init_cache_read_error(
    hass: HomeAssistant,
    tmp_path: Path,
    error_no: int,
    translation_key: str,
    error_type: type[HomeAssistantError],
) -> None:
    """Test a failure to list the cache folder raises a translated error."""
    manager = tts.SpeechManager(hass, True, str(tmp_path), DEFAULT_TIME_MEMORY)

    with (
        patch(
            "homeassistant.components.tts._get_cache_files",
            side_effect=OSError(error_no, "error"),
        ),
        pytest.raises(error_type) as exc_info,
    ):
        manager._init_cache()
    assert exc_info.value.translation_domain == "homeassistant"
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"path": str(tmp_path)}


@pytest.mark.parametrize(
    ("error_no", "translation_key", "error_type"),
    [
        (errno.ENOENT, "os_read_not_found", ServiceValidationError),
        (errno.EACCES, "os_read_permission_denied", HomeAssistantError),
        (errno.EISDIR, "os_read_is_directory", HomeAssistantError),
        (errno.EIO, "os_read_error", HomeAssistantError),
    ],
)
async def test_load_cache_file_error(
    hass: HomeAssistant,
    tmp_path: Path,
    error_no: int,
    translation_key: str,
    error_type: type[HomeAssistantError],
) -> None:
    """Test a failure to read a cached file raises a translated error."""
    manager = tts.SpeechManager(hass, True, str(tmp_path), DEFAULT_TIME_MEMORY)
    manager.file_cache["key"] = "speech.mp3"

    with (
        patch(
            "homeassistant.components.tts.open",
            side_effect=OSError(error_no, "error"),
        ),
        pytest.raises(error_type) as exc_info,
    ):
        async for _ in manager._async_load_file("key"):
            pass
    assert exc_info.value.translation_domain == "homeassistant"
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {
        "path": str(tmp_path / "speech.mp3")
    }
    assert "key" not in manager.file_cache


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(tts, id="tts"),
        pytest.param(tts.const, id="tts.const"),
    ],
)
@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(TextToSpeechServiceArgument.CACHE, "ATTR_", id="ATTR_CACHE"),
        pytest.param(TextToSpeechServiceArgument.LANGUAGE, "ATTR_", id="ATTR_LANGUAGE"),
        pytest.param(
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID,
            "ATTR_",
            id="ATTR_MEDIA_PLAYER_ENTITY_ID",
        ),
        pytest.param(TextToSpeechServiceArgument.MESSAGE, "ATTR_", id="ATTR_MESSAGE"),
        pytest.param(TextToSpeechServiceArgument.OPTIONS, "ATTR_", id="ATTR_OPTIONS"),
        pytest.param(
            TextToSpeechService.CLEAR_CACHE, "SERVICE_", id="SERVICE_CLEAR_CACHE"
        ),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: TextToSpeechService | TextToSpeechServiceArgument,
    constant_prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, constant_prefix, "2028.2.0"
    )
