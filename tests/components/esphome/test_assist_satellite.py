"""Test ESPHome voice assistant server."""

import asyncio
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import replace
from functools import partial
from http import HTTPStatus
import io
from pathlib import Path
import socket
import struct
from typing import Any
from unittest.mock import AsyncMock, Mock, call, patch
import wave

from aioesphomeapi import (
    APIClient,
    MediaPlayerFormatPurpose,
    MediaPlayerInfo,
    MediaPlayerSupportedFormat,
    VoiceAssistantAnnounceFinished,
    VoiceAssistantAudioSettings,
    VoiceAssistantCommandFlag,
    VoiceAssistantEventType,
    VoiceAssistantFeature,
    VoiceAssistantWakeWordAudio,
)
import pytest
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components import (
    assist_pipeline,
    assist_satellite,
    conversation,
    stt,
    voice_support,
)
from homeassistant.components.assist_pipeline import (
    AudioSettings,
    PipelineEvent,
    PipelineEventType,
    PipelineNotFound,
    PipelineStage,
    VadSensitivity,
)
from homeassistant.components.assist_pipeline.runtime import KEY_ASSIST_PIPELINE  # pylint: disable=home-assistant-component-root-import
from homeassistant.components.assist_satellite import (
    AssistSatelliteConfiguration,
    AssistSatelliteEntityFeature,
    AssistSatelliteWakeWord,
)

# pylint: disable-next=home-assistant-component-root-import
from homeassistant.components.assist_satellite.entity import AssistSatelliteState
from homeassistant.components.esphome.assist_satellite import (
    EsphomeAssistSatellite,
    VoiceAssistantUDPServer,
    async_get_custom_wake_words,
)
from homeassistant.components.esphome.const import NO_WAKE_WORD
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN, SelectService
from homeassistant.components.tts import TextToSpeechCommonOption
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, intent as intent_helper
from homeassistant.helpers.network import get_url
from homeassistant.setup import async_setup_component
from homeassistant.util.async_ import create_eager_task

from .common import get_satellite_entity
from .conftest import MockESPHomeDeviceType

from tests.components.tts.common import MockResultStream


@pytest.fixture
def mock_wav() -> bytes:
    """Return test WAV audio."""
    with io.BytesIO() as wav_io:
        with wave.open(wav_io, "wb") as wav_file:
            wav_file.setframerate(16000)
            wav_file.setsampwidth(2)
            wav_file.setnchannels(1)
            wav_file.writeframes(b"test-wav")

        return wav_io.getvalue()


async def test_no_satellite_without_voice_assistant(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test satellite entity is not created without a voice assistant."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={},
    )
    await hass.async_block_till_done()

    # No satellite entity should be created
    assert get_satellite_entity(hass, mock_device.device_info.mac_address) is None


async def test_pipeline_api_audio(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    mock_wav: bytes,
) -> None:
    """Test a complete pipeline run with API audio (over the TCP connection)."""
    conversation_id = "test-conversation-id"

    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
            | VoiceAssistantFeature.API_AUDIO
        },
    )
    await hass.async_block_till_done()
    dev = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, mock_device.entry.unique_id),
        mock_device.entry.entry_id,
    )

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    # Block TTS streaming until we're ready.
    # This makes it easier to verify the order of pipeline events.
    stream_tts_audio_ready = asyncio.Event()
    original_stream_tts_audio = satellite._stream_tts_audio

    async def _stream_tts_audio(*args, **kwargs):
        await stream_tts_audio_ready.wait()
        await original_stream_tts_audio(*args, **kwargs)

    async def async_pipeline_from_audio_stream(*args, device_id, **kwargs):
        assert device_id == dev.id

        stt_stream = kwargs["stt_stream"]

        chunks = [chunk async for chunk in stt_stream]

        # Verify test API audio
        assert chunks == [b"test-mic"]

        event_callback = kwargs["event_callback"]

        # Test unknown event type
        event_callback(
            PipelineEvent(
                type="unknown-event",
                data={},
            )
        )

        mock_client.send_voice_assistant_event.assert_not_called()

        # Test error event
        event_callback(
            PipelineEvent(
                type=PipelineEventType.ERROR,
                data={"code": "test-error-code", "message": "test-error-message"},
            )
        )

        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_ERROR,
            {"code": "test-error-code", "message": "test-error-message"},
        )

        # Wake word
        assert satellite.state == AssistSatelliteState.IDLE

        event_callback(
            PipelineEvent(
                type=PipelineEventType.WAKE_WORD_START,
                data={
                    "entity_id": "test-wake-word-entity-id",
                    "metadata": {},
                    "timeout": 0,
                },
            )
        )

        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_WAKE_WORD_START,
            {},
        )

        # Test no wake word detected
        event_callback(
            PipelineEvent(
                type=PipelineEventType.WAKE_WORD_END, data={"wake_word_output": {}}
            )
        )

        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_ERROR,
            {"code": "no_wake_word", "message": "No wake word detected"},
        )

        # Correct wake word detection
        event_callback(
            PipelineEvent(
                type=PipelineEventType.WAKE_WORD_END,
                data={"wake_word_output": {"wake_word_phrase": "test-wake-word"}},
            )
        )

        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_WAKE_WORD_END,
            {},
        )

        # Wake word rejected by verification
        event_callback(
            PipelineEvent(
                type=PipelineEventType.WAKE_WORD_REJECTED,
                data={
                    "wake_word_output": {
                        "wake_word_phrase": "test-wake-word",
                        "wake_word_audio_ms": 1500,
                        "reason": "test-reason",
                    }
                },
            )
        )

        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_WAKE_WORD_REJECTED,
            {},
        )

        # STT
        event_callback(
            PipelineEvent(
                type=PipelineEventType.STT_START,
                data={"engine": "test-stt-engine", "metadata": {}},
            )
        )

        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_STT_START,
            {},
        )
        assert satellite.state == AssistSatelliteState.LISTENING

        event_callback(
            PipelineEvent(
                type=PipelineEventType.STT_END,
                data={"stt_output": {"text": "test-stt-text"}},
            )
        )
        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_STT_END,
            {"text": "test-stt-text"},
        )

        # Intent
        event_callback(
            PipelineEvent(
                type=PipelineEventType.INTENT_START,
                data={
                    "engine": "test-intent-engine",
                    "language": hass.config.language,
                    "intent_input": "test-intent-text",
                    "conversation_id": conversation_id,
                    "device_id": device_id,
                },
            )
        )

        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_START,
            {},
        )
        assert satellite.state == AssistSatelliteState.PROCESSING

        event_callback(
            PipelineEvent(
                type=PipelineEventType.INTENT_PROGRESS,
                data={"tts_start_streaming": "1"},
            )
        )
        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_PROGRESS,
            {"tts_start_streaming": "1"},
        )

        intent_response = intent_helper.IntentResponse("en")
        intent_response.async_set_speech("test response")
        event_callback(
            PipelineEvent(
                type=PipelineEventType.INTENT_END,
                data={
                    "intent_output": conversation.ConversationResult(
                        response=intent_response,
                        conversation_id=conversation_id,
                        continue_conversation=True,
                    ).as_dict()
                },
            )
        )
        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_END,
            {
                "conversation_id": conversation_id,
                "continue_conversation": "1",
                "speech": "test response",
                "response_type": "action_done",
            },
        )

        # TTS
        event_callback(
            PipelineEvent(
                type=PipelineEventType.TTS_START,
                data={
                    "engine": "test-stt-engine",
                    "language": hass.config.language,
                    "voice": "test-voice",
                    "tts_input": "test-tts-text",
                },
            )
        )

        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_TTS_START,
            {"text": "test-tts-text"},
        )
        assert satellite.state == AssistSatelliteState.RESPONDING

        # Should return mock_wav audio
        mock_tts_result_stream = MockResultStream(hass, "wav", mock_wav)
        event_callback(
            PipelineEvent(
                type=PipelineEventType.TTS_END,
                data={
                    "tts_output": {
                        "media_id": "test-media-id",
                        "url": mock_tts_result_stream.url,
                        "token": mock_tts_result_stream.token,
                    }
                },
            )
        )
        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_TTS_END,
            {"url": get_url(hass) + mock_tts_result_stream.url},
        )

        event_callback(
            PipelineEvent(
                type=PipelineEventType.RUN_START,
                data={
                    "tts_output": {
                        "media_id": "test-media-id",
                        "url": mock_tts_result_stream.url,
                        "token": mock_tts_result_stream.token,
                    }
                },
            )
        )
        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_RUN_START,
            {"url": get_url(hass) + mock_tts_result_stream.url},
        )

        event_callback(PipelineEvent(type=PipelineEventType.RUN_END))
        assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
            VoiceAssistantEventType.VOICE_ASSISTANT_RUN_END,
            {},
        )

        # Allow TTS streaming to proceed
        stream_tts_audio_ready.set()

    pipeline_finished = asyncio.Event()
    original_handle_pipeline_finished = satellite.handle_pipeline_finished

    def handle_pipeline_finished():
        original_handle_pipeline_finished()
        pipeline_finished.set()

    tts_finished = asyncio.Event()
    original_tts_response_finished = satellite.tts_response_finished

    def tts_response_finished():
        original_tts_response_finished()
        tts_finished.set()

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
        patch.object(satellite, "handle_pipeline_finished", handle_pipeline_finished),
        patch.object(satellite, "_stream_tts_audio", _stream_tts_audio),
        patch.object(satellite, "tts_response_finished", tts_response_finished),
    ):
        # Should be cleared at pipeline start
        satellite._audio_queue.put_nowait(b"leftover-data")

        # Should be cancelled at pipeline start
        mock_tts_streaming_task = Mock()
        satellite._tts_streaming_task = mock_tts_streaming_task

        async with asyncio.timeout(1):
            await satellite.handle_pipeline_start(
                conversation_id=conversation_id,
                flags=VoiceAssistantCommandFlag.USE_WAKE_WORD,
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase="",
            )
            mock_tts_streaming_task.cancel.assert_called_once()
            await satellite.handle_audio(b"test-mic")
            await satellite.handle_pipeline_stop(abort=False)
            await pipeline_finished.wait()

            await tts_finished.wait()

    # Verify TTS streaming events.
    # These are definitely the last two events because we blocked TTS streaming
    # until after RUN_END above.
    assert mock_client.send_voice_assistant_event.call_args_list[-2].args == (
        VoiceAssistantEventType.VOICE_ASSISTANT_TTS_STREAM_START,
        {},
    )
    assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
        VoiceAssistantEventType.VOICE_ASSISTANT_TTS_STREAM_END,
        {},
    )

    # Verify TTS WAV audio chunk came through
    mock_client.send_voice_assistant_audio.assert_called_once_with(b"test-wav")


