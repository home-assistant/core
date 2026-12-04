"""The tests for the HTTP API of the Conversation component."""

from datetime import timedelta
from http import HTTPStatus
from typing import Any
from unittest.mock import patch

from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockUser,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import conversation
from homeassistant.components.conversation import (
    AssistantContent,
    ConversationInput,
    async_get_agent,
    async_get_chat_log,
)
from homeassistant.components.conversation.const import HOME_ASSISTANT_AGENT
from homeassistant.components.conversation.models import ConversationResult
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    chat_session,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    intent,
)
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow

from . import MockAgent

AGENT_ID_OPTIONS = [
    None,
    # Current value of conversation.HOME_ASSISTANT_AGENT,
    "conversation.home_assistant",
]


class OrderBeerIntentHandler(intent.IntentHandler):
    """Handle OrderBeer intent."""

    intent_type = "OrderBeer"

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Return speech response."""
        beer_style = intent_obj.slots["beer_style"]["value"]
        response = intent_obj.create_response()
        response.async_set_speech(f"You ordered a {beer_style}")
        return response


@pytest.mark.parametrize("agent_id", AGENT_ID_OPTIONS)
async def test_http_processing_intent(
    hass: HomeAssistant,
    init_components,
    hass_client: ClientSessionGenerator,
    agent_id,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test processing intent via HTTP API."""
    # Add an alias
    entity_registry.async_get_or_create(
        "light", "demo", "1234", suggested_object_id="kitchen"
    )
    entity_registry.async_update_entity("light.kitchen", aliases={"my cool light"})
    hass.states.async_set("light.kitchen", "off")

    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    client = await hass_client()
    data: dict[str, Any] = {"text": "turn on my cool light"}
    if agent_id:
        data["agent_id"] = agent_id
    resp = await client.post("/api/conversation/process", json=data)

    assert resp.status == HTTPStatus.OK
    assert len(calls) == 1
    data = await resp.json()

    assert data == snapshot


