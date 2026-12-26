"""Test AI Task structured data generation."""

from collections.abc import AsyncGenerator, Awaitable, Callable
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from openai import OpenAIError
from openai.types.chat import ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import (
    Choice as ChunkChoice,
    ChoiceDelta,
    ChoiceDeltaToolCall,
    ChoiceDeltaToolCallFunction,
)
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import ai_task, media_source
from homeassistant.components.open_router.const import (
    CONF_INCLUDE_STRUCTURED_MODELS,
    CONF_INPUT_MODALITIES,
    CONF_OUTPUT_MODALITIES,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_MODEL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, selector

from . import get_subentry_id, setup_integration
from .conftest import get_generator_from_data

QUESTIONS: dict[str, ai_task.EvaluationQuestion] = {
    "delivered": {"type": "noul", "instructions": "Was a package delivered?"},
    "location": {
        "type": "choice",
        "instructions": "Where was the package left?",
        "criteria": {"door": "At the front door", "other": "Somewhere else"},
    },
    "attention": {
        "type": "score",
        "instructions": "How urgent is it?",
        "criteria": ["Not urgent", "Somewhat urgent", "Urgent"],
    },
}
EVALUATION_RESPONSE = {
    "delivered": {"noul": 0.97},
    "location": {
        "choice": "door",
        "probabilities": {"door": 0.9, "other": 0.1},
    },
    "attention": {"score": 0.15, "probabilities": [0.9, 0.05, 0.05]},
}
DECISIONS_RESPONSE = {
    "model": "typesafe/jev-1.14-20261014",
    "answers": {
        "delivered": {"type": "noul", "noul": 0.97},
        "location": {
            "type": "choice",
            "choice": "door",
            "probabilities": {"door": 0.9, "other": 0.1},
            "confidence": 0.9,
        },
        "attention": {
            "type": "score",
            "score": 0.15,
            "probabilities": {"0": 0.9, "1": 0.05, "2": 0.05},
            "legend": {"0": "Not urgent", "1": "Somewhat urgent", "2": "Urgent"},
            "confidence": 0.5,
            "evidence": [],
        },
    },
    "usage": {"input_tokens": 10, "output_tokens": 0, "cost": 0.0001},
}


def _evaluation_completion(content: str) -> AsyncGenerator[ChatCompletionChunk]:
    """Build a streamed chat completion carrying an evaluation answer."""
    return get_generator_from_data(
        [
            ChatCompletionChunk.model_construct(
                id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
                choices=[
                    ChunkChoice.model_construct(
                        finish_reason="stop",
                        index=0,
                        delta=ChoiceDelta(
                            content=content,
                            role="assistant",
                        ),
                    )
                ],
                created=1700000000,
                model="deepseek/deepseek-v4.1-flash-1017",
                object="chat.completion.chunk",
                system_fingerprint=None,
            )
        ]
    )


@pytest.fixture
async def evaluation_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_open_router_client: AsyncMock,
) -> str:
    """Create an AI task evaluation entity through the user flow."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "ai_task_evaluate"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_INCLUDE_STRUCTURED_MODELS: True}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL: "deepseek/deepseek-v4.1-flash-1017"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    return "ai_task.deepseek_deepseek_v4_1_flash_1017"


@pytest.fixture
async def decision_evaluation_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_open_router_client: AsyncMock,
) -> str:
    """Create an AI task evaluation entity using a decisions model."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "ai_task_evaluate"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_INCLUDE_STRUCTURED_MODELS: False}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL: "typesafe/jev-1.14"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    return "ai_task.typesafe_jev_1_14"


