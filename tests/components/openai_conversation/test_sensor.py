"""Tests for the OpenAI token usage sensors."""

from unittest.mock import AsyncMock, patch

from openai.types.responses import ResponseError, ResponseUsage
from openai.types.responses.response import IncompleteDetails
from openai.types.responses.response_usage import (
    InputTokensDetails,
    OutputTokensDetails,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)

from homeassistant.components import ai_task, conversation
from homeassistant.components.sensor import (
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, EntityCategory
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from . import create_message_item

CONVERSATION_SENSORS = {
    "sensor.openai_conversation_input_tokens": "1500",
    "sensor.openai_conversation_cached_input_tokens": "1024",
    "sensor.openai_conversation_cache_write_input_tokens": "256",
    "sensor.openai_conversation_output_tokens": "42",
    "sensor.openai_conversation_reasoning_tokens": "12",
}


def create_usage() -> ResponseUsage:
    """Create the token usage of a response."""
    return ResponseUsage(
        input_tokens=1500,
        input_tokens_details=InputTokensDetails(
            cached_tokens=1024, cache_write_tokens=256
        ),
        output_tokens=42,
        output_tokens_details=OutputTokensDetails(reasoning_tokens=12),
        total_tokens=1542,
    )


async def converse(hass: HomeAssistant) -> conversation.ConversationResult:
    """Send a message to the conversation agent."""
    return await conversation.async_converse(
        hass,
        "hello",
        None,
        Context(),
        agent_id="conversation.openai_conversation",
    )


async def setup_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the integration."""
    with patch("openai.resources.models.AsyncModels.list", new_callable=AsyncMock):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_init_component")
async def test_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the token usage sensors of the conversation agent and the AI task."""
    subentries = {
        subentry.subentry_type: subentry
        for subentry in mock_config_entry.subentries.values()
    }
    sensors = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    sensors = [entry for entry in sensors if entry.domain == "sensor"]
    assert len(sensors) == 10

    for subentry_type, device in (
        ("conversation", "openai_conversation"),
        ("ai_task_data", "openai_ai_task"),
    ):
        subentry = subentries[subentry_type]
        for key in (
            "input_tokens",
            "cached_input_tokens",
            "cache_write_input_tokens",
            "output_tokens",
            "reasoning_tokens",
        ):
            entry = entity_registry.async_get(f"sensor.{device}_{key}")
            assert entry is not None
            assert entry.unique_id == f"{subentry.subentry_id}_{key}"
            assert entry.config_subentry_id == subentry.subentry_id
            assert entry.translation_key == key
            assert entry.entity_category is EntityCategory.DIAGNOSTIC
            # The sensors belong to the device of the agent or the task
            assert (
                entry.device_id
                == entity_registry.async_get(
                    f"{'conversation' if subentry_type == 'conversation' else 'ai_task'}"
                    f".{device}"
                ).device_id
            )

            state = hass.states.get(entry.entity_id)
            assert state.state == "0"
            assert (
                state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
                == SensorStateClass.TOTAL_INCREASING
            )
            assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == "tokens"


@pytest.mark.usefixtures("mock_init_component")
async def test_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_create_stream: AsyncMock,
) -> None:
    """Test the sensors are disabled by default and usage is not an error then."""
    for entity_id in CONVERSATION_SENSORS:
        assert hass.states.get(entity_id) is None
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    mock_create_stream.return_value = [
        (
            *create_message_item(id="msg_A", text="Hi!", output_index=0),
            create_usage(),
        )
    ]
    result = await converse(hass)
    assert result.response.speech["plain"]["speech"] == "Hi!"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_init_component")
async def test_conversation_usage(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test the sensors count the tokens of the conversation agent's responses."""
    for entity_id in CONVERSATION_SENSORS:
        assert hass.states.get(entity_id).state == "0"

    mock_create_stream.return_value = [
        (
            *create_message_item(id="msg_A", text="Hi!", output_index=0),
            create_usage(),
        )
    ]
    await converse(hass)

    for entity_id, state in CONVERSATION_SENSORS.items():
        assert hass.states.get(entity_id).state == state

    # The tokens of the next response are added to the count
    mock_create_stream.return_value = [
        (
            *create_message_item(id="msg_B", text="Hi again!", output_index=0),
            create_usage(),
        )
    ]
    await converse(hass)

    for entity_id, state in CONVERSATION_SENSORS.items():
        assert hass.states.get(entity_id).state == str(int(state) * 2)

    # A response without usage leaves the count as it is
    mock_create_stream.return_value = [
        create_message_item(id="msg_C", text="Bye!", output_index=0)
    ]
    await converse(hass)

    for entity_id, state in CONVERSATION_SENSORS.items():
        assert hass.states.get(entity_id).state == str(int(state) * 2)

    # The other subentries do not count the conversation agent's tokens
    assert hass.states.get("sensor.openai_ai_task_input_tokens").state == "0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_init_component")
@pytest.mark.parametrize(
    "end",
    [
        IncompleteDetails(reason="max_output_tokens"),
        ResponseError(code="server_error", message="Something went wrong"),
    ],
    ids=["incomplete", "failed"],
)
async def test_unsuccessful_response_usage(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    end: IncompleteDetails | ResponseError,
) -> None:
    """Test the tokens of an incomplete or failed response are counted too."""
    mock_create_stream.return_value = [
        (
            *create_message_item(id="msg_A", text="Once upon", output_index=0),
            create_usage(),
            end,
        )
    ]
    await converse(hass)

    for entity_id, state in CONVERSATION_SENSORS.items():
        assert hass.states.get(entity_id).state == state


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_init_component")
async def test_ai_task_usage(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test the sensors count the tokens of an AI task."""
    mock_create_stream.return_value = [
        (
            *create_message_item(id="msg_A", text="The test data", output_index=0),
            create_usage(),
        )
    ]
    await ai_task.async_generate_data(
        hass,
        task_name="Test Task",
        entity_id="ai_task.openai_ai_task",
        instructions="Generate test data",
    )

    assert hass.states.get("sensor.openai_ai_task_input_tokens").state == "1500"
    assert hass.states.get("sensor.openai_ai_task_cached_input_tokens").state == "1024"
    assert (
        hass.states.get("sensor.openai_ai_task_cache_write_input_tokens").state == "256"
    )
    assert hass.states.get("sensor.openai_ai_task_output_tokens").state == "42"
    assert hass.states.get("sensor.openai_ai_task_reasoning_tokens").state == "12"

    # The other subentries do not count the AI task's tokens
    for entity_id in CONVERSATION_SENSORS:
        assert hass.states.get(entity_id).state == "0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_restore_usage(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
) -> None:
    """Test the count goes on from the restored state."""
    entity_id = "sensor.openai_conversation_input_tokens"
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(entity_id, ""),
                {"native_value": 100000, "native_unit_of_measurement": "tokens"},
            ),
        ),
    )

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(entity_id).state == "100000"
    assert hass.states.get("sensor.openai_conversation_output_tokens").state == "0"

    mock_create_stream.return_value = [
        (
            *create_message_item(id="msg_A", text="Hi!", output_index=0),
            create_usage(),
        )
    ]
    await converse(hass)

    assert hass.states.get(entity_id).state == "101500"
    assert hass.states.get("sensor.openai_conversation_output_tokens").state == "42"
