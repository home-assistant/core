"""Test the pipeline handing a satellite's audio to the Voice app."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.components import assist_pipeline, stt
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_pipeline.const import (
    MS_PER_CHUNK,
    PAUSE_PROMPT_PATH,
    SATELLITE_ABORT,
)
from homeassistant.components.voice_support import AudioRun, AudioRunRequest
from homeassistant.core import Context, HomeAssistant

from .conftest import (
    AUDIO_AGENT_ID,
    MockAudioConversationEntity,
    MockSTTProviderEntity,
    make_10ms_chunk,
)

from tests.components.voice_support.common import (
    Answer,
    FakeWebsocket,
    accepted,
    rejected,
    speech_ended,
    speech_started,
    speech_waiting,
)

WAKE = make_10ms_chunk(b"wake")
WORD = make_10ms_chunk(b"word")
COMMAND = make_10ms_chunk(b"command")
TAIL = make_10ms_chunk(b"tail")

PHRASE = "okay nabu"


class MockClient:
    """Whatever voice_support has behind its one call, as far as the pipeline can tell.

    The run itself is real; only the app's end of it is faked.
    """

    def __init__(
        self,
        answers: list[tuple[int, Answer]] | None = None,
        *,
        phrases: set[str] | None = None,
        websocket: FakeWebsocket | None = None,
    ) -> None:
        """Set up an app with a canned run."""
        self.answers = answers or []
        self.phrases = {PHRASE} if phrases is None else phrases
        self.requests: list[AudioRunRequest] = []
        self.websocket = websocket

    async def async_start_run(
        self, hass: HomeAssistant, request: AudioRunRequest, audio: AsyncIterable[bytes]
    ) -> AudioRun:
        """Open the run."""
        self.requests.append(request)
        if self.websocket is None:
            self.websocket = FakeWebsocket(self.answers)
        return AudioRun(
            hass,
            self.websocket,  # type: ignore[arg-type]
            audio,
            verifies_wake_word=(
                (request.wake_word_audio_ms is not None)
                and (request.wake_word_phrase in self.phrases)
            ),
        )


async def _audio_stream(*chunks: bytes) -> AsyncGenerator[bytes]:
    for chunk in chunks:
        yield chunk


async def _async_run_pipeline(
    hass: HomeAssistant,
    audio_stream: AsyncIterable[bytes],
    wake_word_audio_ms: int | None = MS_PER_CHUNK,
    wake_word_phrase: str | None = PHRASE,
    is_vad_enabled: bool = False,
    client: MockClient | None = None,
    pipeline_id: str | None = None,
    end_stage: assist_pipeline.PipelineStage = assist_pipeline.PipelineStage.STT,
    events: list[PipelineEvent] | None = None,
) -> list[PipelineEvent]:
    """Run a pipeline with ``client`` answering voice_support's one call."""
    if events is None:
        events = []

    async def _start_run(
        hass: HomeAssistant, request: AudioRunRequest, audio: AsyncIterable[bytes]
    ) -> AudioRun | None:
        if client is None:
            return None
        return await client.async_start_run(hass, request, audio)

    with patch(
        "homeassistant.components.voice_support.async_start_run",
        side_effect=_start_run,
    ):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=events.append,
            stt_metadata=stt.SpeechMetadata(
                language="",
                format=stt.AudioFormats.WAV,
                codec=stt.AudioCodecs.PCM,
                bit_rate=stt.AudioBitRates.BITRATE_16,
                sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
                channel=stt.AudioChannels.CHANNEL_MONO,
            ),
            stt_stream=audio_stream,
            wake_word_phrase=wake_word_phrase,
            wake_word_audio_ms=wake_word_audio_ms,
            audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=is_vad_enabled),
            start_stage=assist_pipeline.PipelineStage.STT,
            end_stage=end_stage,
            pipeline_id=pipeline_id,
            tts_audio_output="wav",
        )
    return events