def _image_completion(
    images: list[dict[str, Any]] | None, content: str | None = None
) -> AsyncGenerator[ChatCompletionChunk]:
    """Build a streamed chat completion carrying generated images."""
    return get_generator_from_data(
        [
            ChatCompletionChunk.model_construct(
                id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
                choices=[
                    ChunkChoice.model_construct(
                        finish_reason="stop",
                        index=0,
                        delta=ChoiceDelta(
                            content=content,
                            role="assistant",
                            images=images,
                        ),
                    )
                ],
                created=1700000000,
                model="google/gemini-2.5-flash-image",
                object="chat.completion.chunk",
                system_fingerprint=None,
            )
        ]
    )


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch(
        "homeassistant.components.open_router.PLATFORMS",
        [Platform.AI_TASK],
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_generate_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task data generation."""
    await setup_integration(hass, mock_config_entry)

    entity_id = "ai_task.gemini_2_5_flash_image"

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=get_generator_from_data(
            [
                ChatCompletionChunk.model_construct(
                    id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
                    choices=[
                        ChunkChoice.model_construct(
                            finish_reason="stop",
                            index=0,
                            delta=ChoiceDelta(
                                content="The test data",
                                role="assistant",
                            ),
                        )
                    ],
                    created=1700000000,
                    model="x-ai/grok-3",
                    object="chat.completion.chunk",
                    system_fingerprint=None,
                )
            ]
        )
    )

    result = await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id=entity_id,
        instructions="Generate test data",
    )

    assert result.data == "The test data"


async def test_generate_structured_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task structured data generation."""
    await setup_integration(hass, mock_config_entry)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=get_generator_from_data(
            [
                ChatCompletionChunk.model_construct(
                    id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
                    choices=[
                        ChunkChoice.model_construct(
                            finish_reason="stop",
                            index=0,
                            delta=ChoiceDelta(
                                content='{"characters": ["Mario", "Luigi"]}',
                                role="assistant",
                            ),
                        )
                    ],
                    created=1700000000,
                    model="x-ai/grok-3",
                    object="chat.completion.chunk",
                    system_fingerprint=None,
                )
            ]
        )
    )

    result = await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id="ai_task.gemini_2_5_flash_image",
        instructions="Generate test data",
        structure=probatio.Schema(
            {
                probatio.Required("characters"): selector.selector(
                    {
                        "text": {
                            "multiple": True,
                        }
                    }
                )
            },
        ),
    )

    assert result.data == {"characters": ["Mario", "Luigi"]}
    assert mock_openai_client.chat.completions.create.call_args.kwargs[
        "extra_body"
    ] == {
        "provider": {"require_parameters": True},
        "session_id": result.conversation_id,
    }
    assert mock_openai_client.chat.completions.create.call_args_list[0][1][
        "response_format"
    ] == {
        "json_schema": {
            "name": "test_task",
            "schema": {
                "properties": {
                    "characters": {
                        "items": {"type": "string"},
                        "type": "array",
                    }
                },
                "required": ["characters"],
                "type": "object",
                "additionalProperties": False,
            },
            "strict": True,
        },
        "type": "json_schema",
    }


async def test_generate_invalid_structured_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task with invalid JSON response."""
    await setup_integration(hass, mock_config_entry)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=get_generator_from_data(
            [
                ChatCompletionChunk.model_construct(
                    id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
                    choices=[
                        ChunkChoice.model_construct(
                            finish_reason="stop",
                            index=0,
                            delta=ChoiceDelta(
                                content="INVALID JSON RESPONSE",
                                role="assistant",
                            ),
                        )
                    ],
                    created=1700000000,
                    model="x-ai/grok-3",
                    object="chat.completion.chunk",
                    system_fingerprint=None,
                )
            ]
        )
    )

    with pytest.raises(
        HomeAssistantError, match="Error with OpenRouter structured response"
    ):
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id="ai_task.gemini_2_5_flash_image",
            instructions="Generate test data",
            structure=probatio.Schema(
                {
                    probatio.Required("characters"): selector.selector(
                        {
                            "text": {
                                "multiple": True,
                            }
                        }
                    )
                },
            ),
        )


async def test_generate_data_empty_response(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task raises HomeAssistantError when API returns empty choices."""
    await setup_integration(hass, mock_config_entry)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=get_generator_from_data(
            [
                ChatCompletionChunk.model_construct(
                    id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
                    choices=[],
                    created=1700000000,
                    model="x-ai/grok-3",
                    object="chat.completion.chunk",
                    system_fingerprint=None,
                )
            ]
        )
    )

    with pytest.raises(
        HomeAssistantError, match="OpenRouter returned an empty response"
    ):
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id="ai_task.gemini_2_5_flash_image",
            instructions="Generate test data",
        )


