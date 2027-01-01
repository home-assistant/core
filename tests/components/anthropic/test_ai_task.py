"""Tests for the Anthropic integration."""

from json import JSONDecodeError
from pathlib import Path
import re
from unittest.mock import AsyncMock, patch

from anthropic.types import (
    Message,
    MessageDeltaUsage,
    RawMessageDeltaEvent,
    StopReason,
    TextBlock,
    Usage,
)
from anthropic.types.raw_message_delta_event import Delta
from freezegun import freeze_time
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import ai_task, media_source
from homeassistant.components.anthropic.const import (
    CONF_CHAT_MODEL,
    CONF_EFFORT,
    CONF_FAST_MODE,
    CONF_THINKING_TYPE,
    CONF_TOOL_SEARCH,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, llm, selector

from . import create_content_block, create_server_tool_use_block


@pytest.mark.usefixtures("mock_init_component")
async def test_generate_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test AI Task data generation."""
    entity_id = "ai_task.claude_ai_task"

    # Ensure entity is linked to the subentry
    entity_entry = entity_registry.async_get(entity_id)
    ai_task_entry = next(
        iter(
            entry
            for entry in mock_config_entry.subentries.values()
            if entry.subentry_type == "ai_task_data"
        )
    )
    assert entity_entry is not None
    assert entity_entry.config_entry_id == mock_config_entry.entry_id
    assert entity_entry.config_subentry_id == ai_task_entry.subentry_id

    mock_create_stream.return_value = [create_content_block(0, ["The test data"])]

    result = await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id=entity_id,
        instructions="Generate test data",
    )

    assert result.data == "The test data"


@pytest.mark.usefixtures("mock_init_component")
async def test_generate_data_tool_search(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    mock_llm_api: llm.API,
) -> None:
    """Test an AI task uses the tool search of Anthropic, not code mode."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(
            subentry
            for subentry in mock_config_entry.subentries.values()
            if subentry.subentry_type == "ai_task_data"
        ),
        data={CONF_CHAT_MODEL: "claude-sonnet-4-6", CONF_TOOL_SEARCH: True},
    )
    await hass.async_block_till_done()
    mock_create_stream.return_value = [create_content_block(0, ["The test data"])]

    await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id="ai_task.claude_ai_task",
        instructions="Generate test data",
        llm_api=mock_llm_api,
    )

    tools = mock_create_stream.call_args.kwargs["tools"]
    assert [tool["name"] for tool in tools] == [
        *(f"tool_{index}" for index in range(30)),
        "tool_search_tool_bm25",
    ]


@pytest.mark.usefixtures("mock_init_component")
async def test_generate_data_fast_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
) -> None:
    """Test AI Task requests use fast mode when it is enabled."""
    subentry = next(
        entry
        for entry in mock_config_entry.subentries.values()
        if entry.subentry_type == "ai_task_data"
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={CONF_CHAT_MODEL: "claude-opus-5-5", CONF_FAST_MODE: True},
    )
    await hass.async_block_till_done()
    mock_create_stream.return_value = [create_content_block(0, ["The test data"])]

    await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id="ai_task.claude_ai_task",
        instructions="Generate test data",
    )

    assert mock_create_stream.call_args.kwargs["speed"] == "fast"


@pytest.mark.usefixtures("mock_init_component")
async def test_translation_key(
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity translation key."""
    entry = entity_registry.async_get("ai_task.claude_ai_task")
    assert entry is not None
    assert entry.translation_key == "ai_task_data"


@pytest.mark.usefixtures("mock_init_component")
async def test_empty_data(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test a completed empty response returns empty data."""
    mock_create_stream.return_value = [create_content_block(0, [""])]

    result = await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id="ai_task.claude_ai_task",
        instructions="Generate test data",
    )

    assert result.data == ""