@pytest.mark.usefixtures("socket_enabled")
@pytest.mark.parametrize("abort_reply", [None, "current", "replacement"])
async def test_pipeline_udp_audio(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    mock_wav: bytes,
    abort_reply: str | None,
) -> None:
    """Test a complete pipeline run with legacy UDP audio.

    This test is not as comprehensive as test_pipeline_api_audio since we're
    mainly focused on the UDP server.
    """
    conversation_id = "test-conversation-id"

    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    mic_audio_event = asyncio.Event()
    wav_ready = asyncio.Event()
    run_ended = asyncio.Event()

    async def stream_wav_result(_stream: MockResultStream) -> AsyncIterable[bytes]:
        await wav_ready.wait()
        yield mock_wav

    async def async_pipeline_from_audio_stream(*args, device_id, **kwargs):
        stt_stream = kwargs["stt_stream"]

        chunks = []
        async for chunk in stt_stream:
            chunks.append(chunk)
            mic_audio_event.set()

        # Verify test UDP audio
        assert chunks == [b"test-mic"]

        event_callback = kwargs["event_callback"]

        # STT
        event_callback(
            PipelineEvent(
                type=PipelineEventType.STT_START,
                data={"engine": "test-stt-engine", "metadata": {}},
            )
        )

        event_callback(
            PipelineEvent(
                type=PipelineEventType.STT_END,
                data={"stt_output": {"text": "test-stt-text"}},
            )
        )

        # Intent
        event_callback(
            PipelineEvent(
                type=PipelineEventType.INTENT_START,
                data={
                    "engine": "test-intent-engine",
                    "language": hass.config.language,
                    "intent_input": "test-intent-text",
                    "conversation_id": conversation_id,
                    "device_id": device_id,
                },
            )
        )

        event_callback(
            PipelineEvent(
                type=PipelineEventType.INTENT_END,
                data={
                    "intent_output": conversation.ConversationResult(
                        response=intent_helper.IntentResponse("en"),
                        conversation_id=conversation_id,
                    ).as_dict()
                },
            )
        )

        # TTS
        event_callback(
            PipelineEvent(
                type=PipelineEventType.TTS_START,
                data={
                    "engine": "test-stt-engine",
                    "language": hass.config.language,
                    "voice": "test-voice",
                    "tts_input": "test-tts-text",
                },
            )
        )

        # Should return mock_wav audio
        mock_tts_result_stream = MockResultStream(hass, "wav", mock_wav)
        event_callback(
            PipelineEvent(
                type=PipelineEventType.TTS_END,
                data={
                    "tts_output": {
                        "media_id": "test-media-id",
                        "url": mock_tts_result_stream.url,
                        "token": mock_tts_result_stream.token,
                    }
                },
            )
        )

        event_callback(PipelineEvent(type=PipelineEventType.RUN_END))
        asyncio.get_running_loop().call_soon(run_ended.set)

    pipeline_finished = asyncio.Event()
    original_handle_pipeline_finished = satellite.handle_pipeline_finished

    def handle_pipeline_finished():
        original_handle_pipeline_finished()
        pipeline_finished.set()

    tts_finished = asyncio.Event()
    original_tts_response_finished = satellite.tts_response_finished

    def tts_response_finished():
        original_tts_response_finished()
        tts_finished.set()

    received = asyncio.Event()

    class TestProtocol(asyncio.DatagramProtocol):
        def __init__(self) -> None:
            self.transport = None
            self.data_received: list[bytes] = []

        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data: bytes, addr):
            self.data_received.append(data)
            received.set()

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
        patch.object(MockResultStream, "async_stream_result", stream_wav_result),
        patch.object(satellite, "handle_pipeline_finished", handle_pipeline_finished),
        patch.object(satellite, "tts_response_finished", tts_response_finished),
    ):
        async with asyncio.timeout(1):
            port = await satellite.handle_pipeline_start(
                conversation_id=conversation_id,
                flags=VoiceAssistantCommandFlag(0),  # stt
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase="",
            )
            assert (port is not None) and (port > 0)

            (
                transport,
                protocol,
            ) = await asyncio.get_running_loop().create_datagram_endpoint(
                TestProtocol, remote_addr=("127.0.0.1", port)
            )
            assert isinstance(protocol, TestProtocol)

            # Send audio over UDP
            transport.sendto(b"test-mic")

            # Wait for audio chunk to be delivered
            await mic_audio_event.wait()

            await satellite.handle_pipeline_stop(abort=False)
            await run_ended.wait()
            try:
                if abort_reply == "replacement":
                    assert (previous := satellite._run_pipeline_task) is not None
                    replacement = create_eager_task(
                        satellite.handle_pipeline_start(
                            "", 0, VoiceAssistantAudioSettings(), None
                        )
                    )
                    await satellite.handle_pipeline_stop(abort=True)
                    with pytest.raises(asyncio.CancelledError):
                        await replacement
                    await asyncio.wait((previous,))
                elif abort_reply:
                    assert satellite.state == AssistSatelliteState.RESPONDING
                    await satellite.handle_pipeline_stop(abort=True)
                else:
                    wav_ready.set()
                    await received.wait()
                if abort_reply != "replacement":
                    await pipeline_finished.wait()
                assert satellite.state == AssistSatelliteState.IDLE
                assert tts_finished.is_set()
            finally:
                transport.close()

    # Verify TTS audio (from UDP)
    assert protocol.data_received == ([] if abort_reply else [b"test-wav"])

    # Check that UDP server was stopped
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    sock.bind(("", port))  # will fail if UDP server is still running
    sock.close()


@pytest.mark.usefixtures("socket_enabled")
@pytest.mark.parametrize("abort", [False, True], ids=["replacement", "device-abort"])
async def test_cancel_udp_start(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    abort: bool,
) -> None:
    """A cancelled UDP start closes its socket and leaves the next request usable."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
        },
    )
    await hass.async_block_till_done()
    satellite = get_satellite_entity(hass, device.device_info.mac_address)
    assert satellite is not None

    loop = asyncio.get_running_loop()
    create_endpoint = loop.create_datagram_endpoint
    first_socket: asyncio.Future[asyncio.DatagramTransport] = loop.create_future()
    resume_setup = asyncio.Event()

    async def pause_after_bind(
        *args: Any, **kwargs: Any
    ) -> tuple[asyncio.DatagramTransport, asyncio.DatagramProtocol]:
        transport, protocol = await create_endpoint(*args, **kwargs)
        first_socket.set_result(transport)
        await resume_setup.wait()
        return transport, protocol

    release_previous = asyncio.Event()
    previous_finished = asyncio.Event()

    async def previous_run(**kwargs: Any) -> None:
        try:
            await asyncio.Future[None]()
        finally:
            await release_previous.wait()
            previous_finished.set()

    with patch.object(
        satellite, "async_accept_pipeline_from_satellite", new=previous_run
    ):
        await satellite.handle_pipeline_start(
            "", 0, VoiceAssistantAudioSettings(), None
        )

    finish = asyncio.Event()

    async def wait_for_finish(**kwargs: Any) -> None:
        await finish.wait()

    with patch.object(
        satellite, "async_accept_pipeline_from_satellite", side_effect=wait_for_finish
    ) as pipeline:
        async with asyncio.timeout(1):
            with patch.object(loop, "create_datagram_endpoint", new=pause_after_bind):
                first = create_eager_task(
                    satellite.handle_pipeline_start(
                        "", 0, VoiceAssistantAudioSettings(), None
                    )
                )
                first_transport = await first_socket

            if abort:
                await satellite.handle_pipeline_stop(abort=True)
            else:
                port = await satellite.handle_pipeline_start(
                    "", 0, VoiceAssistantAudioSettings(), None
                )
            try:
                release_previous.set()
                resume_setup.set()
                with pytest.raises(asyncio.CancelledError):
                    await first
                await previous_finished.wait()

                assert first_transport.is_closing()
                if abort:
                    pipeline.assert_not_awaited()
                    assert satellite._udp_server is None
                    port = await satellite.handle_pipeline_start(
                        "", 0, VoiceAssistantAudioSettings(), None
                    )
                assert (receiver := satellite._udp_server) is not None
                assert (transport := receiver.transport) is not None
                assert not transport.is_closing()
                assert transport.get_extra_info("sockname")[1] == port
                pipeline.assert_awaited_once()
            finally:
                finish.set()
                await hass.async_block_till_done()


async def test_udp_errors() -> None:
    """Test UDP protocol error conditions."""
    audio_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
    protocol = VoiceAssistantUDPServer(audio_queue)

    protocol.datagram_received(b"test", ("", 0))
    assert audio_queue.qsize() == 1
    assert (await audio_queue.get()) == b"test"

    # None will stop the pipeline
    protocol.error_received(RuntimeError())
    assert audio_queue.qsize() == 1
    assert (await audio_queue.get()) is None

    # No transport
    assert protocol.transport is None
    protocol.send_audio_bytes(b"test")

    # No remote address
    protocol.transport = Mock()
    protocol.remote_addr = None
    protocol.send_audio_bytes(b"test")
    protocol.transport.sendto.assert_not_called()


async def test_pipeline_media_player(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    mock_wav: bytes,
) -> None:
    """Test pipeline run with TTS response sent to a media player.

    This test is not as comprehensive as test_pipeline_api_audio since we're
    mainly focused on tts_response_finished getting automatically called.
    """
    conversation_id = "test-conversation-id"

    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    async def async_pipeline_from_audio_stream(*args, device_id, **kwargs):
        stt_stream = kwargs["stt_stream"]

        async for _chunk in stt_stream:
            break

        event_callback = kwargs["event_callback"]

        # STT
        event_callback(
            PipelineEvent(
                type=PipelineEventType.STT_START,
                data={"engine": "test-stt-engine", "metadata": {}},
            )
        )

        event_callback(
            PipelineEvent(
                type=PipelineEventType.STT_END,
                data={"stt_output": {"text": "test-stt-text"}},
            )
        )

        # Intent
        event_callback(
            PipelineEvent(
                type=PipelineEventType.INTENT_START,
                data={
                    "engine": "test-intent-engine",
                    "language": hass.config.language,
                    "intent_input": "test-intent-text",
                    "conversation_id": conversation_id,
                    "device_id": device_id,
                },
            )
        )

        event_callback(
            PipelineEvent(
                type=PipelineEventType.INTENT_END,
                data={
                    "intent_output": conversation.ConversationResult(
                        response=intent_helper.IntentResponse("en"),
                        conversation_id=conversation_id,
                    ).as_dict()
                },
            )
        )

        # TTS
        event_callback(
            PipelineEvent(
                type=PipelineEventType.TTS_START,
                data={
                    "engine": "test-stt-engine",
                    "language": hass.config.language,
                    "voice": "test-voice",
                    "tts_input": "test-tts-text",
                },
            )
        )

        # Should return mock_wav audio
        mock_tts_result_stream = MockResultStream(hass, "wav", mock_wav)
        event_callback(
            PipelineEvent(
                type=PipelineEventType.TTS_END,
                data={
                    "tts_output": {
                        "media_id": "test-media-id",
                        "url": mock_tts_result_stream.url,
                        "token": mock_tts_result_stream.token,
                    }
                },
            )
        )

        event_callback(PipelineEvent(type=PipelineEventType.RUN_END))

    pipeline_finished = asyncio.Event()
    original_handle_pipeline_finished = satellite.handle_pipeline_finished

    def handle_pipeline_finished():
        original_handle_pipeline_finished()
        pipeline_finished.set()

    tts_finished = asyncio.Event()
    original_tts_response_finished = satellite.tts_response_finished

    def tts_response_finished():
        original_tts_response_finished()
        tts_finished.set()

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
        patch.object(satellite, "handle_pipeline_finished", handle_pipeline_finished),
        patch.object(satellite, "tts_response_finished", tts_response_finished),
    ):
        async with asyncio.timeout(1):
            await satellite.handle_pipeline_start(
                conversation_id=conversation_id,
                flags=VoiceAssistantCommandFlag(0),  # stt
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase="",
            )

            await satellite.handle_pipeline_stop(abort=False)
            await pipeline_finished.wait()

            assert satellite.state == AssistSatelliteState.RESPONDING

            # Will trigger tts_response_finished
            await mock_device.mock_voice_assistant_handle_announcement_finished(
                VoiceAssistantAnnounceFinished(success=True)
            )
            await tts_finished.wait()

            assert satellite.state == AssistSatelliteState.IDLE


def _intent_end(
    satellite: EsphomeAssistSatellite,
    mock_client: APIClient,
    response: intent_helper.IntentResponse,
) -> dict[str, str]:
    """Send an intent-end event for a response and return the data the device got."""
    satellite.on_pipeline_event(
        PipelineEvent(
            type=PipelineEventType.INTENT_END,
            data={
                "intent_output": conversation.ConversationResult(
                    response=response,
                    conversation_id="test-conversation-id",
                ).as_dict()
            },
        )
    )
    event_type, data = mock_client.send_voice_assistant_event.call_args_list[-1].args
    assert event_type == VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_END
    return data


def _answered(
    response_type: intent_helper.IntentResponseType,
) -> intent_helper.IntentResponse:
    """Build a response for an intent Home Assistant handled."""
    response = intent_helper.IntentResponse("en")
    response.response_type = response_type
    response.async_set_speech("Turned on the light")
    return response


def _failed(
    error_code: intent_helper.IntentResponseErrorCode,
) -> intent_helper.IntentResponse:
    """Build a response for an intent Home Assistant could not handle."""
    response = intent_helper.IntentResponse("en")
    response.async_set_error(error_code, "Sorry, I couldn't understand that")
    return response


@pytest.mark.parametrize(
    ("response", "expected_response_type", "expected_error_code"),
    [
        pytest.param(
            _answered(intent_helper.IntentResponseType.ACTION_DONE),
            "action_done",
            None,
            id="action_done",
        ),
        pytest.param(
            _answered(intent_helper.IntentResponseType.QUERY_ANSWER),
            "query_answer",
            None,
            id="query_answer",
        ),
        pytest.param(
            _failed(intent_helper.IntentResponseErrorCode.NO_INTENT_MATCH),
            "error",
            "no_intent_match",
            id="no_intent_match",
        ),
        pytest.param(
            _failed(intent_helper.IntentResponseErrorCode.NO_VALID_TARGETS),
            "error",
            "no_valid_targets",
            id="no_valid_targets",
        ),
        pytest.param(
            _failed(intent_helper.IntentResponseErrorCode.FAILED_TO_HANDLE),
            "error",
            "failed_to_handle",
            id="failed_to_handle",
        ),
        pytest.param(
            _failed(intent_helper.IntentResponseErrorCode.UNKNOWN),
            "error",
            "unknown",
            id="unknown",
        ),
    ],
)
async def test_intent_end_reports_what_happened_to_the_intent(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    response: intent_helper.IntentResponse,
    expected_response_type: str,
    expected_error_code: str | None,
) -> None:
    """Test that intent-end tells the device how Home Assistant answered."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    data = _intent_end(satellite, mock_client, response)
    assert data["response_type"] == expected_response_type
    assert data.get("error_code") == expected_error_code