async def test_generate_data_with_attachments(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task data generation with attachments."""
    await setup_integration(hass, mock_config_entry)

    entity_id = "ai_task.gemini_2_5_flash_image"

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=get_generator_from_data(
            [
                ChatCompletionChunk.model_construct(
                    id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
                    choices=[
                        ChunkChoice.model_construct(
                            finish_reason="stop",
                            index=0,
                            delta=ChoiceDelta(
                                content="Hi there!",
                                role="assistant",
                            ),
                        )
                    ],
                    created=1700000000,
                    model="x-ai/grok-3",
                    object="chat.completion.chunk",
                    system_fingerprint=None,
                )
            ]
        )
    )

    # Test with attachments
    with (
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            side_effect=[
                media_source.PlayMedia(
                    url="http://example.com/doorbell_snapshot.jpg",
                    mime_type="image/jpeg",
                    path=Path("doorbell_snapshot.jpg"),
                ),
                media_source.PlayMedia(
                    url="http://example.com/context.pdf",
                    mime_type="application/pdf",
                    path=Path("context.pdf"),
                ),
            ],
        ),
        patch("pathlib.Path.exists", return_value=True),
        patch(
            "homeassistant.components.open_router.entity.guess_file_type",
            return_value=("image/jpeg", None),
        ),
        patch("pathlib.Path.read_bytes", return_value=b"fake_image_data"),
    ):
        result = await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id=entity_id,
            instructions="Test prompt",
            attachments=[
                {"media_content_id": "media-source://media/doorbell_snapshot.jpg"},
                {"media_content_id": "media-source://media/context.pdf"},
            ],
        )

    assert result.data == "Hi there!"

    # Verify that the create was called with the correct parameters
    # The last call should have the user message with attachments
    call_args = mock_openai_client.chat.completions.create.call_args
    assert call_args is not None

    # Check that the input includes the attachments
    input_messages = call_args[1]["messages"]
    assert len(input_messages) > 0

    # Find the user message with attachments
    user_message_with_attachments = input_messages[-2]

    assert user_message_with_attachments is not None
    assert len(user_message_with_attachments["content"]) == 3  # Text + attachments
    assert user_message_with_attachments["content"] == [
        {"type": "text", "text": "Test prompt"},
        {
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64,ZmFrZV9pbWFnZV9kYXRh"},
        },
        {
            "type": "image_url",
            "image_url": {"url": "data:application/pdf;base64,ZmFrZV9pbWFnZV9kYXRh"},
        },
    ]


@pytest.mark.parametrize(
    ("output_modalities", "supports_image"),
    [
        (["text", "image"], True),
        (["text"], False),
    ],
)
@pytest.mark.usefixtures("mock_openai_client")
async def test_generate_image_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    supports_image: bool,
) -> None:
    """Test GENERATE_IMAGE is advertised only for image-capable models."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("ai_task.gemini_2_5_flash_image")
    assert state is not None
    features = ai_task.AITaskEntityFeature(state.attributes["supported_features"])
    assert (ai_task.AITaskEntityFeature.GENERATE_IMAGE in features) is supports_image


async def test_generate_image(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task image generation."""
    await setup_integration(hass, mock_config_entry)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_image_completion(
            [
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,aGVsbG8="},
                }
            ]
        )
    )

    with patch.object(
        media_source.local_source.LocalSource,
        "async_upload_media",
        return_value="media-source://ai_task/image/2025-06-14_225900_test_task.png",
    ) as mock_upload_media:
        result = await ai_task.async_generate_image(
            hass,
            task_name="Test Task",
            entity_id="ai_task.gemini_2_5_flash_image",
            instructions="Generate a test image",
        )

    assert result["mime_type"] == "image/png"
    assert result["model"] == "google/gemini-2.5-flash-image"

    image_data = mock_upload_media.call_args[0][1]
    assert image_data.file.getvalue() == b"hello"
    assert image_data.content_type == "image/png"

    call_kwargs = mock_openai_client.chat.completions.create.call_args[1]
    assert call_kwargs["extra_body"]["modalities"] == ["image", "text"]


async def test_generate_image_no_image(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task image generation raises when no image is returned."""
    await setup_integration(hass, mock_config_entry)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_image_completion(None, content="I cannot generate that image")
    )

    with pytest.raises(HomeAssistantError, match="OpenRouter did not return an image"):
        await ai_task.async_generate_image(
            hass,
            task_name="Test Task",
            entity_id="ai_task.gemini_2_5_flash_image",
            instructions="Generate a test image",
        )


@pytest.mark.parametrize(
    "images",
    [
        pytest.param([{"type": "image_url"}], id="missing_url"),
        pytest.param(
            [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}],
            id="not_a_data_uri",
        ),
        pytest.param(
            [{"type": "image_url", "image_url": {"url": "data:;base64,aGVsbG8="}}],
            id="empty_mime_type",
        ),
    ],
)
async def test_generate_image_invalid_image(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    images: list[dict[str, Any]],
) -> None:
    """Test AI Task image generation raises on a malformed image response."""
    await setup_integration(hass, mock_config_entry)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_image_completion(images)
    )

    with pytest.raises(
        HomeAssistantError, match="OpenRouter returned an invalid image"
    ):
        await ai_task.async_generate_image(
            hass,
            task_name="Test Task",
            entity_id="ai_task.gemini_2_5_flash_image",
            instructions="Generate a test image",
        )


