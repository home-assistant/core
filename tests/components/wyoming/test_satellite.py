"""Test Wyoming satellite."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
import io
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
import wave

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.error import Error
from wyoming.event import Event
from wyoming.info import Info
from wyoming.ping import Ping, Pong
from wyoming.pipeline import PipelineStage, RunPipeline
from wyoming.satellite import PauseSatellite, RunSatellite
from wyoming.snd import Played
from wyoming.timer import TimerCancelled, TimerFinished, TimerStarted, TimerUpdated
from wyoming.tts import Synthesize
from wyoming.vad import VoiceStarted, VoiceStopped
from wyoming.wake import Detect, Detection

from homeassistant.components import assist_pipeline, assist_satellite
from homeassistant.components.timer_list import (
    DOMAIN as TIMER_LIST_DOMAIN,
    TimerItem,
    TimerListEvent,
    TimerListEventType,
    TimerStatus,
)
from homeassistant.components.wyoming import DOMAIN
from homeassistant.components.wyoming.assist_satellite import WyomingAssistSatellite
from homeassistant.components.wyoming.devices import SatelliteDevice
from homeassistant.const import STATE_ON, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er, intent as intent_helper
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import SATELLITE_INFO, WAKE_WORD_INFO, MockAsyncTcpClient

from tests.components.tts.common import MockResultStream


async def setup_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up config entry for Wyoming satellite.

    This is separated from the satellite_config_entry method in conftest.py so
    we can patch functions before the satellite task is run during setup.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "host": "1.2.3.4",
            "port": 1234,
        },
        title="Test Satellite",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    return entry


def get_test_wav(chunk_copies: int = 1) -> bytes:
    """Get bytes for test WAV file."""
    with io.BytesIO() as wav_io:
        with wave.open(wav_io, "wb") as wav_file:
            wav_file.setframerate(22050)
            wav_file.setsampwidth(2)
            wav_file.setnchannels(1)

            # Single frame
            wav_file.writeframes(b"1234" * chunk_copies)

        return wav_io.getvalue()


class SatelliteAsyncTcpClient(MockAsyncTcpClient):
    """Satellite AsyncTcpClient."""

    def __init__(
        self, responses: list[Event], block_until_inject: bool = False
    ) -> None:
        """Initialize client."""
        super().__init__(responses)

        self.block_until_inject = block_until_inject
        self._responses_ready = asyncio.Event()

        self.connect_event = asyncio.Event()
        self.run_satellite_event = asyncio.Event()
        self.detect_event = asyncio.Event()

        self.pause_satellite_event = asyncio.Event()
        self.disconnect_event = asyncio.Event()
        self.paused_before_disconnect = False

        self.detection_event = asyncio.Event()
        self.detection: Detection | None = None

        self.transcribe_event = asyncio.Event()
        self.transcribe: Transcribe | None = None

        self.voice_started_event = asyncio.Event()
        self.voice_started: VoiceStarted | None = None

        self.voice_stopped_event = asyncio.Event()
        self.voice_stopped: VoiceStopped | None = None

        self.transcript_event = asyncio.Event()
        self.transcript: Transcript | None = None

        self.synthesize_event = asyncio.Event()
        self.synthesize: Synthesize | None = None

        self.tts_audio_start_event = asyncio.Event()
        self.tts_audio_chunk_event = asyncio.Event()
        self.tts_audio_stop_event = asyncio.Event()
        self.tts_audio_chunk: AudioChunk | None = None
        self.tts_audio_chunks: list[AudioChunk] = []

        self.error_event = asyncio.Event()
        self.error: Error | None = None

        self.pong_event = asyncio.Event()
        self.pong: Pong | None = None

        self.ping_event = asyncio.Event()
        self.ping: Ping | None = None

        self.timer_started_event = asyncio.Event()
        self.timer_started: TimerStarted | None = None

        self.timer_updated_event = asyncio.Event()
        self.timer_updated: TimerUpdated | None = None

        self.timer_cancelled_event = asyncio.Event()
        self.timer_cancelled: TimerCancelled | None = None

        self.timer_finished_event = asyncio.Event()
        self.timer_finished: TimerFinished | None = None

        self._mic_audio_chunk = AudioChunk(
            rate=16000, width=2, channels=1, audio=b"chunk"
        ).event()

    async def connect(self) -> None:
        """Connect."""
        self.connect_event.set()

    async def disconnect(self) -> None:
        """Disconnect."""
        self.paused_before_disconnect = self.pause_satellite_event.is_set()
        self.disconnect_event.set()
        await super().disconnect()

    async def write_event(self, event: Event):
        """Send."""
        if RunSatellite.is_type(event.type):
            self.run_satellite_event.set()
        elif PauseSatellite.is_type(event.type):
            self.pause_satellite_event.set()
        elif Detect.is_type(event.type):
            self.detect_event.set()
        elif Detection.is_type(event.type):
            self.detection = Detection.from_event(event)
            self.detection_event.set()
        elif Transcribe.is_type(event.type):
            self.transcribe = Transcribe.from_event(event)
            self.transcribe_event.set()
        elif VoiceStarted.is_type(event.type):
            self.voice_started = VoiceStarted.from_event(event)
            self.voice_started_event.set()
        elif VoiceStopped.is_type(event.type):
            self.voice_stopped = VoiceStopped.from_event(event)
            self.voice_stopped_event.set()
        elif Transcript.is_type(event.type):
            self.transcript = Transcript.from_event(event)
            self.transcript_event.set()
        elif Synthesize.is_type(event.type):
            self.synthesize = Synthesize.from_event(event)
            self.synthesize_event.set()
        elif AudioStart.is_type(event.type):
            self.tts_audio_start_event.set()
        elif AudioChunk.is_type(event.type):
            self.tts_audio_chunk = AudioChunk.from_event(event)
            self.tts_audio_chunks.append(self.tts_audio_chunk)
            self.tts_audio_chunk_event.set()
        elif AudioStop.is_type(event.type):
            self.tts_audio_stop_event.set()
        elif Error.is_type(event.type):
            self.error = Error.from_event(event)
            self.error_event.set()
        elif Pong.is_type(event.type):
            self.pong = Pong.from_event(event)
            self.pong_event.set()
        elif Ping.is_type(event.type):
            self.ping = Ping.from_event(event)
            self.ping_event.set()
        elif TimerStarted.is_type(event.type):
            self.timer_started = TimerStarted.from_event(event)
            self.timer_started_event.set()
        elif TimerUpdated.is_type(event.type):
            self.timer_updated = TimerUpdated.from_event(event)
            self.timer_updated_event.set()
        elif TimerCancelled.is_type(event.type):
            self.timer_cancelled = TimerCancelled.from_event(event)
            self.timer_cancelled_event.set()
        elif TimerFinished.is_type(event.type):
            self.timer_finished = TimerFinished.from_event(event)
            self.timer_finished_event.set()

    async def read_event(self) -> Event | None:
        """Receive."""
        if self.block_until_inject and (not self.responses):
            await self._responses_ready.wait()

        event = await super().read_event()

        # Keep sending audio chunks instead of None
        return event or self._mic_audio_chunk

    def inject_event(self, event: Event) -> None:
        """Put an event in as the next response."""
        self.responses = [event, *self.responses]
        self._responses_ready.set()


async def test_satellite_pipeline(hass: HomeAssistant) -> None:
    """Test running a pipeline with a satellite."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE,
            end_stage=PipelineStage.TTS,
            restart_on_end=True,
        ).event(),
    ]

    pipeline_kwargs: dict[str, Any] = {}
    pipeline_event_callback: Callable[[assist_pipeline.PipelineEvent], None] | None = (
        None
    )
    run_pipeline_called = asyncio.Event()
    audio_chunk_received = asyncio.Event()

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context,
        event_callback,
        stt_metadata,
        stt_stream,
        **kwargs,
    ) -> None:
        nonlocal pipeline_kwargs, pipeline_event_callback
        pipeline_kwargs = kwargs
        pipeline_event_callback = event_callback

        run_pipeline_called.set()
        async for chunk in stt_stream:
            if chunk:
                audio_chunk_received.set()
                break

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            async_pipeline_from_audio_stream,
        ),
        patch("homeassistant.components.wyoming.assist_satellite._PING_SEND_DELAY", 0),
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device
        assert device is not None

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        async with asyncio.timeout(1):
            await run_pipeline_called.wait()

            # Reset so we can check the pipeline is automatically restarted below
            run_pipeline_called.clear()

        assert pipeline_event_callback is not None
        assert pipeline_kwargs.get("device_id") == device.device_id

        # Test a ping
        mock_client.inject_event(Ping("test-ping").event())

        # Pong is expected with the same text
        async with asyncio.timeout(1):
            await mock_client.pong_event.wait()

        assert mock_client.pong is not None
        assert mock_client.pong.text == "test-ping"

        # The client should have received the first ping
        async with asyncio.timeout(1):
            await mock_client.ping_event.wait()

        assert mock_client.ping is not None

        # Reset and send a pong back.
        # We will get a second ping by the end of the test.
        mock_client.ping_event.clear()
        mock_client.ping = None
        mock_client.inject_event(Pong().event())

        # Start detecting wake word
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.WAKE_WORD_START
            )
        )
        async with asyncio.timeout(1):
            await mock_client.detect_event.wait()

        assert not device.is_active
        assert not device.is_muted

        # Push in some audio
        mock_client.inject_event(
            AudioChunk(rate=16000, width=2, channels=1, audio=bytes(1024)).event()
        )

        # Wake word is detected
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.WAKE_WORD_END,
                {"wake_word_output": {"wake_word_id": "test_wake_word"}},
            )
        )
        async with asyncio.timeout(1):
            await mock_client.detection_event.wait()

        assert mock_client.detection is not None
        assert mock_client.detection.name == "test_wake_word"

        # Speech-to-text started
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.STT_START,
                {"metadata": {"language": "en"}},
            )
        )
        async with asyncio.timeout(1):
            await mock_client.transcribe_event.wait()

        assert mock_client.transcribe is not None
        assert mock_client.transcribe.language == "en"

        # "Assist in progress" sensor should be active now
        assert device.is_active

        # Push in some audio
        mock_client.inject_event(
            AudioChunk(rate=16000, width=2, channels=1, audio=bytes(1024)).event()
        )

        # User started speaking
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.STT_VAD_START, {"timestamp": 1234}
            )
        )
        async with asyncio.timeout(1):
            await mock_client.voice_started_event.wait()

        assert mock_client.voice_started is not None
        assert mock_client.voice_started.timestamp == 1234

        # User stopped speaking
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.STT_VAD_END, {"timestamp": 5678}
            )
        )
        async with asyncio.timeout(1):
            await mock_client.voice_stopped_event.wait()

        assert mock_client.voice_stopped is not None
        assert mock_client.voice_stopped.timestamp == 5678

        # Speech-to-text transcription
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.STT_END,
                {"stt_output": {"text": "test transcript"}},
            )
        )
        async with asyncio.timeout(1):
            await mock_client.transcript_event.wait()

        assert mock_client.transcript is not None
        assert mock_client.transcript.text == "test transcript"

        # Text-to-speech text
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.TTS_START,
                {
                    "tts_input": "test text to speak",
                    "voice": "test voice",
                },
            )
        )
        async with asyncio.timeout(1):
            await mock_client.synthesize_event.wait()

        assert mock_client.synthesize is not None
        assert mock_client.synthesize.text == "test text to speak"
        assert mock_client.synthesize.voice is not None
        assert mock_client.synthesize.voice.name == "test voice"

        # Text-to-speech media
        mock_tts_result_stream = MockResultStream(hass, "wav", get_test_wav())
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.TTS_END,
                {"tts_output": {"token": mock_tts_result_stream.token}},
            )
        )
        async with asyncio.timeout(1):
            await mock_client.tts_audio_start_event.wait()
            await mock_client.tts_audio_chunk_event.wait()
            await mock_client.tts_audio_stop_event.wait()

        # Verify audio chunk from test WAV
        assert mock_client.tts_audio_chunk is not None
        assert mock_client.tts_audio_chunk.rate == 22050
        assert mock_client.tts_audio_chunk.width == 2
        assert mock_client.tts_audio_chunk.channels == 1
        assert mock_client.tts_audio_chunk.audio == b"1234"

        # Pipeline finished
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(assist_pipeline.PipelineEventType.RUN_END)
        )
        assert not device.is_active

        # Pipeline should automatically restart
        async with asyncio.timeout(1):
            await run_pipeline_called.wait()

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_satellite_pipeline_error_no_restart(hass: HomeAssistant) -> None:
    """Test that a pipeline error does not auto-restart an "always on" satellite."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE,
            end_stage=PipelineStage.TTS,
            restart_on_end=True,
        ).event(),
    ]

    pipeline_event_callback: Callable[[assist_pipeline.PipelineEvent], None] | None = (
        None
    )
    run_pipeline_called = asyncio.Event()

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context,
        event_callback,
        stt_metadata,
        stt_stream,
        **kwargs,
    ) -> None:
        nonlocal pipeline_event_callback
        pipeline_event_callback = event_callback
        run_pipeline_called.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            async_pipeline_from_audio_stream,
        ),
        patch("homeassistant.components.wyoming.assist_satellite._PING_SEND_DELAY", 0),
    ):
        entry = await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()
            await run_pipeline_called.wait()

        assert pipeline_event_callback is not None

        # Reset so we can detect an (unwanted) restart below
        run_pipeline_called.clear()

        # Pipeline fails, then ends
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.ERROR,
                {"code": "test-code", "message": "test-message"},
            )
        )
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(assist_pipeline.PipelineEventType.RUN_END)
        )

        # A ping/pong round trip guarantees the loop has processed the run end
        mock_client.inject_event(Ping("test-ping").event())
        async with asyncio.timeout(1):
            await mock_client.pong_event.wait()

        # Pipeline must not have automatically restarted after the error
        assert not run_pipeline_called.is_set()

        # A new run request from the satellite clears the error and runs again
        mock_client.inject_event(
            RunPipeline(
                start_stage=PipelineStage.WAKE,
                end_stage=PipelineStage.TTS,
                restart_on_end=True,
            ).event()
        )
        async with asyncio.timeout(1):
            await run_pipeline_called.wait()

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_satellite_pipeline_error_after_wake_word_restarts(
    hass: HomeAssistant,
) -> None:
    """Test that an error after a wake word still auto-restarts an "always on" satellite."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE,
            end_stage=PipelineStage.TTS,
            restart_on_end=True,
        ).event(),
    ]

    pipeline_event_callback: Callable[[assist_pipeline.PipelineEvent], None] | None = (
        None
    )
    run_pipeline_called = asyncio.Event()

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context,
        event_callback,
        stt_metadata,
        stt_stream,
        **kwargs,
    ) -> None:
        nonlocal pipeline_event_callback
        pipeline_event_callback = event_callback
        run_pipeline_called.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            async_pipeline_from_audio_stream,
        ),
        patch("homeassistant.components.wyoming.assist_satellite._PING_SEND_DELAY", 0),
    ):
        entry = await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()
            await run_pipeline_called.wait()

        assert pipeline_event_callback is not None
        run_pipeline_called.clear()

        # Wake word is detected, but the user doesn't say anything
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.WAKE_WORD_END,
                {"wake_word_output": {"wake_word_id": "test_wake_word"}},
            )
        )
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.ERROR,
                {"code": "stt-no-text-recognized", "message": "No text recognized"},
            )
        )
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(assist_pipeline.PipelineEventType.RUN_END)
        )

        # Pipeline should automatically restart to listen for the wake word again
        async with asyncio.timeout(1):
            await run_pipeline_called.wait()

        run_pipeline_called.clear()

        # The wake word detection doesn't carry over into the restarted run, so an
        # error before the next wake word must not restart it
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.ERROR,
                {"code": "test-code", "message": "test-message"},
            )
        )
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(assist_pipeline.PipelineEventType.RUN_END)
        )

        # A ping/pong round trip guarantees the loop has processed the run end
        mock_client.inject_event(Ping("test-ping").event())
        async with asyncio.timeout(1):
            await mock_client.pong_event.wait()

        assert not run_pipeline_called.is_set()

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_satellite_muted(hass: HomeAssistant) -> None:
    """Test callback for a satellite that has been muted."""
    on_muted_event = asyncio.Event()

    original_on_muted = WyomingAssistSatellite.on_muted

    async def on_muted(self):
        # Trigger original function
        self._muted_changed_event.set()
        await original_on_muted(self)

        # Ensure satellite stops
        self.is_running = False

        # Proceed with test
        self.device.set_is_muted(False)
        on_muted_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient([]),
        ),
        patch(
            "homeassistant.components.wyoming.switch.WyomingSatelliteMuteSwitch.async_get_last_state",
            return_value=State("switch.test_mute", STATE_ON),
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite.on_muted",
            on_muted,
        ),
    ):
        entry = await setup_config_entry(hass)
        async with asyncio.timeout(1):
            await on_muted_event.wait()

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_satellite_restart(hass: HomeAssistant) -> None:
    """Test pipeline loop restart after unexpected error."""
    on_restart_event = asyncio.Event()

    original_on_restart = WyomingAssistSatellite.on_restart

    async def on_restart(self):
        await original_on_restart(self)
        self.stop_satellite()
        on_restart_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite._connect_and_loop",
            side_effect=RuntimeError(),
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite.on_restart",
            on_restart,
        ),
        patch("homeassistant.components.wyoming.assist_satellite._RESTART_SECONDS", 0),
    ):
        await setup_config_entry(hass)
        async with asyncio.timeout(1):
            await on_restart_event.wait()


