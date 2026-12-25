"""Tests for the Live conversation agent of Google Generative AI Conversation."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Generator
from contextlib import asynccontextmanager
import json
from types import MappingProxyType
from unittest.mock import AsyncMock, MagicMock, Mock, _Call, call, patch

from freezegun import freeze_time
from google.genai.types import (
    Blob,
    Content,
    FunctionCall,
    FunctionResponse,
    LiveServerContent,
    LiveServerMessage,
    LiveServerToolCall,
    Modality,
    Part,
    Transcription,
    UsageMetadata,
    VoiceActivity,
    VoiceActivityType,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import conversation
from homeassistant.components.conversation import (
    AssistantContent,
    ToolResultContent,
    UserContent,
)
from homeassistant.components.google_generative_ai_conversation.const import (
    DEFAULT_LIVE_NAME,
    LIVE_MODEL,
    RECOMMENDED_LIVE_OPTIONS,
)
from homeassistant.components.google_generative_ai_conversation.entity import (
    ERROR_GETTING_RESPONSE,
)
from homeassistant.components.tts import PcmFormat
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_LLM_HASS_API
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import intent, llm

from . import API_ERROR_500

from tests.components.conversation import (
    MockChatLog,
    mock_chat_log,  # noqa: F401
)

AGENT_ID = "conversation.google_ai_live"
CONVERSATION_ID = "mock-conversation-id"
INPUT_FORMAT = PcmFormat(sample_rate=16000, sample_width=2, channels=1)


@pytest.fixture(autouse=True)
def freeze_the_time() -> Generator[None]:
    """Freeze the time."""
    with freeze_time("2024-05-24 12:00:00", tz_offset=0):
        yield


@pytest.fixture
async def mock_init_live_component(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Set up the integration with a Live agent."""
    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType(RECOMMENDED_LIVE_OPTIONS),
            subentry_type="live",
            title=DEFAULT_LIVE_NAME,
            subentry_id="ulid-live",
            unique_id=None,
        ),
    )
    with patch("google.genai.models.AsyncModels.get"):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()


class MockLiveSession:
    """Live session that answers each model step with prepared messages."""

    def __init__(self) -> None:
        """Initialize the session."""
        self.steps: list[list[LiveServerMessage] | Exception] = []
        self.send_client_content = AsyncMock()
        self.send_realtime_input = AsyncMock()
        self.send_tool_response = AsyncMock()

    async def receive(self) -> AsyncGenerator[LiveServerMessage]:
        """Yield the messages of the next model step, until its turn completes.

        A step without a completed turn waits for more messages forever.
        """
        step = self.steps.pop(0) if self.steps else []
        if isinstance(step, Exception):
            raise step
        for message in step:
            # Like waiting for the websocket
            await asyncio.sleep(0)
            yield message
        if not (
            step
            and step[-1].server_content is not None
            and step[-1].server_content.turn_complete
        ):
            await asyncio.Event().wait()


@pytest.fixture
def mock_live_session() -> MockLiveSession:
    """Return the Live session of the agent."""
    return MockLiveSession()


@pytest.fixture
def mock_live_connect(mock_live_session: MockLiveSession) -> Generator[MagicMock]:
    """Mock connecting to the Live API."""

    @asynccontextmanager
    async def connect(**kwargs: object) -> AsyncIterator[MockLiveSession]:
        yield mock_live_session

    with patch(
        "google.genai.live.AsyncLive.connect", MagicMock(side_effect=connect)
    ) as mock_connect:
        yield mock_connect


class MockAudioInput:
    """Spoken audio of the user, which ends when the agent ends the input."""

    def __init__(self, input_ended: asyncio.Event) -> None:
        """Initialize the audio input."""
        self.input_ended = input_ended
        self.async_end_input = Mock(side_effect=input_ended.set)

    async def _async_stream(self) -> AsyncGenerator[bytes]:
        """Yield 50 ms of audio in 10 ms chunks, then wait for the input to end."""
        for value in range(1, 6):
            yield bytes([value]) * 320
        await self.input_ended.wait()

    def as_input(self) -> conversation.ConversationAudioInput:
        """Return the audio as conversation input."""
        return conversation.ConversationAudioInput(
            pcm_format=INPUT_FORMAT,
            stream=self._async_stream(),
            async_end_input=self.async_end_input,
        )