async def test_generate_data_api_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task raises when the API call fails."""
    await setup_integration(hass, mock_config_entry)

    mock_openai_client.chat.completions.create = AsyncMock(
        side_effect=OpenAIError("boom")
    )

    with pytest.raises(
        HomeAssistantError,
        match="Error communicating with the OpenRouter API: boom",
    ) as exc_info:
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id="ai_task.gemini_2_5_flash_image",
            instructions="Generate test data",
        )
    assert exc_info.value.translation_key == "api_error"


async def test_generate_data_invalid_tool_arguments(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task raises when the tool arguments are not valid JSON."""
    await setup_integration(hass, mock_config_entry)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=get_generator_from_data(
            [
                ChatCompletionChunk.model_construct(
                    id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
                    choices=[
                        ChunkChoice.model_construct(
                            finish_reason="tool_calls",
                            index=0,
                            delta=ChoiceDelta(
                                role="assistant",
                                tool_calls=[
                                    ChoiceDeltaToolCall(
                                        index=0,
                                        id="call_call_1",
                                        type="function",
                                        function=ChoiceDeltaToolCallFunction(
                                            name="test_tool",
                                            arguments='{"param1"',
                                        ),
                                    )
                                ],
                            ),
                        )
                    ],
                    created=1700000000,
                    model="x-ai/grok-3",
                    object="chat.completion.chunk",
                    system_fingerprint=None,
                )
            ]
        )
    )

    with pytest.raises(
        HomeAssistantError, match="OpenRouter returned invalid tool arguments"
    ) as exc_info:
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id="ai_task.gemini_2_5_flash_image",
            instructions="Generate test data",
        )
    assert exc_info.value.translation_key == "tool_args_parse_error"


@pytest.mark.parametrize(
    ("exists", "mime_type", "translation_key", "message"),
    [
        pytest.param(
            False,
            "image/jpeg",
            "file_not_found",
            "`context.txt` does not exist",
            id="file_not_found",
        ),
        pytest.param(
            True,
            "text/plain",
            "unsupported_file_type",
            "Only images and PDF are supported by the OpenRouter API, "
            "`context.txt` is not an image file or PDF",
            id="unsupported_file_type",
        ),
    ],
)
@pytest.mark.usefixtures("mock_openai_client")
async def test_generate_data_invalid_attachment(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    exists: bool,
    mime_type: str,
    translation_key: str,
    message: str,
) -> None:
    """Test AI Task raises on attachments that cannot be sent."""
    await setup_integration(hass, mock_config_entry)

    with (
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            return_value=media_source.PlayMedia(
                url="http://example.com/context.txt",
                mime_type=mime_type,
                path=Path("context.txt"),
            ),
        ),
        patch("pathlib.Path.exists", return_value=exists),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id="ai_task.gemini_2_5_flash_image",
            instructions="Test prompt",
            attachments=[{"media_content_id": "media-source://media/context.txt"}],
        )
    assert exc_info.value.translation_key == translation_key
    assert str(exc_info.value) == message


@pytest.mark.parametrize(
    "generate",
    [
        pytest.param(ai_task.async_generate_data, id="generate_data"),
        pytest.param(ai_task.async_generate_image, id="generate_image"),
    ],
)
@pytest.mark.usefixtures("mock_openai_client")
async def test_response_not_found(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    generate: Callable[..., Awaitable[Any]],
) -> None:
    """Test AI Task raises when the chat log does not end with a response."""
    await setup_integration(hass, mock_config_entry)

    with (
        patch(
            "homeassistant.components.open_router.ai_task."
            "OpenRouterAITaskEntity._async_handle_chat_log",
        ),
        pytest.raises(
            HomeAssistantError,
            match="Last content in chat log is not an AssistantContent",
        ) as exc_info,
    ):
        await generate(
            hass,
            task_name="Test Task",
            entity_id="ai_task.gemini_2_5_flash_image",
            instructions="Test prompt",
        )
    assert exc_info.value.translation_key == "response_not_found"


