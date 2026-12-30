"""Test for the default agent."""

from collections import defaultdict
from collections.abc import Callable, Generator
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from hassil.intents import Intents
from hassil.recognize import Intent, IntentData, MatchEntity, RecognizeResult
from home_assistant_intents import ErrorKey
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockUser,
    async_mock_service,
    setup_test_component_platform,
)
from syrupy.assertion import SnapshotAssertion
import yaml

from homeassistant.components import conversation, cover, media_player, weather
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.conversation import (
    DOMAIN,
    ConversationServiceArgument,
    async_get_agent,
    default_agent,
    gazetteer,
    get_agent_manager,
)
from homeassistant.components.conversation.chat_log import (
    AssistantContent,
    ToolResultContent,
    async_get_chat_log,
)
from homeassistant.components.conversation.default_agent import (
    METADATA_CUSTOM_SENTENCE,
    LanguageIntents,
    _get_match_error_response,
)
from homeassistant.components.conversation.models import ConversationInput
from homeassistant.components.cover import CoverService
from homeassistant.components.homeassistant.exposed_entities import (
    async_get_assistant_settings,
)
from homeassistant.components.intent import (
    TimerEventType,
    TimerInfo,
    async_register_timer_handler,
)
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.timer_list import DOMAIN as TIMER_LIST_DOMAIN
from homeassistant.const import (
    STATE_CLOSED,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Context,
    HomeAssistant,
    callback,
)
from homeassistant.helpers import (
    area_registry as ar,
    chat_session,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    intent,
)
from homeassistant.setup import async_setup_component

from . import expose_entity, expose_new

from tests.components.light.common import MockLight


class OrderBeerIntentHandler(intent.IntentHandler):
    """Handle OrderBeer intent."""

    intent_type = "OrderBeer"

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Return speech response."""
        beer_style = intent_obj.slots["beer_style"]["value"]
        response = intent_obj.create_response()
        response.async_set_speech(f"You ordered a {beer_style}")
        return response


@pytest.fixture
async def init_components(hass: HomeAssistant) -> None:
    """Initialize relevant components with empty configs."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, TIMER_LIST_DOMAIN, {})
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "intent", {})


@pytest.fixture
def set_custom_sentences(
    hass: HomeAssistant, tmp_path: Path
) -> Generator[Callable[[dict[str, Any]], None]]:
    """Return a function that sets the intents of the English custom sentences."""
    config_path = hass.config.path

    def path(*parts: str) -> str:
        if parts[:1] == ("custom_sentences",):
            return str(tmp_path.joinpath(*parts[1:]))
        return config_path(*parts)

    def set_intents(intents: dict[str, Any]) -> None:
        (tmp_path / "en").mkdir()
        (tmp_path / "en" / "sentences.yaml").write_text(
            yaml.dump({"language": "en", "intents": intents}), encoding="utf-8"
        )

    with patch.object(hass.config, "path", path):
        yield set_intents


@pytest.mark.parametrize(
    "er_kwargs",
    [
        {"hidden_by": er.RegistryEntryHider.USER},
        {"hidden_by": er.RegistryEntryHider.INTEGRATION},
        {"entity_category": EntityCategory.CONFIG},
        {"entity_category": EntityCategory.DIAGNOSTIC},
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_hidden_entities_skipped(
    hass: HomeAssistant, er_kwargs: dict[str, Any], entity_registry: er.EntityRegistry
) -> None:
    """Test we skip hidden entities."""

    entity_registry.async_get_or_create(
        "light", "demo", "1234", suggested_object_id="Test light", **er_kwargs
    )
    hass.states.async_set("light.test_light", "off")
    calls = async_mock_service(hass, HOMEASSISTANT_DOMAIN, "turn_on")
    result = await conversation.async_converse(
        hass, "turn on test light", None, Context(), None
    )

    assert len(calls) == 0
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS


@pytest.mark.usefixtures("init_components")
async def test_exposed_domains(hass: HomeAssistant) -> None:
    """Test that we can't interact with entities that aren't exposed."""
    hass.states.async_set(
        "lock.front_door",
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "Front Door"},
    )
    hass.states.async_set(
        "script.my_script",
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "My Script"},
    )

    # These are match failures instead of handle failures because the domains
    # aren't exposed by default.
    result = await conversation.async_converse(
        hass, "unlock front door", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS

    result = await conversation.async_converse(
        hass, "run my script", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS


@pytest.mark.usefixtures("init_components")
async def test_exposed_areas(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that all areas are exposed."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")
    area_bedroom = area_registry.async_get_or_create("bedroom_id")
    area_bedroom = area_registry.async_update(area_bedroom.id, name="bedroom")

    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    kitchen_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("demo", "id-1234")},
    )
    device_registry.async_update_device(kitchen_device.id, area_id=area_kitchen.id)

    kitchen_light = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light = entity_registry.async_update_entity(
        kitchen_light.entity_id, device_id=kitchen_device.id
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "on",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "kitchen light"},
    )

    bedroom_light = entity_registry.async_get_or_create("light", "demo", "5678")
    bedroom_light = entity_registry.async_update_entity(
        bedroom_light.entity_id, area_id=area_bedroom.id
    )
    hass.states.async_set(
        bedroom_light.entity_id,
        "on",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "bedroom light"},
    )

    # Hide the bedroom light
    expose_entity(hass, bedroom_light.entity_id, False)

    result = await conversation.async_converse(
        hass, "turn on lights in the kitchen", None, Context(), None
    )

    # All is well for the exposed kitchen light
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert result.response.intent.slots["area"]["value"] == area_kitchen.id
    assert result.response.intent.slots["area"]["text"] == area_kitchen.normalized_name

    # Bedroom has no exposed entities
    result = await conversation.async_converse(
        hass, "turn on lights in the bedroom", None, Context(), None
    )

    # This should be an error because the lights in that area are not exposed
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS

    # But we can still ask questions about the bedroom, even with no exposed entities
    result = await conversation.async_converse(
        hass, "how many lights are on in the bedroom?", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.QUERY_ANSWER


@pytest.mark.usefixtures("init_components")
async def test_conversation_agent(hass: HomeAssistant) -> None:
    """Test DefaultAgent."""
    agent = async_get_agent(hass)
    with patch(
        "homeassistant.components.conversation.default_agent.get_languages",
        return_value=["dwarvish", "elvish", "entish"],
    ):
        assert agent.supported_languages == ["dwarvish", "elvish", "entish"]

    state = hass.states.get(agent.entity_id)
    assert state
    assert state.state == STATE_UNKNOWN
    assert (
        state.attributes["supported_features"]
        == conversation.ConversationEntityFeature.CONTROL
    )


@pytest.mark.usefixtures("init_components")
async def test_punctuation(hass: HomeAssistant) -> None:
    """Test punctuation is handled properly."""
    hass.states.async_set(
        "light.test_light",
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "Test light"},
    )
    expose_entity(hass, "light.test_light", True)

    calls = async_mock_service(hass, "light", "turn_on")
    result = await conversation.async_converse(
        hass, "Turn?? on,, test;; light!!!", None, Context(), None
    )

    assert len(calls) == 1
    assert calls[0].data["entity_id"][0] == "light.test_light"
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert result.response.intent.slots["name"]["value"] == "test light"
    assert result.response.intent.slots["name"]["text"] == "test light"


