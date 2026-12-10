"""The tests for the Conversation component."""

from enum import StrEnum
from http import HTTPStatus
from unittest.mock import patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockUser,
    async_mock_service,
    import_and_test_deprecated_constant_enum,
    mock_integration,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import conversation
from homeassistant.components.conversation import (
    DOMAIN,
    ConversationInput,
    ConversationService,
    ConversationServiceArgument,
    async_get_agent,
    async_get_chat_log,
    async_handle_intents,
    async_handle_sentence_triggers,
    default_agent,
)
from homeassistant.components.conversation.agent_manager import agent_id_validator
from homeassistant.components.conversation.const import HOME_ASSISTANT_AGENT
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import chat_session, intent
from homeassistant.setup import async_setup_component

from . import MockAgent

AGENT_ID_OPTIONS = [
    None,
    # Current value of conversation.HOME_ASSISTANT_AGENT,
    "conversation.home_assistant",
]


@pytest.mark.parametrize("agent_id", AGENT_ID_OPTIONS)
@pytest.mark.parametrize("sentence", ["turn on kitchen", "turn kitchen on"])
@pytest.mark.parametrize("conversation_id", ["my_new_conversation", None])
async def test_turn_on_intent(
    hass: HomeAssistant,
    init_components,
    conversation_id,
    sentence,
    agent_id,
    snapshot: SnapshotAssertion,
) -> None:
    """Test calling the turn on intent."""
    hass.states.async_set("light.kitchen", "off")
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    data = {ConversationServiceArgument.TEXT: sentence}
    if agent_id is not None:
        data[ConversationServiceArgument.AGENT_ID] = agent_id
    if conversation_id is not None:
        data[ConversationServiceArgument.CONVERSATION_ID] = conversation_id
    result = await hass.services.async_call(
        "conversation",
        "process",
        data,
        blocking=True,
        return_response=True,
    )

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == LIGHT_DOMAIN
    assert call.service == "turn_on"
    assert call.data == {"entity_id": ["light.kitchen"]}

    assert result == snapshot


async def test_service_fails(hass: HomeAssistant, init_components) -> None:
    """Test calling the turn on intent."""
    with (
        pytest.raises(HomeAssistantError) as exc_info,
        patch(
            "homeassistant.components.conversation.services.async_converse",
            side_effect=intent.IntentHandleError("boom"),
        ),
    ):
        await hass.services.async_call(
            "conversation",
            "process",
            {"text": "bla"},
            blocking=True,
        )
    assert exc_info.value.translation_domain == "conversation"
    assert exc_info.value.translation_key == "process_failed"
    assert str(exc_info.value) == "Error processing bla: boom"