@pytest.mark.usefixtures("evaluation_entity")
@pytest.mark.parametrize(
    ("state", "expected_state"),
    [
        pytest.param("Delivered at the door", "Delivered at the door", id="text"),
        pytest.param({"count": 2}, '{"count":2}', id="json"),
    ],
)
async def test_evaluate(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    state: Any,
    expected_state: str,
) -> None:
    """Test evaluation answers all question types through structured output."""
    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_evaluation_completion(json.dumps(EVALUATION_RESPONSE))
    )

    result = await ai_task.async_evaluate(
        hass,
        task_name="Delivery",
        entity_id="ai_task.deepseek_deepseek_v4_1_flash_1017",
        state=state,
        questions=QUESTIONS,
    )

    assert result.answers == {
        "delivered": ai_task.NoulAnswer(noul=0.97),
        "location": ai_task.ChoiceAnswer(
            choice="door", probabilities={"door": 0.9, "other": 0.1}
        ),
        "attention": ai_task.ScoreAnswer(score=0.15, probabilities=[0.9, 0.05, 0.05]),
    }
    call_kwargs = mock_openai_client.chat.completions.create.call_args.kwargs
    assert call_kwargs["model"] == "deepseek/deepseek-v4.1-flash-1017"
    assert call_kwargs["stream"] is True
    assert call_kwargs["extra_body"]["provider"] == {"require_parameters": True}
    response_format = call_kwargs["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["name"] == "delivery"
    assert response_format["json_schema"]["strict"] is True
    schema = response_format["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["delivered", "location", "attention"]
    assert schema["properties"]["delivered"] == {
        "type": "object",
        "properties": {"noul": {"type": "number", "minimum": 0, "maximum": 1}},
        "required": ["noul"],
        "additionalProperties": False,
    }
    assert schema["properties"]["location"]["properties"]["choice"]["enum"] == [
        "door",
        "other",
    ]
    assert schema["properties"]["attention"]["properties"]["score"]["maximum"] == 2
    assert (
        schema["properties"]["attention"]["properties"]["probabilities"]["minItems"]
        == 3
    )
    messages = call_kwargs["messages"]
    assert [message["role"] for message in messages] == ["system", "user"]
    user_prompt = messages[1]["content"]
    assert "Question ID: delivered" in user_prompt
    assert "Was a package delivered?" in user_prompt
    assert "- door: At the front door" in user_prompt
    assert "- 2: Urgent" in user_prompt
    assert f"State:\n{expected_state}" in user_prompt
    assert "extra fields" in messages[0]["content"].lower()


@pytest.mark.usefixtures("evaluation_entity")
@pytest.mark.parametrize(
    "content_type",
    [
        "image/jpeg",
        "image/jpg",
        "IMAGE/JPEG",
        "image/jpeg; charset=binary",
    ],
)
@pytest.mark.parametrize(
    "state",
    [
        pytest.param(None, id="image-only"),
        pytest.param("Look at the front door", id="image-and-state"),
    ],
)
async def test_evaluate_with_attachments(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    content_type: str,
    state: str | None,
) -> None:
    """Test camera snapshots are sent as normalized image parts."""
    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_evaluation_completion(json.dumps(EVALUATION_RESPONSE))
    )

    with patch(
        "homeassistant.components.media_source.async_get_media_image",
        return_value=media_source.MediaImage(
            mime_type=content_type, content=b"camera image"
        ),
    ):
        result = await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.deepseek_deepseek_v4_1_flash_1017",
            state=state,
            questions=QUESTIONS,
            attachments=[
                {
                    "media_content_id": "media-source://camera/camera.front_door",
                    "media_content_type": "application/vnd.apple.mpegurl",
                }
            ],
        )

    assert result.answers["delivered"] == ai_task.NoulAnswer(noul=0.97)
    user_content = mock_openai_client.chat.completions.create.call_args.kwargs[
        "messages"
    ][1]["content"]
    assert isinstance(user_content, list)
    assert user_content[0]["type"] == "text"
    assert "Question ID: delivered" in user_content[0]["text"]
    if state is None:
        assert "State:" not in user_content[0]["text"]
    else:
        assert f"State:\n{state}" in user_content[0]["text"]
    assert user_content[1] == {
        "type": "image_url",
        "image_url": {"url": "data:image/jpeg;base64,Y2FtZXJhIGltYWdl"},
    }


def _with_answer(question_id: str, answer: Any) -> dict[str, Any]:
    """Return an evaluation response with one answer replaced."""
    return {**EVALUATION_RESPONSE, question_id: answer}


@pytest.mark.usefixtures("evaluation_entity")
@pytest.mark.parametrize(
    "response",
    [
        pytest.param(
            {
                "delivered": EVALUATION_RESPONSE["delivered"],
                "location": EVALUATION_RESPONSE["location"],
            },
            id="missing-question",
        ),
        pytest.param(
            _with_answer("extra", {"noul": 0.5}),
            id="unknown-question",
        ),
        pytest.param(
            _with_answer(
                "location",
                {
                    "choice": "garage",
                    "probabilities": {"door": 0.9, "other": 0.1},
                },
            ),
            id="unknown-choice",
        ),
        pytest.param(
            _with_answer(
                "location",
                {
                    "choice": "door",
                    "probabilities": {"door": 0.9, "garage": 0.1},
                },
            ),
            id="unknown-probability-key",
        ),
        pytest.param(
            _with_answer(
                "attention",
                {"score": 0.15, "probabilities": [0.5, 0.5]},
            ),
            id="wrong-probability-count",
        ),
        pytest.param(
            _with_answer("delivered", {"noul": 1.2}),
            id="noul-out-of-range",
        ),
        pytest.param(
            _with_answer(
                "location",
                {
                    "choice": "door",
                    "probabilities": {"door": 1.1, "other": -0.1},
                },
            ),
            id="probability-out-of-range",
        ),
        pytest.param(
            _with_answer(
                "location",
                {
                    "choice": "door",
                    "probabilities": {"door": 0.5, "other": 0.1},
                },
            ),
            id="probabilities-do-not-sum-to-one",
        ),
        pytest.param(
            _with_answer(
                "attention",
                {"score": 3, "probabilities": [0.9, 0.05, 0.05]},
            ),
            id="score-out-of-range",
        ),
        pytest.param(
            _with_answer(
                "delivered",
                {"noul": 0.5, "unexpected": True},
            ),
            id="unexpected-field",
        ),
    ],
)
async def test_evaluate_invalid_response(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    response: dict[str, Any],
) -> None:
    """Test malformed evaluation responses raise a translated error."""
    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_evaluation_completion(json.dumps(response))
    )

    with pytest.raises(
        HomeAssistantError,
        match="OpenRouter returned an invalid evaluation response",
    ) as exc_info:
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.deepseek_deepseek_v4_1_flash_1017",
            state="Delivered",
            questions=QUESTIONS,
        )
    assert exc_info.value.translation_key == "invalid_evaluation_response"


