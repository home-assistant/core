"""Tests for the Google Generative AI token usage sensors."""

from collections.abc import AsyncIterable
from types import MappingProxyType
from unittest.mock import AsyncMock, patch

from google.genai import interactions, types
from google.genai.decisions import CreateDecisionResponse
from google.genai.types import (
    Candidate,
    Content,
    FinishReason,
    FunctionCall,
    GenerateContentResponse,
    GenerateContentResponsePromptFeedback,
    GenerateContentResponseUsageMetadata,
    LiveServerMessage,
    LiveServerToolCall,
    Part,
    UsageMetadata,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import ai_task, conversation, media_source, stt, tts
from homeassistant.components.google_generative_ai_conversation.const import (
    CONF_CHAT_MODEL,
    DEFAULT_LIVE_NAME,
    RECOMMENDED_LIVE_OPTIONS,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er, intent

from . import API_ERROR_500
from .conftest import MockLiveSession

from tests.components.conversation import (
    MockChatLog,
    mock_chat_log,  # noqa: F401
)

CONVERSATION_SENSORS = {
    "sensor.google_ai_conversation_input_tokens": "1500",
    "sensor.google_ai_conversation_cached_input_tokens": "1024",
    "sensor.google_ai_conversation_output_tokens": "42",
    "sensor.google_ai_conversation_thought_tokens": "18",
}


def _assert_state(hass: HomeAssistant, entity_id: str, expected: str) -> None:
    """Assert an entity exists and has the expected state."""
    state = hass.states.get(entity_id)
    assert state is not None, f"Missing state for {entity_id}"
    assert state.state == expected


def _text_candidate(text: str, finish_reason: FinishReason | None = None) -> Candidate:
    """Create a typed model text candidate."""
    return Candidate(
        content=Content(role="model", parts=[Part(text=text)]),
        finish_reason=finish_reason,
    )


def create_usage(
    *,
    prompt: int = 1500,
    cached: int = 1024,
    candidates: int = 42,
    thoughts: int = 18,
    tool_use_prompt: int | None = None,
) -> GenerateContentResponseUsageMetadata:
    """Create a GenerateContentResponseUsageMetadata fixture."""
    return GenerateContentResponseUsageMetadata(
        prompt_token_count=prompt,
        cached_content_token_count=cached,
        candidates_token_count=candidates,
        thoughts_token_count=thoughts,
        tool_use_prompt_token_count=tool_use_prompt,
    )


async def converse(
    hass: HomeAssistant,
    agent_id: str = "conversation.google_ai_conversation",
    conversation_id: str | None = None,
) -> conversation.ConversationResult:
    """Send a message to a conversation agent."""
    return await conversation.async_converse(
        hass,
        "hello",
        conversation_id,
        Context(),
        agent_id=agent_id,
    )


async def setup_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the integration."""
    with patch("google.genai.models.AsyncModels.get", new_callable=AsyncMock):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def _async_audio_stream(data: bytes) -> AsyncIterable[bytes]:
    """Yield audio bytes for STT testing."""
    yield data


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the token usage sensors for all subentry types."""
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

    with patch(
        "homeassistant.components.google_generative_ai_conversation.PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "mock_init_live_component"
)
async def test_sensors_share_device_with_primary_entities(
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test each subentry's token sensors attach to its primary entity's device."""

    subentries = {
        subentry.subentry_type: subentry
        for subentry in mock_config_entry.subentries.values()
    }
    assert (
        len(
            dr.async_entries_for_config_entry(
                device_registry, mock_config_entry.entry_id
            )
        )
        == 6
    )

    for subentry_type, primary_entity_id, sensor_prefix in (
        (
            "conversation",
            "conversation.google_ai_conversation",
            "google_ai_conversation",
        ),
        ("ai_task_data", "ai_task.google_ai_task", "google_ai_task"),
        (
            "ai_task_evaluate",
            "ai_task.google_ai_evaluation",
            "google_ai_evaluation",
        ),
        ("live", "conversation.google_ai_live", "google_ai_live"),
        ("stt", "stt.google_ai_stt", "google_ai_stt"),
        ("tts", "tts.google_ai_tts", "google_ai_tts"),
    ):
        subentry = subentries[subentry_type]
        primary_entry = entity_registry.async_get(primary_entity_id)
        assert primary_entry is not None
        assert primary_entry.device_id is not None
        assert primary_entry.config_subentry_id == subentry.subentry_id

        for suffix in (
            "input_tokens",
            "cached_input_tokens",
            "output_tokens",
            "thought_tokens",
        ):
            sensor_entry = entity_registry.async_get(f"sensor.{sensor_prefix}_{suffix}")
            assert sensor_entry is not None
            assert sensor_entry.device_id == primary_entry.device_id
            assert sensor_entry.config_subentry_id == subentry.subentry_id


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_init_component")
async def test_conversation_usage(
    hass: HomeAssistant,
    mock_send_message_stream: AsyncMock,
) -> None:
    """Test multi-chunk streaming does not double-count and accumulates across turns."""
    for entity_id in CONVERSATION_SENSORS:
        _assert_state(hass, entity_id, "0")

    # Multi-chunk stream where both chunks report cumulative usage_metadata:
    # only the final chunk's usage must be added once.
    mock_send_message_stream.return_value = [
        [
            GenerateContentResponse(
                candidates=[_text_candidate("Hi ")],
                usage_metadata=create_usage(
                    prompt=1500, cached=1024, candidates=5, thoughts=10
                ),
            ),
            GenerateContentResponse(
                candidates=[_text_candidate("there!", FinishReason.STOP)],
                usage_metadata=create_usage(),
            ),
        ]
    ]
    await converse(hass)

    for entity_id, expected in CONVERSATION_SENSORS.items():
        _assert_state(hass, entity_id, expected)

    # A second turn adds to the running totals (including server-side tool_use_prompt
    # tokens, while zero deltas leave cached/thought alone)
    mock_send_message_stream.return_value = [
        [
            GenerateContentResponse(
                candidates=[_text_candidate("Again!", FinishReason.STOP)],
                usage_metadata=create_usage(
                    prompt=500, cached=0, candidates=10, thoughts=0, tool_use_prompt=250
                ),
            )
        ]
    ]
    await converse(hass)

    _assert_state(hass, "sensor.google_ai_conversation_input_tokens", "2250")
    _assert_state(hass, "sensor.google_ai_conversation_cached_input_tokens", "1024")
    _assert_state(hass, "sensor.google_ai_conversation_output_tokens", "52")
    _assert_state(hass, "sensor.google_ai_conversation_thought_tokens", "18")

    # Responses without usage_metadata or with negative counts leave totals unchanged
    mock_send_message_stream.return_value = [
        [
            GenerateContentResponse(
                candidates=[_text_candidate("Bye!", FinishReason.STOP)],
            )
        ]
    ]
    await converse(hass)

    mock_send_message_stream.return_value = [
        [
            GenerateContentResponse(
                candidates=[_text_candidate("Negative!", FinishReason.STOP)],
                usage_metadata=create_usage(
                    prompt=-10, cached=-5, candidates=-3, thoughts=-1
                ),
            )
        ]
    ]
    await converse(hass)

    _assert_state(hass, "sensor.google_ai_conversation_input_tokens", "2250")
    _assert_state(hass, "sensor.google_ai_conversation_cached_input_tokens", "1024")
    _assert_state(hass, "sensor.google_ai_conversation_output_tokens", "52")
    _assert_state(hass, "sensor.google_ai_conversation_thought_tokens", "18")
    # Other subentries stay at 0
    _assert_state(hass, "sensor.google_ai_task_input_tokens", "0")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_conversation_tool_call_usage(
    hass: HomeAssistant,
    mock_config_entry_with_assist: MockConfigEntry,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_send_message_stream: AsyncMock,
) -> None:
    """Test multi-step tool-call conversation accumulates each step once."""
    await setup_integration(hass, mock_config_entry_with_assist)
    mock_chat_log.mock_tool_results({"call-1": {"result": "ok"}})
    mock_send_message_stream.return_value = [
        # Step 1: multi-chunk stream ending in a function call
        [
            GenerateContentResponse(
                candidates=[_text_candidate("Checking...")],
                usage_metadata=create_usage(
                    prompt=1000, cached=400, candidates=5, thoughts=8
                ),
            ),
            GenerateContentResponse(
                candidates=[
                    Candidate(
                        content=Content(
                            role="model",
                            parts=[
                                Part(
                                    function_call=FunctionCall(
                                        name="test_tool",
                                        args={},
                                    )
                                )
                            ],
                        ),
                        finish_reason=FinishReason.STOP,
                    )
                ],
                usage_metadata=create_usage(
                    prompt=1000, cached=400, candidates=15, thoughts=12
                ),
            ),
        ],
        # Step 2: multi-chunk stream after tool response
        [
            GenerateContentResponse(
                candidates=[_text_candidate("Done ")],
                usage_metadata=create_usage(
                    prompt=1200, cached=800, candidates=4, thoughts=3
                ),
            ),
            GenerateContentResponse(
                candidates=[_text_candidate("now!", FinishReason.STOP)],
                usage_metadata=create_usage(
                    prompt=1200, cached=800, candidates=20, thoughts=6
                ),
            ),
        ],
    ]
    with patch("homeassistant.helpers.llm.ulid_now", return_value="call-1"):
        await converse(hass, conversation_id=mock_chat_log.conversation_id)

    _assert_state(hass, "sensor.google_ai_conversation_input_tokens", "2200")
    _assert_state(hass, "sensor.google_ai_conversation_cached_input_tokens", "1200")
    _assert_state(hass, "sensor.google_ai_conversation_output_tokens", "35")
    _assert_state(hass, "sensor.google_ai_conversation_thought_tokens", "18")


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_init_component")
@pytest.mark.parametrize(
    "chunk",
    [
        pytest.param(
            GenerateContentResponse(
                candidates=[_text_candidate("Partial", FinishReason.MAX_TOKENS)],
                usage_metadata=create_usage(),
            ),
            id="max_tokens",
        ),
        pytest.param(
            GenerateContentResponse(
                prompt_feedback=GenerateContentResponsePromptFeedback(
                    block_reason_message="Safety violation"
                ),
                usage_metadata=create_usage(),
            ),
            id="blocked",
        ),
    ],
)
async def test_unsuccessful_stream_usage(
    hass: HomeAssistant,
    mock_send_message_stream: AsyncMock,
    chunk: GenerateContentResponse,
) -> None:
    """Test that tokens from incomplete or blocked streams are still counted."""
    mock_send_message_stream.return_value = [[chunk]]
    await converse(hass)

    for entity_id, expected in CONVERSATION_SENSORS.items():
        _assert_state(hass, entity_id, expected)


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_init_component")
async def test_ai_task_usage(
    hass: HomeAssistant,
    mock_send_message_stream: AsyncMock,
    mock_generate_content: AsyncMock,
) -> None:
    """Test both data generation and image generation update AI Task sensors."""
    mock_send_message_stream.return_value = [
        [
            GenerateContentResponse(
                candidates=[_text_candidate("Result", FinishReason.STOP)],
                usage_metadata=create_usage(),
            )
        ]
    ]
    await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id="ai_task.google_ai_task",
        instructions="Generate test data",
    )

    _assert_state(hass, "sensor.google_ai_task_input_tokens", "1500")
    _assert_state(hass, "sensor.google_ai_task_cached_input_tokens", "1024")
    _assert_state(hass, "sensor.google_ai_task_output_tokens", "42")
    _assert_state(hass, "sensor.google_ai_task_thought_tokens", "18")

    # Image generation also reports usage on the AI Task subentry
    mock_generate_content.return_value = GenerateContentResponse(
        candidates=[
            Candidate(
                content=Content(
                    parts=[
                        Part(
                            inline_data=types.Blob(
                                data=b"fake-png-bytes", mime_type="image/png"
                            )
                        )
                    ]
                )
            )
        ],
        usage_metadata=create_usage(prompt=200, cached=0, candidates=1290, thoughts=0),
    )
    with patch.object(
        media_source.local_source.LocalSource,
        "async_upload_media",
        return_value="media-source://ai_task/image/test.png",
    ):
        await ai_task.async_generate_image(
            hass,
            task_name="Test Image",
            entity_id="ai_task.google_ai_task",
            instructions="Draw a cat",
        )

    _assert_state(hass, "sensor.google_ai_task_input_tokens", "1700")
    _assert_state(hass, "sensor.google_ai_task_output_tokens", "1332")
    # Conversation sensors remain untouched
    for entity_id in CONVERSATION_SENSORS:
        _assert_state(hass, entity_id, "0")


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "mock_init_live_component",
    "mock_live_connect",
)
async def test_live_usage(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_live_session: MockLiveSession,
) -> None:
    """Test Live API deduplicates usage within a step and sums across tool steps."""
    mock_chat_log.mock_tool_results({"live-call-1": "Done"})
    mock_live_session.steps = [
        # Step 1: two messages with cumulative usage_metadata + a tool call;
        # only the final metadata in this step must be added.
        [
            LiveServerMessage(
                server_content=types.LiveServerContent(
                    output_transcription=types.Transcription(text="Checking..."),
                ),
                usage_metadata=UsageMetadata(
                    prompt_token_count=300,
                    cached_content_token_count=100,
                    response_token_count=10,
                    thoughts_token_count=5,
                ),
            ),
            LiveServerMessage(
                tool_call=LiveServerToolCall(
                    function_calls=[
                        FunctionCall(
                            id="live-call-1",
                            name="HassTurnOn",
                            args={"name": "kitchen light"},
                        )
                    ]
                ),
                server_content=types.LiveServerContent(
                    generation_complete=True,
                    turn_complete=True,
                ),
                usage_metadata=UsageMetadata(
                    prompt_token_count=300,
                    cached_content_token_count=100,
                    response_token_count=55,
                    thoughts_token_count=25,
                ),
            ),
        ],
        # Step 2: post-tool-response model step adds its own usage
        [
            LiveServerMessage(
                server_content=types.LiveServerContent(
                    output_transcription=types.Transcription(text="The light is on."),
                    generation_complete=True,
                    turn_complete=True,
                ),
                usage_metadata=UsageMetadata(
                    prompt_token_count=450,
                    tool_use_prompt_token_count=50,
                    cached_content_token_count=200,
                    response_token_count=40,
                    thoughts_token_count=15,
                ),
            ),
        ],
    ]

    await converse(
        hass,
        agent_id="conversation.google_ai_live",
        conversation_id=mock_chat_log.conversation_id,
    )

    mock_live_session.send_tool_response.assert_awaited_once()
    _assert_state(hass, "sensor.google_ai_live_input_tokens", "800")
    _assert_state(hass, "sensor.google_ai_live_cached_input_tokens", "300")
    _assert_state(hass, "sensor.google_ai_live_output_tokens", "95")
    _assert_state(hass, "sensor.google_ai_live_thought_tokens", "40")


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "mock_init_live_component",
    "mock_live_connect",
)
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(API_ERROR_500, id="api_error"),
        pytest.param(TimeoutError(), id="timeout"),
    ],
)
async def test_live_interrupted_usage(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_live_session: MockLiveSession,
    error: Exception,
) -> None:
    """Test Live API retains reported usage when a turn fails before completion."""
    mock_live_session.steps = [
        [
            LiveServerMessage(
                server_content=types.LiveServerContent(
                    output_transcription=types.Transcription(text="Partial..."),
                ),
                usage_metadata=UsageMetadata(
                    prompt_token_count=300,
                    cached_content_token_count=100,
                    response_token_count=20,
                    thoughts_token_count=10,
                ),
            ),
            error,
        ]
    ]

    result = await converse(
        hass,
        agent_id="conversation.google_ai_live",
        conversation_id=mock_chat_log.conversation_id,
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    _assert_state(hass, "sensor.google_ai_live_input_tokens", "300")
    _assert_state(hass, "sensor.google_ai_live_cached_input_tokens", "100")
    _assert_state(hass, "sensor.google_ai_live_output_tokens", "20")
    _assert_state(hass, "sensor.google_ai_live_thought_tokens", "10")


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_init_component")
async def test_stt_generate_content_usage(
    hass: HomeAssistant,
    mock_generate_content: AsyncMock,
) -> None:
    """Test STT generate_content updates STT token usage sensors."""
    mock_generate_content.return_value = GenerateContentResponse(
        candidates=[_text_candidate("Turn on the lights")],
        usage_metadata=create_usage(prompt=400, cached=50, candidates=12, thoughts=5),
    )
    entity: stt.SpeechToTextEntity = hass.data[stt.DOMAIN].get_entity(
        "stt.google_ai_stt"
    )
    result = await entity.async_process_audio_stream(
        stt.SpeechMetadata(
            language="en-US",
            format=stt.AudioFormats.OGG,
            codec=stt.AudioCodecs.OPUS,
            bit_rate=stt.AudioBitRates.BITRATE_16,
            sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        ),
        _async_audio_stream(b"fake-audio"),
    )
    assert result.result is stt.SpeechResultState.SUCCESS
    _assert_state(hass, "sensor.google_ai_stt_input_tokens", "400")
    _assert_state(hass, "sensor.google_ai_stt_cached_input_tokens", "50")
    _assert_state(hass, "sensor.google_ai_stt_output_tokens", "12")
    _assert_state(hass, "sensor.google_ai_stt_thought_tokens", "5")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_stt_interactions_usage(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test STT Interactions API updates STT token usage sensors."""
    stt_subentry = next(
        s for s in mock_config_entry.subentries.values() if s.subentry_type == "stt"
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        stt_subentry,
        data={CONF_CHAT_MODEL: "models/gemini-3.5-transcribe"},
    )
    await setup_integration(hass, mock_config_entry)

    interaction = interactions.Interaction(
        status="completed",
        steps=[
            interactions.ModelOutputStep(
                type="model_output",
                content=[interactions.TextContent(type="text", text="Transcribed")],
            )
        ],
        usage=interactions.Usage(
            total_input_tokens=600,
            total_tool_use_tokens=120,
            total_cached_tokens=80,
            total_output_tokens=15,
            total_thought_tokens=7,
        ),
    )
    entity: stt.SpeechToTextEntity = hass.data[stt.DOMAIN].get_entity(
        "stt.google_ai_stt"
    )
    with patch.object(
        mock_config_entry.runtime_data.aio.interactions,
        "create",
        new_callable=AsyncMock,
        return_value=interaction,
    ):
        result = await entity.async_process_audio_stream(
            stt.SpeechMetadata(
                language="en-US",
                format=stt.AudioFormats.OGG,
                codec=stt.AudioCodecs.OPUS,
                bit_rate=stt.AudioBitRates.BITRATE_16,
                sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
                channel=stt.AudioChannels.CHANNEL_MONO,
            ),
            _async_audio_stream(b"fake-audio"),
        )

    assert result.result is stt.SpeechResultState.SUCCESS
    _assert_state(hass, "sensor.google_ai_stt_input_tokens", "720")
    _assert_state(hass, "sensor.google_ai_stt_cached_input_tokens", "80")
    _assert_state(hass, "sensor.google_ai_stt_output_tokens", "15")
    _assert_state(hass, "sensor.google_ai_stt_thought_tokens", "7")


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_init_component")
async def test_tts_usage(
    hass: HomeAssistant,
    mock_generate_content: AsyncMock,
) -> None:
    """Test TTS generation updates TTS token usage sensors."""
    mock_generate_content.return_value = GenerateContentResponse(
        candidates=[
            Candidate(
                content=Content(
                    parts=[
                        Part(
                            inline_data=types.Blob(
                                data=b"raw-audio-bytes",
                                mime_type="audio/L16;rate=24000",
                            )
                        )
                    ]
                )
            )
        ],
        usage_metadata=create_usage(prompt=35, cached=0, candidates=250, thoughts=0),
    )
    tts_entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")
    fmt, data = await tts_entity.async_get_tts_audio(
        "Hello world", "en-US", {"voice": "zephyr"}
    )
    assert fmt == "wav"
    assert data
    _assert_state(hass, "sensor.google_ai_tts_input_tokens", "35")
    _assert_state(hass, "sensor.google_ai_tts_output_tokens", "250")

    # Even if extraction fails after API response, billed usage is still counted
    mock_generate_content.return_value = GenerateContentResponse(
        candidates=[],
        usage_metadata=create_usage(prompt=15, cached=0, candidates=0, thoughts=0),
    )
    with pytest.raises(HomeAssistantError):
        await tts_entity.async_get_tts_audio(
            "Hello world", "en-US", {"voice": "zephyr"}
        )
    _assert_state(hass, "sensor.google_ai_tts_input_tokens", "50")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_restore_usage(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_send_message_stream: AsyncMock,
) -> None:
    """Test the counter restores its previous state and continues accumulating."""
    entity_id = "sensor.google_ai_conversation_input_tokens"
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(entity_id, ""),
                {"native_value": 100000, "native_unit_of_measurement": "tokens"},
            ),
            (
                State("sensor.google_ai_conversation_output_tokens", ""),
                {"native_value": None, "native_unit_of_measurement": "tokens"},
            ),
        ),
    )

    await setup_integration(hass, mock_config_entry)

    _assert_state(hass, entity_id, "100000")
    _assert_state(hass, "sensor.google_ai_conversation_output_tokens", "0")

    mock_send_message_stream.return_value = [
        [
            GenerateContentResponse(
                candidates=[_text_candidate("Hi!", FinishReason.STOP)],
                usage_metadata=create_usage(),
            )
        ]
    ]
    await converse(hass)

    _assert_state(hass, entity_id, "101500")
    _assert_state(hass, "sensor.google_ai_conversation_output_tokens", "42")


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_init_component")
async def test_evaluation_usage(
    hass: HomeAssistant,
) -> None:
    """Test AI task evaluation updates evaluation token usage sensors."""
    decision_response = CreateDecisionResponse.model_validate(
        {
            "answers": {
                "delivered": {"type": "noul", "noul": 0.97, "confidence": 0.97}
            },
            "usage": interactions.Usage(
                total_input_tokens=400,
                total_tool_use_tokens=50,
                total_cached_tokens=80,
                total_output_tokens=0,
                total_thought_tokens=0,
            ),
        }
    )
    questions = {
        "delivered": {"type": "noul", "instructions": "Was a package delivered?"}
    }
    with patch(
        "google.genai._gaos.decisions.AsyncDecisions.create",
        new_callable=AsyncMock,
        return_value=decision_response,
    ) as mock_decisions:
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.google_ai_evaluation",
            state="Delivered",
            questions=questions,
        )
        _assert_state(hass, "sensor.google_ai_evaluation_input_tokens", "450")
        _assert_state(hass, "sensor.google_ai_evaluation_cached_input_tokens", "80")
        _assert_state(hass, "sensor.google_ai_evaluation_output_tokens", "0")
        _assert_state(hass, "sensor.google_ai_evaluation_thought_tokens", "0")

        # Even if prompt feedback blocks the response, billed usage is still counted
        mock_decisions.return_value = CreateDecisionResponse.model_validate(
            {
                "prompt_feedback": {"block_reason": "SAFETY"},
                "usage": interactions.Usage(total_input_tokens=100),
            }
        )
        with pytest.raises(HomeAssistantError):
            await ai_task.async_evaluate(
                hass,
                task_name="Delivery",
                entity_id="ai_task.google_ai_evaluation",
                state="Delivered",
                questions=questions,
            )

    _assert_state(hass, "sensor.google_ai_evaluation_input_tokens", "550")