async def test_satellite_reconnect(hass: HomeAssistant) -> None:
    """Test satellite reconnect call after connection refused."""
    num_reconnects = 0
    reconnect_event = asyncio.Event()
    stopped_event = asyncio.Event()

    original_on_reconnect = WyomingAssistSatellite.on_reconnect

    async def on_reconnect(self):
        await original_on_reconnect(self)

        nonlocal num_reconnects
        num_reconnects += 1
        if num_reconnects >= 2:
            reconnect_event.set()
            self.stop_satellite()

    async def on_stopped(self):
        stopped_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient.connect",
            side_effect=ConnectionRefusedError(),
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite.on_reconnect",
            on_reconnect,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite.on_stopped",
            on_stopped,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite._RECONNECT_SECONDS", 0
        ),
    ):
        await setup_config_entry(hass)
        async with asyncio.timeout(1):
            await reconnect_event.wait()
            await stopped_event.wait()


async def test_satellite_disconnect_before_pipeline(hass: HomeAssistant) -> None:
    """Test satellite disconnecting before pipeline run."""
    on_restart_event = asyncio.Event()

    async def on_restart(self):
        self.stop_satellite()
        on_restart_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            MockAsyncTcpClient([]),  # no RunPipeline event
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        ) as mock_run_pipeline,
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite.on_restart",
            on_restart,
        ),
    ):
        await setup_config_entry(hass)
        async with asyncio.timeout(1):
            await on_restart_event.wait()

        # Pipeline should never have run
        mock_run_pipeline.assert_not_called()


