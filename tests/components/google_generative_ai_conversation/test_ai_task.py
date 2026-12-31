"""Test AI Task platform of Google Generative AI Conversation integration."""

from collections.abc import Generator
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from google.genai._interactions_errors import APIConnectionError
from google.genai.decisions import CreateDecisionResponse
from google.genai.types import File, FileState, GenerateContentResponse
import httpx2
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import ai_task, media_source
from homeassistant.components.google_generative_ai_conversation.const import (
    CONF_CHAT_MODEL,
    CONF_RECOMMENDED,
    CONF_THINKING_LEVEL,
    RECOMMENDED_EVALUATION_MODEL,
    RECOMMENDED_IMAGE_MODEL,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, selector
from homeassistant.util.json import JsonValueType

from tests.components.conversation import (
    MockChatLog,
    mock_chat_log,  # noqa: F401
)


@pytest.mark.usefixtures("mock_init_component")
async def test_generate_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_send_message_stream: AsyncMock,
    mock_chat_create: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test generating data."""
    entity_id = "ai_task.google_ai_task"

    # Ensure it's linked to the subentry
    entity_entry = entity_registry.async_get(entity_id)
    ai_task_entry = next(
        iter(
            entry
            for entry in mock_config_entry.subentries.values()
            if entry.subentry_type == "ai_task_data"
        )
    )
    assert entity_entry.config_entry_id == mock_config_entry.entry_id
    assert entity_entry.config_subentry_id == ai_task_entry.subentry_id

    mock_send_message_stream.return_value = [
        [
            GenerateContentResponse(
                candidates=[
                    {
                        "content": {
                            "parts": [{"text": "Hi there!"}],
                            "role": "model",
                        },
                    }
                ],
            ),
        ],
    ]
    result = await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id=entity_id,
        instructions="Test prompt",
    )
    assert result.data == "Hi there!"

    # Test with attachments
    mock_send_message_stream.return_value = [
        [
            GenerateContentResponse(
                candidates=[
                    {
                        "content": {
                            "parts": [{"text": "Hi there!"}],
                            "role": "model",
                        },
                    }
                ],
            ),
        ],
    ]
    file1 = File(name="doorbell_snapshot.jpg", state=FileState.ACTIVE)
    file2 = File(name="context.txt", state=FileState.ACTIVE)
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
                    url="http://example.com/context.txt",
                    mime_type="text/plain",
                    path=Path("context.txt"),
                ),
            ],
        ),
        patch(
            "google.genai.files.Files.upload",
            side_effect=[file1, file2],
        ) as mock_upload,
        patch("pathlib.Path.exists", return_value=True),
        patch.object(hass.config, "is_allowed_path", return_value=True),
        patch("mimetypes.guess_type", return_value=["image/jpeg"]),
    ):
        result = await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id=entity_id,
            instructions="Test prompt",
            attachments=[
                {"media_content_id": "media-source://media/doorbell_snapshot.jpg"},
                {"media_content_id": "media-source://media/context.txt"},
            ],
        )

    outgoing_message = mock_send_message_stream.mock_calls[1][2]["message"]
    assert outgoing_message == ["Test prompt", file1, file2]

    assert result.data == "Hi there!"
    assert len(mock_upload.mock_calls) == 2
    assert mock_upload.mock_calls[0][2]["file"] == Path("doorbell_snapshot.jpg")
    assert mock_upload.mock_calls[1][2]["file"] == Path("context.txt")

    # Test attachments require play media with a path
    with (
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            side_effect=[
                media_source.PlayMedia(
                    url="http://example.com/doorbell_snapshot.jpg",
                    mime_type="image/jpeg",
                    path=None,
                ),
            ],
        ),
        pytest.raises(
            HomeAssistantError, match="Only local attachments are currently supported"
        ),
    ):
        result = await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id=entity_id,
            instructions="Test prompt",
            attachments=[
                {"media_content_id": "media-source://media/doorbell_snapshot.jpg"},
            ],
        )

    # Test with structure
    mock_send_message_stream.return_value = [
        [
            GenerateContentResponse(
                candidates=[
                    {
                        "content": {
                            "parts": [{"text": '{"characters": ["Mario", "Luigi"]}'}],
                            "role": "model",
                        },
                    }
                ],
            ),
        ],
    ]
    result = await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id=entity_id,
        instructions="Give me 2 mario characters",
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

    assert len(mock_chat_create.mock_calls) == 3
    config = mock_chat_create.mock_calls[-1][2]["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_schema == {
        "properties": {"characters": {"items": {"type": "STRING"}, "type": "ARRAY"}},
        "required": ["characters"],
        "type": "OBJECT",
    }
    # Raise error on invalid JSON response
    mock_send_message_stream.return_value = [
        [
            GenerateContentResponse(
                candidates=[
                    {
                        "content": {
                            "parts": [{"text": "INVALID JSON RESPONSE"}],
                            "role": "model",
                        },
                    }
                ],
            ),
        ],
    ]
    with pytest.raises(HomeAssistantError):
        result = await ai_task.async_generate_data(
            hass,
            task_name="Test Task",
            entity_id=entity_id,
            instructions="Test prompt",
            structure=probatio.Schema({probatio.Required("bla"): str}),
        )


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.freeze_time("2025-06-14 22:59:00")
async def test_generate_image(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_generate_content: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test AI Task image generation."""
    mock_image_data = b"fake_image_data"
    mock_generate_content.return_value = Mock(
        text="Here is your generated image",
        prompt_feedback=None,
        usage_metadata=None,
        candidates=[
            Mock(
                content=Mock(
                    parts=[
                        Mock(
                            text="Here is your generated image",
                            inline_data=None,
                            thought=False,
                        ),
                        Mock(
                            inline_data=Mock(
                                data=mock_image_data, mime_type="image/png"
                            ),
                            text=None,
                            thought=False,
                        ),
                    ]
                )
            )
        ],
    )

    with patch.object(
        media_source.local_source.LocalSource,
        "async_upload_media",
        return_value="media-source://ai_task/image/2025-06-14_155900_test_task.png",
    ) as mock_upload_media:
        result = await ai_task.async_generate_image(
            hass,
            task_name="Test Task",
            entity_id="ai_task.google_ai_task",
            instructions="Generate a test image",
        )

    assert result["height"] is None
    assert result["width"] is None
    assert result["revised_prompt"] == "Generate a test image"
    assert result["mime_type"] == "image/png"
    assert result["model"] == RECOMMENDED_IMAGE_MODEL.partition("/")[-1]

    mock_upload_media.assert_called_once()
    image_data = mock_upload_media.call_args[0][1]
    assert image_data.file.getvalue() == mock_image_data
    assert image_data.content_type == "image/png"
    assert image_data.filename == "2025-06-14_155900_test_task.png"

    # Verify that generate_content was called with correct parameters
    assert mock_generate_content.called
    call_args = mock_generate_content.call_args
    assert call_args.kwargs["model"] == RECOMMENDED_IMAGE_MODEL
    assert call_args.kwargs["contents"] == ["Generate a test image"]
    assert call_args.kwargs["config"].response_modalities == ["TEXT", "IMAGE"]


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize("structured", [False, True])
async def test_data_wire_parameters(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_genai_transport: AsyncMock,
    structured: bool,
) -> None:
    """AI Task DATA uses the shared config, preserving schema and actual output cap."""
    subentry = mock_config_entry.subentries["ulid-ai-task"]
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            **subentry.data,
            CONF_CHAT_MODEL: "gemini-3.8-flash",
            CONF_THINKING_LEVEL: "low",
        },
    )
    await hass.async_block_till_done()
    mock_genai_transport.return_value = [
        {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [{"text": '{"value": "Done"}'}],
                    },
                    "finishReason": "STOP",
                }
            ]
        }
    ]
    result = await ai_task.async_generate_data(
        hass,
        task_name="Test",
        entity_id="ai_task.google_ai_task",
        instructions="Test",
        structure=probatio.Schema({probatio.Required("value"): str})
        if structured
        else None,
    )
    config = mock_genai_transport.call_args.kwargs["http_request"].data[
        "generationConfig"
    ]
    assert not {"temperature", "topP", "topK"}.intersection(config)
    assert config["thinkingConfig"] == {
        "include_thoughts": True,
        "thinking_level": "LOW",
    }
    assert config["maxOutputTokens"] == 3000
    assert ("responseSchema" in config) is structured
    assert result.data == ({"value": "Done"} if structured else '{"value": "Done"}')


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    ("model", "expected_image_support"),
    [
        ("models/gemini-2.5-flash-image", True),
        ("gemini-nano-banana-2.1", True),
        ("gemini-2.5-flash", False),
    ],
)
async def test_image_support_without_recommended_settings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    model: str,
    expected_image_support: bool,
) -> None:
    """Test image generation support is derived from the model name."""
    subentry = mock_config_entry.subentries["ulid-ai-task"]
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_RECOMMENDED: False, CONF_CHAT_MODEL: model},
    )
    await hass.async_block_till_done()

    entity = hass.data[ai_task.DATA_COMPONENT].get_entity("ai_task.google_ai_task")
    assert (
        bool(entity.supported_features & ai_task.AITaskEntityFeature.GENERATE_IMAGE)
        is expected_image_support
    )


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    "model", ["models/gemini-2.5-flash-image", "gemini-nano-banana-2.1"]
)
async def test_image_wire_parameters(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_genai_transport: AsyncMock,
    model: str,
) -> None:
    """The dedicated IMAGE path is clean independently of model classification."""
    subentry = mock_config_entry.subentries["ulid-ai-task"]
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data={**subentry.data, CONF_CHAT_MODEL: model}
    )
    await hass.async_block_till_done()
    mock_genai_transport.return_value = [
        {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {
                                "inlineData": {
                                    "data": "aW1hZ2U=",
                                    "mimeType": "image/png",
                                }
                            }
                        ],
                    }
                }
            ]
        }
    ]
    with patch.object(
        media_source.local_source.LocalSource,
        "async_upload_media",
        return_value="media-source://ai_task/image/test.png",
    ):
        result = await ai_task.async_generate_image(
            hass,
            task_name="Test",
            entity_id="ai_task.google_ai_task",
            instructions="Image",
        )
    config = mock_genai_transport.call_args.kwargs["http_request"].data[
        "generationConfig"
    ]
    assert config == {"responseModalities": ["TEXT", "IMAGE"]}
    assert result["mime_type"] == "image/png"