async def test_streaming_tts_errors(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    mock_wav: bytes,
) -> None:
    """Test error conditions for _stream_tts_audio function."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    # Should not stream if not running
    satellite._is_running = False
    await satellite._stream_tts_audio(MockResultStream(hass, "wav", mock_wav))
    mock_client.send_voice_assistant_audio.assert_not_called()
    satellite._is_running = True

    # Should only stream WAV
    await satellite._stream_tts_audio(MockResultStream(hass, "mp3", b""))
    mock_client.send_voice_assistant_audio.assert_not_called()

    # Needs to be the correct sample rate, etc.
    with io.BytesIO() as wav_io:
        with wave.open(wav_io, "wb") as wav_file:
            wav_file.setframerate(48000)
            wav_file.setsampwidth(2)
            wav_file.setnchannels(1)
            wav_file.writeframes(b"test-wav")

        mock_tts_result_stream = MockResultStream(hass, "wav", wav_io.getvalue())

    await satellite._stream_tts_audio(mock_tts_result_stream)
    mock_client.send_voice_assistant_audio.assert_not_called()

    # Check that TTS_STREAM_* events still get sent after cancel
    media_fetched = asyncio.Event()

    mock_tts_result_stream = MockResultStream(hass, "wav", b"")

    async def async_stream_result_slowly():
        media_fetched.set()
        await asyncio.sleep(1)
        yield mock_wav

    mock_tts_result_stream.async_stream_result = async_stream_result_slowly

    mock_client.send_voice_assistant_event.reset_mock()

    task = asyncio.create_task(satellite._stream_tts_audio(mock_tts_result_stream))
    async with asyncio.timeout(1):
        # Wait for media to be fetched
        await media_fetched.wait()

    # Cancel task
    task.cancel()
    await task

    # No audio should have gone out
    mock_client.send_voice_assistant_audio.assert_not_called()
    assert len(mock_client.send_voice_assistant_event.call_args_list) == 2

    # The TTS_STREAM_* events should have gone out
    assert mock_client.send_voice_assistant_event.call_args_list[-2].args == (
        VoiceAssistantEventType.VOICE_ASSISTANT_TTS_STREAM_START,
        {},
    )
    assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
        VoiceAssistantEventType.VOICE_ASSISTANT_TTS_STREAM_END,
        {},
    )


async def test_tts_format_from_media_player(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test that the text-to-speech format is pulled from the first media player."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        entity_info=[
            MediaPlayerInfo(
                object_id="mymedia_player",
                key=1,
                name="my media_player",
                supports_pause=True,
                supported_formats=[
                    MediaPlayerSupportedFormat(
                        format="flac",
                        sample_rate=48000,
                        num_channels=2,
                        purpose=MediaPlayerFormatPurpose.DEFAULT,
                        sample_bytes=2,
                    ),
                    # This is the format that should be used for tts
                    MediaPlayerSupportedFormat(
                        format="mp3",
                        sample_rate=22050,
                        num_channels=1,
                        purpose=MediaPlayerFormatPurpose.ANNOUNCEMENT,
                        sample_bytes=2,
                        bitrate=48,
                    ),
                ],
            )
        ],
        user_service=[],
        states=[],
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
    ) as mock_pipeline_from_audio_stream:
        await satellite.handle_pipeline_start(
            conversation_id="",
            flags=0,
            audio_settings=VoiceAssistantAudioSettings(),
            wake_word_phrase=None,
        )

        mock_pipeline_from_audio_stream.assert_called_once()
        kwargs = mock_pipeline_from_audio_stream.call_args_list[0].kwargs

        # Should be ANNOUNCEMENT format from media player, with the gain for speech
        assert kwargs.get("tts_audio_output") == {
            TextToSpeechCommonOption.PREFERRED_FORMAT: "mp3",
            TextToSpeechCommonOption.PREFERRED_GAIN: 6,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 22050,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 1,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: 2,
            TextToSpeechCommonOption.PREFERRED_BITRATE: 48,
        }


@pytest.mark.parametrize(
    ("sample_rate", "num_channels", "sample_bytes", "tts_audio_output"),
    [
        pytest.param(
            0,
            0,
            0,
            {
                TextToSpeechCommonOption.PREFERRED_FORMAT: "mp3",
                TextToSpeechCommonOption.PREFERRED_GAIN: 6,
            },
            id="codec_only",
        ),
        pytest.param(
            48000,
            0,
            0,
            {
                TextToSpeechCommonOption.PREFERRED_FORMAT: "mp3",
                TextToSpeechCommonOption.PREFERRED_GAIN: 6,
                TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 48000,
            },
            id="rate_only",
        ),
        pytest.param(
            0,
            1,
            2,
            {
                TextToSpeechCommonOption.PREFERRED_FORMAT: "mp3",
                TextToSpeechCommonOption.PREFERRED_GAIN: 6,
                TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 1,
                TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: 2,
            },
            id="channels_and_width_only",
        ),
    ],
)
async def test_tts_partial_format_from_media_player(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    sample_rate: int,
    num_channels: int,
    sample_bytes: int,
    tts_audio_output: dict[str, str | int],
) -> None:
    """Test text-to-speech format when media player leaves some values unset."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        entity_info=[
            MediaPlayerInfo(
                object_id="mymedia_player",
                key=1,
                name="my media_player",
                supports_pause=True,
                supported_formats=[
                    MediaPlayerSupportedFormat(
                        format="flac",
                        sample_rate=48000,
                        num_channels=2,
                        purpose=MediaPlayerFormatPurpose.DEFAULT,
                        sample_bytes=2,
                    ),
                    # This is the format that should be used for tts
                    # 0 means the value of the source audio
                    MediaPlayerSupportedFormat(
                        format="mp3",
                        sample_rate=sample_rate,
                        num_channels=num_channels,
                        purpose=MediaPlayerFormatPurpose.ANNOUNCEMENT,
                        sample_bytes=sample_bytes,
                    ),
                ],
            )
        ],
        user_service=[],
        states=[],
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
    ) as mock_pipeline_from_audio_stream:
        await satellite.handle_pipeline_start(
            conversation_id="",
            flags=0,
            audio_settings=VoiceAssistantAudioSettings(),
            wake_word_phrase=None,
        )

        mock_pipeline_from_audio_stream.assert_called_once()
        kwargs = mock_pipeline_from_audio_stream.call_args_list[0].kwargs

        # Should be ANNOUNCEMENT format from media player
        assert kwargs.get("tts_audio_output") == tts_audio_output


@pytest.mark.parametrize(
    ("device_audio_settings", "expected_audio_settings"),
    [
        pytest.param(
            VoiceAssistantAudioSettings(
                noise_suppression_level=3, auto_gain=20, volume_multiplier=2.0
            ),
            AudioSettings(
                noise_suppression_level=3,
                auto_gain_dbfs=20,
                volume_multiplier=2.0,
                silence_seconds=VadSensitivity.to_seconds(VadSensitivity.DEFAULT),
            ),
            id="device_settings",
        ),
        # What aioesphomeapi decodes when a satellite leaves out audio settings
        pytest.param(
            VoiceAssistantAudioSettings(
                noise_suppression_level=0, auto_gain=0, volume_multiplier=0.0
            ),
            AudioSettings(
                silence_seconds=VadSensitivity.to_seconds(VadSensitivity.DEFAULT)
            ),
            id="unset",
        ),
        pytest.param(
            VoiceAssistantAudioSettings(
                noise_suppression_level=2, auto_gain=0, volume_multiplier=0.0
            ),
            AudioSettings(
                noise_suppression_level=2,
                silence_seconds=VadSensitivity.to_seconds(VadSensitivity.DEFAULT),
            ),
            id="unset_volume_multiplier",
        ),
        pytest.param(
            VoiceAssistantAudioSettings(volume_multiplier=-1.0),
            AudioSettings(
                silence_seconds=VadSensitivity.to_seconds(VadSensitivity.DEFAULT)
            ),
            id="negative_volume_multiplier",
        ),
    ],
)
async def test_pipeline_audio_settings(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    device_audio_settings: VoiceAssistantAudioSettings,
    expected_audio_settings: AudioSettings,
) -> None:
    """Test audio settings from the device are passed to the pipeline."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
    ) as mock_pipeline_from_audio_stream:
        await satellite.handle_pipeline_start(
            conversation_id="",
            flags=0,
            audio_settings=device_audio_settings,
            wake_word_phrase=None,
        )
        await hass.async_block_till_done()

    mock_pipeline_from_audio_stream.assert_called_once()
    assert (
        mock_pipeline_from_audio_stream.call_args.kwargs["audio_settings"]
        == expected_audio_settings
    )


async def test_announce_message(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test announcement with message."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    done = asyncio.Event()

    async def send_voice_assistant_announcement_await_response(
        media_id: str,
        timeout: float,
        text: str,
        start_conversation: bool,
        preannounce_media_id: str | None = None,
    ):
        assert satellite.state == AssistSatelliteState.RESPONDING
        assert media_id == "http://10.10.10.10:8123/api/tts_proxy/test-token"
        assert text == "test-text"
        assert not start_conversation
        assert not preannounce_media_id

        done.set()

    with (
        patch(
            "homeassistant.components.tts.generate_media_source_id",
            return_value="media-source://bla",
        ),
        patch(
            "homeassistant.components.tts.async_resolve_engine",
            return_value="tts.cloud_tts",
        ),
        patch(
            "homeassistant.components.tts.async_create_stream",
            return_value=MockResultStream(hass, "wav", b""),
        ),
        patch.object(
            mock_client,
            "send_voice_assistant_announcement_await_response",
            new=send_voice_assistant_announcement_await_response,
        ),
    ):
        async with asyncio.timeout(1):
            await hass.services.async_call(
                assist_satellite.DOMAIN,
                "announce",
                {
                    ATTR_ENTITY_ID: satellite.entity_id,
                    "message": "test-text",
                    "preannounce": False,
                },
                blocking=True,
            )
            await done.wait()
            assert satellite.state == AssistSatelliteState.IDLE


@pytest.mark.parametrize(("bitrate", "expected_bitrate"), [(0, None), (48, 48)])
async def test_announce_media_id(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    device_registry: dr.DeviceRegistry,
    bitrate: int,
    expected_bitrate: int | None,
) -> None:
    """Test announcement with media id."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        entity_info=[
            MediaPlayerInfo(
                object_id="mymedia_player",
                key=1,
                name="my media_player",
                supports_pause=True,
                supported_formats=[
                    MediaPlayerSupportedFormat(
                        format="flac",
                        sample_rate=48000,
                        num_channels=2,
                        purpose=MediaPlayerFormatPurpose.ANNOUNCEMENT,
                        sample_bytes=2,
                        bitrate=bitrate,
                    ),
                ],
            )
        ],
        user_service=[],
        states=[],
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()

    dev = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, mock_device.entry.unique_id),
        mock_device.entry.entry_id,
    )

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    done = asyncio.Event()

    async def send_voice_assistant_announcement_await_response(
        media_id: str,
        timeout: float,
        text: str,
        start_conversation: bool,
        preannounce_media_id: str | None = None,
    ):
        assert satellite.state == AssistSatelliteState.RESPONDING
        assert media_id == "https://www.home-assistant.io/proxied.flac"
        assert not start_conversation
        assert not preannounce_media_id

        done.set()

    with (
        patch.object(
            mock_client,
            "send_voice_assistant_announcement_await_response",
            new=send_voice_assistant_announcement_await_response,
        ),
        patch(
            "homeassistant.components.esphome.assist_satellite.async_create_proxy_url",
            return_value="https://www.home-assistant.io/proxied.flac",
        ) as mock_async_create_proxy_url,
    ):
        async with asyncio.timeout(1):
            await hass.services.async_call(
                assist_satellite.DOMAIN,
                "announce",
                {
                    ATTR_ENTITY_ID: satellite.entity_id,
                    "media_id": "https://www.home-assistant.io/resolved.mp3",
                    "preannounce": False,
                },
                blocking=True,
            )
            await done.wait()
            assert satellite.state == AssistSatelliteState.IDLE

        mock_async_create_proxy_url.assert_called_once_with(
            hass=hass,
            device_id=dev.id,
            media_url="https://www.home-assistant.io/resolved.mp3",
            media_format="flac",
            rate=48000,
            channels=2,
            width=2,
            bitrate=expected_bitrate,
        )