def _transcript(text: str) -> LiveServerMessage:
    """Return a piece of the transcript of the user."""
    return LiveServerMessage(
        server_content=LiveServerContent(input_transcription=Transcription(text=text))
    )


def _speech(audio: bytes, text: str) -> LiveServerMessage:
    """Return a piece of the spoken response with its transcript."""
    return LiveServerMessage(
        server_content=LiveServerContent(
            model_turn=Content(
                parts=[Part(inline_data=Blob(data=audio, mime_type="audio/pcm"))]
            ),
            output_transcription=Transcription(text=text),
        )
    )


SPEECH_STARTED = LiveServerMessage(
    voice_activity=VoiceActivity(voice_activity_type=VoiceActivityType.ACTIVITY_START)
)
SPEECH_ENDED = LiveServerMessage(
    voice_activity=VoiceActivity(voice_activity_type=VoiceActivityType.ACTIVITY_END)
)
GENERATION_COMPLETE = LiveServerMessage(
    server_content=LiveServerContent(generation_complete=True)
)
TURN_COMPLETE = LiveServerMessage(server_content=LiveServerContent(turn_complete=True))


def _ended_input() -> asyncio.Event:
    """Return the end of an input that already ended."""
    input_ended = asyncio.Event()
    input_ended.set()
    return input_ended


async def _async_read_response_audio(audio_output: Mock) -> list[bytes]:
    """Read the response audio the agent gave to the pipeline."""
    pcm_format, stream = audio_output.async_set_response_audio_stream.call_args.args
    assert pcm_format == PcmFormat(sample_rate=24000, sample_width=2, channels=1)
    return [chunk async for chunk in stream]


FIRST_AUDIO_CHUNK = call(
    audio=Blob(
        data=b"\x01" * 320 + b"\x02" * 320 + b"\x03" * 320 + b"\x04" * 320,
        mime_type="audio/pcm;rate=16000",
    )
)


@pytest.mark.usefixtures("mock_init_live_component", "mock_live_connect")
@pytest.mark.parametrize(
    ("input_ended", "sent_audio"),
    [
        pytest.param(asyncio.Event(), [FIRST_AUDIO_CHUNK], id="model_ends_input"),
        pytest.param(
            _ended_input(),
            [
                FIRST_AUDIO_CHUNK,
                # The rest is padded to a whole chunk
                call(
                    audio=Blob(
                        data=b"\x05" * 320 + bytes(960),
                        mime_type="audio/pcm;rate=16000",
                    )
                ),
                call(audio_stream_end=True),
            ],
            id="satellite_ends_input",
        ),
    ],
)
async def test_audio_turn(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_live_session: MockLiveSession,
    input_ended: asyncio.Event,
    sent_audio: list[_Call],
    snapshot: SnapshotAssertion,
) -> None:
    """Test a spoken turn with a spoken response."""
    mock_chat_log.async_add_user_content(UserContent(content="What time is it?"))
    mock_chat_log.async_add_assistant_content_without_tools(
        AssistantContent(
            agent_id=AGENT_ID,
            tool_calls=[
                llm.ToolInput(
                    tool_name="HassGetCurrentTime",
                    tool_args={},
                    id="earlier-call",
                    external=True,
                )
            ],
        )
    )
    mock_chat_log.async_add_assistant_content_without_tools(
        ToolResultContent(
            agent_id=AGENT_ID,
            tool_call_id="earlier-call",
            tool_name="HassGetCurrentTime",
            result=llm.ToolResult(data="4:24 PM"),
        )
    )
    mock_chat_log.async_add_assistant_content_without_tools(
        AssistantContent(agent_id=AGENT_ID, content="4:24 PM")
    )
    mock_live_session.steps = [
        [
            SPEECH_STARTED,
            _transcript("Tell me"),
            _transcript(" a joke."),
            SPEECH_ENDED,
            _speech(b"audio1", "Why did the chicken"),
            _speech(b"audio2", " cross the road?"),
            GENERATION_COMPLETE,
            # The response audio already ended
            _speech(b"late audio", ""),
            TURN_COMPLETE,
        ]
    ]
    audio_input = MockAudioInput(input_ended)
    audio_output = Mock()

    result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        agent_id=AGENT_ID,
        audio=audio_input.as_input(),
        audio_output=audio_output,
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == (
        "Why did the chicken cross the road?"
    )
    # Earlier turns are sent as text, without their tool calls
    mock_live_session.send_client_content.assert_awaited_once_with(
        turns=[
            Content(role="user", parts=[Part(text="What time is it?")]),
            Content(role="model", parts=[Part(text="4:24 PM")]),
        ],
        turn_complete=False,
    )
    assert mock_live_session.send_realtime_input.mock_calls == sent_audio
    audio_input.async_end_input.assert_called_once()
    assert await _async_read_response_audio(audio_output) == [b"audio1", b"audio2"]
    assert mock_chat_log.content[1:] == snapshot