@pytest.mark.parametrize(
    "sentence",
    [
        # STT may or may not insert the comma based on speech cadence
        "Turn off upstairs, hallway",
        "Turn off upstairs hallway",
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_punctuation_in_alias(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    sentence: str,
) -> None:
    """Test that an alias containing punctuation can still be matched.

    The input is matched with punctuation removed, so the alias must be too.
    """
    entity_registry.async_get_or_create(
        "light", "demo", "1234", suggested_object_id="test_light"
    )
    entity_registry.async_update_entity(
        "light.test_light", aliases=["Upstairs, hallway"]
    )
    hass.states.async_set(
        "light.test_light",
        "on",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "Test light"},
    )
    expose_entity(hass, "light.test_light", True)

    calls = async_mock_service(hass, "light", "turn_off")
    result = await conversation.async_converse(hass, sentence, None, Context(), None)

    assert len(calls) == 1
    assert calls[0].data["entity_id"][0] == "light.test_light"
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE


@pytest.mark.parametrize(
    "sentence",
    [
        # STT may or may not insert the comma based on speech cadence
        "Turn on lights in second, floor",
        "Turn on lights in second floor",
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_punctuation_in_area_alias(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    sentence: str,
) -> None:
    """Test that an area alias containing punctuation can still be matched.

    The input is matched with punctuation removed, so the alias must be too.
    """
    area = area_registry.async_get_or_create("area_id")
    area = area_registry.async_update(area.id, aliases={"Second, floor"})

    entity_registry.async_get_or_create(
        "light", "demo", "1234", suggested_object_id="test_light"
    )
    entity_registry.async_update_entity("light.test_light", area_id=area.id)
    hass.states.async_set(
        "light.test_light",
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "Test light"},
    )
    expose_entity(hass, "light.test_light", True)

    calls = async_mock_service(hass, "light", "turn_on")
    result = await conversation.async_converse(hass, sentence, None, Context(), None)

    assert len(calls) == 1
    assert calls[0].data["entity_id"][0] == "light.test_light"
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert result.response.intent.slots["area"]["value"] == area.id


async def test_expose_flag_automatically_set(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test DefaultAgent sets the expose flag on all entities automatically."""
    assert await async_setup_component(hass, "homeassistant", {})

    light = entity_registry.async_get_or_create("light", "demo", "1234")
    test = entity_registry.async_get_or_create("test", "demo", "1234")

    assert async_get_assistant_settings(hass, conversation.DOMAIN) == {}

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    with patch("homeassistant.components.http.HomeAssistantHTTP.start"):
        await hass.async_start()

    # After setting up conversation, the expose flag should now be set on all entities
    assert async_get_assistant_settings(hass, conversation.DOMAIN) == {
        "conversation.home_assistant": {"should_expose": False},
        light.entity_id: {"should_expose": True},
        test.entity_id: {"should_expose": False},
    }

    # New entities will automatically have the expose flag set
    new_light = "light.demo_2345"
    hass.states.async_set(new_light, "test")
    await hass.async_block_till_done()
    assert async_get_assistant_settings(hass, conversation.DOMAIN) == {
        "conversation.home_assistant": {"should_expose": False},
        light.entity_id: {"should_expose": True},
        new_light: {"should_expose": True},
        test.entity_id: {"should_expose": False},
    }


@pytest.mark.usefixtures("init_components")
async def test_unexposed_entities_skipped(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that unexposed entities are skipped in exposed areas."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")

    # Both lights are in the kitchen
    exposed_light = entity_registry.async_get_or_create("light", "demo", "1234")
    exposed_light = entity_registry.async_update_entity(
        exposed_light.entity_id,
        area_id=area_kitchen.id,
    )
    hass.states.async_set(exposed_light.entity_id, "off")

    unexposed_light = entity_registry.async_get_or_create("light", "demo", "5678")
    unexposed_light = entity_registry.async_update_entity(
        unexposed_light.entity_id,
        area_id=area_kitchen.id,
    )
    hass.states.async_set(unexposed_light.entity_id, "off")

    # On light is exposed, the other is not
    expose_entity(hass, exposed_light.entity_id, True)
    expose_entity(hass, unexposed_light.entity_id, False)

    # Only one light should be turned on
    calls = async_mock_service(hass, "light", "turn_on")
    result = await conversation.async_converse(
        hass, "turn on kitchen lights", None, Context(), None
    )

    assert len(calls) == 1
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert result.response.intent.slots["area"]["value"] == area_kitchen.id
    assert result.response.intent.slots["area"]["text"] == area_kitchen.normalized_name

    # Only one light should be returned
    hass.states.async_set(exposed_light.entity_id, "on")
    hass.states.async_set(unexposed_light.entity_id, "on")
    result = await conversation.async_converse(
        hass, "how many lights are on in the kitchen", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert len(result.response.matched_states) == 1
    assert result.response.matched_states[0].entity_id == exposed_light.entity_id


@pytest.mark.usefixtures("init_components")
async def test_duplicated_names_resolved_with_device_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities deduplication with device ID context."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_bedroom = area_registry.async_get_or_create("bedroom_id")

    kitchen_light = entity_registry.async_get_or_create("light", "demo", "1234")
    bedroom_light = entity_registry.async_get_or_create("light", "demo", "5678")

    # Same name and alias
    for light in (kitchen_light, bedroom_light):
        light = entity_registry.async_update_entity(
            light.entity_id,
            name="top light",
            aliases=[er.COMPUTED_NAME, "overhead light"],
        )
        hass.states.async_set(
            light.entity_id,
            "off",
            attributes={EntityStateAttribute.FRIENDLY_NAME: light.name},
        )
    # Different areas
    kitchen_light = entity_registry.async_update_entity(
        kitchen_light.entity_id,
        area_id=area_kitchen.id,
    )
    bedroom_light = entity_registry.async_update_entity(
        bedroom_light.entity_id,
        area_id=area_bedroom.id,
    )

    # Pipeline device in bedroom area
    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    assist_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("demo", "id-1234")},
    )
    assist_device = device_registry.async_update_device(
        assist_device.id,
        area_id=area_bedroom.id,
    )

    # Check name and alias
    for name in ("top light", "overhead light"):
        # Only one light should be turned on
        calls = async_mock_service(hass, "light", "turn_on")
        result = await conversation.async_converse(
            hass, f"turn on {name}", None, Context(), device_id=assist_device.id
        )

        assert len(calls) == 1
        assert calls[0].data["entity_id"][0] == bedroom_light.entity_id

        assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
        assert result.response.intent is not None
        assert result.response.intent.slots.get("name", {}).get("value") == name
        assert result.response.intent.slots.get("name", {}).get("text") == name


@pytest.mark.usefixtures("init_components")
async def test_device_rename_refreshes_slot_list(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test renaming a device makes the entity matchable by its new computed name."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections=set(),
        identifiers={("demo", "device-1")},
        name="Kitchen",
    )

    light = entity_registry.async_get_or_create(
        "light",
        "demo",
        "1234",
        device_id=device.id,
        has_entity_name=True,
        original_name="Light",
    )
    hass.states.async_set(light.entity_id, "off")
    expose_entity(hass, light.entity_id, True)

    # Populate the slot list cache: the current computed name matches.
    calls = async_mock_service(hass, "light", "turn_on")
    result = await conversation.async_converse(
        hass, "turn on Kitchen Light", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1

    # Renaming the device changes the light's computed name to "Bedroom Light".
    device_registry.async_update_device(device.id, name_by_user="Bedroom")
    await hass.async_block_till_done()

    # The new name is now matchable.
    calls = async_mock_service(hass, "light", "turn_on")
    result = await conversation.async_converse(
        hass, "turn on Bedroom Light", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1


@pytest.mark.usefixtures("init_components")
async def test_entity_moved_to_device_refreshes_slot_list(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test moving an entity to another device updates its matchable computed name."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    kitchen = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections=set(),
        identifiers={("demo", "kitchen")},
        name="Kitchen",
    )
    bedroom = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections=set(),
        identifiers={("demo", "bedroom")},
        name="Bedroom",
    )

    light = entity_registry.async_get_or_create(
        "light",
        "demo",
        "1234",
        device_id=kitchen.id,
        has_entity_name=True,
        original_name="Light",
    )
    hass.states.async_set(light.entity_id, "off")
    expose_entity(hass, light.entity_id, True)

    # Populate the slot list cache: the current computed name matches.
    calls = async_mock_service(hass, "light", "turn_on")
    result = await conversation.async_converse(
        hass, "turn on Kitchen Light", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1

    # Moving the light to the bedroom changes its computed name to "Bedroom Light".
    entity_registry.async_update_entity(light.entity_id, device_id=bedroom.id)
    await hass.async_block_till_done()

    # The new name is now matchable.
    calls = async_mock_service(hass, "light", "turn_on")
    result = await conversation.async_converse(
        hass, "turn on Bedroom Light", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1


@pytest.mark.usefixtures("init_components")
async def test_trigger_sentences(hass: HomeAssistant) -> None:
    """Test registering/unregistering/matching a few trigger sentences."""
    trigger_sentences = ["It's party time", "It is time to party"]
    trigger_response = "Cowabunga!"

    manager = get_agent_manager(hass)

    callback = AsyncMock(return_value=trigger_response)
    unregister = manager.register_trigger(trigger_sentences, callback)

    result = await conversation.async_converse(hass, "Not the trigger", None, Context())
    assert result.response.response_type is intent.IntentResponseType.ERROR

    # Using different case and including punctuation
    test_sentences = ["it's party time!", "IT IS TIME TO PARTY."]
    for sentence in test_sentences:
        callback.reset_mock()
        result = await conversation.async_converse(hass, sentence, None, Context())
        assert callback.call_count == 1
        assert callback.call_args[0][0].text == sentence
        assert result.response.response_type is intent.IntentResponseType.ACTION_DONE, (
            sentence
        )
        assert result.response.speech == {
            "plain": {"speech": trigger_response, "extra_data": None}
        }

    unregister()

    # Should produce errors now
    callback.reset_mock()
    for sentence in test_sentences:
        result = await conversation.async_converse(hass, sentence, None, Context())
        assert result.response.response_type is intent.IntentResponseType.ERROR, (
            sentence
        )

    assert len(callback.mock_calls) == 0


@pytest.mark.parametrize(
    ("language", "expected"),
    [("en", "English done"), ("de", "German done"), ("not_translated", "Done")],
)
@pytest.mark.usefixtures("init_components")
async def test_trigger_sentence_response_translation(
    hass: HomeAssistant, language: str, expected: str
) -> None:
    """Test translation of default response 'done'."""
    hass.config.language = language

    manager = get_agent_manager(hass)

    translations = {
        "en": {"component.conversation.conversation.agent.done": "English done"},
        "de": {"component.conversation.conversation.agent.done": "German done"},
        "not_translated": {},
    }

    with patch(
        "homeassistant.components.conversation.default_agent.translation.async_get_translations",
        return_value=translations.get(language),
    ):
        unregister = manager.register_trigger(
            ["test sentence"], AsyncMock(return_value=None)
        )
        result = await conversation.async_converse(
            hass, "test sentence", None, Context()
        )
        assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
        assert result.response.speech == {
            "plain": {"speech": expected, "extra_data": None}
        }

        unregister()


@pytest.mark.usefixtures("init_components", "sl_setup")
async def test_shopping_list_add_item(hass: HomeAssistant) -> None:
    """Test adding an item to the shopping list through the default agent."""
    result = await conversation.async_converse(
        hass, "add apples to my shopping list", None, Context()
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech == {
        "plain": {"speech": "Added apples", "extra_data": None}
    }


@pytest.mark.usefixtures("init_components")
async def test_nevermind_intent(hass: HomeAssistant) -> None:
    """Test HassNevermind intent through the default agent."""
    result = await conversation.async_converse(hass, "nevermind", None, Context())
    assert result.response.intent is not None
    assert result.response.intent.intent_type == intent.INTENT_NEVERMIND

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert not result.response.speech


@pytest.mark.usefixtures("init_components")
async def test_respond_intent(hass: HomeAssistant) -> None:
    """Test HassRespond intent through the default agent."""
    result = await conversation.async_converse(hass, "hello", None, Context())
    assert result.response.intent is not None
    assert result.response.intent.intent_type == intent.INTENT_RESPOND

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "Hello from Home Assistant."


@pytest.mark.usefixtures("init_components")
async def test_satellite_area_context(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that including a satellite will target a specific area."""
    turn_on_calls = async_mock_service(hass, "light", "turn_on")
    turn_off_calls = async_mock_service(hass, "light", "turn_off")

    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")
    area_bedroom = area_registry.async_get_or_create("bedroom_id")
    area_bedroom = area_registry.async_update(area_bedroom.id, name="bedroom")

    # Create 2 lights in each area
    area_lights = defaultdict(list)
    all_lights = []
    for area in (area_kitchen, area_bedroom):
        for i in range(2):
            light_entity = entity_registry.async_get_or_create(
                "light", "demo", f"{area.name}-light-{i}"
            )
            light_entity = entity_registry.async_update_entity(
                light_entity.entity_id, area_id=area.id
            )
            hass.states.async_set(
                light_entity.entity_id,
                "off",
                attributes={
                    EntityStateAttribute.FRIENDLY_NAME: f"{area.name} light {i}"
                },
            )
            area_lights[area.id].append(light_entity)
            all_lights.append(light_entity)

    # Create voice satellites in each area
    entry = MockConfigEntry()
    entry.add_to_hass(hass)

    kitchen_satellite = entity_registry.async_get_or_create(
        "assist_satellite", "demo", "kitchen"
    )
    entity_registry.async_update_entity(
        kitchen_satellite.entity_id, area_id=area_kitchen.id
    )

    bedroom_satellite = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("demo", "id-satellite-bedroom")},
    )
    device_registry.async_update_device(bedroom_satellite.id, area_id=area_bedroom.id)

    # Turn on lights in the area of a device
    result = await conversation.async_converse(
        hass,
        "turn on the lights",
        None,
        Context(),
        None,
        satellite_id=kitchen_satellite.entity_id,
    )
    await hass.async_block_till_done()
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert result.response.intent.slots["area"]["value"] == area_kitchen.id
    assert result.response.intent.slots["area"]["text"] == area_kitchen.normalized_name

    # Verify only kitchen lights were targeted
    assert {s.entity_id for s in result.response.matched_states} == {
        e.entity_id for e in area_lights[area_kitchen.id]
    }
    assert {c.data["entity_id"][0] for c in turn_on_calls} == {
        e.entity_id for e in area_lights[area_kitchen.id]
    }
    turn_on_calls.clear()

    # Ensure we can still target other areas by name
    result = await conversation.async_converse(
        hass,
        "turn on lights in the bedroom",
        None,
        Context(),
        None,
        satellite_id=kitchen_satellite.entity_id,
    )
    await hass.async_block_till_done()
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert result.response.intent.slots["area"]["value"] == area_bedroom.id
    assert result.response.intent.slots["area"]["text"] == area_bedroom.normalized_name

    # Verify only bedroom lights were targeted
    assert {s.entity_id for s in result.response.matched_states} == {
        e.entity_id for e in area_lights[area_bedroom.id]
    }
    assert {c.data["entity_id"][0] for c in turn_on_calls} == {
        e.entity_id for e in area_lights[area_bedroom.id]
    }
    turn_on_calls.clear()

    # Turn off all lights in the area of the other device
    result = await conversation.async_converse(
        hass,
        "turn lights off",
        None,
        Context(),
        None,
        device_id=bedroom_satellite.id,
    )
    await hass.async_block_till_done()
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert result.response.intent.slots["area"]["value"] == area_bedroom.id
    assert result.response.intent.slots["area"]["text"] == area_bedroom.normalized_name

    # Verify only bedroom lights were targeted
    assert {s.entity_id for s in result.response.matched_states} == {
        e.entity_id for e in area_lights[area_bedroom.id]
    }
    assert {c.data["entity_id"][0] for c in turn_off_calls} == {
        e.entity_id for e in area_lights[area_bedroom.id]
    }
    turn_off_calls.clear()


@pytest.mark.usefixtures("init_components")
async def test_error_no_device(hass: HomeAssistant) -> None:
    """Test error message when device/entity doesn't exist."""
    result = await conversation.async_converse(
        hass, "turn on missing entity", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any device called missing entity"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_exposed(hass: HomeAssistant) -> None:
    """Test error message when device/entity exists but is not exposed."""
    hass.states.async_set("light.kitchen_light", "off")
    expose_entity(hass, "light.kitchen_light", False)

    result = await conversation.async_converse(
        hass, "turn on kitchen light", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, kitchen light is not exposed"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_exposed_query(hass: HomeAssistant) -> None:
    """Test error message when querying an entity that exists but is not exposed."""
    hass.states.async_set("light.kitchen_light", "off")
    expose_entity(hass, "light.kitchen_light", False)

    result = await conversation.async_converse(
        hass, "is the kitchen light on?", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, kitchen light is not exposed"
    )


@pytest.mark.usefixtures("init_components")
async def test_query_state_no_device_exposed(hass: HomeAssistant) -> None:
    """Test that a query without a name is answered when no entity is exposed."""
    hass.states.async_set("light.kitchen_light", "off")
    expose_entity(hass, "light.kitchen_light", False)

    hass.states.async_set("light.bedroom_light", "on")
    expose_entity(hass, "light.bedroom_light", False)

    result = await conversation.async_converse(
        hass, "how many lights are on?", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert not result.response.matched_states


@pytest.mark.usefixtures("init_components")
async def test_error_no_area(hass: HomeAssistant) -> None:
    """Test error message when area doesn't exist."""
    result = await conversation.async_converse(
        hass, "turn on the lights in missing area", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any area called missing area"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_floor(hass: HomeAssistant) -> None:
    """Test error message when floor doesn't exist."""
    result = await conversation.async_converse(
        hass, "turn on all the lights on missing floor", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any floor called missing"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_in_area(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """Test error message when area exists but is does not contain a device/entity."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")
    result = await conversation.async_converse(
        hass, "turn on missing entity in the kitchen", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any device called"
        " missing entity in the kitchen area"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_on_floor(
    hass: HomeAssistant,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test error message when floor exists but is does not contain a device/entity."""
    floor_registry.async_create("ground")
    result = await conversation.async_converse(
        hass, "turn on missing entity on ground floor", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any device called missing entity in the ground floor"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_on_floor_exposed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test error message when a device/entity exists on a floor but isn't exposed."""
    floor_ground = floor_registry.async_create("ground")

    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(
        area_kitchen.id, name="kitchen", floor_id=floor_ground.floor_id
    )

    kitchen_light = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light = entity_registry.async_update_entity(
        kitchen_light.entity_id,
        name="test light",
        area_id=area_kitchen.id,
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: kitchen_light.name},
    )
    expose_entity(hass, kitchen_light.entity_id, False)
    await hass.async_block_till_done()

    # We don't have a sentence for turning on devices by floor
    name = MatchEntity(name="name", value=kitchen_light.name, text=kitchen_light.name)
    floor = MatchEntity(name="floor", value=floor_ground.name, text=floor_ground.name)
    recognize_result = RecognizeResult(
        intent=Intent("HassTurnOn"),
        intent_data=IntentData([]),
        entities={"name": name, "floor": floor},
        entities_list=[name, floor],
    )

    with patch(
        "homeassistant.components.conversation.default_agent.recognize_ranked",
        return_value=[recognize_result],
    ):
        result = await conversation.async_converse(
            hass, "turn on test light on the ground floor", None, Context(), None
        )

        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code
            == intent.IntentResponseErrorCode.NO_VALID_TARGETS
        )
        assert (
            result.response.speech["plain"]["speech"]
            == "Sorry, test light in the ground floor is not exposed"
        )


@pytest.mark.usefixtures("init_components")
async def test_error_device_in_other_area(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test error message when a known device exists, but not in the asked-for area."""
    area_kitchen = area_registry.async_update(
        area_registry.async_get_or_create("kitchen_id").id, name="kitchen"
    )
    area_bedroom = area_registry.async_update(
        area_registry.async_get_or_create("bedroom_id").id, name="bedroom"
    )

    # The kitchen has a light, so the area itself is a valid target
    for object_id, name, area in (
        ("1234", "ceiling", area_kitchen),
        ("5678", "test light", area_bedroom),
    ):
        entry = entity_registry.async_get_or_create("light", "demo", object_id)
        entry = entity_registry.async_update_entity(
            entry.entity_id, name=name, area_id=area.id
        )
        hass.states.async_set(
            entry.entity_id, "off", {EntityStateAttribute.FRIENDLY_NAME: name}
        )
        expose_entity(hass, entry.entity_id, True)
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "turn on the test light in the kitchen", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any device called test light in the kitchen area"
    )


@pytest.mark.parametrize("reason", list(intent.MatchFailedReason))
def test_match_error_response_never_falls_back(
    reason: intent.MatchFailedReason,
) -> None:
    """Test every failure keeps its own message when the constraint was set.

    A reason with no branch used to reach the generic "couldn't understand"
    error, which says nothing about what was actually wrong.
    """
    match_error = intent.MatchFailedError(
        result=intent.MatchTargetsResult(False, reason, no_match_name="test light"),
        constraints=intent.MatchTargetsConstraints(
            name="test light",
            area_name="kitchen",
            domains={"light"},
            device_classes={"garage"},
            states={"on"},
        ),
    )

    error_key, _error_args = _get_match_error_response(match_error)

    assert error_key is not ErrorKey.NO_INTENT


@pytest.mark.parametrize(
    ("reason", "expected_key", "expected_args"),
    [
        pytest.param(
            intent.MatchFailedReason.NAME,
            ErrorKey.NO_ENTITY,
            {"entity": "test light"},
            id="name",
        ),
        pytest.param(
            intent.MatchFailedReason.DOMAIN,
            ErrorKey.NO_DOMAIN,
            {"domain": "light"},
            id="domain",
        ),
        pytest.param(
            intent.MatchFailedReason.ASSISTANT,
            ErrorKey.NO_ENTITY_EXPOSED,
            {"entity": "test light"},
            id="assistant",
        ),
    ],
)
def test_match_error_response_names_the_failed_constraint(
    reason: intent.MatchFailedReason,
    expected_key: ErrorKey,
    expected_args: dict[str, str],
) -> None:
    """Test the reason picks the subject, not whichever constraint was set first.

    A domain failure alongside a name means no entity of that domain exists, so
    saying nothing is called that name would be wrong.
    """
    match_error = intent.MatchFailedError(
        result=intent.MatchTargetsResult(False, reason),
        constraints=intent.MatchTargetsConstraints(
            name="test light", domains={"light"}
        ),
    )

    assert _get_match_error_response(match_error) == (expected_key, expected_args)


@pytest.mark.parametrize(
    ("reason", "expected_key", "expected_args"),
    [
        pytest.param(
            intent.MatchFailedReason.FLOOR,
            ErrorKey.NO_ENTITY_IN_FLOOR,
            {"entity": "test light", "floor": "ground"},
            id="floor",
        ),
        pytest.param(
            intent.MatchFailedReason.AREA,
            ErrorKey.NO_ENTITY_IN_AREA,
            {"entity": "test light", "area": "kitchen"},
            id="area",
        ),
    ],
)
def test_match_error_response_names_the_failed_scope(
    reason: intent.MatchFailedReason,
    expected_key: ErrorKey,
    expected_args: dict[str, str],
) -> None:
    """Test the reason picks the scope when both an area and a floor were asked for.

    Floors are filtered before areas, so a floor failure says nothing about
    whether the area would have matched.
    """
    match_error = intent.MatchFailedError(
        result=intent.MatchTargetsResult(False, reason),
        constraints=intent.MatchTargetsConstraints(
            name="test light", area_name="kitchen", floor_name="ground"
        ),
    )

    assert _get_match_error_response(match_error) == (expected_key, expected_args)


@pytest.mark.usefixtures("init_components")
async def test_error_multiple_targets_without_name_is_spoken(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test an ambiguous match with nothing named speaks a real response.

    duplicate_targets is not an ErrorKey, so this asserts the rendered speech to
    catch the key failing to resolve and falling back to the generic error.
    """
    area_kitchen = area_registry.async_update(
        area_registry.async_get_or_create("kitchen_id").id, name="kitchen"
    )
    for object_id, name in (("1234", "Thermostat One"), ("5678", "Thermostat Two")):
        entry = entity_registry.async_get_or_create("climate", "demo", object_id)
        entry = entity_registry.async_update_entity(
            entry.entity_id, name=name, area_id=area_kitchen.id
        )
        hass.states.async_set(
            entry.entity_id,
            "heat",
            {
                EntityStateAttribute.FRIENDLY_NAME: name,
                "current_temperature": 20,
                EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
            },
        )
        expose_entity(hass, entry.entity_id, True)
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "what is the temperature in the kitchen", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, more than one device matched your request"
    )


def test_match_error_response_multiple_targets_without_name() -> None:
    """Test an ambiguous match with nothing named still reports the ambiguity.

    Several single_target callers constrain only a domain or device class, so
    there is no name to say which one was meant.
    """
    match_error = intent.MatchFailedError(
        result=intent.MatchTargetsResult(
            False, intent.MatchFailedReason.MULTIPLE_TARGETS
        ),
        constraints=intent.MatchTargetsConstraints(
            area_name="kitchen", domains={"climate"}
        ),
    )

    assert _get_match_error_response(match_error) == ("duplicate_targets", {})


@pytest.mark.usefixtures("init_components")
async def test_error_text_prefers_the_language_over_english(
    hass: HomeAssistant,
) -> None:
    """Test a language that translates only some errors still answers in itself.

    Most languages translate a subset of the errors, and a missing one used to
    fall through to English no matter what language was being spoken.
    """
    generic = "Ho sento, no entenc això"
    lang_intents = LanguageIntents(
        intents=Intents.from_dict({"language": "ca", "intents": {}}),
        intents_dict={},
        intent_responses={},
        error_responses={ErrorKey.NO_INTENT.value: generic},
        language_variant="ca",
    )
    agent = conversation.async_get_agent(hass)

    assert (
        agent._get_error_text(
            ErrorKey.NO_ENTITY_EXPOSED, lang_intents, entity="test light"
        )
        == generic
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_in_area_exposed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test error message when a device/entity exists in an area but isn't exposed."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")

    kitchen_light = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light = entity_registry.async_update_entity(
        kitchen_light.entity_id,
        name="test light",
        area_id=area_kitchen.id,
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: kitchen_light.name},
    )
    expose_entity(hass, kitchen_light.entity_id, False)
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "turn on test light in the kitchen", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, test light in the kitchen area is not exposed"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_domain(hass: HomeAssistant) -> None:
    """Test error message when no devices/entities exist for a domain."""

    # We don't have a sentence for turning on all fans
    fan_domain = MatchEntity(name="domain", value="fan", text="fans")
    recognize_result = RecognizeResult(
        intent=Intent("HassTurnOn"),
        intent_data=IntentData([]),
        entities={"domain": fan_domain},
        entities_list=[fan_domain],
    )

    with patch(
        "homeassistant.components.conversation.default_agent.recognize_ranked",
        return_value=[recognize_result],
    ):
        result = await conversation.async_converse(
            hass, "turn on the fans", None, Context(), None
        )

        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code
            == intent.IntentResponseErrorCode.NO_VALID_TARGETS
        )
        assert (
            result.response.speech["plain"]["speech"]
            == "Sorry, I am not aware of any fan"
        )


@pytest.mark.usefixtures("init_components")
async def test_error_no_domain_exposed(hass: HomeAssistant) -> None:
    """Test error when entities exist but are not exposed."""
    hass.states.async_set("fan.test_fan", "off")
    expose_entity(hass, "fan.test_fan", False)
    await hass.async_block_till_done()

    # We don't have a sentence for turning on all fans
    fan_domain = MatchEntity(name="domain", value="fan", text="fans")
    recognize_result = RecognizeResult(
        intent=Intent("HassTurnOn"),
        intent_data=IntentData([]),
        entities={"domain": fan_domain},
        entities_list=[fan_domain],
    )

    with patch(
        "homeassistant.components.conversation.default_agent.recognize_ranked",
        return_value=[recognize_result],
    ):
        result = await conversation.async_converse(
            hass, "turn on the fans", None, Context(), None
        )

        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code
            == intent.IntentResponseErrorCode.NO_VALID_TARGETS
        )
        assert result.response.speech["plain"]["speech"] == "Sorry, no fan is exposed"


@pytest.mark.usefixtures("init_components")
async def test_error_no_domain_in_area(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """Test error message when no devices/entities for a domain exist in an area."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")
    result = await conversation.async_converse(
        hass, "turn on the lights in the kitchen", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any light in the kitchen area"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_domain_in_area_exposed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test error when area entities exist but are not exposed."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")

    kitchen_light = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light = entity_registry.async_update_entity(
        kitchen_light.entity_id,
        name="test light",
        area_id=area_kitchen.id,
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: kitchen_light.name},
    )
    expose_entity(hass, kitchen_light.entity_id, False)
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "turn on the lights in the kitchen", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, no light in the kitchen area is exposed"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_domain_on_floor(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test error message when no devices/entities for a domain exist on a floor."""
    floor_ground = floor_registry.async_create("ground")
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(
        area_kitchen.id, name="kitchen", floor_id=floor_ground.floor_id
    )
    result = await conversation.async_converse(
        hass, "turn on all lights on the ground floor", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any light on the ground floor"
    )

    # Add a new floor/area to trigger registry event handlers
    floor_upstairs = floor_registry.async_create("upstairs")
    area_bedroom = area_registry.async_get_or_create("bedroom_id")
    area_bedroom = area_registry.async_update(
        area_bedroom.id, name="bedroom", floor_id=floor_upstairs.floor_id
    )

    result = await conversation.async_converse(
        hass, "turn on all lights upstairs", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any light on the upstairs floor"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_domain_on_floor_exposed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test error when floor entities exist but are not exposed."""
    floor_ground = floor_registry.async_create("ground")
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(
        area_kitchen.id, name="kitchen", floor_id=floor_ground.floor_id
    )
    kitchen_light = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light = entity_registry.async_update_entity(
        kitchen_light.entity_id,
        name="test light",
        area_id=area_kitchen.id,
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: kitchen_light.name},
    )
    expose_entity(hass, kitchen_light.entity_id, False)
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "turn on all lights in the ground floor", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, no light in the ground floor is exposed"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_class(hass: HomeAssistant) -> None:
    """Test error message when no entities of a device class exist."""
    # Create a cover entity that is not a window.
    # This ensures that the filtering below won't exit early because there are
    # no entities in the cover domain.
    hass.states.async_set(
        "cover.garage_door",
        STATE_CLOSED,
        attributes={EntityStateAttribute.DEVICE_CLASS: cover.CoverDeviceClass.GARAGE},
    )

    # We don't have a sentence for opening all windows
    cover_domain = MatchEntity(name="domain", value="cover", text="cover")
    window_class = MatchEntity(name="device_class", value="window", text="windows")
    recognize_result = RecognizeResult(
        intent=Intent("HassTurnOn"),
        intent_data=IntentData([]),
        entities={"domain": cover_domain, "device_class": window_class},
        entities_list=[cover_domain, window_class],
    )

    with patch(
        "homeassistant.components.conversation.default_agent.recognize_ranked",
        return_value=[recognize_result],
    ):
        result = await conversation.async_converse(
            hass, "open the windows", None, Context(), None
        )

        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code
            == intent.IntentResponseErrorCode.NO_VALID_TARGETS
        )
        assert (
            result.response.speech["plain"]["speech"]
            == "Sorry, I am not aware of any window"
        )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_class_exposed(hass: HomeAssistant) -> None:
    """Test error message when entities of a device class exist but aren't exposed."""
    # Create a cover entity that is not a window.
    # This ensures that the filtering below won't exit early because there are
    # no entities in the cover domain.
    hass.states.async_set(
        "cover.garage_door",
        STATE_CLOSED,
        attributes={EntityStateAttribute.DEVICE_CLASS: cover.CoverDeviceClass.GARAGE},
    )

    # Create a window an ensure it's not exposed
    hass.states.async_set(
        "cover.test_window",
        STATE_CLOSED,
        attributes={EntityStateAttribute.DEVICE_CLASS: cover.CoverDeviceClass.WINDOW},
    )
    expose_entity(hass, "cover.test_window", False)

    # We don't have a sentence for opening all windows
    cover_domain = MatchEntity(name="domain", value="cover", text="cover")
    window_class = MatchEntity(name="device_class", value="window", text="windows")
    recognize_result = RecognizeResult(
        intent=Intent("HassTurnOn"),
        intent_data=IntentData([]),
        entities={"domain": cover_domain, "device_class": window_class},
        entities_list=[cover_domain, window_class],
    )

    with patch(
        "homeassistant.components.conversation.default_agent.recognize_ranked",
        return_value=[recognize_result],
    ):
        result = await conversation.async_converse(
            hass, "open all the windows", None, Context(), None
        )

        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code
            == intent.IntentResponseErrorCode.NO_VALID_TARGETS
        )
        assert (
            result.response.speech["plain"]["speech"] == "Sorry, no window is exposed"
        )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_class_in_area(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """Test error message when no entities of a device class exist in an area."""
    area_bedroom = area_registry.async_get_or_create("bedroom_id")
    area_bedroom = area_registry.async_update(area_bedroom.id, name="bedroom")
    result = await conversation.async_converse(
        hass, "open bedroom windows", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any window in the bedroom area"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_class_in_area_exposed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test error when device class entities in area are not exposed."""
    area_bedroom = area_registry.async_get_or_create("bedroom_id")
    area_bedroom = area_registry.async_update(area_bedroom.id, name="bedroom")
    bedroom_window = entity_registry.async_get_or_create("cover", "demo", "1234")
    bedroom_window = entity_registry.async_update_entity(
        bedroom_window.entity_id,
        name="test cover",
        area_id=area_bedroom.id,
    )
    hass.states.async_set(
        bedroom_window.entity_id,
        "off",
        attributes={EntityStateAttribute.DEVICE_CLASS: cover.CoverDeviceClass.WINDOW},
    )
    expose_entity(hass, bedroom_window.entity_id, False)
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "open bedroom windows", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, no window in the bedroom area is exposed"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_device_class_on_floor_exposed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test error when device class entities on floor are not exposed."""
    floor_ground = floor_registry.async_create("ground")

    area_bedroom = area_registry.async_get_or_create("bedroom_id")
    area_bedroom = area_registry.async_update(
        area_bedroom.id, name="bedroom", floor_id=floor_ground.floor_id
    )
    bedroom_window = entity_registry.async_get_or_create("cover", "demo", "1234")
    bedroom_window = entity_registry.async_update_entity(
        bedroom_window.entity_id,
        name="test cover",
        area_id=area_bedroom.id,
    )
    hass.states.async_set(
        bedroom_window.entity_id,
        "off",
        attributes={EntityStateAttribute.DEVICE_CLASS: cover.CoverDeviceClass.WINDOW},
    )
    expose_entity(hass, bedroom_window.entity_id, False)
    await hass.async_block_till_done()

    # We don't have a sentence for opening all windows on a floor
    cover_domain = MatchEntity(name="domain", value="cover", text="cover")
    window_class = MatchEntity(name="device_class", value="window", text="windows")
    floor = MatchEntity(name="floor", value=floor_ground.name, text=floor_ground.name)
    recognize_result = RecognizeResult(
        intent=Intent("HassTurnOn"),
        intent_data=IntentData([]),
        entities={"domain": cover_domain, "device_class": window_class, "floor": floor},
        entities_list=[cover_domain, window_class, floor],
    )

    with patch(
        "homeassistant.components.conversation.default_agent.recognize_ranked",
        return_value=[recognize_result],
    ):
        result = await conversation.async_converse(
            hass, "open ground floor windows", None, Context(), None
        )

        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code
            == intent.IntentResponseErrorCode.NO_VALID_TARGETS
        )
        assert (
            result.response.speech["plain"]["speech"]
            == "Sorry, no window in the ground floor is exposed"
        )


@pytest.mark.usefixtures("init_components")
async def test_error_no_intent(hass: HomeAssistant) -> None:
    """Test response with an intent match failure."""
    with patch(
        "homeassistant.components.conversation.default_agent.recognize_ranked",
        return_value=[],
    ):
        result = await conversation.async_converse(
            hass, "do something", None, Context(), None
        )

        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code == intent.IntentResponseErrorCode.NO_INTENT_MATCH
        )
        assert (
            result.response.speech["plain"]["speech"]
            == "Sorry, I couldn't understand that"
        )


@pytest.mark.usefixtures("init_components")
async def test_error_duplicate_names(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test error message when multiple devices have the same name (or alias)."""
    kitchen_light_1 = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light_2 = entity_registry.async_get_or_create("light", "demo", "5678")

    # Same name and alias
    for light in (kitchen_light_1, kitchen_light_2):
        light = entity_registry.async_update_entity(
            light.entity_id,
            name="kitchen light",
            aliases=[er.COMPUTED_NAME, "overhead light"],
        )
        hass.states.async_set(
            light.entity_id,
            "off",
            attributes={EntityStateAttribute.FRIENDLY_NAME: light.name},
        )

    # Check name and alias
    for name in ("kitchen light", "overhead light"):
        # command
        result = await conversation.async_converse(
            hass, f"turn on {name}", None, Context(), None
        )
        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code
            == intent.IntentResponseErrorCode.NO_VALID_TARGETS
        )
        assert (
            result.response.speech["plain"]["speech"]
            == f"Sorry, there are multiple devices called {name}"
        )

        # question
        result = await conversation.async_converse(
            hass, f"is {name} on?", None, Context(), None
        )
        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code
            == intent.IntentResponseErrorCode.NO_VALID_TARGETS
        )
        assert (
            result.response.speech["plain"]["speech"]
            == f"Sorry, there are multiple devices called {name}"
        )


@pytest.mark.usefixtures("init_components")
async def test_duplicate_names_but_one_is_exposed(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test duplicate names where only one is exposed."""
    kitchen_light_1 = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light_2 = entity_registry.async_get_or_create("light", "demo", "5678")

    # Same name and alias
    for light in (kitchen_light_1, kitchen_light_2):
        light = entity_registry.async_update_entity(
            light.entity_id,
            name="kitchen light",
            aliases=[er.COMPUTED_NAME, "overhead light"],
        )
        hass.states.async_set(
            light.entity_id,
            "off",
            attributes={EntityStateAttribute.FRIENDLY_NAME: light.name},
        )

    # Only expose one
    expose_entity(hass, kitchen_light_1.entity_id, True)
    expose_entity(hass, kitchen_light_2.entity_id, False)

    # Check name and alias
    async_mock_service(hass, "light", "turn_on")
    for name in ("kitchen light", "overhead light"):
        # command
        result = await conversation.async_converse(
            hass, f"turn on {name}", None, Context(), None
        )
        assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
        assert result.response.matched_states[0].entity_id == kitchen_light_1.entity_id


@pytest.mark.usefixtures("init_components")
async def test_error_duplicate_names_same_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test error when duplicate names exist in same area."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")

    kitchen_light_1 = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light_2 = entity_registry.async_get_or_create("light", "demo", "5678")

    # Same name and alias
    for light in (kitchen_light_1, kitchen_light_2):
        light = entity_registry.async_update_entity(
            light.entity_id,
            name="kitchen light",
            area_id=area_kitchen.id,
            aliases=[er.COMPUTED_NAME, "overhead light"],
        )
        hass.states.async_set(
            light.entity_id,
            "off",
            attributes={EntityStateAttribute.FRIENDLY_NAME: light.name},
        )

    # Check name and alias
    for name in ("kitchen light", "overhead light"):
        # command
        result = await conversation.async_converse(
            hass, f"turn on {name} in {area_kitchen.name}", None, Context(), None
        )
        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code
            == intent.IntentResponseErrorCode.NO_VALID_TARGETS
        )
        assert (
            result.response.speech["plain"]["speech"]
            == f"Sorry, there are multiple devices called"
            f" {name} in the {area_kitchen.name} area"
        )


@pytest.mark.usefixtures("init_components")
async def test_duplicate_names_same_area_but_one_is_exposed(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test duplicate names in same area with one exposed."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")

    kitchen_light_1 = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light_2 = entity_registry.async_get_or_create("light", "demo", "5678")

    # Same name and alias
    for light in (kitchen_light_1, kitchen_light_2):
        light = entity_registry.async_update_entity(
            light.entity_id,
            name="kitchen light",
            area_id=area_kitchen.id,
            aliases=[er.COMPUTED_NAME, "overhead light"],
        )
        hass.states.async_set(
            light.entity_id,
            "off",
            attributes={EntityStateAttribute.FRIENDLY_NAME: light.name},
        )

    # Only expose one
    expose_entity(hass, kitchen_light_1.entity_id, True)
    expose_entity(hass, kitchen_light_2.entity_id, False)

    # Check name and alias
    async_mock_service(hass, "light", "turn_on")
    for name in ("kitchen light", "overhead light"):
        # command
        result = await conversation.async_converse(
            hass, f"turn on {name} in {area_kitchen.name}", None, Context(), None
        )
        assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
        assert result.response.matched_states[0].entity_id == kitchen_light_1.entity_id


@pytest.mark.usefixtures("init_components")
async def test_duplicate_names_different_areas(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test preferred area with duplicate names in different areas."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")

    area_bedroom = area_registry.async_get_or_create("bedroom_id")
    area_bedroom = area_registry.async_update(area_bedroom.id, name="bedroom")

    kitchen_light = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light = entity_registry.async_update_entity(
        kitchen_light.entity_id, area_id=area_kitchen.id
    )
    bedroom_light = entity_registry.async_get_or_create("light", "demo", "5678")
    bedroom_light = entity_registry.async_update_entity(
        bedroom_light.entity_id, area_id=area_bedroom.id
    )

    # Same name and alias
    for light in (kitchen_light, bedroom_light):
        light = entity_registry.async_update_entity(
            light.entity_id,
            name="test light",
            aliases=[er.COMPUTED_NAME, "overhead light"],
        )
        hass.states.async_set(
            light.entity_id,
            "off",
            attributes={EntityStateAttribute.FRIENDLY_NAME: light.name},
        )

    # Add a satellite in the kitchen and bedroom
    kitchen_entry = MockConfigEntry()
    kitchen_entry.add_to_hass(hass)
    device_kitchen = device_registry.async_get_or_create(
        config_entry_id=kitchen_entry.entry_id,
        connections=set(),
        identifiers={("demo", "device-kitchen")},
    )
    device_registry.async_update_device(device_kitchen.id, area_id=area_kitchen.id)

    bedroom_entry = MockConfigEntry()
    bedroom_entry.add_to_hass(hass)
    device_bedroom = device_registry.async_get_or_create(
        config_entry_id=bedroom_entry.entry_id,
        connections=set(),
        identifiers={("demo", "device-bedroom")},
    )
    device_registry.async_update_device(device_bedroom.id, area_id=area_bedroom.id)

    # Check name and alias
    async_mock_service(hass, "light", "turn_on")
    for name in ("test light", "overhead light"):
        # Should fail without a preferred area
        result = await conversation.async_converse(
            hass, f"turn on {name}", None, Context(), None
        )
        assert result.response.response_type is intent.IntentResponseType.ERROR

        # Target kitchen light by using kitchen device
        result = await conversation.async_converse(
            hass, f"turn on {name}", None, Context(), None, device_id=device_kitchen.id
        )
        assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
        assert result.response.matched_states[0].entity_id == kitchen_light.entity_id

        # Target bedroom light by using bedroom device
        result = await conversation.async_converse(
            hass, f"turn on {name}", None, Context(), None, device_id=device_bedroom.id
        )
        assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
        assert result.response.matched_states[0].entity_id == bedroom_light.entity_id


@pytest.mark.usefixtures("init_components")
async def test_error_wrong_state(hass: HomeAssistant) -> None:
    """Test error message when no entities are in the correct state."""
    assert await async_setup_component(hass, media_player.DOMAIN, {})
    await hass.async_block_till_done()

    hass.states.async_set(
        "media_player.test_player",
        media_player.STATE_IDLE,
        {EntityStateAttribute.FRIENDLY_NAME: "test player"},
    )

    result = await conversation.async_converse(
        hass, "pause test player", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert result.response.speech["plain"]["speech"] == "Sorry, no device is playing"


@pytest.mark.usefixtures("init_components")
async def test_error_feature_not_supported(hass: HomeAssistant) -> None:
    """Test error message when no devices support a required feature."""
    assert await async_setup_component(hass, media_player.DOMAIN, {})
    await hass.async_block_till_done()

    hass.states.async_set(
        "media_player.test_player",
        media_player.STATE_PLAYING,
        {EntityStateAttribute.FRIENDLY_NAME: "test player"},
        # missing VOLUME_SET feature
    )

    result = await conversation.async_converse(
        hass, "set test player volume to 100%", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, no device supports the required features"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_no_timer_support(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test error when device has no timer support."""
    area_kitchen = area_registry.async_create("kitchen")

    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    device_kitchen = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("demo", "device-kitchen")},
    )
    device_registry.async_update_device(device_kitchen.id, area_id=area_kitchen.id)
    device_id = device_kitchen.id

    # No timer handler is registered for the device
    result = await conversation.async_converse(
        hass, "set a 5 minute timer", None, Context(), None, device_id=device_id
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.FAILED_TO_HANDLE
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, timers are not supported on this device"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_timer_not_found(hass: HomeAssistant) -> None:
    """Test error message when a timer cannot be matched."""
    device_id = "test_device"

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        pass

    # Register a handler so the device "supports" timers
    async_register_timer_handler(hass, device_id, handle_timer)

    result = await conversation.async_converse(
        hass, "pause timer", None, Context(), None, device_id=device_id
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.FAILED_TO_HANDLE
    assert (
        result.response.speech["plain"]["speech"] == "Sorry, I couldn't find that timer"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_multiple_timers_matched(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test error message when an intent would target multiple timers."""
    area_kitchen = area_registry.async_create("kitchen")

    # Starting a timer requires a device in an area
    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    device_kitchen = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("demo", "device-kitchen")},
    )
    device_registry.async_update_device(device_kitchen.id, area_id=area_kitchen.id)
    device_id = device_kitchen.id

    @callback
    def handle_timer(event_type: TimerEventType, timer: TimerInfo) -> None:
        pass

    # Register a handler so the device "supports" timers
    async_register_timer_handler(hass, device_id, handle_timer)

    # Create two identical timers from the same device
    result = await conversation.async_converse(
        hass, "set a timer for 5 minutes", None, Context(), None, device_id=device_id
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE

    result = await conversation.async_converse(
        hass, "set a timer for 5 minutes", None, Context(), None, device_id=device_id
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE

    # Cannot target multiple timers
    result = await conversation.async_converse(
        hass, "cancel timer", None, Context(), None, device_id=device_id
    )
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.FAILED_TO_HANDLE
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am unable to target multiple timers"
    )


@pytest.mark.usefixtures("init_components")
async def test_no_states_matched_default_error(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """Test default response when no states match and slots are missing."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")

    with patch(
        "homeassistant.components.conversation.default_agent.intent.async_handle",
        side_effect=intent.MatchFailedError(
            intent.MatchTargetsResult(False), intent.MatchTargetsConstraints()
        ),
    ):
        result = await conversation.async_converse(
            hass, "turn on lights in the kitchen", None, Context(), None
        )

        assert result.response.response_type is intent.IntentResponseType.ERROR
        assert (
            result.response.error_code
            == intent.IntentResponseErrorCode.NO_VALID_TARGETS
        )
        assert (
            result.response.speech["plain"]["speech"]
            == "Sorry, I couldn't understand that"
        )


@pytest.mark.parametrize(
    "empty_alias",
    [
        pytest.param(" ", id="whitespace"),
        pytest.param("!!!", id="punctuation"),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_empty_aliases(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    floor_registry: fr.FloorRegistry,
    empty_alias: str,
) -> None:
    """Test that empty aliases are not added to slot lists."""
    floor_1 = floor_registry.async_create("first floor", aliases={" "})

    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")
    area_kitchen = area_registry.async_update(
        area_kitchen.id, aliases={" "}, floor_id=floor_1.floor_id
    )

    kitchen_light = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light = entity_registry.async_update_entity(
        kitchen_light.entity_id,
        area_id=area_kitchen.id,
        name="kitchen light",
        # Area and floor aliases are only guarded against whitespace, so the
        # punctuation case is exercised on the entity.
        aliases=[er.COMPUTED_NAME, empty_alias],
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "on",
        attributes={EntityStateAttribute.FRIENDLY_NAME: kitchen_light.name},
    )

    with patch(
        "homeassistant.components.conversation.default_agent.DefaultAgent._recognize",
        return_value=[],
    ) as mock_recognize_all:
        await conversation.async_converse(
            hass, "turn on kitchen light", None, Context(), None
        )

        assert mock_recognize_all.call_count > 0
        slot_lists = mock_recognize_all.call_args[0][2]

        # Slot lists should only contain non-empty text
        assert slot_lists.keys() == {"area", "name", "floor"}
        areas = slot_lists["area"]
        assert len(areas.values) == 1
        assert areas.values[0].text_in.text == area_kitchen.normalized_name

        names = slot_lists["name"]
        assert len(names.values) == 1
        assert names.values[0].text_in.text == kitchen_light.name

        floors = slot_lists["floor"]
        assert len(floors.values) == 1
        assert floors.values[0].text_in.text == floor_1.name


@pytest.mark.usefixtures("init_components")
async def test_all_domains_loaded(hass: HomeAssistant) -> None:
    """Test that sentences for all domains are always loaded."""

    # light domain is not loaded
    assert "light" not in hass.config.components

    result = await conversation.async_converse(
        hass, "set brightness of test light to 100%", None, Context(), None
    )

    # Invalid target vs. no intent recognized
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any device called test light"
    )


@pytest.mark.usefixtures("init_components")
async def test_same_named_entities_in_different_areas(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that entities with the same name in different areas can be targeted."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")

    area_bedroom = area_registry.async_get_or_create("bedroom_id")
    area_bedroom = area_registry.async_update(area_bedroom.id, name="bedroom")

    # Both lights have the same name, but are in different areas
    kitchen_light = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light = entity_registry.async_update_entity(
        kitchen_light.entity_id,
        area_id=area_kitchen.id,
        name="overhead light",
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: kitchen_light.name},
    )

    bedroom_light = entity_registry.async_get_or_create("light", "demo", "5678")
    bedroom_light = entity_registry.async_update_entity(
        bedroom_light.entity_id,
        area_id=area_bedroom.id,
        name="overhead light",
    )
    hass.states.async_set(
        bedroom_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: bedroom_light.name},
    )

    # Target kitchen light
    calls = async_mock_service(hass, "light", "turn_on")
    result = await conversation.async_converse(
        hass, "turn on overhead light in the kitchen", None, Context(), None
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert (
        result.response.intent.slots.get("name", {}).get("value") == kitchen_light.name
    )
    assert (
        result.response.intent.slots.get("name", {}).get("text") == kitchen_light.name
    )
    assert len(result.response.matched_states) == 1
    assert result.response.matched_states[0].entity_id == kitchen_light.entity_id
    assert calls[0].data.get("entity_id") == [kitchen_light.entity_id]

    # Target bedroom light
    calls.clear()
    result = await conversation.async_converse(
        hass, "turn on overhead light in the bedroom", None, Context(), None
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert (
        result.response.intent.slots.get("name", {}).get("value") == bedroom_light.name
    )
    assert (
        result.response.intent.slots.get("name", {}).get("text") == bedroom_light.name
    )
    assert len(result.response.matched_states) == 1
    assert result.response.matched_states[0].entity_id == bedroom_light.entity_id
    assert calls[0].data.get("entity_id") == [bedroom_light.entity_id]

    # Targeting a duplicate name should fail
    result = await conversation.async_converse(
        hass, "turn on overhead light", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ERROR

    # Querying a duplicate name should also fail
    result = await conversation.async_converse(
        hass, "is the overhead light on?", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ERROR

    # But we can still ask questions that don't rely on the name
    result = await conversation.async_converse(
        hass, "how many lights are on?", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.QUERY_ANSWER


@pytest.mark.usefixtures("init_components")
async def test_same_aliased_entities_in_different_areas(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test same-alias entities in different areas."""
    area_kitchen = area_registry.async_get_or_create("kitchen_id")
    area_kitchen = area_registry.async_update(area_kitchen.id, name="kitchen")

    area_bedroom = area_registry.async_get_or_create("bedroom_id")
    area_bedroom = area_registry.async_update(area_bedroom.id, name="bedroom")

    # Both lights have the same alias, but are in different areas
    kitchen_light = entity_registry.async_get_or_create("light", "demo", "1234")
    kitchen_light = entity_registry.async_update_entity(
        kitchen_light.entity_id,
        area_id=area_kitchen.id,
        name="kitchen overhead light",
        aliases=[er.COMPUTED_NAME, "overhead light"],
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: kitchen_light.name},
    )

    bedroom_light = entity_registry.async_get_or_create("light", "demo", "5678")
    bedroom_light = entity_registry.async_update_entity(
        bedroom_light.entity_id,
        area_id=area_bedroom.id,
        name="bedroom overhead light",
        aliases=[er.COMPUTED_NAME, "overhead light"],
    )
    hass.states.async_set(
        bedroom_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: bedroom_light.name},
    )

    # Target kitchen light
    calls = async_mock_service(hass, "light", "turn_on")
    result = await conversation.async_converse(
        hass, "turn on overhead light in the kitchen", None, Context(), None
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert result.response.intent.slots.get("name", {}).get("value") == "overhead light"
    assert result.response.intent.slots.get("name", {}).get("text") == "overhead light"
    assert len(result.response.matched_states) == 1
    assert result.response.matched_states[0].entity_id == kitchen_light.entity_id
    assert calls[0].data.get("entity_id") == [kitchen_light.entity_id]

    # Target bedroom light
    calls.clear()
    result = await conversation.async_converse(
        hass, "turn on overhead light in the bedroom", None, Context(), None
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.intent is not None
    assert result.response.intent.slots.get("name", {}).get("value") == "overhead light"
    assert result.response.intent.slots.get("name", {}).get("text") == "overhead light"
    assert len(result.response.matched_states) == 1
    assert result.response.matched_states[0].entity_id == bedroom_light.entity_id
    assert calls[0].data.get("entity_id") == [bedroom_light.entity_id]

    # Targeting a duplicate alias should fail
    result = await conversation.async_converse(
        hass, "turn on overhead light", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ERROR

    # Querying a duplicate alias should also fail
    result = await conversation.async_converse(
        hass, "is the overhead light on?", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ERROR

    # But we can still ask questions that don't rely on the alias
    result = await conversation.async_converse(
        hass, "how many lights are on?", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.QUERY_ANSWER


@pytest.mark.usefixtures("init_components")
async def test_device_id_in_handler(hass: HomeAssistant) -> None:
    """Test that the default agent passes device_id to intent handler."""
    device_id = "test_device"

    # Reuse custom sentences in test config to trigger default agent.
    class OrderBeerIntentHandler(intent.IntentHandler):
        intent_type = "OrderBeer"

        def __init__(self) -> None:
            super().__init__()
            self.device_id: str | None = None

        async def async_handle(
            self, intent_obj: intent.Intent
        ) -> intent.IntentResponse:
            self.device_id = intent_obj.device_id
            return intent_obj.create_response()

    handler = OrderBeerIntentHandler()
    intent.async_register(hass, handler)

    result = await conversation.async_converse(
        hass,
        "I'd like to order a stout please",
        None,
        Context(),
        device_id=device_id,
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert handler.device_id == device_id


@pytest.mark.usefixtures("init_components")
async def test_name_wildcard_lower_priority(hass: HomeAssistant) -> None:
    """Test default agent deprioritizes wildcard name slot."""

    class OrderBeerIntentHandler(intent.IntentHandler):
        intent_type = "OrderBeer"

        def __init__(self) -> None:
            super().__init__()
            self.triggered = False

        async def async_handle(
            self, intent_obj: intent.Intent
        ) -> intent.IntentResponse:
            self.triggered = True
            return intent_obj.create_response()

    class OrderFoodIntentHandler(intent.IntentHandler):
        intent_type = "OrderFood"

        def __init__(self) -> None:
            super().__init__()
            self.triggered = False

        async def async_handle(
            self, intent_obj: intent.Intent
        ) -> intent.IntentResponse:
            self.triggered = True
            return intent_obj.create_response()

    beer_handler = OrderBeerIntentHandler()
    food_handler = OrderFoodIntentHandler()
    intent.async_register(hass, beer_handler)
    intent.async_register(hass, food_handler)

    # Matches OrderBeer because more literal text is matched ("a")
    result = await conversation.async_converse(
        hass, "I'd like to order a stout please", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert beer_handler.triggered
    assert not food_handler.triggered

    # Matches OrderFood because "cookie" is not in the beer styles list
    beer_handler.triggered = False
    result = await conversation.async_converse(
        hass, "I'd like to order a cookie please", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert not beer_handler.triggered
    assert food_handler.triggered


async def test_intent_entity_added_removed(
    hass: HomeAssistant,
    init_components,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test processing intent via HTTP API with entities added later.

    We want to ensure that adding an entity later busts the cache
    so that the new entity is available as well as any aliases.
    """
    context = Context()
    entity_registry.async_get_or_create(
        "light", "demo", "1234", suggested_object_id="kitchen"
    )
    entity_registry.async_update_entity(
        "light.kitchen", aliases=[er.COMPUTED_NAME, "my cool light"]
    )
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", "off")

    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    result = await conversation.async_converse(
        hass, "turn on my cool light", None, context
    )

    assert len(calls) == 1
    data = result.as_dict()

    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"

    # Add an entity
    entity_registry.async_get_or_create(
        "light",
        "demo",
        "5678",
        suggested_object_id="late",
        original_name="friendly light",
    )
    hass.states.async_set("light.late", "off", {"friendly_name": "friendly light"})

    result = await conversation.async_converse(
        hass, "turn on friendly light", None, context
    )
    data = result.as_dict()

    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"

    # Now add an alias
    entity_registry.async_update_entity(
        "light.late", aliases=[er.COMPUTED_NAME, "late added light"]
    )

    result = await conversation.async_converse(
        hass, "turn on late added light", None, context
    )

    data = result.as_dict()

    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"

    # Now delete the entity
    hass.states.async_remove("light.late")

    result = await conversation.async_converse(
        hass, "turn on late added light", None, context
    )
    data = result.as_dict()
    assert data == snapshot
    assert data["response"]["response_type"] == "error"


async def test_intent_alias_added_removed(
    hass: HomeAssistant,
    init_components,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test processing intent via HTTP API with aliases added later.

    We want to ensure that adding an alias later busts the cache
    so that the new alias is available.
    """
    context = Context()
    entity_registry.async_get_or_create(
        "light",
        "demo",
        "1234",
        suggested_object_id="kitchen",
        original_name="kitchen light",
    )
    hass.states.async_set("light.kitchen", "off", {"friendly_name": "kitchen light"})

    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    result = await conversation.async_converse(
        hass, "turn on kitchen light", None, context
    )
    assert len(calls) == 1
    data = result.as_dict()

    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"

    # Add an alias
    entity_registry.async_update_entity(
        "light.kitchen", aliases=[er.COMPUTED_NAME, "late added alias"]
    )

    result = await conversation.async_converse(
        hass, "turn on late added alias", None, context
    )

    data = result.as_dict()

    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"

    # Now remove the alias
    entity_registry.async_update_entity("light.kitchen", aliases=[er.COMPUTED_NAME])

    result = await conversation.async_converse(
        hass, "turn on late added alias", None, context
    )

    data = result.as_dict()
    assert data == snapshot
    assert data["response"]["response_type"] == "error"


async def test_intent_entity_renamed(
    hass: HomeAssistant,
    init_components,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test processing intent via HTTP API with entities renamed later.

    We want to ensure that renaming an entity later busts the cache
    so that the new name is used.
    """
    context = Context()
    entity = MockLight("kitchen light", STATE_ON)
    entity._attr_unique_id = "1234"
    entity.entity_id = "light.kitchen"
    setup_test_component_platform(hass, LIGHT_DOMAIN, [entity])

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {LIGHT_DOMAIN: [{"platform": "test"}]},
    )
    await hass.async_block_till_done()

    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    result = await conversation.async_converse(
        hass, "turn on kitchen light", None, context
    )

    assert len(calls) == 1
    data = result.as_dict()

    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"

    # Rename the entity
    entity_registry.async_update_entity("light.kitchen", name="renamed light")
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "turn on renamed light", None, context
    )

    data = result.as_dict()

    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"


async def test_intent_entity_remove_custom_name(
    hass: HomeAssistant,
    init_components,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test removing custom name restores auto-generated name."""
    context = Context()
    entity = MockLight("kitchen light", STATE_ON)
    entity._attr_unique_id = "1234"
    entity.entity_id = "light.kitchen"
    setup_test_component_platform(hass, LIGHT_DOMAIN, [entity])

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {LIGHT_DOMAIN: [{"platform": "test"}]},
    )
    await hass.async_block_till_done()

    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    # Should fail with auto-generated name
    entity_registry.async_update_entity("light.kitchen", name="renamed light")
    result = await conversation.async_converse(
        hass, "turn on kitchen light", None, context
    )

    data = result.as_dict()
    assert data == snapshot
    assert data["response"]["response_type"] == "error"

    # Now clear the custom name
    entity_registry.async_update_entity("light.kitchen", name=None)
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "turn on kitchen light", None, context
    )

    data = result.as_dict()

    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"
    assert len(calls) == 1

    result = await conversation.async_converse(
        hass, "turn on renamed light", None, context
    )

    data = result.as_dict()
    assert data == snapshot
    assert data["response"]["response_type"] == "error"


async def test_intent_entity_fail_if_unexposed(
    hass: HomeAssistant,
    init_components,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that an entity is not usable if unexposed."""
    context = Context()
    entity = MockLight("kitchen light", STATE_ON)
    entity._attr_unique_id = "1234"
    entity.entity_id = "light.kitchen"
    setup_test_component_platform(hass, LIGHT_DOMAIN, [entity])

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {LIGHT_DOMAIN: [{"platform": "test"}]},
    )
    await hass.async_block_till_done()

    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    # Unexpose the entity
    expose_entity(hass, "light.kitchen", False)
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await conversation.async_converse(
        hass, "turn on kitchen light", None, context
    )

    data = result.as_dict()
    assert data == snapshot
    assert data["response"]["response_type"] == "error"
    assert len(calls) == 0


async def test_intent_entity_exposed(
    hass: HomeAssistant,
    init_components,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test processing intent via HTTP API with manual expose.

    We want to ensure that manually exposing an entity later busts the cache
    so that the new setting is used.
    """
    context = Context()
    entity = MockLight("kitchen light", STATE_ON)
    entity._attr_unique_id = "1234"
    entity.entity_id = "light.kitchen"
    setup_test_component_platform(hass, LIGHT_DOMAIN, [entity])

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {LIGHT_DOMAIN: [{"platform": "test"}]},
    )
    await hass.async_block_till_done()

    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    # Unexpose, then expose the entity
    expose_entity(hass, "light.kitchen", False)
    await hass.async_block_till_done()
    expose_entity(hass, "light.kitchen", True)
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "turn on kitchen light", None, context
    )

    data = result.as_dict()
    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"
    assert len(calls) == 1


async def test_intent_conversion_not_expose_new(
    hass: HomeAssistant,
    init_components,
    hass_admin_user: MockUser,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test processing intent via HTTP API when not exposing new entities."""
    # Disable exposing new entities to the default agent
    expose_new(hass, False)

    context = Context()
    entity = MockLight("kitchen light", STATE_ON)
    entity._attr_unique_id = "1234"
    entity.entity_id = "light.kitchen"
    setup_test_component_platform(hass, LIGHT_DOMAIN, [entity])

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {LIGHT_DOMAIN: [{"platform": "test"}]},
    )
    await hass.async_block_till_done()

    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    result = await conversation.async_converse(
        hass, "turn on kitchen light", None, context
    )

    data = result.as_dict()
    assert data == snapshot
    assert data["response"]["response_type"] == "error"

    # Expose the entity
    expose_entity(hass, "light.kitchen", True)
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "turn on kitchen light", None, context
    )

    assert len(calls) == 1
    data = result.as_dict()

    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"


async def test_custom_sentences(
    hass: HomeAssistant,
    init_components,
    snapshot: SnapshotAssertion,
) -> None:
    """Test custom sentences with a custom intent."""
    # Expecting testing_config/custom_sentences/en/beer.yaml
    intent.async_register(hass, OrderBeerIntentHandler())

    # Don't use "en" to test loading custom sentences with language variants.
    language = "en-us"

    # Invoke intent via HTTP API
    for beer_style in ("stout", "lager"):
        result = await conversation.async_converse(
            hass,
            f"I'd like to order a {beer_style}, please",
            None,
            Context(),
            language=language,
        )

        data = result.as_dict()
        assert data == snapshot
        assert data["response"]["response_type"] == "action_done"
        assert (
            data["response"]["speech"]["plain"]["speech"]
            == f"You ordered a {beer_style}"
        )


async def test_custom_sentences_config(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
) -> None:
    """Test custom sentences with a custom intent in config."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(
        hass,
        DOMAIN,
        {"conversation": {"intents": {"StealthMode": ["engage stealth mode"]}}},
    )
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(
        hass,
        "intent_script",
        {
            "intent_script": {
                "StealthMode": {"speech": {"text": "Stealth mode engaged"}}
            }
        },
    )

    # Invoke intent via HTTP API
    result = await conversation.async_converse(
        hass, "engage stealth mode", None, Context(), None
    )

    data = result.as_dict()
    assert data == snapshot
    assert data["response"]["response_type"] == "action_done"
    assert data["response"]["speech"]["plain"]["speech"] == "Stealth mode engaged"


async def test_language_region(hass: HomeAssistant, init_components) -> None:
    """Test regional languages."""
    hass.states.async_set("light.kitchen", "off")
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    # Add fake region
    language = f"{hass.config.language}-YZ"
    await hass.services.async_call(
        "conversation",
        "process",
        {
            ConversationServiceArgument.TEXT: "turn on the kitchen",
            ConversationServiceArgument.LANGUAGE: language,
        },
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == LIGHT_DOMAIN
    assert call.service == "turn_on"
    assert call.data == {"entity_id": ["light.kitchen"]}


async def test_non_default_response(hass: HomeAssistant, init_components) -> None:
    """Test intent response that is not the default."""
    hass.states.async_set("cover.front_door", "closed")
    calls = async_mock_service(hass, "cover", CoverService.OPEN)

    agent = async_get_agent(hass)

    result = await agent.async_process(
        ConversationInput(
            text="open the front door",
            context=Context(),
            conversation_id=None,
            device_id=None,
            satellite_id=None,
            language=hass.config.language,
            agent_id=None,
        )
    )
    assert len(calls) == 1
    assert result.response.speech["plain"]["speech"] == "Opening"


async def test_turn_on_area(
    hass: HomeAssistant,
    init_components,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test turning on an area."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    kitchen_area = area_registry.async_create("kitchen")
    device_registry.async_update_device(device.id, area_id=kitchen_area.id)

    entity_registry.async_get_or_create(
        "light", "demo", "1234", suggested_object_id="stove"
    )
    entity_registry.async_update_entity(
        "light.stove",
        aliases=[er.COMPUTED_NAME, "my stove light"],
        area_id=kitchen_area.id,
    )
    hass.states.async_set("light.stove", "off")

    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await hass.services.async_call(
        "conversation",
        "process",
        {ConversationServiceArgument.TEXT: "turn on lights in the kitchen"},
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == LIGHT_DOMAIN
    assert call.service == "turn_on"
    assert call.data == {"entity_id": ["light.stove"]}

    basement_area = area_registry.async_create("basement")
    device_registry.async_update_device(device.id, area_id=basement_area.id)
    entity_registry.async_update_entity("light.stove", area_id=basement_area.id)
    calls.clear()

    # Test that the area is updated
    await hass.services.async_call(
        "conversation",
        "process",
        {ConversationServiceArgument.TEXT: "turn on lights in the kitchen"},
    )
    await hass.async_block_till_done()

    assert len(calls) == 0

    # Test the new area works
    await hass.services.async_call(
        "conversation",
        "process",
        {ConversationServiceArgument.TEXT: "turn on lights in the basement"},
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == LIGHT_DOMAIN
    assert call.service == "turn_on"
    assert call.data == {"entity_id": ["light.stove"]}


async def test_light_area_same_name(
    hass: HomeAssistant,
    init_components,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test turning on a light with the same name as an area."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    kitchen_area = area_registry.async_create("kitchen")
    device_registry.async_update_device(device.id, area_id=kitchen_area.id)

    kitchen_light = entity_registry.async_get_or_create(
        "light", "demo", "1234", original_name="light in the kitchen"
    )
    entity_registry.async_update_entity(
        kitchen_light.entity_id, area_id=kitchen_area.id
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "light in the kitchen"},
    )

    ceiling_light = entity_registry.async_get_or_create(
        "light", "demo", "5678", original_name="ceiling light"
    )
    entity_registry.async_update_entity(
        ceiling_light.entity_id, area_id=kitchen_area.id
    )
    hass.states.async_set(
        ceiling_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "ceiling light"},
    )

    bathroom_light = entity_registry.async_get_or_create(
        "light", "demo", "9012", original_name="light"
    )
    hass.states.async_set(
        bathroom_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "light"},
    )

    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await hass.services.async_call(
        "conversation",
        "process",
        {ConversationServiceArgument.TEXT: "turn on light in the kitchen"},
    )
    await hass.async_block_till_done()

    # Should only turn on one light instead of all lights in the kitchen
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == LIGHT_DOMAIN
    assert call.service == "turn_on"
    assert call.data == {"entity_id": [kitchen_light.entity_id]}


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    (
        "named_light_name",
        "named_light_area",
        "named_light_device_area",
        "text",
        "expected_entity_ids",
    ),
    [
        pytest.param(
            "light",
            "bedroom",
            None,
            "turn on the light",
            {"light.named"},
            id="implicit_area_name_inside",
        ),
        pytest.param(
            "light",
            "kitchen",
            None,
            "turn on the light",
            {"light.bedroom_ceiling"},
            id="implicit_area_name_outside",
        ),
        pytest.param(
            "light",
            None,
            None,
            "turn on the light",
            {"light.bedroom_ceiling"},
            id="implicit_area_name_unassigned",
        ),
        pytest.param(
            "light",
            None,
            "bedroom",
            "turn on the light",
            {"light.named"},
            id="implicit_area_name_inside_device",
        ),
        pytest.param(
            "light",
            "kitchen",
            None,
            "turn on the kitchen light",
            {"light.named"},
            id="spoken_area_name_inside",
        ),
        pytest.param(
            "light",
            "bedroom",
            None,
            "turn on the kitchen light",
            {"light.kitchen_ceiling"},
            id="spoken_area_name_outside",
        ),
        pytest.param(
            "light",
            "kitchen",
            None,
            "turn on the light on the downstairs floor",
            {"light.named"},
            id="spoken_floor_name_inside",
        ),
        pytest.param(
            "light",
            "bedroom",
            None,
            "turn on the light on the downstairs floor",
            {"light.kitchen_ceiling"},
            id="spoken_floor_name_outside",
        ),
        pytest.param(
            "kitchen light",
            "bedroom",
            None,
            "turn on the kitchen light",
            {"light.named"},
            id="spoken_area_in_name_outside",
        ),
        pytest.param(
            "desk",
            "kitchen",
            None,
            "turn on the desk",
            {"light.named"},
            id="no_alternative",
        ),
    ],
)
async def test_name_match_scope(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    floor_registry: fr.FloorRegistry,
    named_light_name: str,
    named_light_area: str | None,
    named_light_device_area: str | None,
    text: str,
    expected_entity_ids: set[str],
) -> None:
    """Test that a name match only wins if the entity is where the sentence points."""
    turn_on_calls = async_mock_service(hass, "light", "turn_on")

    floor_downstairs = floor_registry.async_create("downstairs")
    floor_upstairs = floor_registry.async_create("upstairs")
    area_kitchen = area_registry.async_get_or_create("kitchen")
    area_registry.async_update(area_kitchen.id, floor_id=floor_downstairs.floor_id)
    area_bedroom = area_registry.async_get_or_create("bedroom")
    area_registry.async_update(area_bedroom.id, floor_id=floor_upstairs.floor_id)
    area_ids = {"kitchen": area_kitchen.id, "bedroom": area_bedroom.id, None: None}

    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    named_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("demo", "named")}
    )
    device_registry.async_update_device(
        named_device.id, area_id=area_ids[named_light_device_area]
    )

    for object_id, name, area_id, device_id in (
        ("kitchen_ceiling", "kitchen ceiling", area_kitchen.id, None),
        ("bedroom_ceiling", "bedroom ceiling", area_bedroom.id, None),
        ("named", named_light_name, area_ids[named_light_area], named_device.id),
    ):
        entry = entity_registry.async_get_or_create(
            "light",
            "demo",
            object_id,
            suggested_object_id=object_id,
            original_name=name,
            device_id=device_id,
        )
        # The alias keeps the device name out of the name of the entity
        entity_registry.async_update_entity(
            entry.entity_id, area_id=area_id, aliases=[name]
        )
        hass.states.async_set(
            entry.entity_id, STATE_OFF, {EntityStateAttribute.FRIENDLY_NAME: name}
        )

    satellite = entity_registry.async_get_or_create("assist_satellite", "demo", "sat")
    entity_registry.async_update_entity(satellite.entity_id, area_id=area_bedroom.id)

    result = await conversation.async_converse(
        hass, text, None, Context(), None, satellite_id=satellite.entity_id
    )
    await hass.async_block_till_done()

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert {call.data["entity_id"][0] for call in turn_on_calls} == expected_entity_ids


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("kitchen_alias", "bedroom_alias"),
    [
        pytest.param("light.", "light", id="punctuation_outside"),
        pytest.param("light", "light.", id="punctuation_inside"),
    ],
)
async def test_name_match_scope_punctuation(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    kitchen_alias: str,
    bedroom_alias: str,
) -> None:
    """Test that names only differing in punctuation do not share their areas."""
    turn_on_calls = async_mock_service(hass, "light", "turn_on")

    area_kitchen = area_registry.async_get_or_create("kitchen")
    area_bedroom = area_registry.async_get_or_create("bedroom")

    # The kitchen light is first, so hassil reports its name
    for object_id, alias, area_id in (
        ("kitchen_fixture", kitchen_alias, area_kitchen.id),
        ("bedroom_fixture", bedroom_alias, area_bedroom.id),
    ):
        entry = entity_registry.async_get_or_create(
            "light", "demo", object_id, suggested_object_id=object_id
        )
        entity_registry.async_update_entity(
            entry.entity_id, area_id=area_id, aliases=[alias]
        )
        hass.states.async_set(entry.entity_id, STATE_OFF)

    satellite = entity_registry.async_get_or_create("assist_satellite", "demo", "sat")
    entity_registry.async_update_entity(satellite.entity_id, area_id=area_bedroom.id)

    result = await conversation.async_converse(
        hass,
        "turn on the light",
        None,
        Context(),
        None,
        satellite_id=satellite.entity_id,
    )
    await hass.async_block_till_done()

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert [call.data["entity_id"] for call in turn_on_calls] == [
        ["light.bedroom_fixture"]
    ]


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("domain", "name", "area", "attributes", "text", "service"),
    [
        pytest.param(
            "light",
            "lights",
            "kitchen",
            {},
            "turn on the lights",
            "turn_on",
            id="outside",
        ),
        pytest.param(
            "light",
            "lights",
            None,
            {},
            "turn on the lights",
            "turn_on",
            id="unassigned",
        ),
        pytest.param(
            "fan", "fan", "kitchen", {}, "turn on the fan", "turn_on", id="domain_name"
        ),
        pytest.param(
            "cover",
            "garage door",
            "garage",
            {EntityStateAttribute.DEVICE_CLASS: cover.CoverDeviceClass.GARAGE},
            "open the garage door",
            CoverService.OPEN,
            id="device_class_name",
        ),
    ],
)
async def test_name_match_fallback(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    domain: str,
    name: str,
    area: str | None,
    attributes: dict[str, Any],
    text: str,
    service: str,
) -> None:
    """Test that a name match wins if nothing else is where the sentence points."""
    calls = async_mock_service(hass, domain, service)

    area_bedroom = area_registry.async_get_or_create("bedroom")
    area_ids = {
        "kitchen": area_registry.async_get_or_create("kitchen").id,
        "garage": area_registry.async_get_or_create("garage").id,
        None: None,
    }

    entry = entity_registry.async_get_or_create(
        domain, "demo", "named", suggested_object_id="named", original_name=name
    )
    entity_registry.async_update_entity(entry.entity_id, area_id=area_ids[area])
    hass.states.async_set(
        entry.entity_id,
        STATE_OFF,
        {EntityStateAttribute.FRIENDLY_NAME: name, **attributes},
    )

    satellite = entity_registry.async_get_or_create("assist_satellite", "demo", "sat")
    entity_registry.async_update_entity(satellite.entity_id, area_id=area_bedroom.id)

    result = await conversation.async_converse(
        hass, text, None, Context(), None, satellite_id=satellite.entity_id
    )
    await hass.async_block_till_done()

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert [state.entity_id for state in result.response.matched_states] == [
        entry.entity_id
    ]


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    "kitchen_alias",
    [
        pytest.param("light.", id="punctuation_alias"),
        pytest.param("light", id="identical_alias"),
    ],
)
async def test_punctuation_alias_scope(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    kitchen_alias: str,
) -> None:
    """A raw alias cannot borrow another alias's area after punctuation removal."""
    calls = async_mock_service(hass, "light", "turn_on")
    kitchen = area_registry.async_create("Kitchen")
    bedroom = area_registry.async_create("Bedroom")
    for name, area, alias in (
        ("kitchen_fixture", kitchen, kitchen_alias),
        ("bedroom_fixture", bedroom, "light"),
    ):
        entry = entity_registry.async_get_or_create(
            "light", "demo", name, suggested_object_id=name, original_name=name
        )
        entity_registry.async_update_entity(
            entry.entity_id, area_id=area.id, aliases=[alias]
        )
        hass.states.async_set(
            entry.entity_id, STATE_OFF, {EntityStateAttribute.FRIENDLY_NAME: name}
        )
    satellite = entity_registry.async_get_or_create("assist_satellite", "demo", "sat")
    entity_registry.async_update_entity(satellite.entity_id, area_id=bedroom.id)

    await conversation.async_converse(
        hass,
        "turn on the light",
        None,
        Context(),
        None,
        satellite_id=satellite.entity_id,
    )
    await hass.async_block_till_done()
    assert [call.data["entity_id"] for call in calls] == [["light.bedroom_fixture"]]


@pytest.mark.usefixtures("init_components")
async def test_name_match_wildcard(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a wildcard covering a name does not replace the name match."""
    area_kitchen = area_registry.async_get_or_create("kitchen")
    area_bedroom = area_registry.async_get_or_create("bedroom")

    for object_id, name, area_id in (
        ("kitchen_speaker", "kitchen speaker", area_kitchen.id),
        ("bedroom_speaker", "bedroom speaker", area_bedroom.id),
    ):
        entry = entity_registry.async_get_or_create(
            "media_player",
            "demo",
            object_id,
            suggested_object_id=object_id,
            original_name=name,
        )
        entity_registry.async_update_entity(entry.entity_id, area_id=area_id)
        hass.states.async_set(
            entry.entity_id, STATE_OFF, {EntityStateAttribute.FRIENDLY_NAME: name}
        )

    satellite = entity_registry.async_get_or_create("assist_satellite", "demo", "sat")
    entity_registry.async_update_entity(satellite.entity_id, area_id=area_bedroom.id)

    [result] = await async_get_agent(hass).async_recognize_intents(
        ConversationInput(
            text="play jazz on kitchen speaker",
            context=Context(),
            conversation_id=None,
            device_id=None,
            satellite_id=satellite.entity_id,
            language=hass.config.language,
            agent_id=None,
        )
    )

    assert result.entities["name"].value == "kitchen speaker"
    assert result.entities["search_query"].value == "jazz"


@pytest.mark.usefixtures("init_components")
async def test_name_match_fallback_error(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that the name match gives the error if no candidate finds targets."""
    area_registry.async_get_or_create("kitchen")
    area_bedroom = area_registry.async_get_or_create("bedroom")

    entry = entity_registry.async_get_or_create(
        "light", "demo", "named", suggested_object_id="named", original_name="light"
    )
    entity_registry.async_update_entity(entry.entity_id, area_id=area_bedroom.id)
    hass.states.async_set(
        entry.entity_id, STATE_OFF, {EntityStateAttribute.FRIENDLY_NAME: "light"}
    )

    result = await conversation.async_converse(
        hass, "turn on the light in the kitchen", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert (
        result.response.speech["plain"]["speech"]
        == "Sorry, I am not aware of any device called light in the kitchen area"
    )


@pytest.mark.usefixtures("init_components")
async def test_name_match_fallback_empty_answer(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that the name match is tried if a query finds no entities."""
    area_registry.async_get_or_create("bedroom")
    area_garage = area_registry.async_get_or_create("garage")

    entry = entity_registry.async_get_or_create(
        "cover", "demo", "named", suggested_object_id="named", original_name="door"
    )
    entity_registry.async_update_entity(entry.entity_id, area_id=area_garage.id)
    hass.states.async_set(
        entry.entity_id, STATE_CLOSED, {EntityStateAttribute.FRIENDLY_NAME: "door"}
    )

    area = MatchEntity(name="area", value="bedroom", text="bedroom")
    domain = MatchEntity(name="domain", value="cover", text="")
    state = MatchEntity(name="state", value="open", text="open")
    name = MatchEntity(name="name", value="door", text="door")
    area_result = RecognizeResult(
        intent=Intent("HassGetState"),
        intent_data=IntentData([]),
        entities={"area": area, "domain": domain, "state": state},
        entities_list=[area, domain, state],
    )
    named_result = RecognizeResult(
        intent=Intent("HassGetState"),
        intent_data=IntentData([]),
        entities={"name": name, "state": state},
        entities_list=[name, state],
    )

    with patch(
        "homeassistant.components.conversation.default_agent.DefaultAgent.async_recognize_intents",
        return_value=[area_result, named_result],
    ):
        result = await conversation.async_converse(
            hass, "is the door open", None, Context(), None
        )

    assert result.response.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert [state.entity_id for state in result.response.unmatched_states] == [
        entry.entity_id
    ]


async def test_custom_sentences_priority(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    snapshot: SnapshotAssertion,
    set_custom_sentences: Callable[[dict[str, Any]], None],
) -> None:
    """Test custom_sentences have priority over builtins."""
    # Add a custom sentence that would match a builtin sentence.
    # Custom sentences have priority.
    set_custom_sentences(
        {"CustomIntent": {"data": [{"sentences": ["turn on the lamp"]}]}}
    )

    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "light", {})
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(
        hass,
        "intent_script",
        {"intent_script": {"CustomIntent": {"speech": {"text": "custom response"}}}},
    )

    # Ensure that a "lamp" exists so that we can verify the custom intent
    # overrides the builtin sentence.
    hass.states.async_set("light.lamp", "off")

    result = await conversation.async_converse(
        hass,
        "turn on the lamp",
        None,
        Context(),
        language=hass.config.language,
    )

    data = result.as_dict()
    assert data["response"]["response_type"] == "action_done"
    assert data["response"]["speech"]["plain"]["speech"] == "custom response"


async def test_fixed_name_slot_priority(
    hass: HomeAssistant, set_custom_sentences: Callable[[dict[str, Any]], None]
) -> None:
    """Test that a name from a sentence's fixed slots beats a match without a name."""
    # Without the name, the first intent would win the tie on its name
    set_custom_sentences(
        {
            "AaaNameless": {"data": [{"sentences": ["movie time"]}]},
            "ZzzNamed": {
                "data": [{"sentences": ["movie time"], "slots": {"name": "tv"}}]
            },
        }
    )
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})

    [result] = await async_get_agent(hass).async_recognize_intents(
        ConversationInput(
            text="movie time",
            context=Context(),
            conversation_id=None,
            device_id=None,
            satellite_id=None,
            language=hass.config.language,
            agent_id=None,
        )
    )

    assert result.intent.name == "ZzzNamed"


async def test_custom_sentence_name_outside_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    set_custom_sentences: Callable[[dict[str, Any]], None],
) -> None:
    """Test that a built-in sentence in the satellite area does not beat a custom one."""
    set_custom_sentences(
        {"CustomIntent": {"data": [{"sentences": ["turn on [the] {name}"]}]}}
    )
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(
        hass,
        "intent_script",
        {"intent_script": {"CustomIntent": {"speech": {"text": "custom response"}}}},
    )
    turn_on_calls = async_mock_service(hass, "light", "turn_on")

    area_kitchen = area_registry.async_get_or_create("kitchen")
    area_bedroom = area_registry.async_get_or_create("bedroom")
    for object_id, name, area_id in (
        ("named", "light", area_kitchen.id),
        ("bedroom_ceiling", "bedroom ceiling", area_bedroom.id),
    ):
        entry = entity_registry.async_get_or_create(
            "light",
            "demo",
            object_id,
            suggested_object_id=object_id,
            original_name=name,
        )
        entity_registry.async_update_entity(entry.entity_id, area_id=area_id)
        hass.states.async_set(
            entry.entity_id, STATE_OFF, {EntityStateAttribute.FRIENDLY_NAME: name}
        )

    satellite = entity_registry.async_get_or_create("assist_satellite", "demo", "sat")
    entity_registry.async_update_entity(satellite.entity_id, area_id=area_bedroom.id)

    result = await conversation.async_converse(
        hass,
        "turn on the light",
        None,
        Context(),
        None,
        satellite_id=satellite.entity_id,
    )
    await hass.async_block_till_done()

    assert result.response.speech["plain"]["speech"] == "custom response"
    assert not turn_on_calls


async def test_config_sentences_priority(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    snapshot: SnapshotAssertion,
) -> None:
    """Test config intents have priority over builtins.

    Also test that they follow proper selection logic.
    """
    # Add a custom sentence that would match a builtin sentence.
    # Custom sentences have priority.
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "conversation": {
                "intents": {
                    "CustomIntent": ["turn on [the] {name}"],
                    "WorseCustomIntent": ["turn on the lamp"],
                    "FakeCustomIntent": ["turn on [the] {name}"],
                }
            }
        },
    )

    # Fake intent not being custom
    intents = (
        await conversation.async_get_agent(hass).async_get_or_load_intents(
            hass.config.language
        )
    ).intents.intents
    intents["FakeCustomIntent"].data[0].metadata[METADATA_CUSTOM_SENTENCE] = False

    assert await async_setup_component(hass, "light", {})
    assert await async_setup_component(
        hass,
        "intent_script",
        {
            "intent_script": {
                "CustomIntent": {"speech": {"text": "custom response"}},
                "WorseCustomIntent": {"speech": {"text": "worse custom response"}},
                "FakeCustomIntent": {"speech": {"text": "fake custom response"}},
            }
        },
    )

    # Ensure that a "lamp" exists so that we can verify the custom intent
    # overrides the builtin sentence.
    hass.states.async_set("light.lamp", "off")

    result = await conversation.async_converse(
        hass,
        "turn on the lamp",
        None,
        Context(),
        language=hass.config.language,
    )
    data = result.as_dict()
    assert data["response"]["response_type"] == "action_done"
    assert data["response"]["speech"]["plain"]["speech"] == "custom response"


async def test_query_same_name_different_areas(
    hass: HomeAssistant,
    init_components,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test asking a question about entities with the same name in different areas."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)

    kitchen_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    kitchen_area = area_registry.async_create("kitchen")
    device_registry.async_update_device(kitchen_device.id, area_id=kitchen_area.id)

    kitchen_light = entity_registry.async_get_or_create(
        "light",
        "demo",
        "1234",
        original_name="overhead light",
    )
    entity_registry.async_update_entity(
        kitchen_light.entity_id, area_id=kitchen_area.id
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "on",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "overhead light"},
    )

    bedroom_area = area_registry.async_create("bedroom")
    bedroom_light = entity_registry.async_get_or_create(
        "light",
        "demo",
        "5678",
        original_name="overhead light",
    )
    entity_registry.async_update_entity(
        bedroom_light.entity_id, area_id=bedroom_area.id
    )
    hass.states.async_set(
        bedroom_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "overhead light"},
    )

    # Should fail without a preferred area (duplicate name)
    result = await conversation.async_converse(
        hass, "is the overhead light on?", None, Context(), None
    )
    assert result.response.response_type is intent.IntentResponseType.ERROR

    # Succeeds using area from device (kitchen)
    result = await conversation.async_converse(
        hass,
        "is the overhead light on?",
        None,
        Context(),
        None,
        device_id=kitchen_device.id,
    )
    assert result.response.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert len(result.response.matched_states) == 1
    assert result.response.matched_states[0].entity_id == kitchen_light.entity_id


@pytest.mark.usefixtures("init_components")
async def test_intent_cache_exposed(hass: HomeAssistant) -> None:
    """Test that intent recognition results are cached for exposed entities."""
    agent = async_get_agent(hass)

    entity_id = "light.test_light"
    hass.states.async_set(entity_id, "off")
    expose_entity(hass, entity_id, True)
    await hass.async_block_till_done()

    user_input = ConversationInput(
        text="turn on test light",
        context=Context(),
        conversation_id=None,
        device_id=None,
        satellite_id=None,
        language=hass.config.language,
        agent_id=None,
    )
    [result] = await agent.async_recognize_intents(user_input)
    assert result.entities["name"].text == "test light"

    # Mark this result so we know it is from cache next time
    mark = "_from_cache"
    setattr(result, mark, True)

    # Should be from cache this time
    [result] = await agent.async_recognize_intents(user_input)
    assert getattr(result, mark, None) is True

    # Unexposing clears the cache
    expose_entity(hass, entity_id, False)
    [result] = await agent.async_recognize_intents(user_input)
    assert getattr(result, mark, None) is None


@pytest.mark.usefixtures("init_components")
async def test_intent_cache_all_entities(hass: HomeAssistant) -> None:
    """Test that intent recognition results are cached for all entities."""
    agent = async_get_agent(hass)

    entity_id = "light.test_light"
    hass.states.async_set(entity_id, "off")
    expose_entity(hass, entity_id, False)  # not exposed
    await hass.async_block_till_done()

    user_input = ConversationInput(
        text="turn on test light",
        context=Context(),
        conversation_id=None,
        device_id=None,
        satellite_id=None,
        language=hass.config.language,
        agent_id=None,
    )
    [result] = await agent.async_recognize_intents(user_input)
    assert result.entities["name"].text == "test light"

    # Mark this result so we know it is from cache next time
    mark = "_from_cache"
    setattr(result, mark, True)

    # Should be from cache this time
    [result] = await agent.async_recognize_intents(user_input)
    assert getattr(result, mark, None) is True

    # Adding a new entity clears the cache
    hass.states.async_set("light.new_light", "off")
    [result] = await agent.async_recognize_intents(user_input)
    assert getattr(result, mark, None) is None


@pytest.mark.usefixtures("init_components")
async def test_entities_names_are_not_templates(hass: HomeAssistant) -> None:
    """Test that entities names are not treated as hassil templates."""
    # Contains hassil template characters
    hass.states.async_set(
        "light.test_light",
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "<test [light"},
    )

    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    # Exposed
    result = await conversation.async_converse(
        hass,
        "turn on <test [light",
        None,
        Context(),
        language=hass.config.language,
    )

    assert result is not None
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE

    # Not exposed
    expose_entity(hass, "light.test_light", False)
    result = await conversation.async_converse(
        hass,
        "turn on <test [light",
        None,
        Context(),
        language=hass.config.language,
    )

    assert result is not None
    assert result.response.response_type is intent.IntentResponseType.ERROR


@pytest.mark.parametrize(
    ("language", "light_name", "on_sentence", "off_sentence"),
    [
        ("en", "test light", "turn on test light", "turn off test light"),
        ("de", "Testlicht", "Schalte Testlicht ein", "Schalte Testlicht aus"),
        (
            "fr",
            "lumière de test",
            "Allumer la lumière de test",
            "Éteindre la lumière de test",
        ),
        ("nl", "testlicht", "Zet testlicht aan", "Zet testlicht uit"),
        ("zh-cn", "卧室灯", "打开卧室灯", "关闭卧室灯"),
        ("zh-hk", "睡房燈", "打開睡房燈", "關閉睡房燈"),
        ("zh-tw", "臥室檯燈", "打開臥室檯燈", "關臥室檯燈"),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_turn_on_off(
    hass: HomeAssistant,
    language: str,
    light_name: str,
    on_sentence: str,
    off_sentence: str,
) -> None:
    """Test turn on/off in multiple languages."""
    entity_id = "light.light1234"
    hass.states.async_set(
        entity_id,
        STATE_OFF,
        attributes={EntityStateAttribute.FRIENDLY_NAME: light_name},
    )

    on_calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await conversation.async_converse(
        hass,
        on_sentence,
        None,
        Context(),
        language=language,
    )
    assert len(on_calls) == 1
    assert on_calls[0].data.get("entity_id") == [entity_id]

    off_calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await conversation.async_converse(
        hass,
        off_sentence,
        None,
        Context(),
        language=language,
    )
    assert len(off_calls) == 1
    assert off_calls[0].data.get("entity_id") == [entity_id]


@pytest.mark.parametrize(
    ("error_code", "return_response"),
    [
        (intent.IntentResponseErrorCode.NO_INTENT_MATCH, False),
        (intent.IntentResponseErrorCode.NO_VALID_TARGETS, False),
        (intent.IntentResponseErrorCode.FAILED_TO_HANDLE, True),
        (intent.IntentResponseErrorCode.UNKNOWN, True),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_handle_intents_with_response_errors(
    hass: HomeAssistant,
    init_components: None,
    area_registry: ar.AreaRegistry,
    error_code: intent.IntentResponseErrorCode,
    return_response: bool,
) -> None:
    """Test that handle_intents does not return response errors."""
    assert await async_setup_component(hass, "climate", {})
    area_registry.async_create("living room")

    agent = async_get_agent(hass)

    user_input = ConversationInput(
        text="What is the temperature in the living room?",
        context=Context(),
        conversation_id=None,
        device_id=None,
        satellite_id=None,
        language=hass.config.language,
        agent_id=None,
    )

    with (
        patch(
            "homeassistant.components.conversation.default_agent.DefaultAgent._async_process_intent_result",
            return_value=default_agent._make_error_result(
                user_input.language, error_code, "Mock error message"
            ),
        ) as mock_process,
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, user_input) as chat_log,
    ):
        response = await agent.async_handle_intents(user_input, chat_log)

    assert len(mock_process.mock_calls) == 1

    if return_response:
        assert response is not None and response.error_code == error_code
    else:
        assert response is None


@pytest.mark.parametrize(
    ("side_effect", "error_code", "return_response", "chat_log_roles"),
    [
        (
            intent.MatchFailedError(
                result=intent.MatchTargetsResult(is_match=False),
                constraints=intent.MatchTargetsConstraints(),
            ),
            intent.IntentResponseErrorCode.NO_VALID_TARGETS,
            False,
            ["system", "user"],
        ),
        (
            intent.IntentHandleError(),
            intent.IntentResponseErrorCode.FAILED_TO_HANDLE,
            True,
            ["system", "user", "assistant", "tool_result"],
        ),
        (
            intent.IntentUnexpectedError(),
            intent.IntentResponseErrorCode.UNKNOWN,
            True,
            ["system", "user", "assistant", "tool_result"],
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_handle_failed_intents(
    hass: HomeAssistant,
    init_components: None,
    area_registry: ar.AreaRegistry,
    side_effect: intent.IntentError,
    error_code: intent.IntentResponseErrorCode,
    return_response: bool,
    chat_log_roles: list[str],
) -> None:
    """Test that only error results that are returned are saved to chat_log."""
    assert await async_setup_component(hass, "climate", {})
    area_registry.async_create("living room")

    agent = async_get_agent(hass)

    user_input = ConversationInput(
        text="What is the temperature in the living room?",
        context=Context(),
        conversation_id=None,
        device_id=None,
        satellite_id=None,
        language=hass.config.language,
        agent_id=None,
    )

    with (
        patch(
            "homeassistant.components.conversation.default_agent.intent.async_handle",
            side_effect=side_effect,
        ) as mock_handle,
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, user_input) as chat_log,
    ):
        response = await agent.async_handle_intents(user_input, chat_log)
        assert [content.role for content in chat_log.content] == chat_log_roles

    assert len(mock_handle.mock_calls) == 1

    if return_response:
        assert response is not None and response.error_code == error_code
    else:
        assert response is None


@pytest.mark.parametrize(
    ("log_level", "has_traceback"),
    [(logging.INFO, False), (logging.DEBUG, True)],
)
@pytest.mark.usefixtures("init_components")
async def test_intent_handle_error_logging(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    log_level: int,
    has_traceback: bool,
) -> None:
    """Test a traceback for an intent handling error is only logged when debugging."""
    caplog.set_level(log_level, logger=default_agent.__name__)

    with patch(
        "homeassistant.components.conversation.default_agent.intent.async_handle",
        side_effect=intent.IntentHandleError("Timer not found"),
    ):
        await conversation.async_converse(hass, "cancel the timer", None, Context())

    [record] = [
        record
        for record in caplog.records
        if record.name == default_agent.__name__
        and record.getMessage().startswith("Intent handling error")
    ]
    assert record.levelno == logging.WARNING
    assert record.getMessage() == "Intent handling error: Timer not found"
    assert bool(record.exc_info) is has_traceback


@pytest.mark.usefixtures("init_components")
async def test_handle_intents_empty_answer(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """Test that handle_intents does not return an answer about no entities."""
    area_registry.async_create("kitchen")

    agent = async_get_agent(hass)

    user_input = ConversationInput(
        text="are any lights on in the kitchen",
        context=Context(),
        conversation_id=None,
        device_id=None,
        satellite_id=None,
        language=hass.config.language,
        agent_id=None,
    )

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, user_input) as chat_log,
    ):
        response = await agent.async_handle_intents(user_input, chat_log)
        assert [content.role for content in chat_log.content] == ["system", "user"]

    assert response is None


@pytest.mark.usefixtures("init_components")
async def test_handle_intents_filters_results(
    hass: HomeAssistant,
    init_components: None,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test that handle_intents can filter responses."""
    assert await async_setup_component(hass, "climate", {})
    area_registry.async_create("living room")

    agent = async_get_agent(hass)

    user_input = ConversationInput(
        text="What is the temperature in the living room?",
        context=Context(),
        conversation_id=None,
        device_id=None,
        satellite_id=None,
        language=hass.config.language,
        agent_id=None,
    )

    mock_result = RecognizeResult(
        intent=Intent("HassTurnOn"),
        intent_data=IntentData([]),
        entities={},
        entities_list=[],
    )
    results = []

    def _filter_intents(result):
        results.append(result)
        # We filter first, not 2nd.
        return len(results) == 1

    with (
        patch(
            "homeassistant.components.conversation.default_agent.DefaultAgent.async_recognize_intents",
            return_value=[mock_result],
        ) as mock_recognize,
        patch(
            "homeassistant.components.conversation.default_agent.DefaultAgent._async_process_intent_result",
        ) as mock_process,
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, user_input) as chat_log,
    ):
        response = await agent.async_handle_intents(
            user_input, chat_log, intent_filter=_filter_intents
        )

        assert len(mock_recognize.mock_calls) == 1
        assert len(mock_process.mock_calls) == 0

        # It was ignored
        assert response is None

        # Check we filtered things
        assert len(results) == 1
        assert results[0] is mock_result

        # Second time it is not filtered
        response = await agent.async_handle_intents(
            user_input, chat_log, intent_filter=_filter_intents
        )

        assert len(mock_recognize.mock_calls) == 2
        assert mock_process.call_count == 1

        # Check we filtered things
        assert len(results) == 2
        assert results[1] is mock_result

        # It was ignored
        assert response is not None


@pytest.mark.usefixtures("init_components")
async def test_handle_intents_filters_candidates(hass: HomeAssistant) -> None:
    """Test that handle_intents only tries the candidates that pass the filter."""
    agent = async_get_agent(hass)

    user_input = ConversationInput(
        text="turn on the lights",
        context=Context(),
        conversation_id=None,
        device_id=None,
        satellite_id=None,
        language=hass.config.language,
        agent_id=None,
    )

    filtered_result, passed_result = (
        RecognizeResult(
            intent=Intent(intent_name),
            intent_data=IntentData([]),
            entities={},
            entities_list=[],
        )
        for intent_name in ("HassGetState", "HassTurnOn")
    )

    with (
        patch(
            "homeassistant.components.conversation.default_agent.DefaultAgent.async_recognize_intents",
            return_value=[filtered_result, passed_result],
        ),
        patch(
            "homeassistant.components.conversation.default_agent.DefaultAgent._async_process_intent_result",
        ) as mock_process,
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, user_input) as chat_log,
    ):
        response = await agent.async_handle_intents(
            user_input,
            chat_log,
            intent_filter=lambda result: result.intent.name == "HassGetState",
        )

    assert response is not None
    assert mock_process.call_count == 1
    assert mock_process.call_args.args[0] is passed_result


@pytest.mark.usefixtures("init_components")
async def test_state_names_are_not_translated(
    hass: HomeAssistant,
    init_components: None,
) -> None:
    """Test that state names are not translated in responses."""
    await async_setup_component(hass, "weather", {})

    hass.states.async_set("weather.test_weather", weather.ATTR_CONDITION_PARTLYCLOUDY)
    expose_entity(hass, "weather.test_weather", True)

    with patch(
        "homeassistant.helpers.template.Template.async_render"
    ) as mock_async_render:
        result = await conversation.async_converse(
            hass, "what is the weather like?", None, Context(), None
        )
        assert result.response.response_type is intent.IntentResponseType.QUERY_ANSWER
        mock_async_render.assert_called_once()

        assert (
            mock_async_render.call_args.args[0]["state"].state
            == weather.ATTR_CONDITION_PARTLYCLOUDY
        )


async def test_language_with_alternative_code(
    hass: HomeAssistant, init_components
) -> None:
    """Test different codes for the same language."""
    entity_ids: dict[str, str] = {}
    for i, (lang_code, sentence, name) in enumerate(
        (
            ("no", "slå på lampen", "lampen"),  # nb
            ("no-NO", "slå på lampen", "lampen"),  # nb
            ("iw", "הדליקי את המנורה", "מנורה"),  # he
        )
    ):
        if not (entity_id := entity_ids.get(name)):
            # Reuse entity id for the same name
            entity_id = f"light.test{i}"
            entity_ids[name] = entity_id

        hass.states.async_set(
            entity_id, "off", attributes={EntityStateAttribute.FRIENDLY_NAME: name}
        )
        calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
        await hass.services.async_call(
            "conversation",
            "process",
            {
                ConversationServiceArgument.TEXT: sentence,
                ConversationServiceArgument.LANGUAGE: lang_code,
            },
        )
        await hass.async_block_till_done()

        assert len(calls) == 1, f"Failed for {lang_code}, {sentence}"
        call = calls[0]
        assert call.domain == LIGHT_DOMAIN
        assert call.service == "turn_on"
        assert call.data == {"entity_id": [entity_id]}


@pytest.mark.usefixtures("init_components")
async def test_intent_tool_call_in_chat_log(hass: HomeAssistant) -> None:
    """Test that intent tool calls are stored in the chat log."""
    hass.states.async_set(
        "light.test_light",
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "Test Light"},
    )
    async_mock_service(hass, "light", "turn_on")

    result = await conversation.async_converse(
        hass, "turn on test light", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE

    with (
        chat_session.async_get_chat_session(
            hass, result.conversation_id, context=None
        ) as session,
        async_get_chat_log(hass, session) as chat_log,
    ):
        pass

    # Find the tool call in the chat log
    tool_call_content: AssistantContent | None = None
    tool_result_content: ToolResultContent | None = None
    assistant_content: AssistantContent | None = None

    for content in chat_log.content:
        if content.role == "assistant" and content.tool_calls:
            tool_call_content = content
        if content.role == "tool_result":
            tool_result_content = content
        if content.role == "assistant" and not content.tool_calls:
            assistant_content = content

    # Verify tool call was stored
    assert tool_call_content is not None and tool_call_content.tool_calls is not None
    assert len(tool_call_content.tool_calls) == 1
    assert tool_call_content.tool_calls[0].tool_name == "HassTurnOn"
    assert tool_call_content.tool_calls[0].external is True
    assert tool_call_content.tool_calls[0].tool_args.get("name") == "Test Light"

    # Verify tool result was stored
    assert tool_result_content is not None
    assert tool_result_content.tool_name == "HassTurnOn"
    assert tool_result_content.result.data["response_type"] == "action_done"

    # Verify final assistant content with speech
    assert assistant_content is not None
    assert assistant_content.content is not None


@pytest.mark.usefixtures("init_components")
async def test_trigger_tool_call_in_chat_log(hass: HomeAssistant) -> None:
    """Test that trigger tool calls are stored in the chat log."""
    trigger_sentence = "test automation trigger"
    trigger_response = "Trigger activated!"

    manager = get_agent_manager(hass)
    callback = AsyncMock(return_value=trigger_response)
    manager.register_trigger([trigger_sentence], callback)

    result = await conversation.async_converse(
        hass, trigger_sentence, None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE

    with (
        chat_session.async_get_chat_session(
            hass, result.conversation_id, context=None
        ) as session,
        async_get_chat_log(hass, session) as chat_log,
    ):
        pass

    # Find the tool call in the chat log
    tool_call_content: AssistantContent | None = None
    tool_result_content: ToolResultContent | None = None

    for content in chat_log.content:
        if content.role == "assistant" and content.tool_calls:
            tool_call_content = content
        if content.role == "tool_result":
            tool_result_content = content

    # Verify tool call was stored
    assert tool_call_content is not None and tool_call_content.tool_calls is not None
    assert len(tool_call_content.tool_calls) == 1
    assert tool_call_content.tool_calls[0].tool_name == "trigger_sentence"
    assert tool_call_content.tool_calls[0].external is True
    assert tool_call_content.tool_calls[0].tool_args == {}

    # Verify tool result was stored
    assert tool_result_content is not None
    assert tool_result_content.tool_name == "trigger_sentence"
    assert tool_result_content.result.data["response"] == trigger_response


@pytest.mark.usefixtures("init_components")
async def test_no_tool_call_on_no_intent_match(hass: HomeAssistant) -> None:
    """Test that no tool call is stored when no intent is matched."""
    result = await conversation.async_converse(
        hass, "this is a random sentence that should not match", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR

    with (
        chat_session.async_get_chat_session(
            hass, result.conversation_id, context=None
        ) as session,
        async_get_chat_log(hass, session) as chat_log,
    ):
        pass

    # Verify no tool call was stored
    for content in chat_log.content:
        if content.role == "assistant":
            assert content.tool_calls is None or len(content.tool_calls) == 0
            break
    else:
        pytest.fail("No assistant content found in chat log")


@pytest.mark.usefixtures("init_components")
async def test_intent_tool_call_with_error_response(hass: HomeAssistant) -> None:
    """Test that intent tool calls store error information correctly."""
    # Request to turn on a non-existent device
    result = await conversation.async_converse(
        hass, "turn on the non existent device", None, Context(), None
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == intent.IntentResponseErrorCode.NO_VALID_TARGETS

    with (
        chat_session.async_get_chat_session(
            hass, result.conversation_id, context=None
        ) as session,
        async_get_chat_log(hass, session) as chat_log,
    ):
        pass

    # Verify no tool call was stored for unmatched entities
    tool_call_found = False
    for content in chat_log.content:
        if content.role == "assistant" and content.tool_calls:
            tool_call_found = True

    # No tool call should be stored since the entity could not be matched
    assert not tool_call_found


@pytest.mark.parametrize(
    ("first", "second"),
    [("office", "bedroom"), ("bedroom", "office")],
    ids=["office_first", "bedroom_first"],
)
@pytest.mark.usefixtures("init_components")
async def test_intent_cache_is_per_device(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    first: str,
    second: str,
) -> None:
    """Test that a cached recognition is not reused for a device in another area."""
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    satellites: dict[str, str] = {}
    thermostats: dict[str, str] = {}
    for area_name, temperature in (("office", 70), ("bedroom", 60)):
        area = area_registry.async_get_or_create(area_name)

        satellite = device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={("test", f"satellite_{area_name}")},
        )
        device_registry.async_update_device(satellite.id, area_id=area.id)
        satellites[area_name] = satellite.id

        thermostat = entity_registry.async_get_or_create(
            "climate", "test", f"thermostat_{area_name}"
        )
        entity_registry.async_update_entity(thermostat.entity_id, area_id=area.id)
        hass.states.async_set(
            thermostat.entity_id,
            "cool",
            {
                "friendly_name": f"{area_name} thermostat",
                "current_temperature": temperature,
            },
        )
        expose_entity(hass, thermostat.entity_id, True)
        thermostats[area_name] = thermostat.entity_id

    await hass.async_block_till_done()

    # The sentence carries no area of its own, so it is resolved from the
    # device the request came from.
    for area_name in (first, second):
        result = await conversation.async_converse(
            hass,
            "what is the temperature",
            None,
            Context(),
            None,
            device_id=satellites[area_name],
        )

        assert result.response.response_type is intent.IntentResponseType.QUERY_ANSWER
        assert [state.entity_id for state in result.response.matched_states] == [
            thermostats[area_name]
        ]


@pytest.mark.usefixtures("init_components")
async def test_prepare_builds_what_recognition_needs(hass: HomeAssistant) -> None:
    """Test recognition reuses everything prepare built."""
    hass.states.async_set(
        "light.kitchen",
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "Kitchen light"},
    )
    get_agent_manager(hass).register_trigger(
        ["it is party time"], AsyncMock(return_value="Party")
    )
    agent = async_get_agent(hass)
    assert isinstance(agent, default_agent.DefaultAgent)

    with (
        patch.object(
            agent, "_load_intents", wraps=agent._load_intents
        ) as mock_load_intents,
        patch.object(
            agent, "_get_entity_name_tuples", wraps=agent._get_entity_name_tuples
        ) as mock_entity_names,
        patch.object(
            agent, "_rebuild_trigger_intents", wraps=agent._rebuild_trigger_intents
        ) as mock_rebuild_triggers,
        patch.object(
            gazetteer, "async_build_home", wraps=gazetteer.async_build_home
        ) as mock_build_home,
        patch.object(
            gazetteer.GazetteerFallback,
            "async_interpret",
            autospec=True,
            side_effect=gazetteer.GazetteerFallback.async_interpret,
        ) as mock_interpret,
    ):
        await agent.async_prepare("en")

        mock_load_intents.assert_called_once_with("en")
        # Once for the exposed names, once for the unexposed names
        assert mock_entity_names.call_count == 2
        mock_rebuild_triggers.assert_called_once()
        mock_build_home.assert_called_once()

        mock_load_intents.reset_mock()
        mock_entity_names.reset_mock()
        mock_rebuild_triggers.reset_mock()
        mock_build_home.reset_mock()

        await agent.async_prepare("en")
        # Fails hassil, so it reaches the unexposed names and the gazetteer
        result = await conversation.async_converse(
            hass, "turn on the kichen light", None, Context(), "en"
        )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    mock_interpret.assert_called_once()
    mock_load_intents.assert_not_called()
    mock_entity_names.assert_not_called()
    mock_rebuild_triggers.assert_not_called()
    mock_build_home.assert_not_called()


@pytest.mark.usefixtures("init_components")
async def test_prepare_strict_intents_only(hass: HomeAssistant) -> None:
    """Test a strict prepare skips what only the fallbacks use."""
    hass.states.async_set(
        "light.kitchen",
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "Kitchen light"},
    )
    get_agent_manager(hass).register_trigger(
        ["it is party time"], AsyncMock(return_value="Party")
    )
    agent = async_get_agent(hass)
    assert isinstance(agent, default_agent.DefaultAgent)

    with (
        patch.object(
            agent, "_load_intents", wraps=agent._load_intents
        ) as mock_load_intents,
        patch.object(
            agent, "_get_entity_name_tuples", wraps=agent._get_entity_name_tuples
        ) as mock_entity_names,
        patch.object(
            agent, "_rebuild_trigger_intents", wraps=agent._rebuild_trigger_intents
        ) as mock_rebuild_triggers,
        patch.object(
            gazetteer, "async_build_home", wraps=gazetteer.async_build_home
        ) as mock_build_home,
    ):
        await conversation.async_prepare_intents(hass, "en")

    mock_load_intents.assert_called_once_with("en")
    # Only the exposed names, which strict recognition matches against
    mock_entity_names.assert_called_once_with(exposed=True)
    mock_rebuild_triggers.assert_called_once()
    mock_build_home.assert_not_called()