@pytest.mark.usefixtures("evaluation_entity")
async def test_evaluate_invalid_json(
    hass: HomeAssistant, mock_openai_client: AsyncMock
) -> None:
    """Test a non-JSON evaluation response raises a translated error."""
    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_evaluation_completion("INVALID JSON")
    )

    with pytest.raises(
        HomeAssistantError,
        match="OpenRouter returned an invalid evaluation response",
    ) as exc_info:
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.deepseek_deepseek_v4_1_flash_1017",
            state="Delivered",
            questions=QUESTIONS,
        )
    assert exc_info.value.translation_key == "invalid_evaluation_response"


@pytest.mark.usefixtures("evaluation_entity")
async def test_evaluate_unsupported_attachment(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    tmp_path: Path,
) -> None:
    """Test non-image attachments are rejected before calling the API."""
    with (
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            return_value=media_source.PlayMedia(
                url="/media/audio.wav",
                mime_type="audio/wav",
                path=tmp_path / "audio.wav",
            ),
        ),
        pytest.raises(
            HomeAssistantError,
            match="Only JPEG, PNG, WebP, and GIF image attachments are supported",
        ) as exc_info,
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.deepseek_deepseek_v4_1_flash_1017",
            questions=QUESTIONS,
            attachments=[
                {
                    "media_content_id": "media-source://media_source/local/audio.wav",
                    "media_content_type": "audio/wav",
                }
            ],
        )
    assert exc_info.value.translation_key == "unsupported_evaluation_attachment"
    mock_openai_client.chat.completions.create.assert_not_called()


@pytest.mark.usefixtures("evaluation_entity")
async def test_evaluate_unreadable_attachment(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    tmp_path: Path,
) -> None:
    """Test an unreadable image attachment raises a translated error."""
    with (
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            return_value=media_source.PlayMedia(
                url="/media/missing.jpg",
                mime_type="image/jpeg",
                path=tmp_path / "missing.jpg",
            ),
        ),
        pytest.raises(
            HomeAssistantError,
            match="Unable to read evaluation attachment",
        ) as exc_info,
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.deepseek_deepseek_v4_1_flash_1017",
            questions=QUESTIONS,
            attachments=[
                {
                    "media_content_id": "media-source://media_source/local/missing.jpg",
                    "media_content_type": "image/jpeg",
                }
            ],
        )
    assert exc_info.value.translation_key == "attachment_read_error"
    mock_openai_client.chat.completions.create.assert_not_called()


@pytest.mark.usefixtures("evaluation_entity")
async def test_evaluate_api_error(
    hass: HomeAssistant, mock_openai_client: AsyncMock
) -> None:
    """Test OpenRouter API errors are translated."""
    mock_openai_client.chat.completions.create = AsyncMock(
        side_effect=OpenAIError("boom")
    )

    with pytest.raises(
        HomeAssistantError,
        match="Error communicating with the OpenRouter API: boom",
    ) as exc_info:
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.deepseek_deepseek_v4_1_flash_1017",
            state="Delivered",
            questions=QUESTIONS,
        )
    assert exc_info.value.translation_key == "api_error"