@pytest.mark.usefixtures("init_components")
async def test_accepted_runs_the_pipeline(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test an accepted wake word runs the pipeline as usual."""
    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, COMMAND),
        client=MockClient([(0, accepted(MS_PER_CHUNK))]),
    )

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.WAKE_WORD_END,
        PipelineEventType.STT_START,
        PipelineEventType.STT_END,
        PipelineEventType.RUN_END,
    ]
    # Speech-to-text hears the command and nothing of the wake word
    assert b"".join(mock_stt_provider_entity.received) == COMMAND


@pytest.mark.usefixtures("init_components")
async def test_rejected_ends_the_run(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test a refused wake word ends the run with the provider's reason."""
    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, COMMAND),
        client=MockClient([(0, rejected("last"))]),
    )

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.WAKE_WORD_REJECTED,
        PipelineEventType.RUN_END,
    ]
    assert events[1].data == {
        "wake_word_output": {
            "wake_word_phrase": PHRASE,
            "wake_word_audio_ms": MS_PER_CHUNK,
            "reason": "last",
        }
    }
    assert not mock_stt_provider_entity.received


@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_rejection_leaves_no_cooldown(hass: HomeAssistant) -> None:
    """Test a refused wake word does not make the next one a duplicate.

    Accepting starts the cooldown that rejects the next one, so the app has
    to be asked before anything is accepted.
    """
    first = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, COMMAND),
        client=MockClient([(0, rejected("last"))]),
    )
    assert first[1].type is PipelineEventType.WAKE_WORD_REJECTED

    second = await _async_run_pipeline(hass, _audio_stream(WAKE, COMMAND))
    assert second[1].type is PipelineEventType.WAKE_WORD_END


@pytest.mark.usefixtures("init_components")
async def test_the_provider_moves_the_split(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test speech-to-text starts where the provider found the wake word ending."""
    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, WORD, COMMAND),
        client=MockClient([(0, accepted(2 * MS_PER_CHUNK))]),
    )

    assert events[1].type is PipelineEventType.WAKE_WORD_END
    # The detection said the wake word was one chunk; the provider said two
    assert events[1].data["wake_word_output"]["wake_word_audio_ms"] == (
        2 * MS_PER_CHUNK
    )
    assert b"".join(mock_stt_provider_entity.received) == COMMAND


@pytest.mark.usefixtures("init_components")
async def test_a_verdict_can_wait_for_more_of_the_run(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test an app that answers only after hearing past the detection.

    Audio keeps being fed until the verdict comes, rather than the app
    having to ask for it.
    """
    websocket = FakeWebsocket([(2, accepted(MS_PER_CHUNK))])

    await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, TAIL, COMMAND),
        client=MockClient(websocket=websocket),
    )

    assert bytes(websocket.audio) == WAKE + TAIL + COMMAND
    # Hearing further in does not take that audio from speech-to-text
    assert b"".join(mock_stt_provider_entity.received) == TAIL + COMMAND


@pytest.mark.usefixtures("init_components")
async def test_a_wake_word_it_does_not_know_is_never_delayed(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test the run is still watched, but the detection is not second-guessed."""
    websocket = FakeWebsocket([])

    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, COMMAND),
        client=MockClient(phrases=set(), websocket=websocket),
    )

    assert events[1].type is PipelineEventType.WAKE_WORD_END
    assert b"".join(mock_stt_provider_entity.received) == COMMAND
    assert bytes(websocket.audio) == WAKE + COMMAND


@pytest.mark.usefixtures("init_components")
async def test_a_wake_word_not_in_the_audio_is_never_verified(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test a satellite that only names the wake word is not second-guessed."""
    websocket = FakeWebsocket([(0, rejected("last"))])

    events = await _async_run_pipeline(
        hass,
        _audio_stream(COMMAND),
        wake_word_audio_ms=None,
        is_vad_enabled=True,
        client=MockClient(websocket=websocket),
    )

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.STT_START,
        PipelineEventType.STT_END,
        PipelineEventType.RUN_END,
    ]
    assert b"".join(mock_stt_provider_entity.received) == COMMAND
    assert bytes(websocket.audio) == COMMAND