@pytest.mark.usefixtures("mock_init_live_component")
async def test_text_turn(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_live_session: MockLiveSession,
    mock_live_connect: MagicMock,
) -> None:
    """Test a typed turn, whose spoken response nobody hears."""
    mock_live_session.steps = [
        [
            _speech(b"audio1", "Hello, how can I help?"),
            LiveServerMessage(
                usage_metadata=UsageMetadata(
                    prompt_token_count=100, response_token_count=10
                )
            ),
            TURN_COMPLETE,
        ]
    ]

    result = await conversation.async_converse(
        hass, "hello", CONVERSATION_ID, Context(), agent_id=AGENT_ID
    )

    assert result.response.speech["plain"]["speech"] == "Hello, how can I help?"
    mock_live_session.send_client_content.assert_awaited_once_with(
        turns=[Content(role="user", parts=[Part(text="hello")])],
        turn_complete=True,
    )
    mock_live_session.send_realtime_input.assert_not_awaited()

    kwargs = mock_live_connect.call_args.kwargs
    assert kwargs["model"] == LIVE_MODEL
    config = kwargs["config"]
    assert config.response_modalities == [Modality.AUDIO]
    assert config.speech_config.voice_config.prebuilt_voice_config.voice_name == (
        "zephyr"
    )
    assert config.system_instruction == mock_chat_log.content[0].content
    assert config.tools