async def test_create_evaluation_entity_and_service(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_open_router_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the evaluation subentry flow, preferred entity, and service call."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "ai_task_evaluate"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_INCLUDE_STRUCTURED_MODELS: True}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "model"
    assert result["data_schema"].schema["model"].config["options"] == [
        {"value": "typesafe/jev-1.14", "label": "TypeSafe: Jev 1.14"},
        {"value": "openai/gpt-4", "label": "OpenAI: GPT-4"},
        {
            "value": "google/gemini-2.5-flash-image",
            "label": "Google: Gemini 2.5 Flash Image",
        },
        {
            "value": "deepseek/deepseek-v4.1-flash-1017",
            "label": "DeepSeek: DeepSeek V4.1 Flash 1017",
        },
        {"value": "openrouter/auto", "label": "Auto Router"},
        {"value": "openai/gpt-oss-20b", "label": "OpenAI: gpt-oss-20b"},
    ]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL: "deepseek/deepseek-v4.1-flash-1017"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "DeepSeek: DeepSeek V4.1 Flash 1017"
    assert result["data"] == {
        CONF_MODEL: "deepseek/deepseek-v4.1-flash-1017",
        CONF_INPUT_MODALITIES: ["text", "image"],
        CONF_OUTPUT_MODALITIES: ["text"],
    }
    await hass.async_block_till_done()

    entity_id = "ai_task.deepseek_deepseek_v4_1_flash_1017"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["supported_features"] == 10
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.config_subentry_id == get_subentry_id(
        mock_config_entry, "ai_task_evaluate"
    )

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "ai_task/preferences/set", "evaluate_entity_id": entity_id}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"]["evaluate_entity_id"] == entity_id

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_evaluation_completion(json.dumps(EVALUATION_RESPONSE))
    )
    response = await hass.services.async_call(
        "ai_task",
        "evaluate",
        {
            "task_name": "Delivery",
            "state": "Your package was left at the front door.",
            "questions": QUESTIONS,
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "answers": {
            "delivered": {"type": "noul", "noul": 0.97},
            "location": {
                "type": "choice",
                "choice": "door",
                "probabilities": {"door": 0.9, "other": 0.1},
            },
            "attention": {
                "type": "score",
                "score": 0.15,
                "probabilities": [0.9, 0.05, 0.05],
            },
        }
    }


@pytest.mark.usefixtures("decision_evaluation_entity")
async def test_evaluate_decisions(
    hass: HomeAssistant, mock_openai_client: AsyncMock
) -> None:
    """Test evaluation uses the OpenRouter Decisions API for a decision model."""
    mock_openai_client.post = AsyncMock(return_value=DECISIONS_RESPONSE)

    result = await ai_task.async_evaluate(
        hass,
        task_name="Delivery",
        entity_id="ai_task.typesafe_jev_1_14",
        state="Delivered at the door",
        questions=QUESTIONS,
    )

    assert result.answers == {
        "delivered": ai_task.NoulAnswer(noul=0.97),
        "location": ai_task.ChoiceAnswer(
            choice="door", probabilities={"door": 0.9, "other": 0.1}
        ),
        "attention": ai_task.ScoreAnswer(score=0.15, probabilities=[0.9, 0.05, 0.05]),
    }
    call = mock_openai_client.post.call_args
    assert call.args[0] == "/decisions"
    body = call.kwargs["body"]
    assert body["model"] == "typesafe/jev-1.14"
    assert body["state"] == "Delivered at the door"
    assert body["questions"] == QUESTIONS
    assert isinstance(body["session_id"], str)
    assert call.kwargs["options"]["headers"]["X-Title"] == "Home Assistant"
    mock_openai_client.chat.completions.create.assert_not_called()


@pytest.mark.usefixtures("decision_evaluation_entity")
@pytest.mark.parametrize(
    "state",
    [
        pytest.param(None, id="image-only"),
        pytest.param("Look at the front door", id="image-and-state"),
    ],
)
async def test_evaluate_decisions_with_attachments(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    state: str | None,
) -> None:
    """Test decisions image attachments are sent as state content parts."""
    mock_openai_client.post = AsyncMock(return_value=DECISIONS_RESPONSE)

    with patch(
        "homeassistant.components.media_source.async_get_media_image",
        return_value=media_source.MediaImage(
            mime_type="image/jpg", content=b"camera image"
        ),
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.typesafe_jev_1_14",
            state=state,
            questions=QUESTIONS,
            attachments=[
                {
                    "media_content_id": "media-source://camera/camera.front_door",
                    "media_content_type": "application/vnd.apple.mpegurl",
                }
            ],
        )

    expected_state = [] if state is None else [state]
    assert mock_openai_client.post.call_args.kwargs["body"]["state"] == [
        *expected_state,
        {
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64,Y2FtZXJhIGltYWdl"},
        },
    ]


def _decisions_response(answers: dict[str, Any]) -> dict[str, Any]:
    """Return a decisions response with the provided answers."""
    return {**DECISIONS_RESPONSE, "answers": answers}


def _decisions_with_answer(question_id: str, answer: dict[str, Any]) -> dict[str, Any]:
    """Return a decisions response with one answer replaced."""
    return _decisions_response({**DECISIONS_RESPONSE["answers"], question_id: answer})


@pytest.mark.usefixtures("decision_evaluation_entity")
@pytest.mark.parametrize(
    "response",
    [
        pytest.param(
            _decisions_with_answer("delivered", {"type": "refusal"}),
            id="refusal",
        ),
        pytest.param(
            _decisions_with_answer(
                "delivered",
                {
                    **DECISIONS_RESPONSE["answers"]["delivered"],
                    "unexpected": True,
                },
            ),
            id="unexpected-noul-field",
        ),
        pytest.param(
            _decisions_with_answer(
                "location",
                {
                    **DECISIONS_RESPONSE["answers"]["location"],
                    "unexpected": True,
                },
            ),
            id="unexpected-choice-field",
        ),
        pytest.param(
            _decisions_with_answer(
                "attention",
                {
                    **DECISIONS_RESPONSE["answers"]["attention"],
                    "unexpected": True,
                },
            ),
            id="unexpected-score-field",
        ),
        pytest.param(
            _decisions_with_answer("delivered", {"type": "choice", "noul": 0.5}),
            id="wrong-answer-type",
        ),
        pytest.param(
            _decisions_with_answer("delivered", {"type": "noul", "noul": 1.2}),
            id="noul-out-of-range",
        ),
        pytest.param(
            _decisions_response(
                {
                    "delivered": DECISIONS_RESPONSE["answers"]["delivered"],
                    "location": DECISIONS_RESPONSE["answers"]["location"],
                }
            ),
            id="missing-question",
        ),
        pytest.param(
            _decisions_with_answer("extra", {"type": "noul", "noul": 0.5}),
            id="unknown-question",
        ),
        pytest.param(
            _decisions_with_answer(
                "location",
                {
                    "type": "choice",
                    "choice": "garage",
                    "probabilities": {"door": 0.9, "other": 0.1},
                },
            ),
            id="unknown-choice",
        ),
        pytest.param(
            _decisions_with_answer(
                "location",
                {
                    "type": "choice",
                    "choice": "door",
                    "probabilities": {"door": 0.9},
                },
            ),
            id="missing-probability-key",
        ),
        pytest.param(
            _decisions_with_answer(
                "location",
                {
                    "type": "choice",
                    "choice": "door",
                    "probabilities": {"door": 0.5, "other": 0.1},
                },
            ),
            id="probabilities-do-not-sum-to-one",
        ),
        pytest.param(
            _decisions_with_answer(
                "attention",
                {
                    "type": "score",
                    "score": 0.15,
                    "probabilities": {"0": 0.5, "1": 0.5},
                },
            ),
            id="wrong-score-probability-keys",
        ),
        pytest.param(
            _decisions_with_answer(
                "attention",
                {
                    "type": "score",
                    "score": 3,
                    "probabilities": {"0": 0.9, "1": 0.05, "2": 0.05},
                },
            ),
            id="score-out-of-range",
        ),
    ],
)
async def test_evaluate_decisions_invalid_response(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    response: dict[str, Any],
) -> None:
    """Test malformed decisions responses raise a translated error."""
    mock_openai_client.post = AsyncMock(return_value=response)

    with pytest.raises(
        HomeAssistantError,
        match="OpenRouter returned an invalid evaluation response",
    ) as exc_info:
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.typesafe_jev_1_14",
            state="Delivered",
            questions=QUESTIONS,
        )
    assert exc_info.value.translation_key == "invalid_evaluation_response"