async def test_satellite_disconnect_during_pipeline(hass: HomeAssistant) -> None:
    """Test satellite disconnecting during pipeline run."""
    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]  # no audio chunks after RunPipeline

    on_restart_event = asyncio.Event()
    on_stopped_event = asyncio.Event()

    async def on_restart(self):
        # Pretend sensor got stuck on
        self.device.is_active = True
        self.stop_satellite()
        on_restart_event.set()

    async def on_stopped(self):
        on_stopped_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            MockAsyncTcpClient(events),
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        ) as mock_run_pipeline,
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite.on_restart",
            on_restart,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite.on_stopped",
            on_stopped,
        ),
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device

        async with asyncio.timeout(1):
            await on_restart_event.wait()
            await on_stopped_event.wait()

        # Pipeline should have run once
        mock_run_pipeline.assert_called_once()

        # Sensor should have been turned off
        assert not device.is_active


async def test_satellite_disconnect_cancels_running_pipeline(
    hass: HomeAssistant,
) -> None:
    """Test that a satellite disconnect cancels the in-flight pipeline task.

    Regression test for a memory leak introduced in 2026.4.0 where a Wyoming
    client disconnection left the pipeline task running in the background, so
    every lingering pipeline event tried to write to a now-``None`` client and
    accumulated background tasks until the process was OOM-killed.
    """
    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]  # no audio chunks after RunPipeline, peer goes away

    pipeline_started = asyncio.Event()
    pipeline_cancelled = asyncio.Event()
    on_restart_event = asyncio.Event()
    on_stopped_event = asyncio.Event()

    async def _long_running_pipeline(*args: Any, **kwargs: Any) -> None:
        pipeline_started.set()
        try:
            # Keep the pipeline alive until it gets cancelled by the satellite.
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pipeline_cancelled.set()
            raise

    async def on_restart(self):
        self.stop_satellite()
        on_restart_event.set()

    async def on_stopped(self):
        on_stopped_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            MockAsyncTcpClient(events),
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            wraps=_long_running_pipeline,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite.on_restart",
            on_restart,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite.on_stopped",
            on_stopped,
        ),
    ):
        await setup_config_entry(hass)

        async with asyncio.timeout(1):
            # Pipeline starts, then the peer disconnects, satellite should
            # cancel the pipeline before restarting the connection.
            await pipeline_started.wait()
            await pipeline_cancelled.wait()
            await on_restart_event.wait()
            await on_stopped_event.wait()