async def test_announce_message_with_preannounce(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test announcement with message and preannounce media id."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    done = asyncio.Event()

    async def send_voice_assistant_announcement_await_response(
        media_id: str,
        timeout: float,
        text: str,
        start_conversation: bool,
        preannounce_media_id: str | None = None,
    ):
        assert satellite.state == AssistSatelliteState.RESPONDING
        assert media_id == "http://10.10.10.10:8123/api/tts_proxy/test-token"
        assert text == "test-text"
        assert not start_conversation
        assert preannounce_media_id == "test-preannounce"

        done.set()

    with (
        patch(
            "homeassistant.components.tts.generate_media_source_id",
            return_value="media-source://bla",
        ),
        patch(
            "homeassistant.components.tts.async_resolve_engine",
            return_value="tts.cloud_tts",
        ),
        patch(
            "homeassistant.components.tts.async_create_stream",
            return_value=MockResultStream(hass, "wav", b""),
        ),
        patch.object(
            mock_client,
            "send_voice_assistant_announcement_await_response",
            new=send_voice_assistant_announcement_await_response,
        ),
    ):
        async with asyncio.timeout(1):
            await hass.services.async_call(
                assist_satellite.DOMAIN,
                "announce",
                {
                    ATTR_ENTITY_ID: satellite.entity_id,
                    "message": "test-text",
                    "preannounce_media_id": "test-preannounce",
                },
                blocking=True,
            )
            await done.wait()
            assert satellite.state == AssistSatelliteState.IDLE


async def test_non_default_supported_features(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test that the start conversation and announce are not set by default."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    assert not (
        satellite.supported_features & AssistSatelliteEntityFeature.START_CONVERSATION
    )
    assert not (satellite.supported_features & AssistSatelliteEntityFeature.ANNOUNCE)


async def test_start_conversation_message(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test start conversation with message."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.ANNOUNCE
            | VoiceAssistantFeature.START_CONVERSATION
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    pipeline = assist_pipeline.Pipeline(
        conversation_engine="test engine",
        conversation_language="en",
        language="en",
        name="test pipeline",
        stt_engine="test stt",
        stt_language="en",
        tts_engine="test tts",
        tts_language="en",
        tts_voice=None,
        wake_word_entity=None,
        wake_word_id=None,
    )

    done = asyncio.Event()

    async def send_voice_assistant_announcement_await_response(
        media_id: str,
        timeout: float,
        text: str,
        start_conversation: bool,
        preannounce_media_id: str,
    ):
        assert satellite.state == AssistSatelliteState.RESPONDING
        assert media_id == "http://10.10.10.10:8123/api/tts_proxy/test-token"
        assert text == "test-text"
        assert start_conversation
        assert not preannounce_media_id

        done.set()

    with (
        patch(
            "homeassistant.components.tts.generate_media_source_id",
            return_value="media-source://bla",
        ),
        patch(
            "homeassistant.components.tts.async_resolve_engine",
            return_value="tts.cloud_tts",
        ),
        patch(
            "homeassistant.components.tts.async_create_stream",
            return_value=MockResultStream(hass, "wav", b""),
        ),
        patch.object(
            mock_client,
            "send_voice_assistant_announcement_await_response",
            new=send_voice_assistant_announcement_await_response,
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_get_pipeline",
            return_value=pipeline,
        ),
    ):
        async with asyncio.timeout(1):
            await hass.services.async_call(
                assist_satellite.DOMAIN,
                "start_conversation",
                {
                    ATTR_ENTITY_ID: satellite.entity_id,
                    "start_message": "test-text",
                    "preannounce": False,
                },
                blocking=True,
            )
            await done.wait()
            assert satellite.state == AssistSatelliteState.IDLE


async def test_start_conversation_media_id(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test start conversation with media id."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        entity_info=[
            MediaPlayerInfo(
                object_id="mymedia_player",
                key=1,
                name="my media_player",
                supports_pause=True,
                supported_formats=[
                    MediaPlayerSupportedFormat(
                        format="flac",
                        sample_rate=48000,
                        num_channels=2,
                        purpose=MediaPlayerFormatPurpose.ANNOUNCEMENT,
                        sample_bytes=2,
                    ),
                ],
            )
        ],
        user_service=[],
        states=[],
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.ANNOUNCE
            | VoiceAssistantFeature.START_CONVERSATION
        },
    )
    await hass.async_block_till_done()

    dev = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, mock_device.entry.unique_id),
        mock_device.entry.entry_id,
    )

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    pipeline = assist_pipeline.Pipeline(
        conversation_engine="test engine",
        conversation_language="en",
        language="en",
        name="test pipeline",
        stt_engine="test stt",
        stt_language="en",
        tts_engine="test tts",
        tts_language="en",
        tts_voice=None,
        wake_word_entity=None,
        wake_word_id=None,
    )

    done = asyncio.Event()

    async def send_voice_assistant_announcement_await_response(
        media_id: str,
        timeout: float,
        text: str,
        start_conversation: bool,
        preannounce_media_id: str,
    ):
        assert satellite.state == AssistSatelliteState.RESPONDING
        assert media_id == "https://www.home-assistant.io/proxied.flac"
        assert start_conversation
        assert not preannounce_media_id

        done.set()

    with (
        patch.object(
            mock_client,
            "send_voice_assistant_announcement_await_response",
            new=send_voice_assistant_announcement_await_response,
        ),
        patch(
            "homeassistant.components.esphome.assist_satellite.async_create_proxy_url",
            return_value="https://www.home-assistant.io/proxied.flac",
        ) as mock_async_create_proxy_url,
        patch(
            "homeassistant.components.assist_satellite.entity.async_get_pipeline",
            return_value=pipeline,
        ),
    ):
        async with asyncio.timeout(1):
            await hass.services.async_call(
                assist_satellite.DOMAIN,
                "start_conversation",
                {
                    ATTR_ENTITY_ID: satellite.entity_id,
                    "start_media_id": "https://www.home-assistant.io/resolved.mp3",
                    "preannounce": False,
                },
                blocking=True,
            )
            await done.wait()
            assert satellite.state == AssistSatelliteState.IDLE

        mock_async_create_proxy_url.assert_called_once_with(
            hass=hass,
            device_id=dev.id,
            media_url="https://www.home-assistant.io/resolved.mp3",
            media_format="flac",
            rate=48000,
            channels=2,
            width=2,
            bitrate=None,
        )


async def test_start_conversation_message_with_preannounce(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test start conversation with message and preannounce media id."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.ANNOUNCE
            | VoiceAssistantFeature.START_CONVERSATION
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    pipeline = assist_pipeline.Pipeline(
        conversation_engine="test engine",
        conversation_language="en",
        language="en",
        name="test pipeline",
        stt_engine="test stt",
        stt_language="en",
        tts_engine="test tts",
        tts_language="en",
        tts_voice=None,
        wake_word_entity=None,
        wake_word_id=None,
    )

    done = asyncio.Event()

    async def send_voice_assistant_announcement_await_response(
        media_id: str,
        timeout: float,
        text: str,
        start_conversation: bool,
        preannounce_media_id: str,
    ):
        assert satellite.state == AssistSatelliteState.RESPONDING
        assert media_id == "http://10.10.10.10:8123/api/tts_proxy/test-token"
        assert text == "test-text"
        assert start_conversation
        assert preannounce_media_id == "test-preannounce"

        done.set()

    with (
        patch(
            "homeassistant.components.tts.generate_media_source_id",
            return_value="media-source://bla",
        ),
        patch(
            "homeassistant.components.tts.async_resolve_engine",
            return_value="tts.cloud_tts",
        ),
        patch(
            "homeassistant.components.tts.async_create_stream",
            return_value=MockResultStream(hass, "wav", b""),
        ),
        patch.object(
            mock_client,
            "send_voice_assistant_announcement_await_response",
            new=send_voice_assistant_announcement_await_response,
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_get_pipeline",
            return_value=pipeline,
        ),
    ):
        async with asyncio.timeout(1):
            await hass.services.async_call(
                assist_satellite.DOMAIN,
                "start_conversation",
                {
                    ATTR_ENTITY_ID: satellite.entity_id,
                    "start_message": "test-text",
                    "preannounce_media_id": "test-preannounce",
                },
                blocking=True,
            )
            await done.wait()
            assert satellite.state == AssistSatelliteState.IDLE


async def test_satellite_unloaded_on_disconnect(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test that the assist satellite platform is unloaded on disconnect."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    state = hass.states.get(satellite.entity_id)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    # Device will be unavailable after disconnect
    await mock_device.mock_disconnect(True)

    state = hass.states.get(satellite.entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_pipeline_abort(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test aborting a pipeline (no further processing)."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    chunks = []
    chunk_received = asyncio.Event()
    pipeline_aborted = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        stt_stream = kwargs["stt_stream"]

        try:
            async for chunk in stt_stream:
                chunks.append(chunk)
                chunk_received.set()
        except asyncio.CancelledError:
            # Aborting cancels the pipeline task
            pipeline_aborted.set()
            raise

    pipeline_finished = asyncio.Event()
    original_handle_pipeline_finished = satellite.handle_pipeline_finished

    def handle_pipeline_finished():
        original_handle_pipeline_finished()
        pipeline_finished.set()

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
        patch.object(satellite, "handle_pipeline_finished", handle_pipeline_finished),
    ):
        async with asyncio.timeout(1):
            await satellite.handle_pipeline_start(
                conversation_id="",
                flags=VoiceAssistantCommandFlag(0),  # stt
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase="",
            )

            await satellite.handle_audio(b"before-abort")
            await chunk_received.wait()

            # Abort the pipeline, no further processing
            await satellite.handle_pipeline_stop(abort=True)
            await pipeline_aborted.wait()

            # This chunk should not make it into the STT stream
            await satellite.handle_audio(b"after-abort")
            await pipeline_finished.wait()

            # Only first chunk
            assert chunks == [b"before-abort"]


@pytest.mark.parametrize(
    "audio",
    [
        pytest.param([], id="no-audio"),
        pytest.param([b"command"], id="audio-stops"),
    ],
)
@patch("homeassistant.components.esphome.assist_satellite._AUDIO_TIMEOUT_SEC", 0.05)
async def test_pipeline_ends_without_audio(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    audio: list[bytes],
) -> None:
    """A satellite that sends no audio has left its run, so the run ends."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
        },
    )
    await hass.async_block_till_done()
    satellite = get_satellite_entity(hass, device.device_info.mac_address)
    assert satellite is not None

    engine = Mock()
    finished = asyncio.Event()

    async def upload(stt_stream: AsyncIterable[bytes]) -> None:
        async for chunk in stt_stream:
            engine.send(chunk)
        engine.transcribe()

    async def run_pipeline(
        *args: Any,
        event_callback: Callable[[PipelineEvent], None],
        stt_stream: AsyncIterable[bytes],
        **kwargs: Any,
    ) -> None:
        event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
        event_callback(PipelineEvent(PipelineEventType.STT_START, {}))
        try:
            # Some engines read the audio in a task of their own
            await asyncio.create_task(upload(stt_stream))
        finally:
            event_callback(PipelineEvent(PipelineEventType.RUN_END))
            finished.set()

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        new=run_pipeline,
    ):
        async with asyncio.timeout(1):
            await satellite.handle_pipeline_start(
                "", 0, VoiceAssistantAudioSettings(), None
            )
            for chunk in audio:
                await satellite.handle_audio(chunk)
            await finished.wait()
        await hass.async_block_till_done()

    # A command that was cut off is not transcribed
    assert engine.mock_calls == [call.send(chunk) for chunk in audio]
    assert satellite.state == AssistSatelliteState.IDLE
    assert (
        mock_client.send_voice_assistant_event.call_args_list[-1].args[0]
        == VoiceAssistantEventType.VOICE_ASSISTANT_RUN_END
    )


@pytest.mark.parametrize(
    "command_end",
    [
        pytest.param(PipelineEvent(PipelineEventType.STT_VAD_END, {}), id="vad-end"),
        pytest.param(
            PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": "hi"}}),
            id="stt-end",
        ),
    ],
)
@patch("homeassistant.components.esphome.assist_satellite._AUDIO_TIMEOUT_SEC", 0.02)
async def test_pipeline_goes_on_without_audio_after_the_command(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    command_end: PipelineEvent,
) -> None:
    """The satellite stops its audio at the end of the command, not the run."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
        },
    )
    await hass.async_block_till_done()
    satellite = get_satellite_entity(hass, device.device_info.mac_address)
    assert satellite is not None

    answered = asyncio.Event()

    async def run_pipeline(
        *args: Any,
        event_callback: Callable[[PipelineEvent], None],
        stt_stream: AsyncIterable[bytes],
        **kwargs: Any,
    ) -> None:
        event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
        # The Voice Support app can read on while the command is transcribed
        reader = asyncio.create_task(anext(aiter(stt_stream)))
        event_callback(command_end)
        try:
            await asyncio.sleep(0.1)
            answered.set()
        finally:
            reader.cancel()
            event_callback(PipelineEvent(PipelineEventType.RUN_END))

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        new=run_pipeline,
    ):
        async with asyncio.timeout(1):
            await satellite.handle_pipeline_start(
                "", 0, VoiceAssistantAudioSettings(), None
            )
            await answered.wait()
        await hass.async_block_till_done()