@pytest.mark.usefixtures("decision_evaluation_entity")
async def test_evaluate_decisions_api_error(
    hass: HomeAssistant, mock_openai_client: AsyncMock
) -> None:
    """Test Decisions API errors are translated."""
    mock_openai_client.post = AsyncMock(side_effect=OpenAIError("boom"))

    with pytest.raises(
        HomeAssistantError,
        match="Error communicating with the OpenRouter API: boom",
    ) as exc_info:
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.typesafe_jev_1_14",
            state="Delivered",
            questions=QUESTIONS,
        )
    assert exc_info.value.translation_key == "api_error"


async def _failing_completion() -> AsyncGenerator[ChatCompletionChunk]:
    """Yield an empty chunk and then fail during stream iteration."""
    yield ChatCompletionChunk.model_construct(
        id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
        choices=[],
        created=1700000000,
        model="deepseek/deepseek-v4.1-flash-1017",
        object="chat.completion.chunk",
        system_fingerprint=None,
    )
    raise OpenAIError("stream boom")


@pytest.mark.usefixtures("evaluation_entity")
async def test_evaluate_stream_api_error(
    hass: HomeAssistant, mock_openai_client: AsyncMock
) -> None:
    """Test errors while consuming the stream are translated."""
    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_failing_completion()
    )

    with pytest.raises(
        HomeAssistantError,
        match="Error communicating with the OpenRouter API: stream boom",
    ) as exc_info:
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id="ai_task.deepseek_deepseek_v4_1_flash_1017",
            state="Delivered",
            questions=QUESTIONS,
        )
    assert exc_info.value.translation_key == "api_error"


async def test_evaluation_entity_text_only_model(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_open_router_client: AsyncMock,
) -> None:
    """Test text-only evaluation models do not advertise attachments."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "ai_task_evaluate"),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_INCLUDE_STRUCTURED_MODELS: True}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL: "openai/gpt-4"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    state = hass.states.get("ai_task.openai_gpt_4")
    assert state is not None
    assert state.attributes["supported_features"] == (
        ai_task.AITaskEntityFeature.EVALUATE
    )