@pytest.mark.usefixtures("init_components")
async def test_a_provider_that_says_nothing_leaves_the_detection_alone(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test a provider with no verdict in time, while the satellite is still talking."""

    async def _stream() -> AsyncGenerator[bytes]:
        yield WAKE
        # The satellite's stream is waiting for audio when the verdict times out
        await asyncio.sleep(0.01)
        yield COMMAND

    with patch(
        "homeassistant.components.voice_support.client.WAKE_WORD_VERDICT_SECONDS", 0
    ):
        events = await _async_run_pipeline(hass, _stream(), client=MockClient([]))

    assert events[1].type is PipelineEventType.WAKE_WORD_END
    assert events[-1].data == {"wake_word_verification": "timed_out"}
    assert b"".join(mock_stt_provider_entity.received) == COMMAND


@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
@pytest.mark.parametrize(
    ("cancel_message", "outcome"),
    [(SATELLITE_ABORT, "satellite_aborted"), (None, "cancelled")],
)
async def test_cancel_while_waiting_for_verdict(
    hass: HomeAssistant, cancel_message: str | None, outcome: str
) -> None:
    """Keep the reason for an interrupted verification in the run trace."""
    events: list[PipelineEvent] = []
    started = asyncio.Event()

    async def stream() -> AsyncGenerator[bytes]:
        started.set()
        await asyncio.Event().wait()
        yield WAKE

    task = asyncio.create_task(
        _async_run_pipeline(hass, stream(), client=MockClient(), events=events)
    )
    await started.wait()
    task.cancel(cancel_message)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events[-1].type is PipelineEventType.RUN_END
    assert events[-1].data == {"wake_word_verification": outcome}


@pytest.mark.usefixtures("init_components")
async def test_no_provider_is_the_pipeline_as_it_was(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test nothing registered leaves the stream exactly as it was."""
    events = await _async_run_pipeline(hass, _audio_stream(WAKE, COMMAND))

    assert events[1].type is PipelineEventType.WAKE_WORD_END
    assert b"".join(mock_stt_provider_entity.received) == COMMAND


@pytest.mark.usefixtures("init_components")
async def test_the_provider_says_where_the_command_begins_and_ends(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test speech boundaries come back as the events satellites animate on."""
    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, COMMAND, COMMAND, COMMAND, COMMAND, COMMAND),
        is_vad_enabled=True,
        client=MockClient(
            [
                (0, accepted(MS_PER_CHUNK)),
                (2, speech_started(20)),
                (4, speech_ended(40)),
            ]
        ),
    )

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.WAKE_WORD_END,
        PipelineEventType.STT_START,
        PipelineEventType.STT_VAD_START,
        PipelineEventType.STT_VAD_END,
        PipelineEventType.STT_END,
        PipelineEventType.RUN_END,
    ]
    assert events[3].data == {"timestamp": 20}
    assert events[4].data == {"timestamp": 40}
    # Speech-to-text hears up to where the command ended, nothing after
    assert b"".join(mock_stt_provider_entity.received) == COMMAND * 3


PAUSE_ANSWERS: list[tuple[int, Answer]] = [
    (0, accepted(MS_PER_CHUNK)),
    (2, speech_waiting(20)),
    (3, speech_started(30)),
    (5, speech_ended(50)),
]
"""Nobody speaks after the wake word, then somebody does."""


@pytest.mark.usefixtures("init_components")
async def test_a_pause_after_the_wake_word_asks_for_the_command(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test the reply to a pause asks for the command and keeps listening."""
    with patch(
        "homeassistant.components.tts.ResultStream.async_override_result",
        autospec=True,
    ) as override:
        events = await _async_run_pipeline(
            hass,
            _audio_stream(WAKE, *([COMMAND] * 6)),
            is_vad_enabled=True,
            client=MockClient(PAUSE_ANSWERS),
            end_stage=assist_pipeline.PipelineStage.TTS,
        )

    types = [event.type for event in events]
    assert types == [
        PipelineEventType.RUN_START,
        PipelineEventType.WAKE_WORD_END,
        PipelineEventType.STT_START,
        PipelineEventType.STT_VAD_END,
        PipelineEventType.STT_END,
        PipelineEventType.INTENT_START,
        PipelineEventType.INTENT_END,
        PipelineEventType.TTS_START,
        PipelineEventType.TTS_END,
        PipelineEventType.RUN_END,
    ]
    # The satellite stops streaming at the pause
    assert events[3].data == {"timestamp": 20}
    # What the provider would have made of the silence is not waited for
    assert events[4].data == {"stt_output": {"text": ""}}

    intent_output = events[types.index(PipelineEventType.INTENT_END)].data[
        "intent_output"
    ]
    # The satellite listens again once it has asked, as after a question
    assert intent_output["continue_conversation"] is True
    assert intent_output["response"]["speech"] == {}
    # It asks with a sound, the same in every language
    tts_start = events[types.index(PipelineEventType.TTS_START)].data
    assert tts_start["tts_input"] == ""
    assert tts_start["acknowledge_override"] is True
    override.assert_called_once()
    assert override.call_args.args[1] == PAUSE_PROMPT_PATH
    assert PAUSE_PROMPT_PATH.is_file()


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    "reads_audio",
    [
        # Still connecting when the app says nobody has spoken
        pytest.param(False, id="not_reading_yet"),
        # Still transcribing once the audio ends at the pause
        pytest.param(True, id="pending_after_the_audio"),
    ],
)
async def test_a_pause_does_not_wait_for_the_provider(
    hass: HomeAssistant,
    mock_stt_provider_entity: MockSTTProviderEntity,
    reads_audio: bool,
) -> None:
    """Test the run asks as soon as the app says so, and stops the provider."""
    websocket = FakeWebsocket([(0, accepted(MS_PER_CHUNK))])
    called = asyncio.Event()
    reading = asyncio.Event()
    received: list[bytes] = []
    cancelled = False

    async def async_process_audio_stream(
        metadata: stt.SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> stt.SpeechResult:
        nonlocal cancelled
        called.set()
        try:
            if reads_audio:
                async for chunk in stream:
                    received.append(chunk)
                    reading.set()
            # Never released
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled = True
            raise
        raise AssertionError("never transcribes")

    events: list[PipelineEvent] = []
    with (
        patch.object(
            mock_stt_provider_entity,
            "async_process_audio_stream",
            side_effect=async_process_audio_stream,
        ),
        patch(
            "homeassistant.components.tts.ResultStream.async_override_result",
            autospec=True,
        ) as override,
    ):
        run = hass.async_create_task(
            _async_run_pipeline(
                hass,
                _audio_stream(WAKE, *([COMMAND] * 6)),
                is_vad_enabled=True,
                client=MockClient(websocket=websocket),
                end_stage=assist_pipeline.PipelineStage.TTS,
                events=events,
            )
        )
        await called.wait()
        if reads_audio:
            # Until the pause, the provider gets the audio as it comes
            await reading.wait()
        websocket.queue_answer(speech_waiting(20))
        async with asyncio.timeout(1):
            await run

    assert cancelled
    if not reads_audio:
        assert not received
    types = [event.type for event in events]
    vad_end = events[types.index(PipelineEventType.STT_VAD_END)]
    assert vad_end.data == {"timestamp": 20}
    intent_output = events[types.index(PipelineEventType.INTENT_END)].data[
        "intent_output"
    ]
    assert intent_output["continue_conversation"] is True
    assert PipelineEventType.TTS_END in types
    override.assert_called_once()


@pytest.mark.usefixtures("init_components")
async def test_a_run_cancelled_while_the_provider_stops_does_not_ask(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test a run cancelled after the pause, while the provider stops, stays cancelled."""
    stopping = asyncio.Event()
    stopped = asyncio.Event()

    async def async_process_audio_stream(
        metadata: stt.SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> stt.SpeechResult:
        async for _chunk in stream:
            pass
        try:
            # Still transcribing at the pause
            await asyncio.Event().wait()
        finally:
            # and slow to stop
            stopping.set()
            await stopped.wait()
        raise AssertionError("never transcribes")

    events: list[PipelineEvent] = []
    with patch.object(
        mock_stt_provider_entity,
        "async_process_audio_stream",
        side_effect=async_process_audio_stream,
    ):
        run = hass.async_create_task(
            _async_run_pipeline(
                hass,
                _audio_stream(WAKE, *([COMMAND] * 6)),
                is_vad_enabled=True,
                client=MockClient(PAUSE_ANSWERS),
                end_stage=assist_pipeline.PipelineStage.TTS,
                events=events,
            )
        )
        await stopping.wait()
        run.cancel()
        stopped.set()
        with pytest.raises(asyncio.CancelledError):
            await run

    assert PipelineEventType.INTENT_END not in [event.type for event in events]


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    "end_stage",
    # No text-to-speech to send the sound with
    [assist_pipeline.PipelineStage.STT, assist_pipeline.PipelineStage.INTENT],
)
async def test_a_run_that_cannot_ask_listens_through_the_pause(
    hass: HomeAssistant,
    mock_stt_provider_entity: MockSTTProviderEntity,
    end_stage: assist_pipeline.PipelineStage,
) -> None:
    """Test a run that cannot ask for the command waits for it."""
    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, *([COMMAND] * 6)),
        is_vad_enabled=True,
        client=MockClient(PAUSE_ANSWERS),
        end_stage=end_stage,
    )

    types = [event.type for event in events]
    # The command is heard to its end
    vad_start = events[types.index(PipelineEventType.STT_VAD_START)]
    vad_end = events[types.index(PipelineEventType.STT_VAD_END)]
    assert vad_start.data == {"timestamp": 30}
    assert vad_end.data == {"timestamp": 50}
    stt_end = events[types.index(PipelineEventType.STT_END)]
    assert stt_end.data["stt_output"]["text"] == "test transcript"


@pytest.mark.usefixtures("init_components")
async def test_a_pause_after_the_command_began_does_not_ask(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test the command is not asked for once it has begun."""
    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, *([COMMAND] * 6)),
        is_vad_enabled=True,
        client=MockClient(
            [
                (0, accepted(MS_PER_CHUNK)),
                (2, speech_started(20)),
                (3, speech_waiting(30)),
                (5, speech_ended(50)),
            ]
        ),
        end_stage=assist_pipeline.PipelineStage.TTS,
    )

    types = [event.type for event in events]
    # The command is heard to its end
    vad_end = events[types.index(PipelineEventType.STT_VAD_END)]
    assert vad_end.data == {"timestamp": 50}
    stt_end = events[types.index(PipelineEventType.STT_END)]
    assert stt_end.data["stt_output"]["text"] == "test transcript"
    # and answered, not asked for
    assert types.count(PipelineEventType.TTS_START) == 1
    assert events[types.index(PipelineEventType.TTS_START)].data["tts_input"]


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("answers", "code"),
    [
        # Nobody answered: nothing was said, whatever the provider made of it
        ([(4, speech_ended(40))], "stt-no-text-recognized"),
        # The run had not caught up when the audio ended
        ([], "stt-no-text-recognized"),
        # Somebody spoke, and the provider failed on it
        ([(1, speech_started(10)), (4, speech_ended(40))], "stt-stream-failed"),
    ],
)
async def test_a_failed_transcript_of_a_run_nobody_spoke_in(
    hass: HomeAssistant,
    mock_stt_provider_entity: MockSTTProviderEntity,
    answers: list[tuple[int, Answer]],
    code: str,
) -> None:
    """Test a provider failing on a run without speech says nothing was said."""
    mock_stt_provider_entity.fail_process_audio = True
    events = await _async_run_pipeline(
        hass,
        _audio_stream(*([COMMAND] * 6)),
        # As after a question: no wake word
        wake_word_audio_ms=None,
        wake_word_phrase=None,
        is_vad_enabled=True,
        client=MockClient(answers),
    )

    errors = [event for event in events if event.type == PipelineEventType.ERROR]
    assert len(errors) == 1
    assert errors[0].data["code"] == code