async def test_http_api_no_match(
    hass: HomeAssistant,
    init_components,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the HTTP conversation API with an intent match failure."""
    client = await hass_client()

    # Shouldn't match any intents
    resp = await client.post("/api/conversation/process", json={"text": "do something"})

    assert resp.status == HTTPStatus.OK
    data = await resp.json()

    assert data == snapshot
    assert data["response"]["response_type"] == "error"
    assert data["response"]["data"]["code"] == "no_intent_match"


async def test_http_api_handle_failure(
    hass: HomeAssistant,
    init_components,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the HTTP conversation API with an error during handling."""
    client = await hass_client()

    hass.states.async_set("light.kitchen", "off")

    # Raise an error during intent handling
    def async_handle_error(*args, **kwargs):
        raise intent.IntentHandleError

    with patch("homeassistant.helpers.intent.async_handle", new=async_handle_error):
        resp = await client.post(
            "/api/conversation/process", json={"text": "turn on the kitchen"}
        )

    assert resp.status == HTTPStatus.OK
    data = await resp.json()

    assert data == snapshot
    assert data["response"]["response_type"] == "error"
    assert data["response"]["data"]["code"] == "failed_to_handle"


async def test_http_api_unexpected_failure(
    hass: HomeAssistant,
    init_components,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the HTTP conversation API with an unexpected error during handling."""
    client = await hass_client()

    hass.states.async_set("light.kitchen", "off")

    # Raise an "unexpected" error during intent handling
    def async_handle_error(*args, **kwargs):
        raise intent.IntentUnexpectedError

    with patch("homeassistant.helpers.intent.async_handle", new=async_handle_error):
        resp = await client.post(
            "/api/conversation/process", json={"text": "turn on the kitchen"}
        )

    assert resp.status == HTTPStatus.OK
    data = await resp.json()

    assert data == snapshot
    assert data["response"]["response_type"] == "error"
    assert data["response"]["data"]["code"] == "unknown"


async def test_http_api_wrong_data(
    hass: HomeAssistant, init_components, hass_client: ClientSessionGenerator
) -> None:
    """Test the HTTP conversation API."""
    client = await hass_client()

    resp = await client.post("/api/conversation/process", json={"text": 123})
    assert resp.status == HTTPStatus.BAD_REQUEST

    resp = await client.post("/api/conversation/process", json={})
    assert resp.status == HTTPStatus.BAD_REQUEST


async def test_http_processing_intent_with_device_satellite_ids(
    hass: HomeAssistant,
    init_components,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test processing intent via HTTP API with both device_id and satellite_id."""
    client = await hass_client()
    mock_result = intent.IntentResponse(language=hass.config.language)
    mock_result.async_set_speech("test")

    with patch(
        "homeassistant.components.conversation.http.async_converse",
        return_value=ConversationResult(response=mock_result),
    ) as mock_converse:
        resp = await client.post(
            "/api/conversation/process",
            json={
                "text": "test",
                "device_id": "test-device-id",
                "satellite_id": "test-satellite-id",
            },
        )

        assert resp.status == HTTPStatus.OK
        mock_converse.assert_called_once()
        call_kwargs = mock_converse.call_args[1]
        assert call_kwargs["device_id"] == "test-device-id"
        assert call_kwargs["satellite_id"] == "test-satellite-id"


@pytest.mark.parametrize(
    "payload",
    [
        {
            "text": "Test Text",
        },
        {
            "text": "Test Text",
            "language": "test-language",
        },
        {
            "text": "Test Text",
            "conversation_id": "test-conv-id",
        },
        {
            "text": "Test Text",
            "conversation_id": None,
        },
        {
            "text": "Test Text",
            "conversation_id": "test-conv-id",
            "language": "test-language",
        },
        {
            "text": "Test Text",
            "agent_id": HOME_ASSISTANT_AGENT,
        },
    ],
)
async def test_ws_api(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
    payload,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Websocket conversation API."""
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "conversation/process", **payload})

    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == snapshot
    assert msg["result"]["response"]["data"]["code"] == "no_intent_match"


async def test_ws_api_with_device_satellite_ids(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the Websocket conversation API with both device_id and satellite_id."""
    client = await hass_ws_client(hass)
    mock_result = intent.IntentResponse(language=hass.config.language)
    mock_result.async_set_speech("test")

    with patch(
        "homeassistant.components.conversation.http.async_converse",
        return_value=ConversationResult(response=mock_result),
    ) as mock_converse:
        await client.send_json_auto_id(
            {
                "type": "conversation/process",
                "text": "test",
                "device_id": "test-device-id",
                "satellite_id": "test-satellite-id",
            }
        )

        msg = await client.receive_json()

        assert msg["success"]
        mock_converse.assert_called_once()
        call_kwargs = mock_converse.call_args[1]
        assert call_kwargs["device_id"] == "test-device-id"
        assert call_kwargs["satellite_id"] == "test-satellite-id"


@pytest.mark.parametrize("agent_id", AGENT_ID_OPTIONS)
async def test_ws_prepare(
    hass: HomeAssistant, init_components, hass_ws_client: WebSocketGenerator, agent_id
) -> None:
    """Test the Websocket prepare conversation API."""
    agent = async_get_agent(hass)

    # No intents should be loaded yet
    assert not agent._lang_intents.get(hass.config.language)

    client = await hass_ws_client(hass)

    msg = {"type": "conversation/prepare"}
    if agent_id is not None:
        msg["agent_id"] = agent_id
    await client.send_json_auto_id(msg)

    msg = await client.receive_json()

    assert msg["success"]

    # Intents should now be load
    assert agent._lang_intents.get(hass.config.language)


async def test_get_agent_list(
    hass: HomeAssistant,
    init_components,
    mock_conversation_agent: MockAgent,
    mock_agent_support_all: MockAgent,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test getting agent info."""
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "conversation/agent/list"})
    msg = await client.receive_json()
    assert msg["type"] == "result"
    assert msg["success"]
    assert msg["result"] == snapshot

    await client.send_json_auto_id(
        {"type": "conversation/agent/list", "language": "smurfish"}
    )
    msg = await client.receive_json()
    assert msg["type"] == "result"
    assert msg["success"]
    assert msg["result"] == snapshot

    await client.send_json_auto_id(
        {"type": "conversation/agent/list", "language": "en"}
    )
    msg = await client.receive_json()
    assert msg["type"] == "result"
    assert msg["success"]
    assert msg["result"] == snapshot

    await client.send_json_auto_id(
        {"type": "conversation/agent/list", "language": "en-UK"}
    )
    msg = await client.receive_json()
    assert msg["type"] == "result"
    assert msg["success"]
    assert msg["result"] == snapshot

    await client.send_json_auto_id(
        {"type": "conversation/agent/list", "language": "de"}
    )
    msg = await client.receive_json()
    assert msg["type"] == "result"
    assert msg["success"]
    assert msg["result"] == snapshot

    await client.send_json_auto_id(
        {"type": "conversation/agent/list", "language": "de", "country": "ch"}
    )
    msg = await client.receive_json()
    assert msg["type"] == "result"
    assert msg["success"]
    assert msg["result"] == snapshot


async def test_ws_hass_agent_debug(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test homeassistant agent debug websocket command."""
    client = await hass_ws_client(hass)

    kitchen_area = area_registry.async_create("kitchen")
    entity_registry.async_get_or_create(
        "light", "demo", "1234", suggested_object_id="kitchen"
    )
    entity_registry.async_update_entity(
        "light.kitchen",
        aliases={"my cool light"},
        area_id=kitchen_area.id,
    )
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", "off")

    on_calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    off_calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")

    await client.send_json_auto_id(
        {
            "type": "conversation/agent/homeassistant/debug",
            "sentences": [
                "turn on my cool light",
                "turn my cool light off",
                "turn on all lights in the kitchen",
                "how many lights are on in the kitchen?",
                "this will not match anything",  # None in results
            ],
        }
    )

    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == snapshot

    # Last sentence should be a failed match
    assert msg["result"]["results"][-1] is None

    # Light state should not have been changed
    assert len(on_calls) == 0
    assert len(off_calls) == 0


async def test_ws_hass_agent_debug_null_result(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test homeassistant agent debug websocket command with a null result."""
    client = await hass_ws_client(hass)

    with patch(
        "homeassistant.components.conversation.default_agent.DefaultAgent.async_recognize_intents",
        return_value=[],
    ):
        await client.send_json_auto_id(
            {
                "type": "conversation/agent/homeassistant/debug",
                "sentences": [
                    "bad sentence",
                ],
            }
        )

        msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == snapshot
    assert msg["result"]["results"] == [None]


async def test_ws_hass_agent_debug_floor(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that debug targets are restricted to the matched floor."""
    first_floor = floor_registry.async_create("first floor")
    floor_registry.async_create("ground floor")

    bedroom_area = area_registry.async_create("bedroom", floor_id=first_floor.floor_id)
    bedroom_light = entity_registry.async_get_or_create(
        "light", "demo", "bedroom", original_name="bedroom light"
    )
    entity_registry.async_update_entity(
        bedroom_light.entity_id, area_id=bedroom_area.id
    )
    hass.states.async_set(bedroom_light.entity_id, "on")

    # Not assigned to a floor
    garage_area = area_registry.async_create("garage")
    garage_light = entity_registry.async_get_or_create(
        "light", "demo", "garage", original_name="garage light"
    )
    entity_registry.async_update_entity(garage_light.entity_id, area_id=garage_area.id)
    hass.states.async_set(garage_light.entity_id, "on")

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "conversation/agent/homeassistant/debug",
            "sentences": [
                "turn off the lights on the first floor",
                "turn off the lights on the ground floor",
            ],
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    results = msg["result"]["results"]
    assert results[0]["match"]
    assert results[0]["targets"] == {bedroom_light.entity_id: {"matched": True}}

    # No areas are assigned to the ground floor
    assert results[1]["match"]
    assert results[1]["targets"] == {}


async def test_ws_hass_agent_debug_unexposed_entity(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that debug targets only include entities exposed to Assist."""
    kitchen_area = area_registry.async_create("kitchen")

    exposed_light = entity_registry.async_get_or_create(
        "light", "demo", "exposed", original_name="exposed light"
    )
    hidden_light = entity_registry.async_get_or_create(
        "light", "demo", "hidden", original_name="hidden light"
    )
    for entity_entry in (exposed_light, hidden_light):
        entity_registry.async_update_entity(
            entity_entry.entity_id, area_id=kitchen_area.id
        )
        hass.states.async_set(entity_entry.entity_id, "on")

    async_expose_entity(hass, conversation.DOMAIN, hidden_light.entity_id, False)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "conversation/agent/homeassistant/debug",
            "sentences": ["turn off the lights in the kitchen"],
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    results = msg["result"]["results"]
    assert results[0]["match"]
    assert results[0]["targets"] == {exposed_light.entity_id: {"matched": True}}


async def test_ws_hass_agent_debug_preferred_area(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that debug targets use the requesting device's area to disambiguate."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)

    bedroom_area = area_registry.async_create("bedroom")
    office_area = area_registry.async_create("office")

    # Duplicate names in two areas
    bedroom_light = entity_registry.async_get_or_create(
        "light", "demo", "bedroom", original_name="overhead light"
    )
    entity_registry.async_update_entity(
        bedroom_light.entity_id, area_id=bedroom_area.id
    )
    hass.states.async_set(bedroom_light.entity_id, "on")

    office_light = entity_registry.async_get_or_create(
        "light", "demo", "office", original_name="overhead light"
    )
    entity_registry.async_update_entity(office_light.entity_id, area_id=office_area.id)
    hass.states.async_set(office_light.entity_id, "on")

    voice_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("demo", "voice-satellite")},
    )
    device_registry.async_update_device(voice_device.id, area_id=office_area.id)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "conversation/agent/homeassistant/debug",
            "sentences": ["turn off the overhead light"],
            "device_id": voice_device.id,
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    results = msg["result"]["results"]
    assert results[0]["match"]
    assert results[0]["targets"] == {office_light.entity_id: {"matched": True}}


@pytest.mark.usefixtures("init_components")
async def test_ws_hass_agent_debug_name_fallback(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that debug shows the name match if nothing is in the device's area."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)

    bedroom_area = area_registry.async_create("bedroom")
    office_area = area_registry.async_create("office")

    office_light = entity_registry.async_get_or_create(
        "light", "demo", "office", original_name="lights"
    )
    entity_registry.async_update_entity(office_light.entity_id, area_id=office_area.id)
    hass.states.async_set(office_light.entity_id, "on")

    voice_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("demo", "voice-satellite")},
    )
    device_registry.async_update_device(voice_device.id, area_id=bedroom_area.id)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "conversation/agent/homeassistant/debug",
            "sentences": ["turn off the lights"],
            "device_id": voice_device.id,
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    results = msg["result"]["results"]
    assert results[0]["match"]
    assert results[0]["slots"] == {"name": "lights"}
    assert results[0]["targets"] == {office_light.entity_id: {"matched": True}}


async def test_ws_hass_agent_debug_out_of_range(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test homeassistant agent debug websocket command with an out of range entity."""
    test_light = entity_registry.async_get_or_create(
        "light", "demo", "1234", original_name="test light"
    )
    hass.states.async_set(
        test_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "test light"},
    )

    client = await hass_ws_client(hass)

    # Brightness is in range (0-100)
    await client.send_json_auto_id(
        {
            "type": "conversation/agent/homeassistant/debug",
            "sentences": [
                "set test light brightness to 100%",
            ],
        }
    )

    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == snapshot

    results = msg["result"]["results"]
    assert len(results) == 1
    assert results[0]["match"]

    # Brightness is out of range
    await client.send_json_auto_id(
        {
            "type": "conversation/agent/homeassistant/debug",
            "sentences": [
                "set test light brightness to 1001%",
            ],
        }
    )

    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == snapshot

    results = msg["result"]["results"]
    assert len(results) == 1
    assert not results[0]["match"]

    # Name matched, but brightness didn't
    assert results[0]["slots"] == {"name": "test light"}
    assert results[0]["unmatched_slots"] == {"brightness": 1001}


async def test_ws_hass_agent_debug_custom_sentence(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test homeassistant agent debug websocket command with a custom sentence."""
    # Expecting testing_config/custom_sentences/en/beer.yaml
    intent.async_register(hass, OrderBeerIntentHandler())

    client = await hass_ws_client(hass)

    # Brightness is in range (0-100)
    await client.send_json_auto_id(
        {
            "type": "conversation/agent/homeassistant/debug",
            "sentences": [
                "I'd like to order a lager, please.",
            ],
        }
    )

    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == snapshot

    debug_results = msg["result"].get("results", [])
    assert len(debug_results) == 1
    assert debug_results[0].get("match")
    assert debug_results[0].get("source") == "custom"
    assert debug_results[0].get("file") == "en/beer.yaml"


async def test_ws_hass_agent_debug_sentence_trigger(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test homeassistant agent debug websocket command with a sentence trigger."""
    calls = async_mock_service(hass, "test", "automation")
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {
                    "platform": "conversation",
                    "command": ["hello", "hello[ world]"],
                },
                "action": {
                    "service": "test.automation",
                    "data_template": {"data": "{{ trigger }}"},
                },
            }
        },
    )

    client = await hass_ws_client(hass)

    # List sentence
    await client.send_json_auto_id(
        {
            "type": "conversation/sentences/list",
        }
    )
    await hass.async_block_till_done()

    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == snapshot

    # Use trigger sentence
    await client.send_json_auto_id(
        {
            "type": "conversation/agent/homeassistant/debug",
            "sentences": ["hello world"],
        }
    )
    await hass.async_block_till_done()

    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == snapshot

    debug_results = msg["result"].get("results", [])
    assert len(debug_results) == 1
    assert debug_results[0].get("match")
    assert debug_results[0].get("source") == "trigger"
    assert debug_results[0].get("sentence_template") == "hello[ world]"

    # Trigger should not have been executed
    assert len(calls) == 0


async def test_ws_hass_language_scores(
    hass: HomeAssistant, init_components, hass_ws_client: WebSocketGenerator
) -> None:
    """Test getting language support scores."""
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "conversation/agent/homeassistant/language_scores"}
    )

    msg = await client.receive_json()
    assert msg["success"]

    # Sanity check
    result = msg["result"]
    assert result["languages"]["en-US"] == {
        "cloud": 3,
        "focused_local": 2,
        "full_local": 3,
    }


async def test_ws_hass_language_scores_with_filter(
    hass: HomeAssistant, init_components, hass_ws_client: WebSocketGenerator
) -> None:
    """Test getting language support scores with language/country filter."""
    client = await hass_ws_client(hass)

    # Language filter
    await client.send_json_auto_id(
        {"type": "conversation/agent/homeassistant/language_scores", "language": "de"}
    )

    msg = await client.receive_json()
    assert msg["success"]

    # German should be preferred
    result = msg["result"]
    assert result["preferred_language"] == "de-DE"

    # Language/country filter
    await client.send_json_auto_id(
        {
            "type": "conversation/agent/homeassistant/language_scores",
            "language": "en",
            "country": "GB",
        }
    )

    msg = await client.receive_json()
    assert msg["success"]

    # GB English should be preferred
    result = msg["result"]
    assert result["preferred_language"] == "en-GB"


async def test_ws_chat_log_index_subscription(
    hass: HomeAssistant,
    init_components,
    mock_conversation_input: ConversationInput,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test that we can subscribe to chat logs."""
    client = await hass_ws_client(hass)

    with freeze_time():
        now = utcnow().isoformat()

        with (
            chat_session.async_get_chat_session(hass, context=None) as session,
            async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
        ):
            before_sub_conversation_id = session.conversation_id
            chat_log.async_add_assistant_content_without_tools(
                AssistantContent("test-agent-id", "I hear you")
            )

        await client.send_json_auto_id(
            {"type": "conversation/chat_log/subscribe_index"}
        )
        msg = await client.receive_json()
        assert msg["success"]
        event_id = msg["id"]

        # 1. The INITIAL_STATE event
        msg = await client.receive_json()
        assert msg == {
            "type": "event",
            "id": event_id,
            "event": {
                "event_type": "initial_state",
                "data": [
                    {
                        "conversation_id": before_sub_conversation_id,
                        "continue_conversation": False,
                        "created": now,
                        "content": [
                            {"role": "system", "content": "", "created": now},
                            {"role": "user", "content": "Hello", "created": now},
                            {
                                "role": "assistant",
                                "agent_id": "test-agent-id",
                                "content": "I hear you",
                                "created": now,
                            },
                        ],
                    }
                ],
            },
        }

        with (
            chat_session.async_get_chat_session(hass, context=None) as session,
            async_get_chat_log(hass, session, mock_conversation_input),
        ):
            conversation_id = session.conversation_id

        # We should receive 2 events for this newly created chat:
        # 1. The CREATED event, with the message of the first turn
        msg = await client.receive_json()
        assert msg == {
            "type": "event",
            "id": event_id,
            "event": {
                "conversation_id": conversation_id,
                "event_type": "created",
                "data": {
                    "chat_log": {
                        "conversation_id": conversation_id,
                        "continue_conversation": False,
                        "created": now,
                        "content": [
                            {"role": "system", "content": "", "created": now},
                            {"role": "user", "content": "Hello", "created": now},
                        ],
                    }
                },
            },
        }

        # Trigger session cleanup
        with patch(
            "homeassistant.helpers.chat_session.CONVERSATION_TIMEOUT",
            timedelta(0),
        ):
            async_fire_time_changed(hass, fire_all=True)

        # 2. The DELETED events of both conversations
        deleted = set()
        for _ in range(2):
            msg = await client.receive_json()
            assert msg["event"]["event_type"] == "deleted"
            deleted.add(msg["event"]["conversation_id"])
        assert deleted == {before_sub_conversation_id, conversation_id}


async def test_ws_chat_log_index_subscription_requires_admin(
    hass: HomeAssistant,
    init_components,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Test that chat log subscription requires admin access."""
    # Create a non-admin user
    hass_admin_user.groups = []
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "conversation/chat_log/subscribe_index",
        }
    )
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"


