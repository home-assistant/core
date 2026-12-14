"""Tests for the Google Assistant SDK conversation platform."""

import asyncio
from collections.abc import AsyncGenerator, Callable, Generator
import http
import struct
import time
from typing import Any
from unittest.mock import MagicMock, Mock, patch

from freezegun import freeze_time
from gassist_text import (
    AssistEvent,
    AudioOutEncoding,
    AudioOutEvent,
    DialogStateEvent,
    EndOfUtteranceEvent,
    MicrophoneMode,
    TranscriptEvent,
)
from grpc import RpcError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import assist_pipeline, conversation, stt, tts
from homeassistant.components.assist_pipeline import (
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
    async_get_pipeline,
)
from homeassistant.components.assist_pipeline.run import PipelineInput, PipelineRun  # pylint: disable=home-assistant-component-root-import
from homeassistant.components.conversation import AssistantContent, UserContent
from homeassistant.components.google_assistant_sdk.const import SUPPORTED_LANGUAGE_CODES
from homeassistant.components.google_assistant_sdk.conversation import (
    EMPTY_RESPONSE_TEXT,
    OUTPUT_AUDIO_FORMAT,
    UNLOAD_CLOSE_TIMEOUT,
)
from homeassistant.components.tts import PcmFormat
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import chat_session, intent
from homeassistant.setup import async_setup_component

from .conftest import ACCESS_TOKEN, ComponentSetup, MockAssistantClient

from tests.components.conversation import (
    MockChatLog,
    mock_chat_log,  # noqa: F401
)

AGENT_ID = "conversation.mock_title"
CONVERSATION_ID = "mock-conversation-id"
INPUT_FORMAT = PcmFormat(sample_rate=16000, sample_width=2, channels=1)


@pytest.fixture(autouse=True)
def freeze_the_time() -> Generator[None]:
    """Freeze the time for deterministic chat log snapshots."""
    with freeze_time("2024-05-24 12:00:00", tz_offset=0):
        yield


class MockAudioInput:
    """Spoken audio input that stops once the agent ends input."""

    def __init__(self, pcm_format: PcmFormat = INPUT_FORMAT) -> None:
        """Initialize the mock audio input."""
        self.pcm_format = pcm_format
        self.input_ended = asyncio.Event()
        self.async_end_input = Mock(side_effect=self.input_ended.set)

    async def _async_stream(self) -> AsyncGenerator[bytes]:
        """Yield 30 ms of audio in 10 ms chunks, then wait for input end."""
        for value in range(1, 4):
            yield bytes([value]) * 320
        await self.input_ended.wait()

    def as_input(self) -> conversation.ConversationAudioInput:
        """Return a ConversationAudioInput instance."""
        return conversation.ConversationAudioInput(
            pcm_format=self.pcm_format,
            stream=self._async_stream(),
            async_end_input=self.async_end_input,
        )


async def _async_read_response_audio(audio_output: Mock) -> list[bytes]:
    """Read all raw PCM chunks delivered to a mocked ConversationAudioOutput."""
    pcm_format, stream = audio_output.async_set_response_audio_stream.call_args.args
    assert pcm_format == OUTPUT_AUDIO_FORMAT
    return [chunk async for chunk in stream]


def _chat_messages(
    chat_log: MockChatLog,
) -> list[tuple[str, str | None]]:
    """Return (role, content) pairs for user and assistant entries in the log."""
    return [
        (content.role, content.content)
        for content in chat_log.content[1:]
        if isinstance(content, (UserContent, AssistantContent))
    ]


async def test_agent_info(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
) -> None:
    """Test the conversation entity advertises audio input and output."""
    await setup_integration()

    agent_info = conversation.async_get_agent_info(hass, AGENT_ID)
    assert agent_info is not None
    assert agent_info.supports_audio_input
    assert agent_info.supports_audio_output

    agent = conversation.async_get_agent(hass, AGENT_ID)
    assert agent is not None
    assert agent.supported_languages == SUPPORTED_LANGUAGE_CODES