async def test_on_pipeline_event_ignores_disconnected_client(
    hass: HomeAssistant,
) -> None:
    """Test that ``on_pipeline_event`` is a no-op after the client disconnected.

    Previously this path hit ``assert self._client is not None``, which raised
    ``AssertionError`` once per event while the pipeline kept running after a
    disconnect, contributing to the memory leak in 2026.4.0.
    """
    events: list[Event] = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    pipeline_event = asyncio.Event()

    def _async_pipeline_from_audio_stream(*args: Any, **kwargs: Any) -> None:
        pipeline_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            wraps=_async_pipeline_from_audio_stream,
        ) as mock_run_pipeline,
    ):
        await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await pipeline_event.wait()
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        event_callback = mock_run_pipeline.call_args.kwargs["event_callback"]
        # event_callback is the base class's bound _internal_on_pipeline_event,
        # so we can reach the satellite entity from there.
        satellite: WyomingAssistSatellite = event_callback.__self__

        # Simulate the disconnect race: the pipeline is still firing events
        # but the TCP client has already been torn down.
        satellite._client = None

        # Must not raise, must not spawn a background write task.
        for event_type in (
            assist_pipeline.PipelineEventType.WAKE_WORD_START,
            assist_pipeline.PipelineEventType.STT_START,
            assist_pipeline.PipelineEventType.STT_END,
            assist_pipeline.PipelineEventType.TTS_START,
            assist_pipeline.PipelineEventType.ERROR,
        ):
            event_callback(
                assist_pipeline.PipelineEvent(
                    event_type,
                    {
                        "metadata": {"language": "en"},
                        "stt_output": {"text": "ignored"},
                        "tts_input": "ignored",
                        "code": "err",
                        "message": "ignored",
                        "timestamp": 0,
                    },
                )
            )

        # RUN_END must not raise with no client
        event_callback(
            assist_pipeline.PipelineEvent(assist_pipeline.PipelineEventType.RUN_END, {})
        )

        # Flush any stray background tasks before asserting on side effects.
        await hass.async_block_till_done()

        # The pipeline has ended: bookkeeping is updated even with no client
        assert not satellite._is_pipeline_running

        # If the guard did not hold, the mock client would have observed
        # ``Detect``, ``Transcribe``, ``Transcript``, ``Synthesize`` and
        # ``Error`` events.
        assert not mock_client.detect_event.is_set()
        assert not mock_client.transcribe_event.is_set()
        assert not mock_client.transcript_event.is_set()
        assert not mock_client.synthesize_event.is_set()
        assert not mock_client.error_event.is_set()


async def test_run_start_without_tts(
    hass: HomeAssistant,
) -> None:
    """Test RUN_START event without tts_output does not crash.

    Regression test for https://github.com/home-assistant/core/issues/165734
    """
    events: list[Event] = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    pipeline_event = asyncio.Event()

    def _async_pipeline_from_audio_stream(*args: Any, **kwargs: Any) -> None:
        pipeline_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            wraps=_async_pipeline_from_audio_stream,
        ) as mock_run_pipeline,
    ):
        await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await pipeline_event.wait()
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        event_callback = mock_run_pipeline.call_args.kwargs["event_callback"]

        # Fire RUN_START without tts_output (TTS not configured)
        # must not raise KeyError
        event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.RUN_START,
                {"pipeline": "test", "language": "en"},
            )
        )


async def test_announce_raises_when_client_disconnected(
    hass: HomeAssistant,
) -> None:
    """Test that async_announce raises ConnectionError when client is None."""
    events: list[Event] = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    pipeline_event = asyncio.Event()

    def _async_pipeline_from_audio_stream(*args: Any, **kwargs: Any) -> None:
        pipeline_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            wraps=_async_pipeline_from_audio_stream,
        ) as mock_run_pipeline,
    ):
        await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await pipeline_event.wait()
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        event_callback = mock_run_pipeline.call_args.kwargs["event_callback"]
        satellite: WyomingAssistSatellite = event_callback.__self__
        satellite._client = None

        with pytest.raises(ConnectionError, match="not connected"):
            await satellite.async_announce(
                assist_satellite.AssistSatelliteAnnouncement(
                    message="test",
                    media_id="test",
                    original_media_id="test",
                    tts_token=None,
                    media_id_source="tts",
                )
            )


async def test_stream_tts_noop_when_client_disconnected(
    hass: HomeAssistant,
) -> None:
    """Test that _stream_tts returns immediately when client is None."""
    events: list[Event] = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    pipeline_event = asyncio.Event()

    def _async_pipeline_from_audio_stream(*args: Any, **kwargs: Any) -> None:
        pipeline_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            wraps=_async_pipeline_from_audio_stream,
        ) as mock_run_pipeline,
    ):
        await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await pipeline_event.wait()
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        event_callback = mock_run_pipeline.call_args.kwargs["event_callback"]
        satellite: WyomingAssistSatellite = event_callback.__self__
        satellite._client = None

        # Should return immediately without touching the stream object
        await satellite._stream_tts(MagicMock())


async def test_handle_timer_noop_when_client_disconnected(
    hass: HomeAssistant,
) -> None:
    """Test that _handle_timer returns immediately when client is None."""
    events: list[Event] = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    pipeline_event = asyncio.Event()

    def _async_pipeline_from_audio_stream(*args: Any, **kwargs: Any) -> None:
        pipeline_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            wraps=_async_pipeline_from_audio_stream,
        ) as mock_run_pipeline,
    ):
        await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await pipeline_event.wait()
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        event_callback = mock_run_pipeline.call_args.kwargs["event_callback"]
        satellite: WyomingAssistSatellite = event_callback.__self__
        satellite._client = None

        # Should not raise
        satellite._handle_timer(
            TimerListEvent(
                event_type=TimerListEventType.CREATED,
                item=TimerItem(
                    timer_id="test-timer",
                    name="test",
                    status=TimerStatus.ACTIVE,
                    created_duration=timedelta(seconds=30),
                    created_at=dt_util.utcnow(),
                ),
            )
        )


async def test_satellite_error_during_pipeline(hass: HomeAssistant) -> None:
    """Test satellite error occurring during pipeline run."""
    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]  # no audio chunks after RunPipeline

    pipeline_event = asyncio.Event()

    def _async_pipeline_from_audio_stream(*args: Any, **kwargs: Any) -> None:
        pipeline_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            wraps=_async_pipeline_from_audio_stream,
        ) as mock_run_pipeline,
    ):
        await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await pipeline_event.wait()
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        mock_run_pipeline.assert_called_once()
        event_callback = mock_run_pipeline.call_args.kwargs["event_callback"]
        event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.ERROR,
                {"code": "test code", "message": "test message"},
            )
        )

        async with asyncio.timeout(1):
            await mock_client.error_event.wait()

        assert mock_client.error is not None
        assert mock_client.error.text == "test message"
        assert mock_client.error.code == "test code"