@pytest.mark.parametrize("sentence", ["turn off kitchen", "turn kitchen off"])
async def test_turn_off_intent(hass: HomeAssistant, init_components, sentence) -> None:
    """Test calling the turn on intent."""
    hass.states.async_set("light.kitchen", "on")
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")

    await hass.services.async_call(
        "conversation", "process", {ConversationServiceArgument.TEXT: sentence}
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == LIGHT_DOMAIN
    assert call.service == "turn_off"
    assert call.data == {"entity_id": ["light.kitchen"]}


@pytest.mark.usefixtures("init_components")
async def test_custom_agent(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_admin_user: MockUser,
    mock_conversation_agent: MockAgent,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a custom conversation agent."""
    client = await hass_client()

    data = {
        "text": "Test Text",
        "conversation_id": "test-conv-id",
        "language": "test-language",
        "agent_id": mock_conversation_agent.agent_id,
    }

    resp = await client.post("/api/conversation/process", json=data)
    assert resp.status == HTTPStatus.OK
    data = await resp.json()
    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"
    assert data["response"]["speech"]["plain"]["speech"] == "Test response"
    assert data["conversation_id"] == "test-conv-id"

    assert len(mock_conversation_agent.calls) == 1
    assert mock_conversation_agent.calls[0].text == "Test Text"
    assert mock_conversation_agent.calls[0].context.user_id == hass_admin_user.id
    assert mock_conversation_agent.calls[0].conversation_id == "test-conv-id"
    assert mock_conversation_agent.calls[0].language == "test-language"

    conversation.async_unset_agent(
        hass, hass.config_entries.async_get_entry(mock_conversation_agent.agent_id)
    )


@pytest.mark.usefixtures("init_components")
async def test_set_agent_not_entity_deprecated(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that setting an agent that is not an entity is deprecated."""
    mock_integration(hass, MockModule("legacy_agent"))
    entry = MockConfigEntry(domain="legacy_agent")
    entry.add_to_hass(hass)

    conversation.async_set_agent(hass, entry, MockAgent(entry.entry_id, ["en"]))

    assert (
        "Detected that integration 'legacy_agent' sets a conversation agent that "
        "is not a conversation entity. Convert the conversation platform to use "
        "ConversationEntity. This will stop working in Home Assistant 2027.6.0"
    ) in caplog.text


@pytest.mark.usefixtures("init_components")
async def test_reload(hass: HomeAssistant) -> None:
    """Test calling the reload service."""
    language = hass.config.language
    agent = async_get_agent(hass)

    # Load intents
    await agent.async_prepare(language)

    # Confirm intents are loaded
    assert agent._lang_intents.get(language)
    # Confirm config intents are empty
    assert not agent._config_intents_config["intents"]

    # Try to clear for a different language
    await hass.services.async_call(
        "conversation", "reload", {"language": "elvish"}, blocking=True
    )

    # Confirm intents are still loaded
    assert agent._lang_intents.get(language)
    # Confirm config intents are still empty
    assert not agent._config_intents_config["intents"]

    # Reload from a changed configuration file
    hass_config_new = {
        "conversation": {
            "intents": {
                "TestIntent": [
                    "Test intent phrase",
                    "Another test intent phrase",
                ]
            }
        }
    }
    with patch(
        "homeassistant.config.load_yaml_config_file", return_value=hass_config_new
    ):
        await hass.services.async_call("conversation", "reload", {}, blocking=True)

    # Confirm intent cache is cleared
    assert not agent._lang_intents.get(language)
    # Confirm new config intents are loaded
    assert agent._config_intents_config["intents"]


@pytest.mark.usefixtures("init_components")
async def test_prepare_fail(hass: HomeAssistant) -> None:
    """Test calling prepare with a non-existent language."""
    agent = async_get_agent(hass)

    # Load intents
    await agent.async_prepare("not-a-language")

    # Confirm no intents were loaded
    assert agent._lang_intents.get("not-a-language") is default_agent.ERROR_SENTINEL


async def test_agent_id_validator_invalid_agent(
    hass: HomeAssistant, init_components
) -> None:
    """Test validating agent id."""
    with pytest.raises(probatio.Invalid):
        agent_id_validator("invalid_agent")

    agent_id_validator(conversation.HOME_ASSISTANT_AGENT)
    agent_id_validator("conversation.home_assistant")


async def test_get_agent_info(
    hass: HomeAssistant,
    init_components,
    mock_conversation_agent: MockAgent,
    snapshot: SnapshotAssertion,
) -> None:
    """Test get agent info."""
    agent_info = conversation.async_get_agent_info(hass)
    # Test it's the default
    assert conversation.async_get_agent_info(hass, HOME_ASSISTANT_AGENT) == agent_info
    assert conversation.async_get_agent_info(hass, HOME_ASSISTANT_AGENT) == snapshot
    assert (
        conversation.async_get_agent_info(hass, mock_conversation_agent.agent_id)
        == snapshot
    )
    assert conversation.async_get_agent_info(hass, "not exist") is None

    # Test the name when config entry title is empty
    agent_entry = hass.config_entries.async_get_entry("mock-entry")
    hass.config_entries.async_update_entry(agent_entry, title="")

    agent_info = conversation.async_get_agent_info(hass)
    assert agent_info == snapshot

    default_agent = conversation.async_get_agent(hass)
    default_agent._attr_supports_streaming = True
    assert (
        conversation.async_get_agent_info(hass, HOME_ASSISTANT_AGENT).supports_streaming
        is True
    )


@pytest.mark.parametrize("agent_id", AGENT_ID_OPTIONS)
async def test_prepare_agent(
    hass: HomeAssistant,
    init_components,
    agent_id: str,
) -> None:
    """Test prepare agent."""
    with patch(
        "homeassistant.components.conversation.default_agent.DefaultAgent.async_prepare"
    ) as mock_prepare:
        await conversation.async_prepare_agent(hass, agent_id, "en")

    assert len(mock_prepare.mock_calls) == 1


@pytest.mark.parametrize(
    ("response_template", "expected_response"),
    [("response {{ trigger.device_id }}", "response 1234"), ("", "")],
)
async def test_async_handle_sentence_triggers(
    hass: HomeAssistant, response_template: str, expected_response: str
) -> None:
    """Test handling sentence triggers with async_handle_sentence_triggers."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})

    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {
                    "platform": "conversation",
                    "command": ["my trigger"],
                },
                "action": {
                    "set_conversation_response": response_template,
                },
            }
        },
    )

    # Device id will be available in response template
    device_id = "1234"
    user_input = ConversationInput(
        text="my trigger",
        context=Context(),
        conversation_id=None,
        agent_id=conversation.HOME_ASSISTANT_AGENT,
        device_id=device_id,
        satellite_id=None,
        language=hass.config.language,
    )
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, user_input) as chat_log,
    ):
        actual_response = await async_handle_sentence_triggers(
            hass, user_input, chat_log
        )
    assert actual_response == expected_response


async def test_async_handle_intents(hass: HomeAssistant) -> None:
    """Test handling registered intents with async_handle_intents."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})

    # Reuse custom sentences in test config to trigger default agent.
    class OrderBeerIntentHandler(intent.IntentHandler):
        intent_type = "OrderBeer"

        def __init__(self) -> None:
            super().__init__()
            self.was_handled = False

        async def async_handle(
            self, intent_obj: intent.Intent
        ) -> intent.IntentResponse:
            self.was_handled = True
            return intent_obj.create_response()

    handler = OrderBeerIntentHandler()
    intent.async_register(hass, handler)

    # Registered intent will be handled
    user_input = ConversationInput(
        text="I'd like to order a stout",
        context=Context(),
        agent_id=conversation.HOME_ASSISTANT_AGENT,
        conversation_id=None,
        device_id=None,
        satellite_id=None,
        language=hass.config.language,
    )
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, user_input) as chat_log,
    ):
        result = await async_handle_intents(hass, user_input, chat_log)
    assert result is not None
    assert result.intent is not None
    assert result.intent.intent_type == handler.intent_type
    assert handler.was_handled

    # No error messages, just None as a result
    user_input2 = ConversationInput(
        text="this sentence does not exist",
        agent_id=conversation.HOME_ASSISTANT_AGENT,
        context=Context(),
        conversation_id=None,
        device_id=None,
        satellite_id=None,
        language=hass.config.language,
    )
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, user_input2) as chat_log,
    ):
        result = await async_handle_intents(hass, user_input2, chat_log)
    assert result is None


@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(ConversationServiceArgument.AGENT_ID, "ATTR_", id="ATTR_AGENT_ID"),
        pytest.param(
            ConversationServiceArgument.CONVERSATION_ID,
            "ATTR_",
            id="ATTR_CONVERSATION_ID",
        ),
        pytest.param(ConversationServiceArgument.LANGUAGE, "ATTR_", id="ATTR_LANGUAGE"),
        pytest.param(ConversationServiceArgument.TEXT, "ATTR_", id="ATTR_TEXT"),
        pytest.param(ConversationService.PROCESS, "SERVICE_", id="SERVICE_PROCESS"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    replacement: StrEnum,
    constant_prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, conversation.const, replacement, constant_prefix, "2028.2.0"
    )