@pytest.mark.usefixtures("init_components")
async def test_a_provider_that_fails_before_the_command_ends_failed(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test a provider that gives up before the command ends is not taken as silence.

    One that cannot be reached fails at once, before anybody could have spoken.
    """
    with patch.object(
        mock_stt_provider_entity,
        "internal_async_process_audio_stream",
        AsyncMock(return_value=stt.SpeechResult(None, stt.SpeechResultState.ERROR)),
    ):
        events = await _async_run_pipeline(
            hass,
            _audio_stream(*([COMMAND] * 6)),
            wake_word_audio_ms=None,
            wake_word_phrase=None,
            is_vad_enabled=True,
            client=MockClient([(4, speech_ended(40))]),
        )

    errors = [event for event in events if event.type == PipelineEventType.ERROR]
    assert len(errors) == 1
    assert errors[0].data["code"] == "stt-stream-failed"


@pytest.mark.usefixtures("init_components")
async def test_a_provider_that_never_ends_the_command(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test the command is cut off when the app never says where it ends."""
    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.RUN_COMMAND_TIMEOUT_MS",
        3 * MS_PER_CHUNK,
    ):
        events = await _async_run_pipeline(
            hass,
            _audio_stream(WAKE, COMMAND, COMMAND, COMMAND, COMMAND, COMMAND),
            is_vad_enabled=True,
            client=MockClient([(0, accepted(MS_PER_CHUNK)), (2, speech_started(20))]),
        )

    vad_ends = [
        event.data for event in events if event.type is PipelineEventType.STT_VAD_END
    ]
    assert vad_ends == [{"timestamp": 4 * MS_PER_CHUNK}]
    assert b"".join(mock_stt_provider_entity.received) == COMMAND * 3


