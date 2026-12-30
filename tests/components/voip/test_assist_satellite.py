"""Test the Assist Satellite platform."""

import asyncio
from collections.abc import AsyncGenerator, Callable
import io
from typing import Any
from unittest.mock import Mock, call, patch
import wave

import pytest

from homeassistant.components import tts
from homeassistant.components.assist_pipeline import (
    async_get_pipeline,
    async_update_pipeline,
)
from homeassistant.components.voip.assist_satellite import Tones, VoipAssistSatellite
from homeassistant.components.voip.devices import VoIPDevice
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent as intent_helper
from homeassistant.helpers.network import NoURLAvailableError, get_url

from tests.components.tts.common import MockResultStream


@pytest.mark.parametrize(
    ("intent_args", "message"),
    [
        (
            {},
            "0:02:00 timer finished",
        ),
        (
            {"name": {"value": "pizza"}},
            "pizza finished",
        ),
    ],
)
async def test_timer_events(
    hass: HomeAssistant, voip_device: VoIPDevice, intent_args: dict, message: str
) -> None:
    """Test for timer events."""

    await intent_helper.async_handle(
        hass,
        "test",
        intent_helper.INTENT_START_TIMER,
        {
            "minutes": {"value": 2},
        }
        | intent_args,
        device_id=voip_device.device_id,
    )

    with (
        patch(
            "homeassistant.components.voip.assist_satellite.VoipAssistSatellite._resolve_announcement_media_id",
        ) as mock_resolve,
        patch(
            "homeassistant.components.voip.assist_satellite.VoipAssistSatellite.async_announce",
        ) as mock_announce,
    ):
        await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_DECREASE_TIMER,
            {
                "minutes": {"value": 2},
            },
            device_id=voip_device.device_id,
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    assert len(mock_resolve.mock_calls) == 1
    assert len(mock_announce.mock_calls) == 1
    assert mock_resolve.mock_calls[0][1][0] == message