async def test_tts_not_wav(hass: HomeAssistant) -> None:
    """Test satellite receiving non-WAV audio from text-to-speech."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    original_stream_tts = WyomingAssistSatellite._stream_tts
    error_event = asyncio.Event()

    async def _stream_tts(self, media_id):
        try:
            await original_stream_tts(self, media_id)
        except ValueError:
            error_event.set()

    events = [
        RunPipeline(start_stage=PipelineStage.TTS, end_stage=PipelineStage.TTS).event(),
    ]
    pipeline_event = asyncio.Event()

    def _async_pipeline_from_audio_stream(*args: Any, **kwargs: Any) -> None:
        pipeline_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            wraps=_async_pipeline_from_audio_stream,
        ) as mock_run_pipeline,
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite._stream_tts",
            _stream_tts,
        ),
    ):
        entry = await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await pipeline_event.wait()
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        mock_run_pipeline.assert_called_once()
        event_callback = mock_run_pipeline.call_args.kwargs["event_callback"]

        # Text-to-speech text
        event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.TTS_START,
                {
                    "tts_input": "test text to speak",
                    "voice": "test voice",
                },
            )
        )
        async with asyncio.timeout(1):
            await mock_client.synthesize_event.wait()

        # Text-to-speech media
        mock_tts_result_stream = MockResultStream(hass, "mp3", bytes(1))
        event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.TTS_END,
                {"tts_output": {"token": mock_tts_result_stream.token}},
            )
        )

        # Expect error because only WAV is supported
        async with asyncio.timeout(1):
            await error_event.wait()

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_pipeline_changed(hass: HomeAssistant) -> None:
    """Test that changing the pipeline setting stops the current pipeline."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    pipeline_event_callback: Callable[[assist_pipeline.PipelineEvent], None] | None = (
        None
    )
    run_pipeline_called = asyncio.Event()
    pipeline_stopped = asyncio.Event()

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context,
        event_callback,
        stt_metadata,
        stt_stream,
        **kwargs,
    ) -> None:
        nonlocal pipeline_event_callback
        pipeline_event_callback = event_callback

        run_pipeline_called.set()
        async for _chunk in stt_stream:
            pass

        pipeline_stopped.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            async_pipeline_from_audio_stream,
        ),
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        # Pipeline has started
        async with asyncio.timeout(1):
            await run_pipeline_called.wait()

        assert pipeline_event_callback is not None

        # Change pipelines
        device.set_pipeline_name("different pipeline")

        # Running pipeline should be cancelled
        async with asyncio.timeout(1):
            await pipeline_stopped.wait()

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_audio_settings_changed(hass: HomeAssistant) -> None:
    """Test that changing audio settings stops the current pipeline."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    pipeline_event_callback: Callable[[assist_pipeline.PipelineEvent], None] | None = (
        None
    )
    run_pipeline_called = asyncio.Event()
    pipeline_stopped = asyncio.Event()

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context,
        event_callback,
        stt_metadata,
        stt_stream,
        **kwargs,
    ) -> None:
        nonlocal pipeline_event_callback
        pipeline_event_callback = event_callback

        run_pipeline_called.set()
        async for _chunk in stt_stream:
            pass

        pipeline_stopped.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            async_pipeline_from_audio_stream,
        ),
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        # Pipeline has started
        async with asyncio.timeout(1):
            await run_pipeline_called.wait()

        assert pipeline_event_callback is not None

        # Change audio setting
        device.set_noise_suppression_level(1)

        # Running pipeline should be cancelled
        async with asyncio.timeout(1):
            await pipeline_stopped.wait()

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_audio_settings_passed_to_pipeline(hass: HomeAssistant) -> None:
    """Test that the device's audio settings are passed to the pipeline."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    pipeline_event = asyncio.Event()

    def _async_pipeline_from_audio_stream(*args: Any, **kwargs: Any) -> None:
        pipeline_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient([], block_until_inject=True),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            wraps=_async_pipeline_from_audio_stream,
        ) as mock_run_pipeline,
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        device.set_noise_suppression_level(2)
        device.set_auto_gain(15)
        device.set_volume_multiplier(2.0)

        mock_client.inject_event(
            RunPipeline(
                start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
            ).event()
        )

        async with asyncio.timeout(1):
            await pipeline_event.wait()

        assert mock_run_pipeline.call_args.kwargs[
            "audio_settings"
        ] == assist_pipeline.AudioSettings(
            noise_suppression_level=2,
            auto_gain_dbfs=15,
            volume_multiplier=2.0,
        )

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_invalid_stages(hass: HomeAssistant) -> None:
    """Test error when providing invalid pipeline stages."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    original_run_pipeline_once = WyomingAssistSatellite._run_pipeline_once
    start_stage_event = asyncio.Event()
    end_stage_event = asyncio.Event()

    def _run_pipeline_once(self, run_pipeline, wake_word_phrase):
        # Set bad start stage
        run_pipeline.start_stage = PipelineStage.INTENT
        run_pipeline.end_stage = PipelineStage.TTS

        try:
            original_run_pipeline_once(self, run_pipeline)
        except ValueError:
            start_stage_event.set()

        # Set bad end stage
        run_pipeline.start_stage = PipelineStage.WAKE
        run_pipeline.end_stage = PipelineStage.INTENT

        try:
            original_run_pipeline_once(self, run_pipeline)
        except ValueError:
            end_stage_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite._run_pipeline_once",
            _run_pipeline_once,
        ),
    ):
        entry = await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        async with asyncio.timeout(1):
            await start_stage_event.wait()
            await end_stage_event.wait()

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_client_stops_pipeline(hass: HomeAssistant) -> None:
    """Test that an AudioStop message stops the current pipeline."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    pipeline_event_callback: Callable[[assist_pipeline.PipelineEvent], None] | None = (
        None
    )
    run_pipeline_called = asyncio.Event()
    pipeline_stopped = asyncio.Event()

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context,
        event_callback,
        stt_metadata,
        stt_stream,
        **kwargs,
    ) -> None:
        nonlocal pipeline_event_callback
        pipeline_event_callback = event_callback

        run_pipeline_called.set()
        async for _chunk in stt_stream:
            pass

        pipeline_stopped.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            async_pipeline_from_audio_stream,
        ),
    ):
        entry = await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        # Pipeline has started
        async with asyncio.timeout(1):
            await run_pipeline_called.wait()

        assert pipeline_event_callback is not None

        # Client sends stop message
        mock_client.inject_event(AudioStop().event())

        # Running pipeline should be cancelled
        async with asyncio.timeout(1):
            await pipeline_stopped.wait()

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_wake_word_phrase(hass: HomeAssistant) -> None:
    """Test that wake word phrase from info is given to pipeline."""
    events = [
        # Fake local wake word detection
        Info(satellite=SATELLITE_INFO.satellite, wake=WAKE_WORD_INFO.wake).event(),
        Detection(name="Test Model").event(),
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    pipeline_event = asyncio.Event()

    def _async_pipeline_from_audio_stream(*args: Any, **kwargs: Any) -> None:
        pipeline_event.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            wraps=_async_pipeline_from_audio_stream,
        ) as mock_run_pipeline,
    ):
        await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await pipeline_event.wait()

        # async_pipeline_from_audio_stream will receive the wake word phrase for
        # deconfliction.
        mock_run_pipeline.assert_called_once()
        assert (
            mock_run_pipeline.call_args.kwargs.get("wake_word_phrase") == "Test Phrase"
        )