EVALUATION_ENTITY_ID = "ai_task.google_ai_evaluation"

QUESTIONS: dict[str, Any] = {
    "delivered": {"type": "noul", "instructions": "Was a package delivered?"},
    "location": {
        "type": "choice",
        "instructions": "Where was it left?",
        "criteria": {"door": "By the front door", "other": "Somewhere else"},
    },
    "attention": {
        "type": "score",
        "instructions": "How urgent is this?",
        "criteria": ["Ignore", "Check soon", "Act now"],
    },
}

DEFAULT_DECISION_ANSWERS: dict[str, Any] = {
    "delivered": {"type": "noul", "noul": 0.97, "confidence": 0.97},
    "location": {
        "type": "choice",
        "choice": "door",
        "probabilities": {"door": 0.9, "other": 0.1},
        "confidence": 0.9,
    },
    "attention": {
        "type": "score",
        "score": 0.15,
        # Intentionally out of index order to verify sorting by numeric index.
        "probabilities": {"2": 0.05, "0": 0.9, "1": 0.05},
        "legend": {"0": "Ignore", "1": "Check soon", "2": "Act now"},
        "confidence": 0.9,
    },
}


def _build_decision_response(
    answers: dict[str, Any] | None = None,
    prompt_feedback: dict[str, Any] | None = None,
) -> CreateDecisionResponse:
    """Build a CreateDecisionResponse from raw dict payloads."""
    return CreateDecisionResponse.model_validate(
        {
            "answers": answers,
            "prompt_feedback": prompt_feedback,
        }
    )