@pytest.mark.parametrize("tls_without_url", [False, True])
@pytest.mark.parametrize(
    ("greeting", "tts_engine", "expected"),
    [
        ("Hello there!", "tts.test", True),
        (None, "tts.test", False),
        ("Hello there!", None, False),
    ],
)
async def test_incoming_call_greeting(
    hass: HomeAssistant,
    satellite: VoipAssistSatellite,
    greeting: str | None,
    tts_engine: str | None,
    expected: bool,
    tls_without_url: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Play an optional greeting only on the first turn of an incoming call."""
    pipeline = async_get_pipeline(hass)
    await async_update_pipeline(
        hass,
        pipeline,
        greeting=greeting,
        tts_engine=tts_engine,
        tts_language="en",
        tts_voice="Test voice",
    )

    if tls_without_url:
        monkeypatch.setattr(
            hass.config,
            "api",
            Mock(use_ssl=True, port=8123, local_ip="192.168.1.10"),
        )
        assert hass.config.internal_url is None
        assert hass.config.external_url is None
        with pytest.raises(NoURLAvailableError):
            get_url(hass)

    async def run_pipeline(**kwargs: Any) -> None:
        await asyncio.sleep(0)
        assert not satellite._tts_done.is_set()
        satellite._tts_done.set()

    audio = b"\x01\x00" * 160
    with io.BytesIO() as wav_io:
        with wave.open(wav_io, "wb") as wav_file:
            wav_file.setframerate(16000)
            wav_file.setsampwidth(2)
            wav_file.setnchannels(1)
            wav_file.writeframes(audio)
        stream = MockResultStream(hass, "wav", wav_io.getvalue())
    with (
        patch.object(tts, "async_resolve_engine", return_value="tts.test"),
        patch.object(tts, "async_create_stream", return_value=stream) as create,
        patch.object(satellite, "_async_send_audio") as send,
        patch.object(
            satellite, "async_accept_pipeline_from_satellite", side_effect=run_pipeline
        ) as accept,
    ):
        satellite._tones = Tones(0)
        satellite.connection_made(Mock())
        for _ in range(2):
            satellite.on_chunk(b"\x00\x00")
            task = satellite._run_pipeline_task
            assert task is not None
            async with asyncio.timeout(1):
                await task

        assert accept.await_count == 2
        assert create.call_count == int(expected)
        assert send.await_count == int(expected)
        assert create.call_args_list == [
            call(
                hass,
                engine="tts.test",
                language="en",
                options={
                    **satellite._resolve_tts_options(),
                    tts.TextToSpeechCommonOption.VOICE: "Test voice",
                },
            )
        ] * int(expected)
        assert stream.test_set_message == (greeting if expected else None)
        assert send.await_args_list == [call(audio)] * int(expected)

        satellite.disconnect()
        satellite.connection_made(Mock())
        satellite.on_chunk(b"\x00\x00")
        task = satellite._run_pipeline_task
        assert task is not None
        async with asyncio.timeout(1):
            await task

        assert create.call_count == 2 * int(expected)
        assert send.await_count == 2 * int(expected)


@pytest.mark.parametrize("engine", [None, "tts.test"])
async def test_incoming_greeting_failure(
    hass: HomeAssistant, satellite: VoipAssistSatellite, engine: str | None
) -> None:
    """Continue listening if the greeting cannot be synthesized."""
    await async_update_pipeline(
        hass,
        async_get_pipeline(hass),
        greeting="Hello there!",
        tts_engine="tts.test",
        tts_language="en",
    )

    async def run_pipeline(**kwargs: Any) -> None:
        await asyncio.sleep(0)
        assert not satellite._tts_done.is_set()
        satellite._tts_done.set()

    with (
        patch.object(tts, "async_resolve_engine", return_value=engine),
        patch.object(
            tts, "async_create_stream", side_effect=HomeAssistantError
        ) as create,
        patch.object(
            satellite, "async_accept_pipeline_from_satellite", side_effect=run_pipeline
        ) as accept,
    ):
        satellite._tones = Tones(0)
        satellite.connection_made(Mock())
        satellite.on_chunk(b"\x00\x00")
        task = satellite._run_pipeline_task
        assert task is not None
        async with asyncio.timeout(1):
            await task
        assert create.call_count == int(engine is not None)
        accept.assert_awaited_once()


@pytest.mark.parametrize("audio", [b"", b"RIFF"], ids=["empty", "truncated"])
async def test_incoming_greeting_invalid_audio(
    hass: HomeAssistant, satellite: VoipAssistSatellite, audio: bytes
) -> None:
    """Continue listening if the greeting WAV result is incomplete."""
    await async_update_pipeline(
        hass,
        async_get_pipeline(hass),
        greeting="Hello there!",
        tts_engine="tts.test",
        tts_language="en",
    )
    stream = MockResultStream(hass, "wav", audio)

    async def run_pipeline(**kwargs: Any) -> None:
        assert not satellite._tts_done.is_set()
        satellite._tts_done.set()

    with (
        patch.object(tts, "async_resolve_engine", return_value="tts.test"),
        patch.object(tts, "async_create_stream", return_value=stream) as create,
        patch.object(satellite, "_async_send_audio") as send,
        patch.object(
            satellite, "async_accept_pipeline_from_satellite", side_effect=run_pipeline
        ) as accept,
    ):
        satellite._tones = Tones(0)
        satellite.connection_made(Mock())
        satellite.on_chunk(b"\x00\x00")
        task = satellite._run_pipeline_task
        assert task is not None
        async with asyncio.timeout(1):
            await task
        create.assert_called_once()
        send.assert_not_awaited()
        accept.assert_awaited_once()


async def _failed_greeting_stream() -> AsyncGenerator[bytes]:
    yield b""
    raise RuntimeError("TTS provider error")


async def _stalled_greeting_stream() -> AsyncGenerator[bytes]:
    yield b""
    await asyncio.Event().wait()


@pytest.mark.parametrize(
    "stream_result",
    [
        pytest.param(_failed_greeting_stream, id="provider-error"),
        pytest.param(_stalled_greeting_stream, id="loading-timeout"),
    ],
)
async def test_incoming_greeting_stream_failure(
    hass: HomeAssistant,
    satellite: VoipAssistSatellite,
    stream_result: Callable[[], AsyncGenerator[bytes]],
) -> None:
    """A failed or stalled TTS provider must not prevent listening."""
    await async_update_pipeline(
        hass,
        async_get_pipeline(hass),
        greeting="Hello there!",
        tts_engine="tts.test",
        tts_language="en",
    )
    stream = MockResultStream(hass, "wav", b"")

    async def run_pipeline(**kwargs: Any) -> None:
        assert not satellite._tts_done.is_set()
        satellite._tts_done.set()

    with (
        patch(
            "homeassistant.components.voip.assist_satellite._PIPELINE_TIMEOUT_SEC",
            0.1,
        ),
        patch.object(stream, "async_stream_result", side_effect=stream_result),
        patch.object(tts, "async_resolve_engine", return_value="tts.test"),
        patch.object(tts, "async_create_stream", return_value=stream),
        patch.object(satellite, "_async_send_audio") as send,
        patch.object(
            satellite, "async_accept_pipeline_from_satellite", side_effect=run_pipeline
        ) as accept,
    ):
        satellite._tones = Tones(0)
        satellite.connection_made(Mock())
        satellite.on_chunk(b"\x00\x00")
        task = satellite._run_pipeline_task
        assert task is not None
        async with asyncio.timeout(1):
            await task

        send.assert_not_awaited()
        accept.assert_awaited_once()


async def test_incoming_greeting_playback_exceeds_synthesis_timeout(
    hass: HomeAssistant, satellite: VoipAssistSatellite
) -> None:
    """Wait for playback to finish even after the synthesis deadline."""
    await async_update_pipeline(
        hass,
        async_get_pipeline(hass),
        greeting="Hello there!",
        tts_engine="tts.test",
        tts_language="en",
    )
    audio = b"\x01\x00" * 11200
    with io.BytesIO() as wav_io:
        with wave.open(wav_io, "wb") as wav_file:
            wav_file.setframerate(16000)
            wav_file.setsampwidth(2)
            wav_file.setnchannels(1)
            wav_file.writeframes(audio)
        stream = MockResultStream(hass, "wav", wav_io.getvalue())

    playback_done = asyncio.Event()

    async def send_audio(audio_bytes: bytes) -> None:
        assert audio_bytes == audio
        await asyncio.sleep(0.7)
        playback_done.set()

    async def run_pipeline(**kwargs: Any) -> None:
        assert playback_done.is_set()
        assert not satellite._tts_done.is_set()
        satellite._tts_done.set()

    with (
        patch(
            "homeassistant.components.voip.assist_satellite._PIPELINE_TIMEOUT_SEC",
            0.5,
        ),
        patch(
            "homeassistant.components.voip.assist_satellite._HANGUP_SEC",
            10.0,
        ),
        patch.object(tts, "async_resolve_engine", return_value="tts.test"),
        patch.object(tts, "async_create_stream", return_value=stream),
        patch.object(satellite, "_async_send_audio", side_effect=send_audio) as send,
        patch.object(
            satellite, "async_accept_pipeline_from_satellite", side_effect=run_pipeline
        ) as accept,
    ):
        satellite._tones = Tones(0)
        satellite.connection_made(Mock())
        satellite.on_chunk(b"\x00\x00")
        task = satellite._run_pipeline_task
        assert task is not None
        async with asyncio.timeout(3):
            await task

        send.assert_awaited_once_with(audio)
        accept.assert_awaited_once()


async def test_hangup_during_greeting(
    hass: HomeAssistant, satellite: VoipAssistSatellite
) -> None:
    """Cancelling a greeting cannot prevent a subsequent call."""
    await async_update_pipeline(
        hass,
        async_get_pipeline(hass),
        greeting="Hello there!",
        tts_engine="tts.test",
        tts_language="en",
    )
    started = asyncio.Event()

    stream = MockResultStream(hass, "wav", b"")

    async def resolve_first() -> AsyncGenerator[bytes]:
        started.set()
        yield b""
        await asyncio.Event().wait()

    async def run_pipeline(**kwargs: Any) -> None:
        await asyncio.sleep(0)
        satellite._tts_done.set()

    with (
        patch.object(tts, "async_resolve_engine", return_value="tts.test"),
        patch.object(tts, "async_create_stream", return_value=stream) as create,
        patch.object(
            stream, "async_stream_result", side_effect=resolve_first
        ) as result,
        patch.object(
            satellite, "async_accept_pipeline_from_satellite", side_effect=run_pipeline
        ) as accept,
    ):
        satellite._tones = Tones(0)
        satellite.connection_made(Mock())
        satellite.on_chunk(b"\x00\x00")
        async with asyncio.timeout(1):
            await started.wait()
        first_task = satellite._run_pipeline_task
        assert first_task is not None

        satellite.disconnect()
        with pytest.raises(asyncio.CancelledError):
            await first_task
        accept.assert_not_awaited()

        result.side_effect = _failed_greeting_stream
        satellite.connection_made(Mock())
        satellite.on_chunk(b"\x00\x00")
        next_task = satellite._run_pipeline_task
        assert next_task is not None
        async with asyncio.timeout(1):
            await next_task
        assert create.call_count == 2
        accept.assert_awaited_once()