async def test_timers(hass: HomeAssistant) -> None:
    """Test timer events."""
    assert await async_setup_component(hass, "intent", {})

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient([]),
        ) as mock_client,
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        # Start timer
        result = await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_START_TIMER,
            {
                "name": {"value": "test timer"},
                "hours": {"value": 1},
                "minutes": {"value": 2},
                "seconds": {"value": 3},
            },
            device_id=device.device_id,
        )

        assert result.response_type is intent_helper.IntentResponseType.ACTION_DONE
        async with asyncio.timeout(1):
            await mock_client.timer_started_event.wait()
            timer_started = mock_client.timer_started
            assert timer_started is not None
            assert timer_started.id
            assert timer_started.name == "test timer"
            assert timer_started.start_hours == 1
            assert timer_started.start_minutes == 2
            assert timer_started.start_seconds == 3
            assert timer_started.total_seconds == (1 * 60 * 60) + (2 * 60) + 3

        # Pause
        mock_client.timer_updated_event.clear()
        result = await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_PAUSE_TIMER,
            {},
            device_id=device.device_id,
        )

        assert result.response_type is intent_helper.IntentResponseType.ACTION_DONE
        async with asyncio.timeout(1):
            await mock_client.timer_updated_event.wait()
            timer_updated = mock_client.timer_updated
            assert timer_updated is not None
            assert timer_updated.id == timer_started.id
            assert not timer_updated.is_active

        # Resume
        mock_client.timer_updated_event.clear()
        result = await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_UNPAUSE_TIMER,
            {},
            device_id=device.device_id,
        )

        assert result.response_type is intent_helper.IntentResponseType.ACTION_DONE
        async with asyncio.timeout(1):
            await mock_client.timer_updated_event.wait()
            timer_updated = mock_client.timer_updated
            assert timer_updated is not None
            assert timer_updated.id == timer_started.id
            assert timer_updated.is_active

        # Add time
        mock_client.timer_updated_event.clear()
        result = await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_INCREASE_TIMER,
            {
                "hours": {"value": 2},
                "minutes": {"value": 3},
                "seconds": {"value": 4},
            },
            device_id=device.device_id,
        )

        assert result.response_type is intent_helper.IntentResponseType.ACTION_DONE
        async with asyncio.timeout(1):
            await mock_client.timer_updated_event.wait()
            timer_updated = mock_client.timer_updated
            assert timer_updated is not None
            assert timer_updated.id == timer_started.id
            assert timer_updated.total_seconds > timer_started.total_seconds

        # Remove time
        mock_client.timer_updated_event.clear()
        result = await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_DECREASE_TIMER,
            {
                "hours": {"value": 2},
                "minutes": {"value": 3},
                "seconds": {"value": 5},  # remove 1 extra second
            },
            device_id=device.device_id,
        )

        assert result.response_type is intent_helper.IntentResponseType.ACTION_DONE
        async with asyncio.timeout(1):
            await mock_client.timer_updated_event.wait()
            timer_updated = mock_client.timer_updated
            assert timer_updated is not None
            assert timer_updated.id == timer_started.id
            assert timer_updated.total_seconds < timer_started.total_seconds

        # Cancel
        result = await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_CANCEL_TIMER,
            {},
            device_id=device.device_id,
        )

        assert result.response_type is intent_helper.IntentResponseType.ACTION_DONE
        async with asyncio.timeout(1):
            await mock_client.timer_cancelled_event.wait()
            timer_cancelled = mock_client.timer_cancelled
            assert timer_cancelled is not None
            assert timer_cancelled.id == timer_started.id

        # Start a new timer
        mock_client.timer_started_event.clear()
        result = await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_START_TIMER,
            {
                "name": {"value": "test timer"},
                "minutes": {"value": 1},
            },
            device_id=device.device_id,
        )

        assert result.response_type is intent_helper.IntentResponseType.ACTION_DONE
        async with asyncio.timeout(1):
            await mock_client.timer_started_event.wait()
            timer_started = mock_client.timer_started
            assert timer_started is not None

        # Finished
        result = await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_DECREASE_TIMER,
            {
                "minutes": {"value": 1},  # force finish
            },
            device_id=device.device_id,
        )

        assert result.response_type is intent_helper.IntentResponseType.ACTION_DONE
        async with asyncio.timeout(1):
            await mock_client.timer_finished_event.wait()
            timer_finished = mock_client.timer_finished
            assert timer_finished is not None
            assert timer_finished.id == timer_started.id


@pytest.mark.parametrize(
    ("duration", "elapsed", "expected_seconds"),
    [
        pytest.param(1, 0.6, 1, id="fractional_remaining"),
        pytest.param(0.4, 0, 1, id="subsecond_duration"),
        pytest.param(10.2, 0, 11, id="fractional_duration"),
    ],
)
async def test_timer_rounding(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    duration: float,
    elapsed: float,
    expected_seconds: int,
) -> None:
    """Round durations and remaining time up in satellite events."""
    assert await async_setup_component(hass, "intent", {})

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient([]),
        ) as mock_client,
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        timer_list_entity_id = device.get_timer_list_entity_id(hass)
        assert timer_list_entity_id is not None
        await hass.services.async_call(
            TIMER_LIST_DOMAIN,
            "create_timer",
            {"duration": {"seconds": duration}},
            target={TargetKey.ENTITY_ID: timer_list_entity_id},
            blocking=True,
            return_response=True,
        )
        async with asyncio.timeout(1):
            await mock_client.timer_started_event.wait()

        assert mock_client.timer_started is not None
        assert mock_client.timer_started.total_seconds == expected_seconds
        assert mock_client.timer_started.start_hours is None
        assert mock_client.timer_started.start_minutes is None
        assert mock_client.timer_started.start_seconds == expected_seconds

        freezer.tick(timedelta(seconds=elapsed))
        await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_PAUSE_TIMER,
            {},
            device_id=device.device_id,
        )
        async with asyncio.timeout(1):
            await mock_client.timer_updated_event.wait()

        assert mock_client.timer_updated is not None
        assert mock_client.timer_updated.total_seconds == expected_seconds
        assert not mock_client.timer_updated.is_active

        mock_client.timer_updated_event.clear()
        await intent_helper.async_handle(
            hass,
            "test",
            intent_helper.INTENT_UNPAUSE_TIMER,
            {},
            device_id=device.device_id,
        )
        async with asyncio.timeout(1):
            await mock_client.timer_updated_event.wait()

        assert mock_client.timer_updated is not None
        assert mock_client.timer_updated.total_seconds == expected_seconds
        assert mock_client.timer_updated.is_active


@pytest.mark.parametrize(
    ("setup_services", "expect_cancelled"),
    [
        pytest.param([], True, id="active"),
        pytest.param(["pause_timer"], True, id="paused"),
        pytest.param(["cancel_timer"], False, id="cancelled"),
        pytest.param(["finish_timer"], False, id="finished"),
    ],
)
async def test_remove_timer(
    hass: HomeAssistant, setup_services: list[str], expect_cancelled: bool
) -> None:
    """Test a timer removed before it ended is cancelled on the satellite."""
    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient([]),
        ) as mock_client,
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device
        timer_list_entity_id = device.get_timer_list_entity_id(hass)
        assert timer_list_entity_id is not None

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        async def create_timer(minutes: int) -> str:
            result = await hass.services.async_call(
                TIMER_LIST_DOMAIN,
                "create_timer",
                {"duration": {"minutes": minutes}},
                target={TargetKey.ENTITY_ID: timer_list_entity_id},
                blocking=True,
                return_response=True,
            )
            assert result is not None
            return result[timer_list_entity_id]["timer_id"]

        async def call(service: str, timer_id: str) -> None:
            await hass.services.async_call(
                TIMER_LIST_DOMAIN,
                service,
                {"timer_id": timer_id},
                target={TargetKey.ENTITY_ID: timer_list_entity_id},
                blocking=True,
            )

        timer_id = await create_timer(5)
        for service in setup_services:
            await call(service, timer_id)

        async with asyncio.timeout(1):
            await mock_client.timer_started_event.wait()
        mock_client.timer_started_event.clear()
        mock_client.timer_cancelled_event.clear()

        await call("remove_timer", timer_id)

        # A cancel event would be written before this timer's start event
        await create_timer(1)
        async with asyncio.timeout(1):
            await mock_client.timer_started_event.wait()

        assert mock_client.timer_cancelled_event.is_set() is expect_cancelled