@patch("homeassistant.components.esphome.assist_satellite._AUDIO_TIMEOUT_SEC", 0.02)
async def test_replaced_pipeline_without_audio_keeps_the_new_one(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """A replaced run that still reads its audio must not stop its replacement."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
        },
    )
    await hass.async_block_till_done()
    satellite = get_satellite_entity(hass, device.device_info.mac_address)
    assert satellite is not None

    started = asyncio.Event()
    finished = asyncio.Event()
    received: list[bytes] = []

    async def replaced_run(
        *args: Any, stt_stream: AsyncIterable[bytes], **kwargs: Any
    ) -> None:
        reader = asyncio.create_task(anext(aiter(stt_stream)))
        started.set()
        try:
            await asyncio.Future[None]()
        finally:
            # The run takes longer to end than the audio timeout
            await asyncio.sleep(0.1)
            reader.cancel()

    async def new_run(
        *args: Any, stt_stream: AsyncIterable[bytes], **kwargs: Any
    ) -> None:
        received.extend([chunk async for chunk in stt_stream])
        finished.set()

    pipeline = "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream"
    async with asyncio.timeout(1):
        with patch(pipeline, new=replaced_run):
            await satellite.handle_pipeline_start(
                "", 0, VoiceAssistantAudioSettings(), None
            )
            await started.wait()
        with patch(pipeline, new=new_run):
            await satellite.handle_pipeline_start(
                "", 0, VoiceAssistantAudioSettings(), None
            )
            await satellite.handle_audio(b"new command")
            await satellite.handle_pipeline_stop(abort=False)
            await finished.wait()

    assert received == [b"new command"]


async def test_get_set_configuration(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test getting and setting the satellite configuration."""
    expected_config = AssistSatelliteConfiguration(
        available_wake_words=[
            AssistSatelliteWakeWord("1234", "okay nabu", ["en"]),
            AssistSatelliteWakeWord("5678", "hey jarvis", ["en"]),
        ],
        active_wake_words=["1234"],
        max_active_wake_words=2,
    )
    mock_client.get_voice_assistant_configuration.return_value = expected_config

    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    # HA should have been updated
    actual_config = satellite.async_get_configuration()
    assert actual_config == expected_config

    updated_config = replace(actual_config, active_wake_words=["5678"])
    mock_client.get_voice_assistant_configuration.return_value = updated_config

    # Change active wake words
    await satellite.async_set_configuration(updated_config)

    # Set config method should be called
    mock_client.set_voice_assistant_configuration.assert_called_once_with(
        active_wake_words=["5678"]
    )

    # Device should have been updated
    assert satellite.async_get_configuration() == updated_config


async def test_intent_progress_optimization(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test intent progress events only sent with early TTS streaming."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    # Test that intent progress without tts_start_streaming is not sent
    mock_client.send_voice_assistant_event.reset_mock()
    satellite.on_pipeline_event(
        PipelineEvent(
            type=PipelineEventType.INTENT_PROGRESS,
            data={"some_other_key": "value"},
        )
    )
    mock_client.send_voice_assistant_event.assert_not_called()

    # Test that intent progress with tts_start_streaming=False is not sent
    satellite.on_pipeline_event(
        PipelineEvent(
            type=PipelineEventType.INTENT_PROGRESS,
            data={"tts_start_streaming": False},
        )
    )
    mock_client.send_voice_assistant_event.assert_not_called()

    # Test that intent progress with tts_start_streaming=True is sent
    satellite.on_pipeline_event(
        PipelineEvent(
            type=PipelineEventType.INTENT_PROGRESS,
            data={"tts_start_streaming": True},
        )
    )
    assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
        VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_PROGRESS,
        {"tts_start_streaming": "1"},
    )

    # Test that intent progress with tts_start_streaming as string "1" is sent
    mock_client.send_voice_assistant_event.reset_mock()
    satellite.on_pipeline_event(
        PipelineEvent(
            type=PipelineEventType.INTENT_PROGRESS,
            data={"tts_start_streaming": "1"},
        )
    )
    assert mock_client.send_voice_assistant_event.call_args_list[-1].args == (
        VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_PROGRESS,
        {"tts_start_streaming": "1"},
    )

    # Test that intent progress with no data is *not* sent
    mock_client.send_voice_assistant_event.reset_mock()
    satellite.on_pipeline_event(
        PipelineEvent(
            type=PipelineEventType.INTENT_PROGRESS,
            data=None,
        )
    )
    mock_client.send_voice_assistant_event.assert_not_called()


async def test_wake_word_select(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test wake word select."""
    device_config = AssistSatelliteConfiguration(
        available_wake_words=[
            AssistSatelliteWakeWord("okay_nabu", "Okay Nabu", ["en"]),
            AssistSatelliteWakeWord("hey_jarvis", "Hey Jarvis", ["en"]),
            AssistSatelliteWakeWord("hey_mycroft", "Hey Mycroft", ["en"]),
        ],
        active_wake_words=["hey_jarvis"],
        max_active_wake_words=2,
    )
    mock_client.get_voice_assistant_configuration.return_value = device_config

    # Wrap mock so we can tell when it's done
    configuration_set = asyncio.Event()

    async def wrapper(*args, **kwargs):
        # Update device config because entity will request it after update
        device_config.active_wake_words = kwargs["active_wake_words"]
        configuration_set.set()

    mock_client.set_voice_assistant_configuration = AsyncMock(side_effect=wrapper)

    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None
    assert satellite.async_get_configuration().active_wake_words == ["hey_jarvis"]

    # First wake word should be selected by default
    state = hass.states.get("select.test_wake_word")
    assert state is not None
    assert state.state == "Hey Jarvis"

    # Changing the select should set the active wake word
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_wake_word",
            "option": "Okay Nabu",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("select.test_wake_word")
    assert state is not None
    assert state.state == "Okay Nabu"

    # Wait for device config to be updated
    async with asyncio.timeout(1):
        await configuration_set.wait()

    # Satellite config should have been updated
    assert satellite.async_get_configuration().active_wake_words == ["okay_nabu"]

    # No secondary wake word should be selected by default
    state = hass.states.get("select.test_wake_word_2")
    assert state is not None
    assert state.state == NO_WAKE_WORD

    # Changing the secondary select should add an active wake word
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_wake_word_2",
            "option": "Hey Jarvis",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("select.test_wake_word_2")
    assert state is not None
    assert state.state == "Hey Jarvis"

    # Wait for device config to be updated
    async with asyncio.timeout(1):
        await configuration_set.wait()

    # Satellite config should have been updated
    assert set(satellite.async_get_configuration().active_wake_words) == {
        "okay_nabu",
        "hey_jarvis",
    }

    # Remove the secondary wake word
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_wake_word_2",
            "option": NO_WAKE_WORD,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    async with asyncio.timeout(1):
        await configuration_set.wait()

    # Only primary wake word remains
    assert satellite.async_get_configuration().active_wake_words == ["okay_nabu"]

    # Remove the primary wake word
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_wake_word",
            "option": NO_WAKE_WORD,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    async with asyncio.timeout(1):
        await configuration_set.wait()

    # No active wake word remain
    assert not satellite.async_get_configuration().active_wake_words


async def test_secondary_pipeline(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test secondary pipeline is used with secondary wake word."""
    assert await async_setup_component(hass, "assist_pipeline", {})
    pipeline_data = hass.data[KEY_ASSIST_PIPELINE]
    pipeline_id_to_name: dict[str, str] = {}
    for pipeline_name in ("Primary Pipeline", "Secondary Pipeline"):
        pipeline = await pipeline_data.pipeline_store.async_create_item(
            {
                "name": pipeline_name,
                "language": "en-US",
                "conversation_engine": None,
                "conversation_language": "en-US",
                "tts_engine": None,
                "tts_language": None,
                "tts_voice": None,
                "stt_engine": None,
                "stt_language": None,
                "wake_word_entity": None,
                "wake_word_id": None,
            }
        )
        pipeline_id_to_name[pipeline.id] = pipeline_name

    device_config = AssistSatelliteConfiguration(
        available_wake_words=[
            AssistSatelliteWakeWord("okay_nabu", "Okay Nabu", ["en"]),
            AssistSatelliteWakeWord("hey_jarvis", "Hey Jarvis", ["en"]),
            AssistSatelliteWakeWord("hey_mycroft", "Hey Mycroft", ["en"]),
        ],
        active_wake_words=["hey_jarvis"],
        max_active_wake_words=2,
    )
    mock_client.get_voice_assistant_configuration.return_value = device_config

    # Wrap mock so we can tell when it's done
    configuration_set = asyncio.Event()

    async def wrapper(*args, **kwargs):
        # Update device config because entity will request it after update
        device_config.active_wake_words = kwargs["active_wake_words"]
        configuration_set.set()

    mock_client.set_voice_assistant_configuration = AsyncMock(side_effect=wrapper)

    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    # Set primary/secondary wake words and assistants
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_wake_word",
            "option": "Okay Nabu",
        },
        blocking=True,
    )
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_assistant",
            "option": "Primary Pipeline",
        },
        blocking=True,
    )
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_wake_word_2",
            "option": "Hey Jarvis",
        },
        blocking=True,
    )
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_assistant_2",
            "option": "Secondary Pipeline",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    pipeline_kwargs: dict[str, Any] = {}

    async def get_pipeline(
        wake_word_phrase: str | None,
        wake_word_audio: VoiceAssistantWakeWordAudio | None = None,
    ) -> str:
        with patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        ) as mock_pipeline_from_audio_stream:
            await satellite.handle_pipeline_start(
                conversation_id="",
                flags=0,
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase=wake_word_phrase,
                wake_word_audio=wake_word_audio,
            )

            mock_pipeline_from_audio_stream.assert_called_once()
            pipeline_kwargs.update(
                mock_pipeline_from_audio_stream.call_args_list[0].kwargs
            )
            return pipeline_id_to_name[pipeline_kwargs["pipeline_id"]]

    def wake_word_audio(wake_word_id: str) -> VoiceAssistantWakeWordAudio:
        return VoiceAssistantWakeWordAudio(
            wake_word_id=wake_word_id,
            audio_bytes=48000,
            audio_bytes2=48000,
            probability=0.75,
            probability_cutoff=0.375,
        )

    # Primary pipeline is the default
    for wake_word_phrase in (None, "Okay Nabu"):
        assert (await get_pipeline(wake_word_phrase)) == "Primary Pipeline"

    # Secondary pipeline requires secondary wake word
    assert (await get_pipeline("Hey Jarvis")) == "Secondary Pipeline"

    # Primary pipeline should be restored after
    assert (await get_pipeline(None)) == "Primary Pipeline"

    # A device that sends only the model ID gets the pipeline of its phrase
    assert (
        await get_pipeline(None, wake_word_audio("hey_jarvis"))
    ) == "Secondary Pipeline"
    assert pipeline_kwargs["wake_word_phrase"] == "Hey Jarvis"

    # An unknown model ID is passed on as the phrase
    assert (await get_pipeline(None, wake_word_audio("unknown"))) == "Primary Pipeline"
    assert pipeline_kwargs["wake_word_phrase"] == "unknown"