async def test_ws_chat_log_subscription_during_turn(
    hass: HomeAssistant,
    init_components,
    mock_conversation_input: ConversationInput,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test subscribing to a chat log while a turn is in progress."""
    client = await hass_ws_client(hass)

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        conversation_id = session.conversation_id
        chat_log.async_add_assistant_content_without_tools(
            AssistantContent("test-agent-id", "I hear you")
        )

    with (
        chat_session.async_get_chat_session(
            hass, conversation_id, context=None
        ) as session,
        async_get_chat_log(hass, session, mock_conversation_input),
    ):
        await client.send_json_auto_id(
            {
                "type": "conversation/chat_log/subscribe",
                "conversation_id": conversation_id,
            }
        )
        msg = await client.receive_json()
        assert msg["success"]

        # The initial state includes the message of the open turn.
        msg = await client.receive_json()
        assert msg["event"]["event_type"] == "initial_state"
        assert [content["role"] for content in msg["event"]["data"]["content"]] == [
            "system",
            "user",
            "assistant",
            "user",
        ]


async def test_ws_chat_log_subscription(
    hass: HomeAssistant,
    init_components,
    mock_conversation_input: ConversationInput,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test that we can subscribe to chat logs."""
    client = await hass_ws_client(hass)

    with freeze_time():
        now = utcnow().isoformat()

        with (
            chat_session.async_get_chat_session(hass, context=None) as session,
            async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
        ):
            conversation_id = session.conversation_id
            chat_log.async_add_assistant_content_without_tools(
                AssistantContent("test-agent-id", "I hear you")
            )

        await client.send_json_auto_id(
            {
                "type": "conversation/chat_log/subscribe",
                "conversation_id": conversation_id,
            }
        )
        msg = await client.receive_json()
        assert msg["success"]
        event_id = msg["id"]

        # 1. The INITIAL_STATE event (fired before content is added)
        msg = await client.receive_json()
        assert msg == {
            "type": "event",
            "id": event_id,
            "event": {
                "event_type": "initial_state",
                "data": {
                    "conversation_id": conversation_id,
                    "continue_conversation": False,
                    "created": now,
                    "content": [
                        {"role": "system", "content": "", "created": now},
                        {"role": "user", "content": "Hello", "created": now},
                        {
                            "role": "assistant",
                            "agent_id": "test-agent-id",
                            "content": "I hear you",
                            "created": now,
                        },
                    ],
                },
            },
        }

        with (
            chat_session.async_get_chat_session(
                hass, conversation_id, context=None
            ) as session,
            async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
        ):
            chat_log.async_add_assistant_content_without_tools(
                AssistantContent("test-agent-id", "I still hear you")
            )

        # 2. The user input content added event
        msg = await client.receive_json()
        assert msg == {
            "type": "event",
            "id": event_id,
            "event": {
                "conversation_id": conversation_id,
                "event_type": "content_added",
                "data": {
                    "content": {
                        "content": "Hello",
                        "role": "user",
                        "created": now,
                    },
                },
            },
        }

        # 3. The assistant input content added event
        msg = await client.receive_json()
        assert msg == {
            "type": "event",
            "id": event_id,
            "event": {
                "conversation_id": conversation_id,
                "event_type": "content_added",
                "data": {
                    "content": {
                        "agent_id": "test-agent-id",
                        "content": "I still hear you",
                        "role": "assistant",
                        "created": now,
                    },
                },
            },
        }

        # Forward time to mimic auto-cleanup

        # 4. The UPDATED event (since no assistant message was added)
        msg = await client.receive_json()
        assert msg == {
            "type": "event",
            "id": event_id,
            "event": {
                "conversation_id": conversation_id,
                "event_type": "updated",
                "data": {
                    "chat_log": {
                        "continue_conversation": False,
                        "conversation_id": conversation_id,
                        "created": now,
                        "content": [
                            {
                                "content": "",
                                "role": "system",
                                "created": now,
                            },
                            {
                                "content": "Hello",
                                "role": "user",
                                "created": now,
                            },
                            {
                                "agent_id": "test-agent-id",
                                "content": "I hear you",
                                "role": "assistant",
                                "created": now,
                            },
                            {
                                "content": "Hello",
                                "role": "user",
                                "created": now,
                            },
                            {
                                "agent_id": "test-agent-id",
                                "content": "I still hear you",
                                "role": "assistant",
                                "created": now,
                            },
                        ],
                    },
                },
            },
        }

        # Trigger session cleanup
        with patch(
            "homeassistant.helpers.chat_session.CONVERSATION_TIMEOUT",
            timedelta(0),
        ):
            async_fire_time_changed(hass, fire_all=True)

        # 5. The DELETED event
        msg = await client.receive_json()
        assert msg == {
            "type": "event",
            "id": event_id,
            "event": {
                "conversation_id": conversation_id,
                "event_type": "deleted",
                "data": {},
            },
        }

        # Subscribing now will fail
        await client.send_json_auto_id(
            {
                "type": "conversation/chat_log/subscribe",
                "conversation_id": conversation_id,
            }
        )
        msg = await client.receive_json()
        assert not msg["success"]
        assert msg["error"]["code"] == "not_found"