async def test_announce(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test announce on satellite."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    def async_process_play_media_url(hass: HomeAssistant, media_id: str) -> str:
        # Don't create a URL
        return media_id

    # Raw PCM audio that the mocked ffmpeg process will return
    pcm_audio = bytes(22050 * 2)  # 1 sec of silence at 22050 Hz, 16-bit mono

    mock_proc = MagicMock()
    mock_proc.stdout.read = AsyncMock(side_effect=[pcm_audio, b""])

    async def create_subprocess_exec(*args, **kwargs):
        # Verify ffmpeg is called with a list of allowed protocols before -i
        protocol_arg_idx: int | None = None
        input_arg_idx: int | None = None
        for arg_idx, arg in enumerate(args):
            if arg == "-protocol_whitelist":
                protocol_arg_idx = arg_idx
            elif arg == "-i":
                input_arg_idx = arg_idx

        assert protocol_arg_idx is not None
        assert input_arg_idx is not None
        assert protocol_arg_idx < input_arg_idx, (
            "-protocol_whitelist must appear before -i"
        )
        assert (protocol_arg_idx + 1) < len(args)

        allowed_protocols = set(args[protocol_arg_idx + 1].split(","))
        assert allowed_protocols == {"file", "http", "https", "tcp", "tls"}

        return mock_proc

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(responses=[], block_until_inject=True),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_process_play_media_url",
            new=async_process_play_media_url,
        ),
        patch("asyncio.create_subprocess_exec", new=create_subprocess_exec),
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device
        assert device is not None

        satellite_entry = next(
            (
                maybe_entry
                for maybe_entry in er.async_entries_for_device(
                    entity_registry, device.device_id
                )
                if maybe_entry.domain == assist_satellite.DOMAIN
            ),
            None,
        )
        assert satellite_entry is not None

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        announce_task = hass.async_create_background_task(
            hass.services.async_call(
                assist_satellite.DOMAIN,
                "announce",
                {
                    "entity_id": satellite_entry.entity_id,
                    "media_id": "test.wav",
                },
                blocking=True,
            ),
            "wyoming_satellite_announce",
        )

        async with asyncio.timeout(1):
            await mock_client.tts_audio_start_event.wait()
            await mock_client.tts_audio_chunk_event.wait()
            await mock_client.tts_audio_stop_event.wait()

            # Stop announcement from blocking
            mock_client.inject_event(Played().event())
            await announce_task

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_tts_timeout(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test entity state goes back to IDLE on a timeout."""
    events = [
        Info(satellite=SATELLITE_INFO.satellite).event(),
        RunPipeline(start_stage=PipelineStage.TTS, end_stage=PipelineStage.TTS).event(),
    ]

    pipeline_kwargs: dict[str, Any] = {}
    pipeline_event_callback: Callable[[assist_pipeline.PipelineEvent], None] | None = (
        None
    )
    run_pipeline_called = asyncio.Event()

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context,
        event_callback,
        stt_metadata,
        stt_stream,
        **kwargs,
    ) -> None:
        nonlocal pipeline_kwargs, pipeline_event_callback
        pipeline_kwargs = kwargs
        pipeline_event_callback = event_callback

        run_pipeline_called.set()

    response_finished = asyncio.Event()

    def tts_response_finished(self):
        response_finished.set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            async_pipeline_from_audio_stream,
        ),
        patch("homeassistant.components.wyoming.assist_satellite._PING_SEND_DELAY", 0),
        patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite.tts_response_finished",
            tts_response_finished,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite._TTS_TIMEOUT_EXTRA",
            0,
        ),
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device
        assert device is not None

        satellite_entry = next(
            (
                maybe_entry
                for maybe_entry in er.async_entries_for_device(
                    entity_registry, device.device_id
                )
                if maybe_entry.domain == assist_satellite.DOMAIN
            ),
            None,
        )
        assert satellite_entry is not None

        async with asyncio.timeout(1):
            await run_pipeline_called.wait()

            # Reset so we can check the pipeline is automatically restarted below
            run_pipeline_called.clear()

        assert pipeline_event_callback is not None
        assert pipeline_kwargs.get("device_id") == device.device_id

        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.TTS_START,
                {
                    "tts_input": "test text to speak",
                    "voice": "test voice",
                },
            )
        )
        mock_tts_result_stream = MockResultStream(hass, "wav", get_test_wav())
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.TTS_END,
                {"tts_output": {"token": mock_tts_result_stream.token}},
            )
        )
        async with asyncio.timeout(1):
            # tts_response_finished should be called on timeout
            await response_finished.wait()

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_satellite_tts_streaming(hass: HomeAssistant) -> None:
    """Test running a streaming TTS pipeline with a satellite."""
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    events = [
        RunPipeline(start_stage=PipelineStage.ASR, end_stage=PipelineStage.TTS).event(),
    ]

    pipeline_kwargs: dict[str, Any] = {}
    pipeline_event_callback: Callable[[assist_pipeline.PipelineEvent], None] | None = (
        None
    )
    run_pipeline_called = asyncio.Event()
    audio_chunk_received = asyncio.Event()

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context,
        event_callback,
        stt_metadata,
        stt_stream,
        **kwargs,
    ) -> None:
        nonlocal pipeline_kwargs, pipeline_event_callback
        pipeline_kwargs = kwargs
        pipeline_event_callback = event_callback

        run_pipeline_called.set()
        async for chunk in stt_stream:
            if chunk:
                audio_chunk_received.set()
                break

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            async_pipeline_from_audio_stream,
        ),
        patch("homeassistant.components.wyoming.assist_satellite._PING_SEND_DELAY", 0),
    ):
        entry = await setup_config_entry(hass)
        device: SatelliteDevice = entry.runtime_data.device
        assert device is not None

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        async with asyncio.timeout(1):
            await run_pipeline_called.wait()

        assert pipeline_event_callback is not None
        assert pipeline_kwargs.get("device_id") == device.device_id

        # Send TTS info early
        mock_tts_result_stream = MockResultStream(hass, "wav", get_test_wav(1000))
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.RUN_START,
                {"tts_output": {"token": mock_tts_result_stream.token}},
            )
        )

        # Speech-to-text started
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.STT_START,
                {"metadata": {"language": "en"}},
            )
        )
        async with asyncio.timeout(1):
            await mock_client.transcribe_event.wait()

        # Push in some audio
        mock_client.inject_event(
            AudioChunk(rate=16000, width=2, channels=1, audio=bytes(1024)).event()
        )

        # User started speaking
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.STT_VAD_START, {"timestamp": 1234}
            )
        )
        async with asyncio.timeout(1):
            await mock_client.voice_started_event.wait()

        # User stopped speaking
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.STT_VAD_END, {"timestamp": 5678}
            )
        )
        async with asyncio.timeout(1):
            await mock_client.voice_stopped_event.wait()

        # Speech-to-text transcription
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.STT_END,
                {"stt_output": {"text": "test transcript"}},
            )
        )
        async with asyncio.timeout(1):
            await mock_client.transcript_event.wait()

        # Intent progress starts TTS streaming early with info received in the
        # run-start event.
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.INTENT_PROGRESS,
                {"tts_start_streaming": True},
            )
        )

        # TTS events are sent now. In practice, these would be streamed as text
        # chunks are generated.
        async with asyncio.timeout(1):
            await mock_client.tts_audio_start_event.wait()
            await mock_client.tts_audio_chunk_event.wait()
            await mock_client.tts_audio_stop_event.wait()

        # Verify audio chunks from test WAV
        assert len(mock_client.tts_audio_chunks) == 2
        chunk_sizes = (2048, 1952)  # 1024 samples per chunk
        for i, audio_chunk in enumerate(mock_client.tts_audio_chunks):
            assert audio_chunk.rate == 22050
            assert audio_chunk.width == 2
            assert audio_chunk.channels == 1
            assert len(audio_chunk.audio) == chunk_sizes[i]

        # Text-to-speech text
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.TTS_START,
                {
                    "tts_input": "test text to speak",
                    "voice": "test voice",
                },
            )
        )

        # synthesize event is sent with complete message for non-streaming clients
        async with asyncio.timeout(1):
            await mock_client.synthesize_event.wait()

        assert mock_client.synthesize is not None
        assert mock_client.synthesize.text == "test text to speak"
        assert mock_client.synthesize.voice is not None
        assert mock_client.synthesize.voice.name == "test voice"

        # Because we started streaming TTS after intent progress, we should not
        # stream it again on tts-end.
        with patch(
            "homeassistant.components.wyoming.assist_satellite.WyomingAssistSatellite._stream_tts"
        ) as mock_stream_tts:
            pipeline_event_callback(
                assist_pipeline.PipelineEvent(
                    assist_pipeline.PipelineEventType.TTS_END,
                    {"tts_output": {"token": mock_tts_result_stream.token}},
                )
            )

            mock_stream_tts.assert_not_called()

        # Pipeline finished
        pipeline_event_callback(
            assist_pipeline.PipelineEvent(assist_pipeline.PipelineEventType.RUN_END)
        )

        # Stop the satellite
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_satellite_pauses_and_disconnects_on_unload(
    hass: HomeAssistant,
) -> None:
    """Test the satellite is paused and disconnected when the entry unloads.

    Without an explicit disconnect the socket is only released on garbage
    collection, which prevents satellites that allow a single connection from
    reconnecting when re-enabled.
    """
    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient([], block_until_inject=True),
        ) as mock_client,
    ):
        entry = await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await mock_client.connect_event.wait()
            await mock_client.run_satellite_event.wait()

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

        async with asyncio.timeout(1):
            await mock_client.disconnect_event.wait()

    # The satellite is paused, and the pause is sent before the disconnect.
    assert mock_client.pause_satellite_event.is_set()
    assert mock_client.paused_before_disconnect
    assert mock_client.is_connected is False


async def test_satellite_audio_without_run_pipeline(hass: HomeAssistant) -> None:
    """Test audio after a wake detection without RunPipeline starts a pipeline.

    Some satellites report a local wake word detection and then start streaming
    audio without sending a RunPipeline event. The audio must not be silently
    dropped.
    """
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    events = [
        # Satellite info (with local wake word) followed by a wake detection,
        # but no RunPipeline event before audio is streamed.
        Info(satellite=SATELLITE_INFO.satellite, wake=WAKE_WORD_INFO.wake).event(),
        Detection(name="Test Model").event(),
    ]

    pipeline_kwargs: dict[str, Any] = {}
    run_pipeline_called = asyncio.Event()
    audio_chunk_received = asyncio.Event()

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context,
        event_callback,
        stt_metadata,
        stt_stream,
        **kwargs,
    ) -> None:
        nonlocal pipeline_kwargs
        pipeline_kwargs = kwargs
        run_pipeline_called.set()
        async for chunk in stt_stream:
            if chunk:
                audio_chunk_received.set()
                break

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            async_pipeline_from_audio_stream,
        ),
        patch("homeassistant.components.wyoming.assist_satellite._PING_SEND_DELAY", 0),
    ):
        entry = await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await run_pipeline_called.wait()
            await audio_chunk_received.wait()

        # Pipeline starts at STT (wake word already detected on the satellite)
        # and is given the resolved wake word phrase.
        assert pipeline_kwargs.get("start_stage") == assist_pipeline.PipelineStage.STT
        assert pipeline_kwargs.get("wake_word_phrase") == "Test Phrase"

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_run_pipeline_replaces_running_pipeline(hass: HomeAssistant) -> None:
    """Test that a pipeline started while another one runs still gets audio.

    The satellite may send RunPipeline while the previous pipeline is still
    running (e.g. the user barges in while the answer is being prepared). The
    old pipeline is cancelled and emits its run-end event late; that must not
    mark the new pipeline as not running, or its audio and AudioStop are dropped.
    """
    assert await async_setup_component(hass, assist_pipeline.DOMAIN, {})

    events = [
        RunPipeline(
            start_stage=PipelineStage.WAKE, end_stage=PipelineStage.TTS
        ).event(),
    ]

    runs: list[dict[str, Any]] = []
    run_started = [asyncio.Event(), asyncio.Event()]

    async def async_pipeline_from_audio_stream(
        hass: HomeAssistant,
        context,
        event_callback,
        stt_metadata,
        stt_stream,
        **kwargs,
    ) -> None:
        run: dict[str, Any] = {"chunks": 0, "ended": asyncio.Event()}
        runs.append(run)
        event_callback(
            assist_pipeline.PipelineEvent(assist_pipeline.PipelineEventType.RUN_START)
        )
        event_callback(
            assist_pipeline.PipelineEvent(
                assist_pipeline.PipelineEventType.WAKE_WORD_START
            )
        )
        run_started[len(runs) - 1].set()
        try:
            async for _chunk in stt_stream:
                run["chunks"] += 1
        finally:
            # Like PipelineRun.end(): run-end comes after an await, also when
            # the run was cancelled
            await asyncio.sleep(0)
            event_callback(
                assist_pipeline.PipelineEvent(assist_pipeline.PipelineEventType.RUN_END)
            )
            run["ended"].set()

    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch(
            "homeassistant.components.wyoming.assist_satellite.AsyncTcpClient",
            SatelliteAsyncTcpClient(events),
        ) as mock_client,
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            async_pipeline_from_audio_stream,
        ),
    ):
        entry = await setup_config_entry(hass)

        async with asyncio.timeout(1):
            await mock_client.run_satellite_event.wait()
            await run_started[0].wait()

        # Satellite starts a new pipeline while the first one is running
        mock_client.inject_event(
            RunPipeline(
                start_stage=PipelineStage.ASR, end_stage=PipelineStage.TTS
            ).event()
        )

        async with asyncio.timeout(1):
            await run_started[1].wait()
            await runs[0]["ended"].wait()

        # The new pipeline keeps receiving microphone audio
        chunks = runs[1]["chunks"]
        for _ in range(20):
            await asyncio.sleep(0)
        assert runs[1]["chunks"] > chunks

        # ... and AudioStop from the satellite still ends it
        mock_client.inject_event(AudioStop().event())
        async with asyncio.timeout(1):
            await runs[1]["ended"].wait()

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