@pytest.mark.parametrize(
    ("wake_word_audio_wanted", "answer_phrase"),
    [
        pytest.param(True, None, id="sends_wake_word_audio"),
        # A wake-up looks the same as a run that answers
        pytest.param(False, "Hey Jarvis", id="sends_no_wake_word_audio"),
    ],
)
async def test_a_run_that_answers_is_no_wake_up(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    wake_word_audio_wanted: bool,
    answer_phrase: str | None,
) -> None:
    """Test a run that answers the satellite's question passes on no wake word.

    It repeats the wake word of the conversation, but nobody said it again.
    """
    with patch.object(
        EsphomeAssistSatellite,
        "_wake_word_audio_wanted",
        property(lambda _self: wake_word_audio_wanted),
    ):
        mock_device = await mock_esphome_device(
            mock_client=mock_client,
            device_info={
                "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
                | VoiceAssistantFeature.API_AUDIO
                | VoiceAssistantFeature.ANNOUNCE
                | VoiceAssistantFeature.WAKE_WORD_AUDIO
            },
        )
        await hass.async_block_till_done()
        assert mock_device.voice_assistant_wake_word_audio == wake_word_audio_wanted

        satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
        assert satellite is not None

        async def start(
            wake_word_audio: VoiceAssistantWakeWordAudio | None = None,
        ) -> str | None:
            """Start a run after "Hey Jarvis", returning the phrase passed on."""
            with patch(
                "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            ) as mock_pipeline_from_audio_stream:
                await satellite.handle_pipeline_start(
                    conversation_id="",
                    flags=0,
                    audio_settings=VoiceAssistantAudioSettings(),
                    wake_word_phrase="Hey Jarvis",
                    wake_word_audio=wake_word_audio,
                )
                mock_pipeline_from_audio_stream.assert_called_once()
                return mock_pipeline_from_audio_stream.call_args.kwargs[
                    "wake_word_phrase"
                ]

        asks = PipelineEvent(
            type=PipelineEventType.INTENT_END,
            data={
                "intent_output": {
                    "conversation_id": "conversation",
                    "continue_conversation": True,
                    "response": {"response_type": "query_answer", "speech": {}},
                }
            },
        )

        satellite.on_pipeline_event(asks)
        assert (await start()) == answer_phrase

        # Only the run right after
        assert (await start()) == "Hey Jarvis"

        # A wake-up the satellite sends the audio of is one of its own
        satellite.on_pipeline_event(asks)
        assert (
            await start(
                VoiceAssistantWakeWordAudio(
                    wake_word_id="hey_jarvis",
                    audio_bytes=48000,
                    audio_bytes2=48000,
                    probability=0.75,
                    probability_cutoff=0.375,
                )
            )
        ) == "Hey Jarvis"

        # A reply that failed is not followed up
        satellite.on_pipeline_event(asks)
        satellite.on_pipeline_event(
            PipelineEvent(
                type=PipelineEventType.ERROR,
                data={"code": "tts-failed", "message": "Reply failed"},
            )
        )
        assert (await start()) == "Hey Jarvis"

        # Nor is a conversation the satellite stopped
        satellite.on_pipeline_event(asks)
        await satellite.handle_pipeline_stop(abort=True)
        assert (await start()) == "Hey Jarvis"

        # Nor one an announcement replaced
        satellite.on_pipeline_event(asks)
        with patch.object(
            mock_client,
            "send_voice_assistant_announcement_await_response",
            AsyncMock(),
        ) as mock_announce:
            await hass.services.async_call(
                assist_satellite.DOMAIN,
                "announce",
                {
                    ATTR_ENTITY_ID: satellite.entity_id,
                    "media_id": "https://www.home-assistant.io/resolved.mp3",
                    "preannounce": False,
                },
                blocking=True,
            )
        mock_announce.assert_awaited_once()
        assert (await start()) == "Hey Jarvis"


@pytest.mark.timeout(5)
async def test_pipeline_start_missing_wake_word_entity_state(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test pipeline selection when a wake word entity has no state.

    Regression test for an infinite loop that occurred when a wake word entity
    existed in the entity registry but had no state in the state machine.
    """
    assert await async_setup_component(hass, "assist_pipeline", {})
    pipeline_data = hass.data[KEY_ASSIST_PIPELINE]
    pipeline_id_to_name: dict[str, str] = {}
    for pipeline_name in ("Primary Pipeline", "Secondary Pipeline"):
        pipeline = await pipeline_data.pipeline_store.async_create_item(
            {
                "name": pipeline_name,
                "language": "en-US",
                "conversation_engine": None,
                "conversation_language": "en-US",
                "tts_engine": None,
                "tts_language": None,
                "tts_voice": None,
                "stt_engine": None,
                "stt_language": None,
                "wake_word_entity": None,
                "wake_word_id": None,
            }
        )
        pipeline_id_to_name[pipeline.id] = pipeline_name

    device_config = AssistSatelliteConfiguration(
        available_wake_words=[
            AssistSatelliteWakeWord("okay_nabu", "Okay Nabu", ["en"]),
            AssistSatelliteWakeWord("hey_jarvis", "Hey Jarvis", ["en"]),
        ],
        active_wake_words=["hey_jarvis"],
        max_active_wake_words=2,
    )
    mock_client.get_voice_assistant_configuration.return_value = device_config

    configuration_set = asyncio.Event()

    async def wrapper(*args, **kwargs):
        device_config.active_wake_words = kwargs["active_wake_words"]
        configuration_set.set()

    mock_client.set_voice_assistant_configuration = AsyncMock(side_effect=wrapper)

    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    # Set primary/secondary wake words and assistants
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_wake_word",
            "option": "Okay Nabu",
        },
        blocking=True,
    )
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_assistant",
            "option": "Primary Pipeline",
        },
        blocking=True,
    )
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_wake_word_2",
            "option": "Hey Jarvis",
        },
        blocking=True,
    )
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.test_assistant_2",
            "option": "Secondary Pipeline",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    # Remove state for primary wake word entity to simulate the bug scenario:
    # entity exists in the registry but has no state in the state machine.
    hass.states.async_remove("select.test_wake_word")

    async def get_pipeline(wake_word_phrase):
        with patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        ) as mock_pipeline_from_audio_stream:
            await satellite.handle_pipeline_start(
                conversation_id="",
                flags=0,
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase=wake_word_phrase,
            )

            mock_pipeline_from_audio_stream.assert_called_once()
            kwargs = mock_pipeline_from_audio_stream.call_args_list[0].kwargs
            return pipeline_id_to_name[kwargs["pipeline_id"]]

    # The primary wake word entity has no state, so the loop must skip it.
    # The secondary wake word entity still has state, so "Hey Jarvis" matches.
    assert (await get_pipeline("Hey Jarvis")) == "Secondary Pipeline"

    # "Okay Nabu" can't match because its entity has no state — falls back to
    # default pipeline (index 0).
    assert (await get_pipeline("Okay Nabu")) == "Primary Pipeline"

    # No wake word phrase also falls back to default.
    assert (await get_pipeline(None)) == "Primary Pipeline"


async def test_custom_wake_words(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test exposing custom wake word models.

    Expects 2 models in testing_config/custom_wake_words:
    - hey_home_assistant
    - choo_choo_homie
    """
    http_client = await hass_client()
    expected_config = AssistSatelliteConfiguration(
        available_wake_words=[
            AssistSatelliteWakeWord("1234", "okay nabu", ["en"]),
        ],
        active_wake_words=["1234"],
        max_active_wake_words=1,
    )
    gvac = mock_client.get_voice_assistant_configuration
    gvac.return_value = expected_config

    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    # Models should be present in testing_config/custom_wake_words
    gvac.assert_called_once()
    external_wake_words = gvac.call_args_list[0].kwargs["external_wake_words"]
    assert len(external_wake_words) == 2

    assert {external_wake_words[0].id, external_wake_words[1].id} == {
        "hey_home_assistant",
        "choo_choo_homie",
    }

    # Verify details
    for eww in external_wake_words:
        if eww.id == "hey_home_assistant":
            assert eww.wake_word == "Hey Home Assistant"
        else:
            assert eww.wake_word == "Choo Choo Homie"

        assert eww.model_type == "micro"
        assert eww.model_size == 4  # tflite files contain "test"
        assert (
            eww.model_hash
            == "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
        )
        assert eww.trained_languages == ["en"]

        # GET config
        config_url = eww.url[eww.url.find("/api") :]
        req = await http_client.get(config_url)
        assert req.status == HTTPStatus.OK
        config_dict = await req.json()

        # GET model
        model = config_dict["model"]
        model_url = config_url[: config_url.rfind("/")] + f"/{model}"
        req = await http_client.get(model_url)
        assert req.status == HTTPStatus.OK

    # Check non-existent wake word
    req = await http_client.get("/api/esphome/wake_words/wrong_wake_word.json")
    assert req.status == HTTPStatus.NOT_FOUND


async def test_custom_wake_word_malformed_config(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test a custom wake word with a config that is not JSON is skipped."""
    (tmp_path / "malformed.json").write_text("not JSON")
    (tmp_path / "malformed.tflite").write_bytes(b"test")

    with patch(
        "homeassistant.components.esphome.assist_satellite.WAKE_WORDS_DIR_NAME",
        str(tmp_path),
    ):
        assert await async_get_custom_wake_words(hass) == {}


async def test_multichannel_audio(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test that stt-start event can switch audio channels after a wake word stage."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.MULTI_CHANNEL_AUDIO
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    pipeline_finished = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        event_callback = kwargs["event_callback"]

        # STT
        event_callback(
            PipelineEvent(
                type=PipelineEventType.STT_START,
                data={
                    "engine": "test-stt-engine",
                    "metadata": {},
                    "audio_processing": {
                        # Request non-enhanced audio (channel 1)
                        "prefers_auto_gain_enabled": False,
                        "prefers_noise_reduction_enabled": False,
                    },
                },
            )
        )

        stt_stream = kwargs["stt_stream"]

        chunks = [chunk async for chunk in stt_stream]

        # Verify correct channel
        assert chunks == [b"channel 1"]

        pipeline_finished.set()

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
    ):
        async with asyncio.timeout(1):
            await satellite.handle_pipeline_start(
                conversation_id="",
                flags=VoiceAssistantCommandFlag.USE_WAKE_WORD,
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase=None,
            )
            await satellite.handle_audio(b"channel 0", b"channel 1")
            await satellite.handle_pipeline_stop(abort=False)
            await pipeline_finished.wait()


@pytest.mark.parametrize(
    ("prefers_unprocessed_audio", "expected_chunks"),
    [
        pytest.param(False, [b"channel 0"], id="channel_0"),
        pytest.param(True, [b"channel 1"], id="channel_1"),
    ],
)
async def test_multichannel_audio_picked_at_start(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    prefers_unprocessed_audio: bool,
    expected_chunks: list[bytes],
) -> None:
    """Test a run starting at stt keeps the channel its request prefers."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.MULTI_CHANNEL_AUDIO
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    chunks: list[bytes] = []
    pipeline_finished = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        # Asking for the other channel here must not switch it mid-run
        kwargs["event_callback"](
            PipelineEvent(
                type=PipelineEventType.STT_START,
                data={
                    "engine": "stt.test",
                    "metadata": {},
                    "audio_processing": {
                        "prefers_auto_gain_enabled": prefers_unprocessed_audio,
                        "prefers_noise_reduction_enabled": prefers_unprocessed_audio,
                    },
                },
            )
        )
        chunks.extend([chunk async for chunk in kwargs["stt_stream"]])
        pipeline_finished.set()

    # The entity's own preference differs from the request's, as for an
    # engine that decides by language
    stt_engine = Mock(
        audio_processing=stt.SpeechAudioProcessing(
            requires_external_vad=False,
            prefers_auto_gain_enabled=prefers_unprocessed_audio,
            prefers_noise_reduction_enabled=prefers_unprocessed_audio,
        ),
        async_get_audio_processing=Mock(
            return_value=stt.SpeechAudioProcessing(
                requires_external_vad=False,
                prefers_auto_gain_enabled=not prefers_unprocessed_audio,
                prefers_noise_reduction_enabled=not prefers_unprocessed_audio,
            )
        ),
    )

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
        patch(
            "homeassistant.components.esphome.assist_satellite.async_get_pipeline",
            return_value=Mock(
                stt_engine="stt.test", stt_language="en-GB", language="en"
            ),
        ),
        patch(
            "homeassistant.components.stt.async_get_speech_to_text_engine",
            return_value=stt_engine,
        ),
    ):
        async with asyncio.timeout(1):
            await satellite.handle_pipeline_start(
                conversation_id="",
                flags=VoiceAssistantCommandFlag(0),  # stt
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase=None,
            )
            await satellite.handle_audio(b"channel 0", b"channel 1")
            await satellite.handle_pipeline_stop(abort=False)
            await pipeline_finished.wait()

    assert chunks == expected_chunks
    metadata = stt_engine.async_get_audio_processing.call_args.args[0]
    assert metadata.language == "en-GB"


@pytest.mark.parametrize(
    "get_pipeline",
    [
        pytest.param(
            {"side_effect": PipelineNotFound("pipeline_not_found", "Not found")},
            id="pipeline_not_found",
        ),
        pytest.param({"return_value": Mock(stt_engine=None)}, id="no_stt_engine"),
        pytest.param(
            {"return_value": Mock(stt_engine="stt.missing")},
            id="stt_engine_not_found",
        ),
    ],
)
async def test_multichannel_audio_unknown_stt_engine(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    get_pipeline: dict[str, Any],
) -> None:
    """Test a run starting at stt keeps channel 0 when its engine is unknown."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.MULTI_CHANNEL_AUDIO
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    chunks: list[bytes] = []
    pipeline_finished = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        # Too late to switch: the run has already streamed
        kwargs["event_callback"](
            PipelineEvent(
                type=PipelineEventType.STT_START,
                data={
                    "engine": "stt.test",
                    "metadata": {},
                    "audio_processing": {
                        "prefers_auto_gain_enabled": False,
                        "prefers_noise_reduction_enabled": False,
                    },
                },
            )
        )
        chunks.extend([chunk async for chunk in kwargs["stt_stream"]])
        pipeline_finished.set()

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
        patch(
            "homeassistant.components.esphome.assist_satellite.async_get_pipeline",
            **get_pipeline,
        ),
        patch(
            "homeassistant.components.stt.async_get_speech_to_text_engine",
            return_value=None,
        ),
    ):
        async with asyncio.timeout(1):
            await satellite.handle_pipeline_start(
                conversation_id="",
                flags=VoiceAssistantCommandFlag(0),  # stt
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase=None,
            )
            await satellite.handle_audio(b"channel 0", b"channel 1")
            await satellite.handle_pipeline_stop(abort=False)
            await pipeline_finished.wait()

    assert chunks == [b"channel 0"]


@pytest.mark.parametrize(
    ("wanted", "feature_flags", "expected_wake_word_audio"),
    [
        pytest.param(True, VoiceAssistantFeature.WAKE_WORD_AUDIO, True, id="wanted"),
        pytest.param(True, 0, False, id="not_supported"),
        pytest.param(
            False, VoiceAssistantFeature.WAKE_WORD_AUDIO, False, id="not_wanted"
        ),
    ],
)
async def test_wake_word_audio_subscription(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    wanted: bool,
    feature_flags: VoiceAssistantFeature,
    expected_wake_word_audio: bool,
) -> None:
    """Test the audio is asked for only when the device can send it and something wants it."""
    with patch.object(
        EsphomeAssistSatellite,
        "_wake_word_audio_wanted",
        property(lambda _self: wanted),
    ):
        mock_device = await mock_esphome_device(
            mock_client=mock_client,
            device_info={
                "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
                | VoiceAssistantFeature.API_AUDIO
                | feature_flags
            },
        )
        await hass.async_block_till_done()

    assert mock_device.voice_assistant_wake_word_audio == expected_wake_word_audio


async def test_wake_word_audio_subscribed_again_when_the_answer_moves(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test a device is told again when something starts wanting its audio.

    The device is told once, in the handshake, so without this a person who
    turns verification on waits for the device to reconnect.
    """
    wanted = False
    with patch.object(
        EsphomeAssistSatellite,
        "_wake_word_audio_wanted",
        property(lambda _self: wanted),
    ):
        mock_device = await mock_esphome_device(
            mock_client=mock_client,
            device_info={
                "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
                | VoiceAssistantFeature.API_AUDIO
                | VoiceAssistantFeature.WAKE_WORD_AUDIO
            },
        )
        await hass.async_block_till_done()
        assert mock_device.voice_assistant_wake_word_audio is False

        wanted = True
        voice_support._async_wake_words_changed(hass)
        await hass.async_block_till_done()
        assert mock_device.voice_assistant_wake_word_audio is True

        # And nothing happens when it fires but nothing moved
        voice_support._async_wake_words_changed(hass)
        await hass.async_block_till_done()
        assert mock_device.voice_assistant_wake_word_audio is True


@pytest.mark.parametrize(
    (
        "prefers_unprocessed_audio",
        "expected_wake_word_audio_ms",
        "expected_stt_audio",
    ),
    [
        pytest.param(False, 1500, b"wakewordcmd", id="channel_0"),
        pytest.param(True, 1443, b"WAKEWOCMD", id="channel_1"),
    ],
)
async def test_wake_word_audio(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    prefers_unprocessed_audio: bool,
    expected_wake_word_audio_ms: int,
    expected_stt_audio: bytes,
) -> None:
    """Test the wake word audio goes to the pipeline with its channel's length in ms."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.MULTI_CHANNEL_AUDIO
            | VoiceAssistantFeature.WAKE_WORD_AUDIO
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    pipeline_kwargs: dict[str, Any] = {}
    stt_audio: bytes | None = None
    pipeline_finished = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        nonlocal stt_audio
        pipeline_kwargs.update(kwargs)
        stt_audio = b"".join([chunk async for chunk in kwargs["stt_stream"]])
        pipeline_finished.set()

    stt_engine = Mock(
        async_get_audio_processing=Mock(
            return_value=stt.SpeechAudioProcessing(
                requires_external_vad=True,
                prefers_auto_gain_enabled=not prefers_unprocessed_audio,
                prefers_noise_reduction_enabled=not prefers_unprocessed_audio,
            )
        )
    )

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
        patch(
            "homeassistant.components.esphome.assist_satellite.async_get_pipeline",
            return_value=Mock(
                stt_engine="stt.test", stt_language="en-US", language="en"
            ),
        ),
        patch(
            "homeassistant.components.stt.async_get_speech_to_text_engine",
            return_value=stt_engine,
        ),
    ):
        async with asyncio.timeout(1):
            # Started like aioesphomeapi starts it
            start_task = create_eager_task(
                satellite.handle_pipeline_start(
                    conversation_id="",
                    flags=VoiceAssistantCommandFlag(0),  # stt
                    audio_settings=VoiceAssistantAudioSettings(),
                    wake_word_phrase="okay nabu",
                    wake_word_audio=VoiceAssistantWakeWordAudio(
                        wake_word_id="okay_nabu",
                        # 1500 ms, and 1443.5 ms rounded down
                        audio_bytes=48000,
                        audio_bytes2=46192,
                        probability=0.75,
                        probability_cutoff=0.375,
                    ),
                )
            )

            # The device streams without waiting for the response
            await satellite.handle_audio(b"wakeword", b"WAKEWO")
            await start_task
            await satellite.handle_audio(b"cmd", b"CMD")
            await satellite.handle_pipeline_stop(abort=False)
            await pipeline_finished.wait()

    assert pipeline_kwargs["wake_word_phrase"] == "okay nabu"
    assert pipeline_kwargs["wake_word_audio_ms"] == expected_wake_word_audio_ms
    assert stt_audio == expected_stt_audio


@pytest.mark.parametrize(("starts", "announce"), [(2, False), (3, False), (2, True)])
async def test_replaced_pipeline_events(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    starts: int,
    announce: bool,
) -> None:
    """A previous run ending must not stop the microphone for its replacement."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()
    satellite = get_satellite_entity(hass, device.device_info.mac_address)
    assert satellite is not None

    audio: list[bytes] = []
    finished = asyncio.Event()

    async def run_pipeline(
        *args: Any,
        event_callback: Callable[[PipelineEvent], None],
        stt_stream: AsyncIterable[bytes],
        **kwargs: Any,
    ) -> None:
        event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
        try:
            audio.extend([chunk async for chunk in stt_stream])
        finally:
            event_callback(PipelineEvent(PipelineEventType.RUN_END))
        finished.set()

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        new=run_pipeline,
    ):
        async with asyncio.timeout(1):
            announcement = None
            for index in range(starts):
                if announce and index == 1:
                    announcement = create_eager_task(
                        satellite.async_internal_announce(
                            media_id="https://example.com/test.mp3", preannounce=False
                        )
                    )
                await satellite.handle_pipeline_start(
                    conversation_id="",
                    flags=0,
                    audio_settings=VoiceAssistantAudioSettings(),
                    wake_word_phrase=None,
                )
            if announcement is not None:
                await announcement
            await satellite.handle_audio(b"new command")
            await satellite.handle_pipeline_stop(abort=False)
            await finished.wait()

    assert audio == [b"new command"]
    assert [
        call.args[0] for call in mock_client.send_voice_assistant_event.call_args_list
    ] == [
        VoiceAssistantEventType.VOICE_ASSISTANT_RUN_START,
        VoiceAssistantEventType.VOICE_ASSISTANT_RUN_START,
        VoiceAssistantEventType.VOICE_ASSISTANT_RUN_END,
    ]


@pytest.mark.parametrize(
    "cancel",
    [
        pytest.param(
            partial(EsphomeAssistSatellite.handle_pipeline_stop, abort=True),
            id="device-abort",
        ),
        pytest.param(
            partial(
                EsphomeAssistSatellite.async_internal_announce,
                media_id="https://example.com/test.mp3",
                preannounce=False,
            ),
            id="announcement",
        ),
    ],
)
@pytest.mark.usefixtures("socket_enabled")
async def test_cancel_queued_pipeline(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    cancel: Callable[[EsphomeAssistSatellite], Awaitable[None]],
) -> None:
    """A cancelled replacement releases its UDP listener without starting Assist."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()
    satellite = get_satellite_entity(hass, device.device_info.mac_address)
    assert satellite is not None

    release_previous = asyncio.Event()
    previous_finished = asyncio.Event()

    async def previous_run(
        *args: Any, event_callback: Callable[[PipelineEvent], None], **kwargs: Any
    ) -> None:
        event_callback(PipelineEvent(PipelineEventType.STT_START, {}))
        event_callback(
            PipelineEvent(PipelineEventType.TTS_START, {"tts_input": "Hello"})
        )
        try:
            await asyncio.Future[None]()
        finally:
            await release_previous.wait()
            event_callback(PipelineEvent(PipelineEventType.RUN_END))
            previous_finished.set()

    pipeline = "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream"
    with patch(pipeline, new=previous_run):
        await satellite.handle_pipeline_start(
            "", 0, VoiceAssistantAudioSettings(), None
        )

    with patch(pipeline) as replacement:
        await satellite.handle_pipeline_start(
            "", 0, VoiceAssistantAudioSettings(), None
        )
        assert (receiver := satellite._udp_server) is not None
        assert (transport := receiver.transport) is not None
        async with asyncio.timeout(1):
            asyncio.get_running_loop().call_soon(release_previous.set)
            await cancel(satellite)
            await previous_finished.wait()
        await hass.async_block_till_done()

    replacement.assert_not_awaited()
    assert transport.is_closing()
    assert satellite.state == AssistSatelliteState.IDLE


async def test_ask_question_during_pipeline_replacement(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Cleanup of a replaced run cannot answer the next question."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()
    satellite = get_satellite_entity(hass, device.device_info.mac_address)
    assert satellite is not None

    release_previous = asyncio.Event()
    announced = asyncio.Event()

    async def previous_run(
        *args: Any, event_callback: Callable[[PipelineEvent], None], **kwargs: Any
    ) -> None:
        try:
            await asyncio.Future[None]()
        finally:
            await release_previous.wait()
            event_callback(PipelineEvent(PipelineEventType.RUN_END))

    async def answer_run(
        *args: Any, event_callback: Callable[[PipelineEvent], None], **kwargs: Any
    ) -> None:
        event_callback(
            PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": "yes"}})
        )
        event_callback(PipelineEvent(PipelineEventType.RUN_END))

    pipeline = "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream"
    mock_client.send_voice_assistant_announcement_await_response.side_effect = (
        lambda *args, **kwargs: announced.set()
    )
    async with asyncio.timeout(1):
        with patch(pipeline, new=previous_run):
            await satellite.handle_pipeline_start(
                "", 0, VoiceAssistantAudioSettings(), None
            )
            await satellite.handle_pipeline_start(
                "", 0, VoiceAssistantAudioSettings(), None
            )
            assert (queued := satellite._run_pipeline_task) is not None
            question = create_eager_task(
                satellite.async_internal_ask_question(
                    question_media_id="https://example.com/question.mp3",
                    preannounce=False,
                )
            )
            await asyncio.wait((queued,))
            release_previous.set()

        await announced.wait()
        with patch(pipeline, new=answer_run):
            await satellite.handle_pipeline_start(
                "", 0, VoiceAssistantAudioSettings(), None
            )
            answer = await question
    assert answer is not None
    assert answer.sentence == "yes"


async def test_ask_question_answer_run_replaced(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Replacing the run that answers a question ends it without an answer."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
            | VoiceAssistantFeature.ANNOUNCE
        },
    )
    await hass.async_block_till_done()
    satellite = get_satellite_entity(hass, device.device_info.mac_address)
    assert satellite is not None

    release_answer_run = asyncio.Event()
    replacement_finished = asyncio.Event()
    replacement_ends: list[PipelineStage] = []

    async def answer_run(
        *args: Any, event_callback: Callable[[PipelineEvent], None], **kwargs: Any
    ) -> None:
        try:
            await asyncio.Future[None]()
        finally:
            await release_answer_run.wait()
            event_callback(PipelineEvent(PipelineEventType.RUN_END))

    async def replacement_run(
        *args: Any,
        event_callback: Callable[[PipelineEvent], None],
        end_stage: PipelineStage,
        **kwargs: Any,
    ) -> None:
        replacement_ends.append(end_stage)
        event_callback(PipelineEvent(PipelineEventType.RUN_END))
        replacement_finished.set()

    runs = iter((answer_run, replacement_run))

    async def run_pipeline(*args: Any, **kwargs: Any) -> None:
        await next(runs)(*args, **kwargs)

    announced = asyncio.Event()
    mock_client.send_voice_assistant_announcement_await_response.side_effect = (
        lambda *args, **kwargs: announced.set()
    )
    async with asyncio.timeout(1):
        question = create_eager_task(
            satellite.async_internal_ask_question(
                question_media_id="https://example.com/question.mp3",
                preannounce=False,
            )
        )
        await announced.wait()
        with patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=run_pipeline,
        ):
            await satellite.handle_pipeline_start(
                "", 0, VoiceAssistantAudioSettings(), None
            )
            # The user stops the answer run and starts again before it has ended.
            await satellite.handle_pipeline_stop(abort=True)
            await satellite.handle_pipeline_start(
                "", 0, VoiceAssistantAudioSettings(), None
            )
            release_answer_run.set()
            with pytest.raises(HomeAssistantError) as exc_info:
                await question
            await replacement_finished.wait()

    assert exc_info.value.translation_key == "no_answer"
    # The replacement is a new command, not an answer, so it runs every stage.
    assert replacement_ends == [PipelineStage.TTS]
    assert [
        call.args[0] for call in mock_client.send_voice_assistant_event.call_args_list
    ] == [VoiceAssistantEventType.VOICE_ASSISTANT_RUN_END]


async def test_empty_audio_frame_does_not_end_stream(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test an empty audio frame from the device doesn't end the audio stream."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.API_AUDIO
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    received_chunks: list[bytes] = []
    pipeline_finished = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        received_chunks.extend([chunk async for chunk in kwargs["stt_stream"]])
        pipeline_finished.set()

    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        new=async_pipeline_from_audio_stream,
    ):
        async with asyncio.timeout(1):
            await satellite.handle_pipeline_start(
                conversation_id="",
                flags=VoiceAssistantCommandFlag(0),  # stt
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase=None,
            )
            await satellite.handle_audio(b"before")
            await satellite.handle_audio(b"")
            await satellite.handle_audio(b"after")
            await satellite.handle_pipeline_stop(abort=False)
            await pipeline_finished.wait()

    assert received_chunks == [b"before", b"after"]


async def test_multichannel_audio_fallback_channel_0(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test that channel 0 is used if multi-channel audio isn't supported."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
            | VoiceAssistantFeature.SPEAKER
            | VoiceAssistantFeature.API_AUDIO
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    pipeline_finished = asyncio.Event()

    async def async_pipeline_from_audio_stream(*args, **kwargs):
        event_callback = kwargs["event_callback"]

        # STT
        event_callback(
            PipelineEvent(
                type=PipelineEventType.STT_START,
                data={
                    "engine": "test-stt-engine",
                    "metadata": {},
                    "audio_processing": {
                        # Request non-enhanced audio (channel 1)
                        "prefers_auto_gain_enabled": False,
                        "prefers_noise_reduction_enabled": False,
                    },
                },
            )
        )

        stt_stream = kwargs["stt_stream"]

        chunks = [chunk async for chunk in stt_stream]

        # Non-enhanced audio (channel 1) was requested, but it isn't supported.
        assert chunks == [b"channel 0"]

        pipeline_finished.set()

    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            new=async_pipeline_from_audio_stream,
        ),
    ):
        async with asyncio.timeout(1):
            await satellite.handle_pipeline_start(
                conversation_id="",
                flags=VoiceAssistantCommandFlag(0),  # stt
                audio_settings=VoiceAssistantAudioSettings(),
                wake_word_phrase=None,
            )
            await satellite.handle_audio(b"channel 0", b"channel 1")
            await satellite.handle_pipeline_stop(abort=False)
            await pipeline_finished.wait()


def _make_wav_header(
    riff: bytes = b"RIFF",
    wave_fmt: bytes = b"WAVE",
    chunk_id: bytes = b"fmt ",
    chunk_size: int = 16,
    audio_format: int = 1,
    num_channels: int = 1,
    sample_rate: int = 16000,
    bits_per_sample: int = 16,
    data_chunk_id: bytes = b"data",
    data_chunk_size: int = 0,
) -> bytes:
    """Build a WAV header for testing."""
    header = struct.pack("<4sI4s", riff, 36 + data_chunk_size, wave_fmt)
    header += struct.pack("<4sI", chunk_id, chunk_size)
    if chunk_size >= 16:
        block_align = num_channels * (bits_per_sample // 8)
        byte_rate = sample_rate * block_align
        header += struct.pack(
            "<HHIIHH",
            audio_format,
            num_channels,
            sample_rate,
            byte_rate,
            block_align,
            bits_per_sample,
        )
    if chunk_size > 16:
        header += b"\x00" * (chunk_size - 16)
    header += struct.pack("<4sI", data_chunk_id, data_chunk_size)
    return header


class _ChunkedMockResultStream(MockResultStream):
    """MockResultStream that yields pre-defined chunks."""

    def __init__(
        self, hass: HomeAssistant, extension: str, chunks: list[bytes]
    ) -> None:
        super().__init__(hass, extension, b"")
        self.chunks = chunks

    async def async_stream_result(self):
        for chunk in self.chunks:
            yield chunk


@pytest.mark.parametrize(
    "wav_data",
    [
        pytest.param(
            _make_wav_header(riff=b"RIF_"),
            id="invalid_riff_header",
        ),
        pytest.param(
            _make_wav_header(audio_format=2),
            id="unsupported_audio_format",
        ),
        pytest.param(
            _make_wav_header(num_channels=2),
            id="incorrect_channels",
        ),
        pytest.param(
            _make_wav_header(sample_rate=22050),
            id="incorrect_sample_rate",
        ),
        pytest.param(
            _make_wav_header(bits_per_sample=8),
            id="incorrect_bits_per_sample",
        ),
        pytest.param(
            struct.pack("<4sI4s", b"RIFF", 20, b"WAVE")
            + struct.pack("<4sI", b"data", 0),
            id="missing_fmt_chunk",
        ),
        pytest.param(
            struct.pack("<4sI4s", b"RIFF", 100, b"WAVE")
            + struct.pack("<4sI", b"fmt ", 8)
            + b"\x00" * 8
            + struct.pack("<4sI", b"data", 4)
            + b"\x01\x02\x03\x04",
            id="fmt_chunk_too_small",
        ),
    ],
)
async def test_stream_tts_audio_invalid_wav(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    wav_data: bytes,
) -> None:
    """Test that invalid WAV headers are rejected without sending audio."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    stream = _ChunkedMockResultStream(hass, "wav", [wav_data])
    await satellite._stream_tts_audio(stream)
    mock_client.send_voice_assistant_audio.assert_not_called()


async def test_stream_tts_audio_junk_chunk_skipping(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test skipping unknown chunks in _stream_tts_audio."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    # Skipping unknown chunks
    junk_chunk = struct.pack("<4sI", b"JUNK", 4) + b"junk"
    header_with_junk = (
        struct.pack("<4sI4s", b"RIFF", 100, b"WAVE")
        + junk_chunk
        + struct.pack("<4sI", b"fmt ", 16)
        + struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16)
        + struct.pack("<4sI", b"data", 8)
        + b"\x00" * 8
    )
    stream = _ChunkedMockResultStream(hass, "wav", [header_with_junk])
    await satellite._stream_tts_audio(stream)
    mock_client.send_voice_assistant_audio.assert_called_once_with(b"\x00" * 8)


async def test_stream_tts_audio_byte_fragmentation(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test fragmentation of incoming stream bytes."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    full_wav = _make_wav_header(data_chunk_size=4) + b"\x01\x02\x03\x04"
    byte_chunks = [bytes([b]) for b in full_wav]
    stream = _ChunkedMockResultStream(hass, "wav", byte_chunks)
    await satellite._stream_tts_audio(stream)
    mock_client.send_voice_assistant_audio.assert_called_once_with(b"\x01\x02\x03\x04")


async def test_stream_tts_audio_multi_chunk_pacing(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test multi-chunk streaming with sleep/wait logic."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    wav_with_16000bytes = _make_wav_header(data_chunk_size=16000) + b"\x00" * 16000
    stream = _ChunkedMockResultStream(hass, "wav", [wav_with_16000bytes])
    await satellite._stream_tts_audio(stream, samples_per_chunk=512)
    assert mock_client.send_voice_assistant_audio.call_count == 16
    for i in range(15):
        assert mock_client.send_voice_assistant_audio.call_args_list[i].args == (
            b"\x00" * 1024,
        )
    assert mock_client.send_voice_assistant_audio.call_args_list[15].args == (
        b"\x00" * 640,
    )


async def test_stream_tts_audio_cancel_between_chunks(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test cancel/abort when self._is_running becomes False (between chunks)."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    header_chunk = _make_wav_header(data_chunk_size=8)

    async def async_stream_cancel():
        yield header_chunk
        satellite._is_running = False
        yield b"\x00" * 8

    stream = _ChunkedMockResultStream(hass, "wav", [])
    stream.async_stream_result = async_stream_cancel
    await satellite._stream_tts_audio(stream)
    mock_client.send_voice_assistant_audio.assert_not_called()


async def test_stream_tts_audio_cancel_inner_loop(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test cancel/abort when self._is_running becomes False (inner chunk loop)."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    audio_data = b"\x00" * 2048
    full_wav = _make_wav_header(data_chunk_size=len(audio_data)) + audio_data

    original_send = satellite._send_tts_audio

    def send_then_stop(payload: bytes) -> None:
        original_send(payload)
        satellite._is_running = False

    stream = _ChunkedMockResultStream(hass, "wav", [full_wav])
    with patch.object(satellite, "_send_tts_audio", side_effect=send_then_stop):
        await satellite._stream_tts_audio(stream, samples_per_chunk=512)
    assert mock_client.send_voice_assistant_audio.call_count == 1


async def test_stream_tts_audio_odd_junk_padding(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test odd-sized JUNK chunk with RIFF word-alignment padding."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    odd_junk_chunk = (
        struct.pack("<4sI", b"JUNK", 5) + b"junk!" + b"\x00"
    )  # 5 bytes + 1 pad
    header_with_odd_junk = (
        struct.pack("<4sI4s", b"RIFF", 200, b"WAVE")
        + odd_junk_chunk
        + struct.pack("<4sI", b"fmt ", 16)
        + struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16)
        + struct.pack("<4sI", b"data", 4)
        + b"\xaa\xbb\xcc\xdd"
    )
    stream = _ChunkedMockResultStream(hass, "wav", [header_with_odd_junk])
    await satellite._stream_tts_audio(stream)
    mock_client.send_voice_assistant_audio.assert_called_once_with(b"\xaa\xbb\xcc\xdd")


async def test_stream_tts_audio_trailing_metadata(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test trailing metadata after data chunk is not forwarded as audio."""
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    audio_payload = b"\x11\x22" * 4  # 8 bytes of audio
    trailing_list = struct.pack("<4sI", b"LIST", 4) + b"INFO"
    wav_with_trailing = (
        _make_wav_header(data_chunk_size=len(audio_payload))
        + audio_payload
        + trailing_list
    )
    stream = _ChunkedMockResultStream(hass, "wav", [wav_with_trailing])
    await satellite._stream_tts_audio(stream)
    mock_client.send_voice_assistant_audio.assert_called_once_with(audio_payload)


@pytest.mark.parametrize(
    ("active_wake_words", "verified_wake_words", "expected"),
    [
        pytest.param(["1234"], {"okay nabu"}, True, id="active_wake_word"),
        pytest.param(["1234"], {"hey jarvis"}, False, id="inactive_wake_word"),
        pytest.param(
            ["1234", "5678"],
            {"okay nabu", "hey jarvis"},
            True,
            id="all_active_wake_words_supported",
        ),
        pytest.param(
            ["1234", "5678"],
            {"okay nabu"},
            False,
            id="unsupported_active_wake_word",
        ),
        pytest.param([], {"okay nabu"}, False, id="no_active_wake_words"),
        pytest.param(
            ["hey_computer"], {"hey_computer"}, True, id="unknown_id_fallback"
        ),
    ],
)
async def test_wake_word_audio_waits_for_the_satellite_configuration(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    active_wake_words: list[str],
    verified_wake_words: set[str],
    expected: bool,
) -> None:
    """Test audio is requested only when all configured wake words can be verified."""
    mock_client.get_voice_assistant_configuration.return_value = (
        AssistSatelliteConfiguration(
            available_wake_words=[
                AssistSatelliteWakeWord(
                    id="1234", wake_word="okay nabu", trained_languages=["en"]
                ),
                AssistSatelliteWakeWord(
                    id="5678", wake_word="hey jarvis", trained_languages=["en"]
                ),
            ],
            active_wake_words=active_wake_words,
            max_active_wake_words=2,
        )
    )

    with patch.object(
        voice_support,
        "async_verifies_wake_word",
        lambda _hass, wake_word: wake_word in verified_wake_words,
    ):
        mock_device = await mock_esphome_device(
            mock_client=mock_client,
            device_info={
                "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
                | VoiceAssistantFeature.API_AUDIO
                | VoiceAssistantFeature.ANNOUNCE
                | VoiceAssistantFeature.WAKE_WORD_AUDIO
            },
        )
        await hass.async_block_till_done()

    assert mock_device.voice_assistant_wake_word_audio is expected