@pytest.mark.usefixtures("mock_init_component")
async def test_missing_response(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test a stream without a response still raises an error."""
    mock_create_stream.side_effect = None
    mock_create_stream.return_value = AsyncMock()
    mock_create_stream.return_value.__aiter__.return_value = []

    with pytest.raises(
        HomeAssistantError, match="Last content in chat log is not an AssistantContent"
    ):
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id="ai_task.claude_ai_task",
            instructions="Generate test data",
        )


@pytest.mark.usefixtures("mock_init_component")
async def test_stream_wrong_type(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test error if the response is not a stream."""
    mock_create_stream.return_value = Message(
        type="message",
        id="message_id",
        model="claude-fable-5",
        role="assistant",
        content=[TextBlock(type="text", text="This is not a stream")],
        usage=Usage(input_tokens=42, output_tokens=42),
    )

    with pytest.raises(HomeAssistantError, match="Expected a stream of messages"):
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id="ai_task.claude_ai_task",
            instructions="Generate test data",
        )


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    ("stop_reason", "translation_key", "message"),
    [
        pytest.param(
            "max_tokens",
            "response_max_tokens",
            "Claude reached the output token limit before completing the response",
            id="max_tokens",
        ),
        pytest.param(
            "model_context_window_exceeded",
            "response_context_window_exceeded",
            "Claude reached the context window limit before completing the response",
            id="context_window_exceeded",
        ),
        pytest.param(
            "refusal",
            "api_refusal",
            "Potential policy violation detected",
            id="refusal",
        ),
        pytest.param(
            "stop_sequence",
            "response_stop_sequence",
            "Claude stopped after encountering a stop sequence",
            id="stop_sequence",
        ),
    ],
)
@pytest.mark.parametrize(
    ("structure", "response_text"),
    [
        pytest.param(None, "The generated data starts with", id="plain"),
        pytest.param(
            probatio.Schema(
                {
                    probatio.Required("characters"): selector.selector(
                        {"text": {"multiple": True}}
                    )
                }
            ),
            '{"characters": ["Mario',
            id="structured",
        ),
    ],
)
async def test_generate_data_stop_reason_error(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    stop_reason: StopReason,
    translation_key: str,
    message: str,
    structure: probatio.Schema | None,
    response_text: str,
) -> None:
    """Reject unsuccessful stop reasons before parsing structured data."""
    mock_create_stream.return_value = [
        [
            *create_content_block(0, [response_text]),
            RawMessageDeltaEvent(
                type="message_delta",
                delta=Delta(stop_reason=stop_reason),
                usage=MessageDeltaUsage(output_tokens=10),
            ),
        ]
    ]

    with pytest.raises(HomeAssistantError, match=re.escape(message)) as exc_info:
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id="ai_task.claude_ai_task",
            instructions="Generate test data",
            structure=structure,
        )

    assert exc_info.value.translation_key == translation_key
    mock_create_stream.assert_awaited_once()