async def test_voice_to_voice_turn(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
    snapshot: SnapshotAssertion,
) -> None:
    """Test a spoken turn with streaming PCM response audio."""
    await setup_integration()

    chunk1 = b"\x01\x02" * 160
    chunk2 = b"\x03\x04" * 160
    mock_assistant.steps.append(
        [
            TranscriptEvent(text="what time", is_final=False),
            EndOfUtteranceEvent(),
            TranscriptEvent(text="what time is it", is_final=True),
            AudioOutEvent(audio=b""),
            AudioOutEvent(audio=chunk1),
            AudioOutEvent(audio=chunk2),
            DialogStateEvent(
                text="It is 12:00 PM.",
                conversation_state=b"state-1",
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            ),
        ]
    )
    audio_input = MockAudioInput()
    audio_output = Mock()

    result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
        audio=audio_input.as_input(),
        audio_output=audio_output,
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "It is 12:00 PM."
    assert result.continue_conversation is False
    audio_input.async_end_input.assert_called_once()
    audio_output.async_set_response_audio_stream.assert_called_once()
    assert await _async_read_response_audio(audio_output) == [chunk1, chunk2]

    call_kwargs = mock_assistant_clients[0].calls[0]
    assert call_kwargs["language_code"] == "en-US"
    assert call_kwargs["text_query"] is None
    assert call_kwargs["audio_in"] is not None
    assert call_kwargs["audio_in_sample_rate"] == 16000
    assert call_kwargs["conversation_state"] is None
    assert call_kwargs["audio_out_encoding"] is AudioOutEncoding.LINEAR16
    assert call_kwargs["audio_out_sample_rate"] == 16000
    assert mock_assistant_clients[0].received_audio == [
        [bytes([1]) * 320, bytes([2]) * 320, bytes([3]) * 320]
    ]
    assert mock_assistant_clients[0].audio_ended_cleanly == [True]

    assert mock_chat_log.content[1:] == snapshot


@pytest.mark.parametrize(
    "transcript_events",
    [
        pytest.param(
            [
                TranscriptEvent(text="turn on", is_final=False),
                TranscriptEvent(text="turn on the lights", is_final=False),
            ],
            id="interim_only",
        ),
        pytest.param(
            [
                TranscriptEvent(text="turn on the lights", is_final=False),
                TranscriptEvent(text="   ", is_final=True),
            ],
            id="whitespace_final_after_interim",
        ),
    ],
)
async def test_voice_turn_interim_transcript_only(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_assistant: MagicMock,
    transcript_events: list[AssistEvent],
) -> None:
    """Test fallback to the latest non-empty interim transcript."""
    await setup_integration()

    mock_assistant.steps.append(
        [
            *transcript_events,
            EndOfUtteranceEvent(),
            DialogStateEvent(
                text="Turning on the lights.",
                conversation_state=None,
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            ),
        ]
    )
    audio_input = MockAudioInput()

    result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
        audio=audio_input.as_input(),
    )

    assert result.response.speech["plain"]["speech"] == "Turning on the lights."
    assert _chat_messages(mock_chat_log) == [
        ("user", "turn on the lights"),
        ("assistant", "Turning on the lights."),
    ]


async def test_voice_turn_audio_ends_input_without_eou(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_assistant: MagicMock,
) -> None:
    """Test first response audio ends input and late transcript stays ordered."""
    await setup_integration()

    mock_assistant.steps.append(
        [
            AudioOutEvent(audio=b"pcm-1"),
            TranscriptEvent(text="what is the weather", is_final=True),
            DialogStateEvent(
                text="It is sunny.",
                conversation_state=None,
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            ),
        ]
    )
    audio_input = MockAudioInput()
    audio_output = Mock()

    await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
        audio=audio_input.as_input(),
        audio_output=audio_output,
    )

    audio_input.async_end_input.assert_called_once()
    assert await _async_read_response_audio(audio_output) == [b"pcm-1"]
    assert _chat_messages(mock_chat_log) == [
        ("user", "what is the weather"),
        ("assistant", "It is sunny."),
    ]