@pytest.mark.usefixtures("init_components")
async def test_run_closed_before_transcription_uses_local_vad(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test local VAD handles the recording despite a stale pause from the app."""
    websocket = FakeWebsocket()

    async def answer_after_audio_end() -> None:
        while not websocket.audio_ended:
            await asyncio.sleep(0)
        websocket.queue_answer(accepted(MS_PER_CHUNK))
        websocket.queue_answer(speech_waiting(20))
        websocket.go_away()

    hass.async_create_task(answer_after_audio_end())
    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.VoiceCommandSegmenter.process",
        side_effect=[True, False],
    ):
        events = await _async_run_pipeline(
            hass,
            _audio_stream(WAKE, COMMAND, TAIL),
            is_vad_enabled=True,
            client=MockClient(websocket=websocket),
            end_stage=assist_pipeline.PipelineStage.TTS,
        )

    assert b"".join(mock_stt_provider_entity.received) == COMMAND
    assert [
        event.data for event in events if event.type is PipelineEventType.STT_VAD_END
    ] == [{"timestamp": 20}]


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("answers", "final_answers", "expected", "vad_ends"),
    [
        pytest.param([], [None], WORD + COMMAND + TAIL, [20], id="audio_end"),
        pytest.param(
            [], [speech_ended(20), None], WORD + COMMAND, [20], id="speech_end"
        ),
        pytest.param([(3, None)], [], b"", [0], id="disconnect"),
    ],
)
async def test_provider_reads_after_the_audio_ends(
    hass: HomeAssistant,
    mock_stt_provider_entity: MockSTTProviderEntity,
    answers: list[tuple[int, Answer]],
    final_answers: list[Answer],
    expected: bytes,
    vad_ends: list[int],
) -> None:
    """Test a delayed provider reads queued audio unless the app disconnected."""
    websocket = FakeWebsocket(answers)
    source_finished = asyncio.Event()
    process = mock_stt_provider_entity.async_process_audio_stream

    async def source() -> AsyncGenerator[bytes]:
        yield WORD
        yield COMMAND
        yield TAIL
        source_finished.set()

    async def delayed_process(
        metadata: stt.SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> stt.SpeechResult:
        await source_finished.wait()
        for answer in final_answers:
            websocket.queue_answer(answer)
        # Let the run read the app's final answers before the first audio read.
        await asyncio.sleep(0)
        return await process(metadata, stream)

    with patch.object(
        mock_stt_provider_entity, "async_process_audio_stream", delayed_process
    ):
        events = await _async_run_pipeline(
            hass,
            source(),
            wake_word_audio_ms=None,
            wake_word_phrase=None,
            is_vad_enabled=True,
            client=MockClient(websocket=websocket),
        )

    assert b"".join(mock_stt_provider_entity.received) == expected
    assert [
        event.data["timestamp"]
        for event in events
        if event.type is PipelineEventType.STT_VAD_END
    ] == vad_ends


@pytest.mark.usefixtures("init_components")
async def test_a_provider_that_goes_away_ends_the_command_there(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test the command ends where the app stopped watching the run.

    One command cut short, once, rather than a segmenter that heard none
    of it taking over mid-command.
    """
    websocket = FakeWebsocket([(0, accepted(MS_PER_CHUNK))])

    async def _stream() -> AsyncGenerator[bytes]:
        yield WAKE
        for _ in range(3):
            yield COMMAND
        websocket.go_away()
        for _ in range(3):
            yield TAIL

    events = await _async_run_pipeline(
        hass, _stream(), is_vad_enabled=True, client=MockClient(websocket=websocket)
    )

    vad_ends = [
        event.data for event in events if event.type is PipelineEventType.STT_VAD_END
    ]
    # Counted from the start of the run, the wake word chunk included
    assert vad_ends == [{"timestamp": 4 * MS_PER_CHUNK}]
    assert b"".join(mock_stt_provider_entity.received) == COMMAND * 3


@pytest.mark.parametrize(
    "answers",
    [
        pytest.param(
            [
                (0, accepted(MS_PER_CHUNK)),
                (0, speech_started(20)),
                (0, speech_ended(40)),
                (0, None),
            ],
            id="before_the_command",
        ),
        pytest.param(
            [
                (0, accepted(MS_PER_CHUNK)),
                (2, speech_started(20)),
                (3, speech_ended(40)),
                (3, None),
            ],
            id="mid_command",
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_a_provider_that_finishes_keeps_its_boundary(
    hass: HomeAssistant,
    mock_stt_provider_entity: MockSTTProviderEntity,
    answers: list[tuple[int, Answer]],
) -> None:
    """Test an app that is done once it said where the command ends.

    Speech-to-text hears everything up to there, whether the app went
    before the command reached speech-to-text or while it was being heard.
    """
    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, COMMAND, COMMAND, COMMAND, COMMAND, COMMAND),
        is_vad_enabled=True,
        client=MockClient(answers),
    )

    vad_ends = [
        event.data for event in events if event.type is PipelineEventType.STT_VAD_END
    ]
    assert vad_ends == [{"timestamp": 40}]
    assert b"".join(mock_stt_provider_entity.received) == COMMAND * 3


@pytest.mark.usefixtures("init_components")
async def test_a_boundary_at_the_end_of_the_audio(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test the end of the command is still reported when no audio follows it."""
    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, COMMAND, COMMAND, COMMAND),
        is_vad_enabled=True,
        client=MockClient(
            [
                (0, accepted(MS_PER_CHUNK)),
                (2, speech_started(20)),
                (4, speech_ended(40)),
            ]
        ),
    )

    vad_ends = [
        event.data for event in events if event.type is PipelineEventType.STT_VAD_END
    ]
    assert vad_ends == [{"timestamp": 40}]
    assert b"".join(mock_stt_provider_entity.received) == COMMAND * 3


@pytest.mark.usefixtures("init_components")
async def test_delayed_boundary_without_more_audio(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test an app boundary ends STT while the source waits for more audio."""
    websocket = FakeWebsocket([(0, accepted(MS_PER_CHUNK))])

    async def audio_stream() -> AsyncGenerator[bytes]:
        yield WAKE
        yield COMMAND
        yield COMMAND
        await asyncio.Event().wait()

    async def send_boundary() -> None:
        while len(mock_stt_provider_entity.received) < 2:
            await asyncio.sleep(0)
        websocket.queue_answer(speech_ended(30))

    hass.async_create_task(send_boundary())
    async with asyncio.timeout(1):
        events = await _async_run_pipeline(
            hass,
            audio_stream(),
            is_vad_enabled=True,
            client=MockClient(websocket=websocket),
        )

    assert b"".join(mock_stt_provider_entity.received) == COMMAND * 2
    assert [
        event.data for event in events if event.type is PipelineEventType.STT_VAD_END
    ] == [{"timestamp": 30}]


@pytest.mark.usefixtures("init_components")
async def test_delayed_boundary_after_audio_end(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test the final app response reaches STT after the source ends."""
    websocket = FakeWebsocket([(0, accepted(MS_PER_CHUNK))])

    async def send_boundary() -> None:
        while not websocket.audio_ended:
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        websocket.queue_answer(speech_ended(40))
        websocket.go_away()

    hass.async_create_task(send_boundary())
    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, COMMAND, COMMAND, COMMAND),
        is_vad_enabled=True,
        client=MockClient(websocket=websocket),
    )

    assert b"".join(mock_stt_provider_entity.received) == COMMAND * 3
    assert [
        event.data for event in events if event.type is PipelineEventType.STT_VAD_END
    ] == [{"timestamp": 40}]


@pytest.mark.usefixtures("init_audio_agent")
async def test_an_agent_that_hears_the_user_ends_the_command(
    hass: HomeAssistant, mock_audio_agent: MockAudioConversationEntity
) -> None:
    """Test the app only verifies the wake word for an agent that hears the user."""
    client = MockClient([(0, accepted(MS_PER_CHUNK))])
    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, *[COMMAND] * 5),
        is_vad_enabled=True,
        client=client,
        pipeline_id=AUDIO_AGENT_ID,
        end_stage=assist_pipeline.PipelineStage.TTS,
    )

    assert client.requests[0].silence_seconds is None
    assert [
        event.type
        for event in events
        if event.type
        in (PipelineEventType.STT_VAD_START, PipelineEventType.STT_VAD_END)
    ] == [PipelineEventType.STT_VAD_END]
    # The agent hears all of the command, without the wake word
    assert b"".join(mock_audio_agent.received_audio) == COMMAND * 5
    assert client.websocket is not None
    assert client.websocket.closed


@pytest.mark.usefixtures("init_components")
async def test_rejection_does_not_wait_for_wake_word_audio(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test a refused wake word ends the run even if the audio stops early.

    The satellite said the wake word was two chunks but sent only one before
    going quiet; nothing should wait for the second.
    """
    stalled = asyncio.Event()

    async def _stalling_stream() -> AsyncGenerator[bytes]:
        yield WAKE
        await stalled.wait()

    async with asyncio.timeout(5):
        events = await _async_run_pipeline(
            hass,
            _stalling_stream(),
            wake_word_audio_ms=2 * MS_PER_CHUNK,
            client=MockClient([(1, rejected("last"))]),
        )

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.WAKE_WORD_REJECTED,
        PipelineEventType.RUN_END,
    ]
    assert not mock_stt_provider_entity.received