@pytest.mark.usefixtures("mock_init_component")
async def test_generate_data_invalid_tool_arguments(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Report invalid tool arguments with the first parsing error as the cause."""
    incomplete_json = '{"command": "echo'
    mock_create_stream.return_value = [
        [
            *create_server_tool_use_block(
                0, "srvtoolu_first", "bash_code_execution", [incomplete_json]
            ),
            *create_server_tool_use_block(
                1, "srvtoolu_second", "bash_code_execution", ['{"command":']
            ),
        ]
    ]

    with pytest.raises(
        HomeAssistantError, match="Claude returned invalid tool arguments"
    ) as exc_info:
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id="ai_task.claude_ai_task",
            instructions="Generate test data",
        )

    assert exc_info.value.translation_key == "tool_args_parse_error"
    assert isinstance(exc_info.value.__cause__, JSONDecodeError)
    assert exc_info.value.__cause__.doc == incomplete_json
    mock_create_stream.assert_awaited_once()


@pytest.mark.usefixtures("mock_init_component")
async def test_generate_invalid_structured_data(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test AI Task with an invalid JSON response."""
    mock_create_stream.return_value = [
        create_content_block(0, ["INVALID JSON RESPONSE"])
    ]

    with pytest.raises(
        HomeAssistantError, match="Error with Claude structured response"
    ):
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id="ai_task.claude_ai_task",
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


@freeze_time("2026-01-01 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_generate_structured_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that structured output preserves effort with thinking disabled."""
    subentry = next(
        entry
        for entry in mock_config_entry.subentries.values()
        if entry.subentry_type == "ai_task_data"
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            CONF_CHAT_MODEL: "claude-sonnet-4-6",
            CONF_EFFORT: "medium",
            CONF_THINKING_TYPE: "disabled",
        },
    )
    await hass.async_block_till_done()
    mock_create_stream.return_value = [
        create_content_block(0, ['{"charac', 'ters": ["Mario', '", "Luigi"]}'])
    ]

    result = await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id="ai_task.claude_ai_task",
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
    assert mock_create_stream.call_args.kwargs.copy() == snapshot


@pytest.mark.usefixtures("mock_init_component")
async def test_generate_data_with_attachments(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test AI Task data generation with attachments."""
    entity_id = "ai_task.claude_ai_task"

    mock_create_stream.return_value = [create_content_block(0, ["Hi there!"])]

    # Test with attachments
    with (
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            side_effect=[
                media_source.PlayMedia(
                    url="http://example.com/doorbell_snapshot.jpg",
                    mime_type="image/jpg",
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

    # Verify that the create stream was called with the correct parameters
    # The last call should have the user message with attachments
    call_args = mock_create_stream.call_args
    assert call_args is not None

    # Check that the input includes the attachments
    input_messages = call_args[1]["messages"]
    assert len(input_messages) > 0

    # Find the user message with attachments
    user_message_with_attachments = input_messages[-2]

    assert user_message_with_attachments is not None
    assert isinstance(user_message_with_attachments["content"], list)
    assert len(user_message_with_attachments["content"]) == 3  # Text + attachments

    text_block, image_block, document_block = user_message_with_attachments["content"]

    # Text block
    assert text_block["type"] == "text"
    assert text_block["text"] == "Test prompt"

    # Image attachment
    assert image_block["type"] == "image"
    assert image_block["source"] == {
        "data": "ZmFrZV9pbWFnZV9kYXRh",
        "media_type": "image/jpeg",
        "type": "base64",
    }

    # Document attachment (ignore extra metadata like cache_control)
    assert document_block["type"] == "document"
    assert document_block["source"]["data"] == "ZmFrZV9pbWFnZV9kYXRh"
    assert document_block["source"]["media_type"] == "application/pdf"
    assert document_block["source"]["type"] == "base64"


@pytest.mark.usefixtures("mock_init_component")
async def test_generate_data_invalid_attachments(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test AI Task data generation with attachments of unsupported type."""
    entity_id = "ai_task.claude_ai_task"

    mock_create_stream.return_value = [create_content_block(0, ["Hi there!"])]

    # Test path that doesn't exist
    with (
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            side_effect=[
                media_source.PlayMedia(
                    url="http://example.com/doorbell_snapshot.jpg",
                    mime_type="image/jpeg",
                    path=Path("doorbell_snapshot.jpg"),
                )
            ],
        ),
        patch("pathlib.Path.exists", return_value=False),
        pytest.raises(
            HomeAssistantError, match="`doorbell_snapshot.jpg` does not exist"
        ),
    ):
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id=entity_id,
            instructions="Test prompt",
            attachments=[
                {"media_content_id": "media-source://media/doorbell_snapshot.jpg"},
            ],
        )

    # Test unsupported file type
    with (
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            side_effect=[
                media_source.PlayMedia(
                    url="http://example.com/doorbell_snapshot.txt",
                    mime_type=None,
                    path=Path("doorbell_snapshot.txt"),
                )
            ],
        ),
        patch("pathlib.Path.exists", return_value=True),
        patch(
            "homeassistant.components.anthropic.entity.guess_file_type",
            return_value=("text/plain", None),
        ),
        pytest.raises(
            HomeAssistantError,
            match=re.escape(
                "The Claude Haiku 5.5 model does not support"
                " text/plain file types"
                " (for `doorbell_snapshot.txt`)"
            ),
        ),
    ):
        await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id=entity_id,
            instructions="Test prompt",
            attachments=[
                {"media_content_id": "media-source://media/doorbell_snapshot.txt"},
            ],
        )


@pytest.mark.usefixtures("mock_init_component")
async def test_generate_data_with_attachments_whitespace_instructions(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test whitespace-only instructions with attachments produce no text block.

    The API rejects whitespace-only text blocks, so the user message should
    contain only the attachment.
    """
    entity_id = "ai_task.claude_ai_task"

    mock_create_stream.return_value = [create_content_block(0, ["Hi there!"])]

    with (
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            side_effect=[
                media_source.PlayMedia(
                    url="http://example.com/doorbell_snapshot.jpg",
                    mime_type="image/jpg",
                    path=Path("doorbell_snapshot.jpg"),
                ),
            ],
        ),
        patch("pathlib.Path.exists", return_value=True),
        patch("pathlib.Path.read_bytes", return_value=b"fake_image_data"),
    ):
        result = await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id=entity_id,
            instructions=" ",
            attachments=[
                {"media_content_id": "media-source://media/doorbell_snapshot.jpg"},
            ],
        )

    assert result.data == "Hi there!"

    input_messages = mock_create_stream.call_args[1]["messages"]
    user_message = input_messages[-2]
    assert user_message["role"] == "user"
    assert isinstance(user_message["content"], list)
    assert [block["type"] for block in user_message["content"]] == ["image"]