async def test_voice_to_text_turn(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test a spoken turn without response audio requested."""
    await setup_integration()

    mock_assistant.steps.append(
        [
            EndOfUtteranceEvent(),
            TranscriptEvent(text="what is 2 plus 2", is_final=True),
            DialogStateEvent(
                text="4",
                conversation_state=b"state-1",
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            ),
        ]
    )
    audio_input = MockAudioInput()

    result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
        audio=audio_input.as_input(),
    )

    assert result.response.speech["plain"]["speech"] == "4"
    assert mock_assistant_clients[0].calls[0]["audio_out_encoding"] is None
    assert _chat_messages(mock_chat_log) == [
        ("user", "what is 2 plus 2"),
        ("assistant", "4"),
    ]


async def test_text_to_voice_turn(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test a text query with streamed PCM audio output."""
    await setup_integration()

    mock_assistant.steps.append(
        [
            AudioOutEvent(audio=b"audio1"),
            AudioOutEvent(audio=b"audio2"),
            DialogStateEvent(
                text="Why did the chicken cross the road?",
                conversation_state=b"state-1",
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            ),
        ]
    )
    audio_output = Mock()

    result = await conversation.async_converse(
        hass,
        "tell me a joke",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
        audio_output=audio_output,
    )

    assert (
        result.response.speech["plain"]["speech"]
        == "Why did the chicken cross the road?"
    )
    assert await _async_read_response_audio(audio_output) == [b"audio1", b"audio2"]
    call_kwargs = mock_assistant_clients[0].calls[0]
    assert call_kwargs["text_query"] == "tell me a joke"
    assert call_kwargs["audio_in"] is None
    assert call_kwargs["audio_out_encoding"] is AudioOutEncoding.LINEAR16
    assert call_kwargs["audio_out_sample_rate"] == 16000
    assert _chat_messages(mock_chat_log) == [
        ("user", "tell me a joke"),
        ("assistant", "Why did the chicken cross the road?"),
    ]


async def test_text_to_text_turn(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
    snapshot: SnapshotAssertion,
) -> None:
    """Test a plain text turn with no audio input or output."""
    await setup_integration()

    mock_assistant.steps.append(
        [
            DialogStateEvent(
                text="Hello!",
                conversation_state=b"state-1",
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            )
        ]
    )

    result = await conversation.async_converse(
        hass,
        "hello",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
    )

    assert result.response.speech["plain"]["speech"] == "Hello!"
    assert mock_assistant_clients[0].calls[0]["audio_out_encoding"] is None
    assert mock_chat_log.content[1:] == snapshot


async def test_multi_turn_conversation_state_and_follow_on(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test conversation_state propagation, preservation, isolation, and DIALOG_FOLLOW_ON."""
    await setup_integration()

    mock_assistant.steps.extend(
        [
            [
                EndOfUtteranceEvent(),
                TranscriptEvent(text="add to my shopping list", is_final=True),
                DialogStateEvent(
                    text="What do you want to add?",
                    conversation_state=b"state-1",
                    microphone_mode=MicrophoneMode.DIALOG_FOLLOW_ON,
                ),
            ],
            [
                DialogStateEvent(
                    text="Added milk.",
                    conversation_state=b"state-2",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
            [
                DialogStateEvent(
                    text="Done.",
                    conversation_state=None,
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
            [
                DialogStateEvent(
                    text="Still in conversation.",
                    conversation_state=b"state-4",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
            [
                DialogStateEvent(
                    text="Other conversation.",
                    conversation_state=b"other-state",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
        ]
    )

    audio_input = MockAudioInput()
    result1 = await conversation.async_converse(
        hass,
        "",
        None,
        Context(),
        "en-US",
        AGENT_ID,
        audio=audio_input.as_input(),
    )
    assert result1.continue_conversation is True
    assert result1.conversation_id is not None
    audio_input.async_end_input.assert_called()

    result2 = await conversation.async_converse(
        hass, "milk", result1.conversation_id, Context(), "en-US", AGENT_ID
    )
    assert result2.continue_conversation is False

    await conversation.async_converse(
        hass, "thanks", result1.conversation_id, Context(), "en-US", AGENT_ID
    )
    await conversation.async_converse(
        hass, "hello again", result1.conversation_id, Context(), "en-US", AGENT_ID
    )
    await conversation.async_converse(
        hass, "separate chat", None, Context(), "en-US", AGENT_ID
    )

    assert [c["conversation_state"] for c in mock_assistant_clients[0].calls] == [
        None,
        b"state-1",
        b"state-2",
        b"state-2",
        None,
    ]


async def test_mixed_agent_chat_log_preserves_conversation_state(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test foreign native data from another agent in the same chat log is ignored."""
    await setup_integration()

    mock_assistant.steps.extend(
        [
            [
                DialogStateEvent(
                    text="What would you like to add?",
                    conversation_state=b"google-state-1",
                    microphone_mode=MicrophoneMode.DIALOG_FOLLOW_ON,
                )
            ],
            [
                DialogStateEvent(
                    text="Added milk.",
                    conversation_state=b"google-state-2",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
        ]
    )

    await conversation.async_converse(
        hass, "add to list", CONVERSATION_ID, Context(), "en-US", AGENT_ID
    )
    mock_chat_log.async_add_user_content(UserContent(content="turn on lamp"))
    mock_chat_log.async_add_assistant_content_without_tools(
        AssistantContent(
            agent_id="conversation.other_agent",
            content="Turned on lamp.",
            native={"foreign": "state"},
        )
    )

    result = await conversation.async_converse(
        hass, "milk", CONVERSATION_ID, Context(), "en-US", AGENT_ID
    )

    assert result.response.speech["plain"]["speech"] == "Added milk."
    assert mock_assistant_clients[0].calls[1]["conversation_state"] == b"google-state-1"


@pytest.mark.parametrize(
    "events",
    [
        pytest.param(
            [
                EndOfUtteranceEvent(),
                DialogStateEvent(
                    text="",
                    conversation_state=b"empty",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                ),
            ],
            id="no_transcript",
        ),
        pytest.param(
            [
                EndOfUtteranceEvent(),
                TranscriptEvent(text="   ", is_final=True),
                DialogStateEvent(
                    text="",
                    conversation_state=b"empty",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                ),
            ],
            id="whitespace_transcript",
        ),
    ],
)
async def test_voice_no_speech_recognized(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_assistant: MagicMock,
    events: list[AssistEvent],
) -> None:
    """Test silent audio returns an empty response without adding a user transcript."""
    await setup_integration()

    mock_assistant.steps.append(events)
    audio_input = MockAudioInput()
    audio_output = Mock()

    result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
        audio=audio_input.as_input(),
        audio_output=audio_output,
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert not result.response.speech
    assert result.continue_conversation is False
    audio_input.async_end_input.assert_called_once()
    audio_output.async_set_response_audio_stream.assert_not_called()
    assert not any(c.role == "user" for c in mock_chat_log.content)


@pytest.mark.parametrize(
    ("silent_events", "expected_next_state", "expected_silent_messages"),
    [
        pytest.param(
            [
                EndOfUtteranceEvent(),
                DialogStateEvent(
                    text="",
                    conversation_state=b"reset-state",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                ),
            ],
            b"reset-state",
            [
                ("user", "add to list"),
                ("assistant", "What do you want to add?"),
                ("assistant", ""),
            ],
            id="updated_state",
        ),
        pytest.param(
            [EndOfUtteranceEvent()],
            b"state-1",
            [
                ("user", "add to list"),
                ("assistant", "What do you want to add?"),
            ],
            id="preserved_state",
        ),
    ],
)
async def test_voice_no_speech_in_follow_up(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
    silent_events: list[AssistEvent],
    expected_next_state: bytes | None,
    expected_silent_messages: list[tuple[str, str | None]],
) -> None:
    """Test silent follow-up preserves prior state or persists empty-string state update."""
    await setup_integration()

    mock_assistant.steps.extend(
        [
            [
                DialogStateEvent(
                    text="What do you want to add?",
                    conversation_state=b"state-1",
                    microphone_mode=MicrophoneMode.DIALOG_FOLLOW_ON,
                )
            ],
            silent_events,
            [
                DialogStateEvent(
                    text="Fresh reply.",
                    conversation_state=b"state-3",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
        ]
    )

    await conversation.async_converse(
        hass, "add to list", CONVERSATION_ID, Context(), "en-US", AGENT_ID
    )

    silent_result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
        audio=MockAudioInput().as_input(),
        audio_output=Mock(),
    )

    assert silent_result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert not silent_result.response.speech
    assert _chat_messages(mock_chat_log) == expected_silent_messages

    await conversation.async_converse(
        hass, "hello", CONVERSATION_ID, Context(), "en-US", AGENT_ID
    )
    assert [c["conversation_state"] for c in mock_assistant_clients[0].calls] == [
        None,
        b"state-1",
        expected_next_state,
    ]


@pytest.mark.parametrize(
    ("audio_output_factory", "events", "expected_speech"),
    [
        pytest.param(
            Mock,
            [
                AudioOutEvent(audio=b"\x01\x02" * 160),
                DialogStateEvent(
                    text="",
                    conversation_state=b"s1",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                ),
            ],
            EMPTY_RESPONSE_TEXT,
            id="audio_output_with_streamed_audio",
        ),
        pytest.param(
            Mock,
            [
                DialogStateEvent(
                    text="",
                    conversation_state=b"s1",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                ),
            ],
            "",
            id="audio_output_without_audio",
        ),
        pytest.param(
            lambda: None,
            [
                DialogStateEvent(
                    text="",
                    conversation_state=b"s1",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                ),
            ],
            EMPTY_RESPONSE_TEXT,
            id="text_only",
        ),
    ],
)
async def test_empty_display_text(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    audio_output_factory: Callable[[], Mock | None],
    events: list[AssistEvent],
    expected_speech: str,
) -> None:
    """Test fallback text handling when Google returns empty display text."""
    await setup_integration()

    mock_assistant.steps.append(events)

    result = await conversation.async_converse(
        hass,
        "turn off the light",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
        audio_output=audio_output_factory(),
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == expected_speech


@pytest.mark.parametrize(
    "pcm_format",
    [
        pytest.param(
            PcmFormat(sample_rate=16000, sample_width=1, channels=1),
            id="8bit_mono",
        ),
        pytest.param(
            PcmFormat(sample_rate=16000, sample_width=2, channels=2),
            id="16bit_stereo",
        ),
        pytest.param(
            PcmFormat(sample_rate=8000, sample_width=2, channels=1),
            id="8khz_mono",
        ),
        pytest.param(
            PcmFormat(sample_rate=48000, sample_width=2, channels=1),
            id="48khz_mono",
        ),
    ],
)
async def test_invalid_audio_format(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    pcm_format: PcmFormat,
) -> None:
    """Test invalid input PCM formats end input and fail with a translated error."""
    await setup_integration()

    audio_input = MockAudioInput(pcm_format)
    result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
        audio=audio_input.as_input(),
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert (
        result.response.speech["plain"]["speech"]
        == "Unsupported audio input format; 16-bit mono PCM at 16-24 kHz is required"
    )
    audio_input.async_end_input.assert_called()
    mock_assistant.assert_not_called()


async def test_rpc_error_text(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
) -> None:
    """Test gRPC errors on a text turn return a translated error response."""
    await setup_integration()

    mock_assistant.steps.append(RpcError())

    result = await conversation.async_converse(
        hass,
        "hello",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert (
        result.response.speech["plain"]["speech"]
        == "Failed to communicate with Google Assistant"
    )


async def test_rpc_error_voice_mid_stream(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
) -> None:
    """Test gRPC error mid-stream ends input and closes the audio output stream."""
    await setup_integration()

    mock_assistant.steps.append(
        [
            TranscriptEvent(text="tell me a joke", is_final=True),
            AudioOutEvent(audio=b"partial"),
            RpcError(),
        ]
    )
    audio_input = MockAudioInput()
    audio_output = Mock()

    result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
        audio=audio_input.as_input(),
        audio_output=audio_output,
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert (
        result.response.speech["plain"]["speech"]
        == "Failed to communicate with Google Assistant"
    )
    audio_input.async_end_input.assert_called()
    pcm_format, stream = audio_output.async_set_response_audio_stream.call_args.args
    assert pcm_format == OUTPUT_AUDIO_FORMAT
    assert await anext(stream) == b"partial"
    with pytest.raises(HomeAssistantError) as exc_info:
        await anext(stream)
    assert exc_info.value.translation_key == "assist_error"


async def test_cancel_inflight_voice_turn(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test cancelling an in-flight voice turn cleans up stream, mic, audio, and client."""
    await setup_integration()

    audio_yielded = asyncio.Event()
    stream_closed = False

    async def blocking_stream(**kwargs: Any) -> AsyncGenerator[AssistEvent]:
        nonlocal stream_closed
        try:
            yield AudioOutEvent(audio=b"partial")
            audio_yielded.set()
            await asyncio.Event().wait()
        finally:
            stream_closed = True

    mock_assistant.stream_handler = blocking_stream
    audio_input = MockAudioInput()
    audio_output = Mock()

    turn_task = hass.async_create_task(
        conversation.async_converse(
            hass,
            "",
            CONVERSATION_ID,
            Context(),
            language="en-US",
            agent_id=AGENT_ID,
            audio=audio_input.as_input(),
            audio_output=audio_output,
        )
    )
    await asyncio.wait_for(audio_yielded.wait(), timeout=2)

    turn_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn_task

    assert stream_closed is True
    audio_input.async_end_input.assert_called()
    assert await _async_read_response_audio(audio_output) == [b"partial"]

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    mock_assistant_clients[0].close.assert_awaited_once_with(grace=UNLOAD_CLOSE_TIMEOUT)


async def test_reauth_error_on_token_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    aioclient_mock: AiohttpClientMocker,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test terminal OAuth refresh failure triggers reauth before starting an RPC."""
    await setup_integration()

    config_entry.data["token"]["expires_at"] = time.time() - 3600
    aioclient_mock.post(
        "https://oauth2.googleapis.com/token",
        status=http.HTTPStatus.UNAUTHORIZED,
    )

    result = await conversation.async_converse(
        hass,
        "hello",
        CONVERSATION_ID,
        Context(),
        language="en-US",
        agent_id=AGENT_ID,
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert any(config_entry.async_get_active_flows(hass, {"reauth"}))
    mock_assistant.assert_called_once()
    assert not mock_assistant_clients[0].received_tokens
    assert not mock_assistant_clients[0].calls


async def test_token_refresh_reuses_client_during_inflight_rpc(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    aioclient_mock: AiohttpClientMocker,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test token rotation uses one shared client without interrupting in-flight RPCs."""
    await setup_integration()

    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def concurrent_stream(**kwargs: Any) -> AsyncGenerator[AssistEvent]:
        if kwargs["text_query"] == "one":
            first_started.set()
            await release_first.wait()
            yield DialogStateEvent(
                text="first-done",
                conversation_state=None,
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            )
            return
        yield DialogStateEvent(
            text="second-done",
            conversation_state=None,
            microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
        )

    mock_assistant.stream_handler = concurrent_stream

    first_task = hass.async_create_task(
        conversation.async_converse(hass, "one", None, Context(), "en-US", AGENT_ID)
    )
    await asyncio.wait_for(first_started.wait(), timeout=2)

    # Expire the token while request 1 is still streaming
    config_entry.data["token"]["expires_at"] = time.time() - 3600
    aioclient_mock.post(
        "https://oauth2.googleapis.com/token",
        json={
            "access_token": "updated-access-token",
            "refresh_token": "updated-refresh-token",
            "expires_at": time.time() + 3600,
            "expires_in": 3600,
        },
    )

    result2 = await conversation.async_converse(
        hass, "two", None, Context(), "en-US", AGENT_ID
    )
    assert result2.response.speech["plain"]["speech"] == "second-done"
    assert len(mock_assistant_clients) == 1
    assert mock_assistant_clients[0].received_tokens == [
        ACCESS_TOKEN,
        "updated-access-token",
    ]
    mock_assistant_clients[0].close.assert_not_awaited()

    release_first.set()
    result1 = await first_task
    assert result1.response.speech["plain"]["speech"] == "first-done"
    mock_assistant_clients[0].close.assert_not_awaited()


async def test_external_token_rotation_reuses_client(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test rotating the shared session token externally reuses the same client."""
    await setup_integration()

    mock_assistant.steps.extend(
        [
            [
                DialogStateEvent(
                    text="one",
                    conversation_state=None,
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
            [
                DialogStateEvent(
                    text="two",
                    conversation_state=None,
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
        ]
    )
    await conversation.async_converse(hass, "first", None, Context(), "en-US", AGENT_ID)

    # Simulate another caller (e.g. send_text_command) refreshing the shared token
    config_entry.data["token"]["access_token"] = "externally-refreshed-token"

    await conversation.async_converse(
        hass, "second", None, Context(), "en-US", AGENT_ID
    )

    assert len(mock_assistant_clients) == 1
    assert mock_assistant_clients[0].received_tokens == [
        ACCESS_TOKEN,
        "externally-refreshed-token",
    ]
    mock_assistant_clients[0].close.assert_not_awaited()


async def test_unload_during_token_refresh_fails_without_opening_rpc(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test unload racing with token refresh aborts before starting an RPC."""
    await setup_integration()

    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()

    async def slow_ensure_token_valid() -> None:
        refresh_started.set()
        await release_refresh.wait()

    agent = conversation.async_get_agent(hass, AGENT_ID)
    assert isinstance(agent, conversation.ConversationEntity)

    with patch.object(
        config_entry.runtime_data.session,
        "async_ensure_token_valid",
        side_effect=slow_ensure_token_valid,
    ):
        rpc_task = hass.async_create_task(
            agent.async_process(
                conversation.ConversationInput(
                    text="hello",
                    context=Context(),
                    conversation_id=CONVERSATION_ID,
                    device_id=None,
                    satellite_id=None,
                    language="en-US",
                    agent_id=AGENT_ID,
                )
            )
        )
        await asyncio.wait_for(refresh_started.wait(), timeout=2)

        assert await hass.config_entries.async_unload(config_entry.entry_id)
        release_refresh.set()

        with pytest.raises(HomeAssistantError) as exc_info:
            await rpc_task
        await hass.async_block_till_done()

    assert exc_info.value.translation_key == "entry_not_loaded"
    mock_assistant.assert_called_once()
    assert not mock_assistant_clients[0].received_tokens
    assert not mock_assistant_clients[0].calls
    mock_assistant_clients[0].close.assert_awaited_once_with(grace=UNLOAD_CLOSE_TIMEOUT)


async def test_request_after_unload_started_fails_without_leaking_client(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
) -> None:
    """Test a request racing with unload raises entry_not_loaded without opening a channel."""
    await setup_integration()

    agent = conversation.async_get_agent(hass, AGENT_ID)
    assert isinstance(agent, conversation.ConversationEntity)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError) as exc_info:
        await agent.async_process(
            conversation.ConversationInput(
                text="hello",
                context=Context(),
                conversation_id=CONVERSATION_ID,
                device_id=None,
                satellite_id=None,
                language="en-US",
                agent_id=AGENT_ID,
            )
        )
    assert exc_info.value.translation_key == "entry_not_loaded"
    mock_assistant.assert_not_called()


async def test_assist_pipeline_auto_exposed(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the entity is auto-exposed as a standalone Assist pipeline."""
    assert await async_setup_component(hass, "assist_pipeline", {})
    await setup_integration()

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "assist_pipeline/pipeline/list"})
    msg = await client.receive_json()
    assert msg["success"]

    entity_pipeline = next(p for p in msg["result"]["pipelines"] if p["id"] == AGENT_ID)
    assert entity_pipeline["conversation_engine"] == AGENT_ID
    assert entity_pipeline["stt_engine"] is None
    assert entity_pipeline["tts_engine"] is None


async def test_assist_pipeline_voice_to_voice(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test end-to-end voice-to-voice Assist pipeline with zero-ffmpeg WAV stream."""
    assert await async_setup_component(hass, "assist_pipeline", {})
    await setup_integration()

    pcm1 = b"\x01\x00" * 160
    pcm2 = b"\x02\x00" * 160
    # Empty display text mirrors live Google Assistant SDK behavior
    mock_assistant.steps.append(
        [
            TranscriptEvent(text="what time", is_final=False),
            EndOfUtteranceEvent(),
            TranscriptEvent(text="what time is it", is_final=True),
            AudioOutEvent(audio=pcm1),
            AudioOutEvent(audio=pcm2),
            DialogStateEvent(
                text="",
                conversation_state=b"state-1",
                microphone_mode=MicrophoneMode.DIALOG_FOLLOW_ON,
            ),
        ]
    )

    events: list[PipelineEvent] = []

    mic_chunks = [bytes([value]) * 320 for value in range(1, 6)]

    async def mic_stream() -> AsyncGenerator[bytes]:
        for chunk in mic_chunks:
            yield chunk
        await asyncio.Event().wait()

    await assist_pipeline.async_pipeline_from_audio_stream(
        hass,
        context=Context(),
        event_callback=events.append,
        stt_metadata=stt.SpeechMetadata(
            language="en-US",
            format=stt.AudioFormats.WAV,
            codec=stt.AudioCodecs.PCM,
            bit_rate=stt.AudioBitRates.BITRATE_16,
            sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        ),
        stt_stream=mic_stream(),
        pipeline_id=AGENT_ID,
        tts_audio_output="wav",
    )

    event_types = [event.type for event in events]
    assert event_types == [
        PipelineEventType.RUN_START,
        PipelineEventType.STT_START,
        PipelineEventType.STT_VAD_END,
        PipelineEventType.INTENT_START,
        PipelineEventType.STT_END,
        PipelineEventType.INTENT_PROGRESS,
        PipelineEventType.INTENT_END,
        PipelineEventType.TTS_START,
        PipelineEventType.TTS_END,
        PipelineEventType.RUN_END,
    ]
    stt_end = next(e for e in events if e.type is PipelineEventType.STT_END)
    assert stt_end.data == {"stt_output": {"text": "what time is it"}}
    intent_progress = next(
        e for e in events if e.type is PipelineEventType.INTENT_PROGRESS
    )
    assert intent_progress.data == {"tts_start_streaming": True}
    intent_end = next(e for e in events if e.type is PipelineEventType.INTENT_END)
    assert intent_end.data is not None
    assert intent_end.data["intent_output"]["continue_conversation"] is True

    # Verify the TTS stream produced a valid 16 kHz 16-bit mono WAV header + PCM
    run_start = next(e for e in events if e.type is PipelineEventType.RUN_START)
    assert run_start.data is not None
    result_stream = tts.async_get_stream(hass, run_start.data["tts_output"]["token"])
    assert result_stream is not None
    wav_bytes = b"".join([chunk async for chunk in result_stream.async_stream_result()])
    assert wav_bytes[:4] == b"RIFF"
    assert wav_bytes[8:12] == b"WAVE"
    fmt_tag, channels, sample_rate, _, _, bits_per_sample = struct.unpack_from(
        "<HHIIHH", wav_bytes, 20
    )
    assert (fmt_tag, channels, sample_rate, bits_per_sample) == (1, 1, 16000, 16)
    assert wav_bytes[44:] == pcm1 + pcm2
    assert mock_assistant_clients[0].received_audio == [mic_chunks]
    assert mock_assistant_clients[0].audio_ended_cleanly == [True]


async def test_assist_pipeline_voice_no_speech(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
) -> None:
    """Test silent voice pipeline run emits stt-no-text-recognized."""
    assert await async_setup_component(hass, "assist_pipeline", {})
    await setup_integration()

    mock_assistant.steps.append(
        [
            EndOfUtteranceEvent(),
            DialogStateEvent(
                text="",
                conversation_state=b"s0",
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            ),
        ]
    )

    events: list[PipelineEvent] = []

    async def silence_stream() -> AsyncGenerator[bytes]:
        yield bytes(320)
        await asyncio.Event().wait()

    await assist_pipeline.async_pipeline_from_audio_stream(
        hass,
        context=Context(),
        event_callback=events.append,
        stt_metadata=stt.SpeechMetadata(
            language="en-US",
            format=stt.AudioFormats.WAV,
            codec=stt.AudioCodecs.PCM,
            bit_rate=stt.AudioBitRates.BITRATE_16,
            sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        ),
        stt_stream=silence_stream(),
        pipeline_id=AGENT_ID,
        tts_audio_output="wav",
    )

    error_event = next(e for e in events if e.type is PipelineEventType.ERROR)
    assert error_event.data == {
        "code": "stt-no-text-recognized",
        "message": "No text recognized",
    }


async def test_assist_pipeline_voice_silent_response(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
) -> None:
    """Test recognized command with neither audio nor text completes silently."""
    assert await async_setup_component(hass, "assist_pipeline", {})
    await setup_integration()

    mock_assistant.steps.append(
        [
            EndOfUtteranceEvent(),
            TranscriptEvent(text="turn off the light", is_final=True),
            DialogStateEvent(
                text="",
                conversation_state=b"s1",
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            ),
        ]
    )

    events: list[PipelineEvent] = []

    async def mic_stream() -> AsyncGenerator[bytes]:
        yield bytes(320)
        await asyncio.Event().wait()

    await assist_pipeline.async_pipeline_from_audio_stream(
        hass,
        context=Context(),
        event_callback=events.append,
        stt_metadata=stt.SpeechMetadata(
            language="en-US",
            format=stt.AudioFormats.WAV,
            codec=stt.AudioCodecs.PCM,
            bit_rate=stt.AudioBitRates.BITRATE_16,
            sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        ),
        stt_stream=mic_stream(),
        pipeline_id=AGENT_ID,
        tts_audio_output="wav",
    )

    event_types = [event.type for event in events]
    assert PipelineEventType.ERROR not in event_types
    assert PipelineEventType.TTS_START not in event_types
    assert PipelineEventType.INTENT_END in event_types


async def test_assist_pipeline_text_to_voice(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
) -> None:
    """Test text-to-voice Assist pipeline streams response WAV audio."""
    assert await async_setup_component(hass, "assist_pipeline", {})
    await setup_integration()

    pcm = b"\x05\x00" * 160
    mock_assistant.steps.append(
        [
            AudioOutEvent(audio=pcm),
            DialogStateEvent(
                text="Here is a joke.",
                conversation_state=b"s1",
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            ),
        ]
    )

    events: list[PipelineEvent] = []
    with chat_session.async_get_chat_session(hass, context=None) as session:
        pipeline_input = PipelineInput(
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=async_get_pipeline(hass, AGENT_ID),
                start_stage=PipelineStage.INTENT,
                end_stage=PipelineStage.TTS,
                event_callback=events.append,
                tts_audio_output="wav",
            ),
            session=session,
            intent_input="tell me a joke",
        )
        await pipeline_input.validate()
        await pipeline_input.execute()

    assert [e.type for e in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.INTENT_START,
        PipelineEventType.INTENT_PROGRESS,
        PipelineEventType.INTENT_END,
        PipelineEventType.TTS_START,
        PipelineEventType.TTS_END,
        PipelineEventType.RUN_END,
    ]
    run_start = next(e for e in events if e.type is PipelineEventType.RUN_START)
    assert run_start.data is not None
    result_stream = tts.async_get_stream(hass, run_start.data["tts_output"]["token"])
    assert result_stream is not None
    wav_bytes = b"".join([chunk async for chunk in result_stream.async_stream_result()])
    assert wav_bytes[:4] == b"RIFF"
    assert wav_bytes[44:] == pcm


@pytest.mark.parametrize(
    ("ha_language", "ha_country", "option_language", "expected_language"),
    [
        pytest.param("en", "NL", "en-GB", "en-GB", id="en_NL_option_en-GB"),
        pytest.param("fr", "BE", "fr-CA", "fr-CA", id="fr_BE_option_fr-CA"),
        pytest.param("de", "DE", "en-GB", "de-DE", id="other_language_option"),
    ],
)
async def test_assist_pipeline_prefers_configured_language(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
    ha_language: str,
    ha_country: str,
    option_language: str,
    expected_language: str,
) -> None:
    """Test the standalone pipeline uses the configured region of its language."""
    hass.config.language = ha_language
    hass.config.country = ha_country
    hass.config_entries.async_update_entry(
        config_entry, options={"language_code": option_language}
    )
    assert await async_setup_component(hass, "assist_pipeline", {})
    await setup_integration()

    mock_assistant.steps.append(
        [
            AudioOutEvent(audio=b"\x05\x00" * 160),
            DialogStateEvent(
                text="Done.",
                conversation_state=None,
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            ),
        ]
    )

    with chat_session.async_get_chat_session(hass, context=None) as session:
        pipeline_input = PipelineInput(
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=async_get_pipeline(hass, AGENT_ID),
                start_stage=PipelineStage.INTENT,
                end_stage=PipelineStage.TTS,
                event_callback=lambda _event: None,
                tts_audio_output="wav",
            ),
            session=session,
            intent_input="hello",
        )
        await pipeline_input.validate()
        await pipeline_input.execute()

    assert mock_assistant_clients[0].calls[0]["language_code"] == expected_language


async def test_requested_supported_language_overrides_option(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test an explicitly requested supported locale is sent unchanged."""
    hass.config_entries.async_update_entry(
        config_entry, options={"language_code": "en-US"}
    )
    await setup_integration()

    agent = conversation.async_get_agent(hass, AGENT_ID)
    assert agent is not None
    assert "en-AU" not in agent.supported_languages
    assert "en-US" in agent.supported_languages

    mock_assistant.steps.append(
        [
            DialogStateEvent(
                text="G'day.",
                conversation_state=None,
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            )
        ]
    )
    await conversation.async_converse(hass, "hello", None, Context(), "en-AU", AGENT_ID)

    assert mock_assistant_clients[0].calls[0]["language_code"] == "en-AU"
