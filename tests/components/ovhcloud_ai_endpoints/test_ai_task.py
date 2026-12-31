"""Tests for the OVHcloud AI Endpoints AI Task entity."""

from unittest.mock import AsyncMock

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import ai_task
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from . import answer_chunks, setup_integration, stream_chunks

ENTITY_ID = "ai_task.mistral_nemo_instruct_2407"


async def test_generate_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task data generation."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    mock_openai_client.chat.completions.create.side_effect = None
    mock_openai_client.chat.completions.create.return_value = stream_chunks(
        answer_chunks("Generated data")
    )

    result = await ai_task.async_generate_data(
        hass,
        task_name="Test task",
        entity_id=ENTITY_ID,
        instructions="Generate test data",
    )

    assert result.data == "Generated data"
    assert mock_openai_client.chat.completions.create.call_args.kwargs["model"] == (
        "Mistral-Nemo-Instruct-2407"
    )


async def test_generate_structured_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task structured data generation."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    mock_openai_client.chat.completions.create.side_effect = None
    mock_openai_client.chat.completions.create.return_value = stream_chunks(
        answer_chunks('{"answer": "generated"}')
    )

    result = await ai_task.async_generate_data(
        hass,
        task_name="Test task",
        entity_id=ENTITY_ID,
        instructions="Generate test data",
        structure=probatio.Schema({probatio.Required("answer"): str}),
    )

    assert result.data == {"answer": "generated"}
    response_format = mock_openai_client.chat.completions.create.call_args.kwargs[
        "response_format"
    ]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["name"] == "test_task"


async def test_generate_data_with_attachment(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Test AI Task data generation rejects attachments."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    with pytest.raises(ServiceValidationError) as exc_info:
        await ai_task.async_generate_data(
            hass,
            task_name="Describe image",
            entity_id=ENTITY_ID,
            instructions="Describe this image",
            attachments=[
                {"media_content_id": "media-source://media/image.jpg"},
            ],
        )
    assert exc_info.value.translation_key == "attachments_not_supported"
    mock_openai_client.chat.completions.create.assert_not_called()