@pytest.mark.usefixtures("mock_init_live_component", "mock_live_connect")
async def test_tool_call(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_live_session: MockLiveSession,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a tool call in the middle of the spoken response."""
    mock_chat_log.mock_tool_results({"call-1": "Test response"})
    mock_live_session.steps = [
        [
            # Without punctuation, the transcript is complete with the generation
            _transcript("Turn on the kitchen light"),
            _speech(b"audio1", "Sure."),
            LiveServerMessage(
                tool_call=LiveServerToolCall(
                    function_calls=[
                        FunctionCall(
                            id="call-1",
                            name="HassTurnOn",
                            args={"name": "kitchen light"},
                        )
                    ]
                )
            ),
            # Speech continues after the tool results
            GENERATION_COMPLETE,
            TURN_COMPLETE,
        ],
        [
            _speech(b"audio2", " The kitchen light is on."),
            GENERATION_COMPLETE,
            TURN_COMPLETE,
        ],
    ]
    audio_input = MockAudioInput(asyncio.Event())
    audio_output = Mock()

    result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        agent_id=AGENT_ID,
        audio=audio_input.as_input(),
        audio_output=audio_output,
    )

    assert result.response.speech["plain"]["speech"] == " The kitchen light is on."
    mock_live_session.send_tool_response.assert_awaited_once_with(
        function_responses=[
            FunctionResponse(
                id="call-1",
                name="HassTurnOn",
                response={"data": "Test response", "error": False},
            )
        ]
    )
    audio_output.async_set_response_audio_stream.assert_called_once()
    assert await _async_read_response_audio(audio_output) == [b"audio1", b"audio2"]
    assert mock_chat_log.content[1:] == snapshot


@pytest.mark.usefixtures("mock_init_live_component", "mock_live_connect")
async def test_no_response_after_tool_call(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_live_session: MockLiveSession,
) -> None:
    """Test the model staying silent after the tool results."""
    mock_chat_log.mock_tool_results({"call-1": "Test response"})
    mock_live_session.steps = [
        [
            _transcript("Turn on the kitchen light."),
            LiveServerMessage(
                tool_call=LiveServerToolCall(
                    function_calls=[
                        FunctionCall(id="call-1", name="HassTurnOn", args={})
                    ]
                )
            ),
            GENERATION_COMPLETE,
            TURN_COMPLETE,
        ],
        [TURN_COMPLETE],
    ]

    result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        agent_id=AGENT_ID,
        audio=MockAudioInput(asyncio.Event()).as_input(),
        audio_output=Mock(),
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    mock_live_session.send_tool_response.assert_awaited_once()


@pytest.mark.usefixtures("mock_init_live_component", "mock_live_connect")
async def test_no_command_in_follow_up(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_live_session: MockLiveSession,
) -> None:
    """Test a follow-up turn without a command does not repeat the last answer."""
    mock_chat_log.async_add_user_content(UserContent(content="What time is it?"))
    mock_chat_log.async_add_assistant_content_without_tools(
        AssistantContent(agent_id=AGENT_ID, content="4:24 PM")
    )
    mock_live_session.steps = [[SPEECH_STARTED, SPEECH_ENDED, TURN_COMPLETE]]

    result = await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        agent_id=AGENT_ID,
        audio=MockAudioInput(asyncio.Event()).as_input(),
        audio_output=Mock(),
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert not result.response.speech


@pytest.mark.usefixtures("mock_init_live_component", "mock_live_connect")
async def test_late_transcript(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_live_session: MockLiveSession,
) -> None:
    """Test the transcript of the user ending after the response started."""
    mock_live_session.steps = [
        [
            _transcript("What is the"),
            _speech(b"audio1", "It is"),
            _transcript(" weather?"),
            _speech(b"audio2", " sunny."),
            _transcript(" Ignored"),
            TURN_COMPLETE,
        ]
    ]
    audio_input = MockAudioInput(asyncio.Event())

    await conversation.async_converse(
        hass,
        "",
        CONVERSATION_ID,
        Context(),
        agent_id=AGENT_ID,
        audio=audio_input.as_input(),
        audio_output=Mock(),
    )

    assert [
        (content.role, content.content) for content in mock_chat_log.content[1:]
    ] == [("user", "What is the weather?"), ("assistant", "It is sunny.")]


@pytest.mark.usefixtures("mock_init_live_component", "mock_live_connect")
@pytest.mark.parametrize(
    (
        "steps",
        "no_speech_timeout",
        "command_timeout",
        "response_timeout",
        "response_type",
        "end_input_calls",
    ),
    [
        pytest.param(
            [], 0, 10, 10, intent.IntentResponseType.ACTION_DONE, 1, id="no_speech"
        ),
        # The input ends when the agent returns
        pytest.param(
            [[SPEECH_STARTED]],
            10,
            0,
            10,
            intent.IntentResponseType.ERROR,
            0,
            id="command_too_long",
        ),
        pytest.param(
            [[SPEECH_STARTED, SPEECH_ENDED]],
            10,
            10,
            0,
            intent.IntentResponseType.ERROR,
            1,
            id="no_response",
        ),
    ],
)
async def test_silence(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_live_session: MockLiveSession,
    steps: list[list[LiveServerMessage]],
    no_speech_timeout: int,
    command_timeout: int,
    response_timeout: int,
    response_type: intent.IntentResponseType,
    end_input_calls: int,
) -> None:
    """Test the user not talking or talking too long, and the model not answering."""
    mock_live_session.steps = steps
    audio_input = MockAudioInput(asyncio.Event())

    with (
        patch(
            "homeassistant.components.google_generative_ai_conversation.conversation.NO_SPEECH_TIMEOUT",
            no_speech_timeout,
        ),
        patch(
            "homeassistant.components.google_generative_ai_conversation.conversation.COMMAND_TIMEOUT",
            command_timeout,
        ),
        patch(
            "homeassistant.components.google_generative_ai_conversation.conversation.RESPONSE_TIMEOUT",
            response_timeout,
        ),
    ):
        result = await conversation.async_converse(
            hass,
            "",
            CONVERSATION_ID,
            Context(),
            agent_id=AGENT_ID,
            audio=audio_input.as_input(),
            audio_output=Mock(),
        )

    assert result.response.response_type is response_type
    assert audio_input.async_end_input.call_count == end_input_calls
    assert not any(content.role == "user" for content in mock_chat_log.content)


@pytest.mark.usefixtures("mock_init_live_component", "mock_chat_log")
async def test_connect_error(hass: HomeAssistant, mock_live_connect: MagicMock) -> None:
    """Test failing to connect to the Live API."""
    mock_live_connect.side_effect = API_ERROR_500

    result = await conversation.async_converse(
        hass, "hello", CONVERSATION_ID, Context(), agent_id=AGENT_ID
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.speech["plain"]["speech"] == ERROR_GETTING_RESPONSE


@pytest.mark.usefixtures(
    "mock_init_live_component", "mock_chat_log", "mock_live_connect"
)
@pytest.mark.parametrize(
    "steps",
    [
        pytest.param([API_ERROR_500], id="error"),
        pytest.param([], id="timeout"),
    ],
)
async def test_session_errors(
    hass: HomeAssistant,
    mock_live_session: MockLiveSession,
    steps: list[Exception],
) -> None:
    """Test errors and silence of the model in a Live session."""
    mock_live_session.steps = steps

    with patch(
        "homeassistant.components.google_generative_ai_conversation.conversation.RESPONSE_TIMEOUT",
        0,
    ):
        result = await conversation.async_converse(
            hass, "hello", CONVERSATION_ID, Context(), agent_id=AGENT_ID
        )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.speech["plain"]["speech"] == ERROR_GETTING_RESPONSE


@pytest.mark.usefixtures("mock_init_live_component")
async def test_agent_info(hass: HomeAssistant) -> None:
    """Test the Live agent hears and speaks itself."""
    agent_info = conversation.async_get_agent_info(hass, AGENT_ID)

    assert agent_info is not None
    assert agent_info.supports_audio_input
    assert agent_info.supports_audio_output
    agent = conversation.async_get_agent(hass, AGENT_ID)
    assert agent is not None
    assert agent.supported_languages == "*"


@pytest.mark.usefixtures("mock_init_live_component", "mock_live_connect")
async def test_converse_error(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test an LLM API that can't be prepared."""
    subentry = mock_config_entry.subentries["ulid-live"]
    with patch("google.genai.models.AsyncModels.get"):
        hass.config_entries.async_update_subentry(
            mock_config_entry,
            subentry,
            data={**subentry.data, CONF_LLM_HASS_API: "invalid_llm_api"},
        )
        await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=AGENT_ID
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.speech["plain"]["speech"] == "Error preparing LLM API"


@pytest.mark.usefixtures("mock_init_live_component", "mock_chat_log")
async def test_live_api_ws_uri(hass: HomeAssistant) -> None:
    """Verify real Live API WebSocket connection uses v1beta endpoint."""
    captured_uris: list[str] = []
    mock_ws = AsyncMock()
    mock_ws.send = AsyncMock()
    mock_ws.recv = AsyncMock(
        side_effect=[
            json.dumps({"setupComplete": {"sessionId": "test-session"}}).encode(),
            json.dumps(
                {
                    "serverContent": {
                        "outputTranscription": {"text": "Hi!"},
                        "turnComplete": True,
                    }
                }
            ).encode(),
        ]
    )

    @asynccontextmanager
    async def fake_ws_connect(uri: str, **kwargs: object) -> AsyncIterator[AsyncMock]:
        captured_uris.append(uri)
        yield mock_ws

    with patch("google.genai.live.ws_connect", side_effect=fake_ws_connect):
        result = await conversation.async_converse(
            hass, "hello", CONVERSATION_ID, Context(), agent_id=AGENT_ID
        )

    assert len(captured_uris) == 1
    assert "v1beta.GenerativeService.BidiGenerateContent" in captured_uris[0]
    assert result.response.speech["plain"]["speech"] == "Hi!"