@pytest.fixture
def mock_decisions() -> Generator[AsyncMock]:
    """Mock Decisions API create endpoint."""
    with patch(
        "google.genai._gaos.decisions.AsyncDecisions.create",
        return_value=_build_decision_response(DEFAULT_DECISION_ANSWERS),
    ) as mock:
        yield mock


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    "state",
    [
        pytest.param("Delivered", id="text"),
        pytest.param({"message": "Delivered", "count": 2}, id="json"),
    ],
)
async def test_evaluate(
    hass: HomeAssistant,
    mock_decisions: AsyncMock,
    state: JsonValueType,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Translate all question types and reorder score probabilities by index."""
    result = await ai_task.async_evaluate(
        hass,
        task_name="Delivery",
        entity_id=EVALUATION_ENTITY_ID,
        state=state,
        questions=QUESTIONS,
    )
    assert result.as_dict() == snapshot
    assert mock_decisions.call_args.kwargs == snapshot
    entity = entity_registry.async_get(EVALUATION_ENTITY_ID)
    assert entity is not None
    assert entity.config_subentry_id is not None
    assert (
        mock_config_entry.subentries[entity.config_subentry_id].subentry_type
        == "ai_task_evaluate"
    )
    entity_state = hass.states.get(EVALUATION_ENTITY_ID)
    assert entity_state is not None
    assert entity_state.attributes["supported_features"] == (
        ai_task.AITaskEntityFeature.EVALUATE
        | ai_task.AITaskEntityFeature.SUPPORT_ATTACHMENTS
    )


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    ("filename", "mime_type", "expected_type", "expected_mime"),
    [
        pytest.param("snapshot.jpg", "image/jpeg", "image", "image/jpeg", id="image"),
        pytest.param(
            "snapshot.jpg",
            "IMAGE/JPG; charset=binary",
            "image",
            "image/jpeg",
            id="image-jpg-normalized",
        ),
        pytest.param("audio.wav", "audio/wav", "audio", "audio/wav", id="audio"),
        pytest.param(
            "audio.wav", "audio/x-wav", "audio", "audio/wav", id="audio-x-wav"
        ),
        pytest.param("audio.m4a", "audio/mp4", "audio", "audio/m4a", id="audio-mp4"),
        pytest.param("clip.mp4", "video/mp4", "video", "video/mp4", id="video"),
        pytest.param(
            "clip.mov",
            "video/quicktime",
            "video",
            "video/mov",
            id="video-quicktime",
        ),
        pytest.param(
            "report.pdf",
            "application/pdf",
            "document",
            "application/pdf",
            id="document",
        ),
        pytest.param(
            "notes.txt",
            "text/plain",
            "document",
            "text/plain",
            id="other-as-document",
        ),
    ],
)
async def test_evaluate_attachments(
    hass: HomeAssistant,
    mock_decisions: AsyncMock,
    tmp_path: Path,
    filename: str,
    mime_type: str,
    expected_type: str,
    expected_mime: str,
) -> None:
    """Pass image, audio, video, and document attachments with normalized MIME."""
    attachment_path = tmp_path / filename
    attachment_path.write_bytes(b"attachment bytes")
    with patch(
        "homeassistant.components.media_source.async_resolve_media",
        return_value=media_source.PlayMedia(
            url=f"/media/{filename}",
            mime_type=mime_type,
            path=attachment_path,
        ),
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=EVALUATION_ENTITY_ID,
            questions=QUESTIONS,
            attachments=[
                {
                    "media_content_id": f"media-source://media_source/local/{filename}",
                    "media_content_type": mime_type,
                }
            ],
        )

    assert mock_decisions.call_args.kwargs["input"] == [
        {
            "type": expected_type,
            "data": b"attachment bytes",
            "mime_type": expected_mime,
        }
    ]


@pytest.mark.usefixtures("mock_init_component")
async def test_evaluate_attachment_with_state(
    hass: HomeAssistant,
    mock_decisions: AsyncMock,
    tmp_path: Path,
) -> None:
    """Include state text block before attachment blocks when state is provided."""
    attachment_path = tmp_path / "snapshot.jpg"
    attachment_path.write_bytes(b"attachment bytes")
    with patch(
        "homeassistant.components.media_source.async_resolve_media",
        return_value=media_source.PlayMedia(
            url="/media/snapshot.jpg",
            mime_type="image/jpeg",
            path=attachment_path,
        ),
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=EVALUATION_ENTITY_ID,
            state="Look at the front door",
            questions=QUESTIONS,
            attachments=[
                {
                    "media_content_id": "media-source://media_source/local/snapshot.jpg",
                    "media_content_type": "image/jpeg",
                }
            ],
        )

    assert mock_decisions.call_args.kwargs["input"] == [
        {"type": "text", "text": "Look at the front door"},
        {"type": "image", "data": b"attachment bytes", "mime_type": "image/jpeg"},
    ]


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    "sizes",
    [
        pytest.param([11], id="single"),
        pytest.param([6, 5], id="combined"),
    ],
)
async def test_evaluate_attachments_too_large(
    hass: HomeAssistant,
    mock_decisions: AsyncMock,
    tmp_path: Path,
    sizes: list[int],
) -> None:
    """Reject attachments whose combined size exceeds the inline byte cap."""
    paths = []
    for idx, size in enumerate(sizes):
        path = tmp_path / f"file_{idx}.png"
        path.write_bytes(b"x" * size)
        paths.append(path)
    with (
        patch(
            "homeassistant.components.google_generative_ai_conversation.ai_task.MAX_EVALUATION_ATTACHMENT_BYTES",
            10,
        ),
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            side_effect=[
                media_source.PlayMedia(
                    url=f"/media/{path.name}", mime_type="image/png", path=path
                )
                for path in paths
            ],
        ),
        pytest.raises(HomeAssistantError, match="exceed"),
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=EVALUATION_ENTITY_ID,
            questions=QUESTIONS,
            attachments=[
                {
                    "media_content_id": f"media-source://media_source/local/{path.name}",
                    "media_content_type": "image/png",
                }
                for path in paths
            ],
        )

    mock_decisions.assert_not_called()


@pytest.mark.usefixtures("mock_init_component")
async def test_evaluate_attachments_at_limit(
    hass: HomeAssistant,
    mock_decisions: AsyncMock,
    tmp_path: Path,
) -> None:
    """Allow attachments whose combined size equals the inline byte cap."""
    paths = []
    for idx, size in enumerate([5, 5]):
        path = tmp_path / f"file_{idx}.png"
        path.write_bytes(b"x" * size)
        paths.append(path)
    with (
        patch(
            "homeassistant.components.google_generative_ai_conversation.ai_task.MAX_EVALUATION_ATTACHMENT_BYTES",
            10,
        ),
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            side_effect=[
                media_source.PlayMedia(
                    url=f"/media/{path.name}", mime_type="image/png", path=path
                )
                for path in paths
            ],
        ),
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=EVALUATION_ENTITY_ID,
            questions=QUESTIONS,
            attachments=[
                {
                    "media_content_id": f"media-source://media_source/local/{path.name}",
                    "media_content_type": "image/png",
                }
                for path in paths
            ],
        )

    assert mock_decisions.call_args.kwargs["input"] == [
        {"type": "image", "data": b"xxxxx", "mime_type": "image/png"},
        {"type": "image", "data": b"xxxxx", "mime_type": "image/png"},
    ]


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    "content_type",
    ["image/jpeg", "image/jpg", "IMAGE/JPEG", "image/jpeg; charset=binary"],
)
async def test_evaluate_camera_snapshot(
    hass: HomeAssistant,
    mock_decisions: AsyncMock,
    content_type: str,
) -> None:
    """Send camera snapshots as image blocks regardless of stream MIME type."""
    with patch(
        "homeassistant.components.media_source.async_get_media_image",
        return_value=media_source.MediaImage(
            mime_type=content_type, content=b"camera image"
        ),
    ) as mock_get_image:
        await hass.services.async_call(
            ai_task.DOMAIN,
            "evaluate",
            {
                "task_name": "Delivery",
                "entity_id": EVALUATION_ENTITY_ID,
                "questions": QUESTIONS,
                "attachments": [
                    {
                        "media_content_id": "media-source://camera/camera.front_door",
                        "media_content_type": "application/vnd.apple.mpegurl",
                    }
                ],
            },
            blocking=True,
            return_response=True,
        )

    mock_get_image.assert_called_once_with(
        hass, "media-source://camera/camera.front_door"
    )
    assert mock_decisions.call_args.kwargs["input"] == [
        {"type": "image", "data": b"camera image", "mime_type": "image/jpeg"}
    ]


@pytest.mark.usefixtures("mock_init_component")
async def test_evaluate_missing_attachment(
    hass: HomeAssistant,
    mock_decisions: AsyncMock,
    tmp_path: Path,
) -> None:
    """Report an unreadable or missing attachment as an action error."""
    with (
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            return_value=media_source.PlayMedia(
                url="/media/missing.jpg",
                mime_type="image/jpeg",
                path=tmp_path / "missing.jpg",
            ),
        ),
        pytest.raises(HomeAssistantError, match="Unable to read evaluation attachment"),
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=EVALUATION_ENTITY_ID,
            questions=QUESTIONS,
            attachments=[
                {
                    "media_content_id": "media-source://media_source/local/missing.jpg",
                    "media_content_type": "image/jpeg",
                }
            ],
        )
    mock_decisions.assert_not_called()


@pytest.mark.usefixtures("mock_init_component")
async def test_evaluate_api_error(
    hass: HomeAssistant,
    mock_decisions: AsyncMock,
) -> None:
    """Translate Interactions API errors into Home Assistant errors."""
    mock_decisions.side_effect = APIConnectionError(
        request=httpx2.Request(
            "POST", "https://generativelanguage.googleapis.com/v1beta/decisions"
        )
    )
    with pytest.raises(HomeAssistantError, match="Error evaluating Gemini task"):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=EVALUATION_ENTITY_ID,
            state="Delivered",
            questions=QUESTIONS,
        )


@pytest.mark.usefixtures("mock_init_component")
async def test_evaluate_prompt_feedback_blocked(
    hass: HomeAssistant,
    mock_decisions: AsyncMock,
) -> None:
    """Raise HomeAssistantError when prompt_feedback reports a block_reason."""
    mock_decisions.return_value = _build_decision_response(
        answers=None,
        prompt_feedback={"block_reason": "safety"},
    )
    with pytest.raises(
        HomeAssistantError,
        match="Error evaluating Gemini task due to content violations, reason: safety",
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=EVALUATION_ENTITY_ID,
            state="Delivered",
            questions=QUESTIONS,
        )


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    ("answers", "error"),
    [
        pytest.param(None, "Gemini returned no evaluation answers", id="none-answers"),
        pytest.param({}, "Gemini returned no evaluation answers", id="empty-answers"),
        pytest.param(
            {"delivered": DEFAULT_DECISION_ANSWERS["delivered"]},
            "Gemini evaluation answers do not match requested questions",
            id="missing-question",
        ),
        pytest.param(
            {
                **DEFAULT_DECISION_ANSWERS,
                "extra": {"type": "noul", "noul": 0.5, "confidence": 0.5},
            },
            "Gemini evaluation answers do not match requested questions",
            id="unexpected-question",
        ),
        pytest.param(
            {
                **DEFAULT_DECISION_ANSWERS,
                "delivered": DEFAULT_DECISION_ANSWERS["location"],
            },
            "Gemini returned a choice answer for noul question delivered",
            id="mismatched-answer-type",
        ),
        pytest.param(
            {
                **DEFAULT_DECISION_ANSWERS,
                "location": {
                    "type": "choice",
                    "choice": "garage",
                    "probabilities": {"door": 0.9, "other": 0.1},
                    "confidence": 0.9,
                },
            },
            "Gemini returned an invalid choice for location",
            id="invalid-choice-option",
        ),
        pytest.param(
            {
                **DEFAULT_DECISION_ANSWERS,
                "location": {
                    "type": "choice",
                    "choice": "door",
                    "probabilities": {"door": 1.0},
                    "confidence": 1.0,
                },
            },
            "Gemini returned an invalid choice for location",
            id="invalid-choice-probabilities",
        ),
        pytest.param(
            {
                **DEFAULT_DECISION_ANSWERS,
                "attention": {
                    "type": "score",
                    "score": 0.5,
                    "probabilities": {"0": 0.5, "1": 0.5},
                    "legend": {"0": "Ignore", "1": "Check soon"},
                    "confidence": 0.5,
                },
            },
            "Gemini returned invalid score levels for attention",
            id="invalid-score-levels",
        ),
    ],
)
async def test_evaluate_invalid_responses(
    hass: HomeAssistant,
    mock_decisions: AsyncMock,
    answers: dict[str, Any] | None,
    error: str,
) -> None:
    """Reject empty, mismatched, or malformed evaluation responses."""
    mock_decisions.return_value = _build_decision_response(answers=answers)
    with pytest.raises(HomeAssistantError, match=error):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=EVALUATION_ENTITY_ID,
            state="Delivered",
            questions=QUESTIONS,
        )


@pytest.mark.usefixtures("mock_init_component")
async def test_evaluate_wire_request(
    hass: HomeAssistant,
    tmp_path: Path,
) -> None:
    """Verify real SDK request hits v1beta/decisions with base64 attachments."""
    captured: list[httpx2.Request] = []

    async def send(
        self: httpx2.AsyncClient, request: httpx2.Request, **kwargs: object
    ) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(
            200,
            json={"answers": DEFAULT_DECISION_ANSWERS},
            request=request,
        )

    image_path = tmp_path / "door.png"
    image_path.write_bytes(b"png-bytes")
    with (
        patch("httpx2.AsyncClient.send", send),
        patch(
            "homeassistant.components.media_source.async_resolve_media",
            return_value=media_source.PlayMedia(
                url="/media/door.png",
                mime_type="image/png",
                path=image_path,
            ),
        ),
    ):
        result = await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=EVALUATION_ENTITY_ID,
            state="Front door",
            questions=QUESTIONS,
            attachments=[
                {
                    "media_content_id": "media-source://media_source/local/door.png",
                    "media_content_type": "image/png",
                }
            ],
        )

    assert len(captured) == 1
    assert captured[0].url.path == "/v1beta/decisions"
    payload = json.loads(captured[0].content)
    assert payload["model"] == RECOMMENDED_EVALUATION_MODEL
    assert payload["input"] == [
        {"type": "text", "text": "Front door"},
        {"type": "image", "data": "cG5nLWJ5dGVz", "mime_type": "image/png"},
    ]
    assert payload["questions"] == QUESTIONS
    assert result.answers["delivered"] == ai_task.NoulAnswer(noul=0.97)


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    ("configured_model", "expected_model"),
    [
        pytest.param("gemini-decision-2", "models/gemini-decision-2", id="bare-model"),
        pytest.param(
            "models/gemini-decision-1",
            "models/gemini-decision-1",
            id="prefixed-model",
        ),
        pytest.param(
            "tunedModels/custom-decision",
            "tunedModels/custom-decision",
            id="tuned-model",
        ),
    ],
)
async def test_evaluate_model_normalization(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_decisions: AsyncMock,
    configured_model: str,
    expected_model: str,
) -> None:
    """Normalize bare custom evaluation model names without altering prefixed ones."""
    subentry = mock_config_entry.subentries["ulid-ai-task-evaluate"]
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={CONF_CHAT_MODEL: configured_model},
    )
    await hass.async_block_till_done()

    await ai_task.async_evaluate(
        hass,
        task_name="Delivery",
        entity_id=EVALUATION_ENTITY_ID,
        state="Delivered",
        questions=QUESTIONS,
    )

    assert mock_decisions.call_args.kwargs["model"] == expected_model
