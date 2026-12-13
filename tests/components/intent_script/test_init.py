"""Test intent_script component."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from pytest_homeassistant.common import (
    MockModule,
    async_mock_service,
    get_fixture_path,
    mock_integration,
    mock_platform,
)

from homeassistant import config as hass_config
from homeassistant.components.intent_script.const import DOMAIN
from homeassistant.components.intent_script.services import IntentScriptService
from homeassistant.const import CONF_ACTION, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    floor_registry as fr,
    intent,
    script,
)
from homeassistant.setup import async_setup_component


async def test_intent_script(hass: HomeAssistant) -> None:
    """Test intent scripts work."""
    calls = async_mock_service(hass, "test", "service")

    await async_setup_component(
        hass,
        DOMAIN,
        {
            "intent_script": {
                "HelloWorld": {
                    "description": "Intent to control a test service.",
                    "platforms": ["switch"],
                    "action": {
                        "service": "test.service",
                        "data_template": {"hello": "{{ name }}"},
                    },
                    "card": {
                        "title": "Hello {{ name }}",
                        "content": "Content for {{ name }}",
                    },
                    "speech": {"text": "Good morning {{ name }}"},
                }
            }
        },
    )

    handlers = [
        intent_handler
        for intent_handler in intent.async_get(hass)
        if intent_handler.intent_type == "HelloWorld"
    ]

    assert len(handlers) == 1
    handler = handlers[0]
    assert handler.description == "Intent to control a test service."
    assert handler.platforms == {"switch"}

    response = await intent.async_handle(
        hass, "test", "HelloWorld", {"name": {"value": "Paulus"}}
    )

    assert len(calls) == 1
    assert calls[0].data["hello"] == "Paulus"

    assert response.speech["plain"]["speech"] == "Good morning Paulus"

    assert not (response.reprompt)

    assert response.card["simple"]["title"] == "Hello Paulus"
    assert response.card["simple"]["content"] == "Content for Paulus"


async def test_intent_script_wait_response(hass: HomeAssistant) -> None:
    """Test intent scripts work."""
    calls = async_mock_service(hass, "test", "service")

    await async_setup_component(
        hass,
        DOMAIN,
        {
            "intent_script": {
                "HelloWorldWaitResponse": {
                    "action": {
                        "service": "test.service",
                        "data_template": {"hello": "{{ name }}"},
                    },
                    "card": {
                        "title": "Hello {{ name }}",
                        "content": "Content for {{ name }}",
                    },
                    "speech": {"text": "Good morning {{ name }}"},
                    "reprompt": {
                        "text": "I didn't hear you, {{ name }}... I said good morning!"
                    },
                }
            }
        },
    )

    handlers = [
        intent_handler
        for intent_handler in intent.async_get(hass)
        if intent_handler.intent_type == "HelloWorldWaitResponse"
    ]

    assert len(handlers) == 1
    handler = handlers[0]
    assert handler.platforms is None

    response = await intent.async_handle(
        hass, "test", "HelloWorldWaitResponse", {"name": {"value": "Paulus"}}
    )

    assert len(calls) == 1
    assert calls[0].data["hello"] == "Paulus"

    assert response.speech["plain"]["speech"] == "Good morning Paulus"

    assert (
        response.reprompt["plain"]["reprompt"]
        == "I didn't hear you, Paulus... I said good morning!"
    )

    assert response.card["simple"]["title"] == "Hello Paulus"
    assert response.card["simple"]["content"] == "Content for Paulus"


async def test_intent_script_service_response(hass: HomeAssistant) -> None:
    """Test intent scripts work."""
    calls = async_mock_service(
        hass, "test", "service", response={"some_key": "some value"}
    )

    await async_setup_component(
        hass,
        DOMAIN,
        {
            "intent_script": {
                "HelloWorldServiceResponse": {
                    "action": [
                        {"service": "test.service", "response_variable": "result"},
                        {"stop": "", "response_variable": "result"},
                    ],
                    "speech": {
                        "text": "The service returned {{ action_response.some_key }}"
                    },
                }
            }
        },
    )

    response = await intent.async_handle(hass, "test", "HelloWorldServiceResponse")

    assert len(calls) == 1
    assert calls[0].return_response

    assert response.speech["plain"]["speech"] == "The service returned some value"


async def test_intent_script_falsy_reprompt(hass: HomeAssistant) -> None:
    """Test intent scripts work."""
    calls = async_mock_service(hass, "test", "service")

    await async_setup_component(
        hass,
        DOMAIN,
        {
            "intent_script": {
                "HelloWorld": {
                    "action": {
                        "service": "test.service",
                        "data_template": {"hello": "{{ name }}"},
                    },
                    "card": {
                        "title": "Hello {{ name }}",
                        "content": "Content for {{ name }}",
                    },
                    "speech": {
                        "type": "ssml",
                        "text": (
                            '<speak><amazon:effect name="whispered">'
                            "Good morning {{ name }}"
                            "</amazon:effect></speak>"
                        ),
                    },
                    "reprompt": {"text": "{{ null }}"},
                }
            }
        },
    )

    response = await intent.async_handle(
        hass, "test", "HelloWorld", {"name": {"value": "Paulus"}}
    )

    assert len(calls) == 1
    assert calls[0].data["hello"] == "Paulus"

    assert response.speech["ssml"]["speech"] == (
        '<speak><amazon:effect name="whispered">'
        "Good morning Paulus</amazon:effect></speak>"
    )

    assert not (response.reprompt)

    assert response.card["simple"]["title"] == "Hello Paulus"
    assert response.card["simple"]["content"] == "Content for Paulus"


async def test_intent_script_targets(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test intent scripts work."""
    calls = async_mock_service(hass, "test", "service")

    await async_setup_component(
        hass,
        DOMAIN,
        {
            "intent_script": {
                "Targets": {
                    "description": "Intent to control a test service.",
                    "action": {
                        "service": "test.service",
                        "data_template": {
                            "targets": "{{ targets if targets is defined }}",
                        },
                    },
                    "speech": {
                        "text": "{{ targets.entities[0] if targets is defined }}"
                    },
                }
            }
        },
    )

    floor_1 = floor_registry.async_create("first floor")
    kitchen = area_registry.async_get_or_create("kitchen")
    area_registry.async_update(kitchen.id, floor_id=floor_1.floor_id)
    bathroom = area_registry.async_get_or_create("bathroom")
    entity_registry.async_get_or_create(
        "light",
        "demo",
        "kitchen",
        suggested_object_id="kitchen",
        original_name="overhead light",
    )
    entity_registry.async_update_entity("light.kitchen", area_id=kitchen.id)
    hass.states.async_set(
        "light.kitchen",
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "overhead light"},
    )
    entity_registry.async_get_or_create(
        "light",
        "demo",
        "bathroom",
        suggested_object_id="bathroom",
        original_name="overhead light",
    )
    entity_registry.async_update_entity("light.bathroom", area_id=bathroom.id)
    hass.states.async_set(
        "light.bathroom",
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "overhead light"},
    )

    response = await intent.async_handle(
        hass,
        "test",
        "Targets",
        {
            "name": {"value": "overhead light"},
            "domain": {"value": "light"},
            "preferred_area_id": {"value": "kitchen"},
        },
    )
    assert len(calls) == 1
    assert calls[0].data["targets"] == {"entities": ["light.kitchen"]}
    assert response.speech["plain"]["speech"] == "light.kitchen"
    calls.clear()

    response = await intent.async_handle(
        hass,
        "test",
        "Targets",
        {
            "area": {"value": "kitchen"},
            "floor": {"value": "first floor"},
        },
    )
    assert len(calls) == 1
    assert calls[0].data["targets"] == {
        "entities": ["light.kitchen"],
        "areas": ["kitchen"],
        "floors": ["first_floor"],
    }
    calls.clear()

    response = await intent.async_handle(
        hass,
        "test",
        "Targets",
        {"device_class": {"value": "door"}},
    )
    assert len(calls) == 1
    assert calls[0].data["targets"] == ""
    calls.clear()


async def test_intent_script_action_validation(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test action validation in intent scripts.

    This tests that async_validate_actions_config is called during setup,
    which resolves entity registry IDs to entity IDs in conditions.
    Without async_validate_actions_config, the entity registry ID would not
    be resolved and the condition would fail.
    """
    calls = async_mock_service(hass, "test", "service")

    entry = entity_registry.async_get_or_create(
        "binary_sensor", "test", "1234", suggested_object_id="test_sensor"
    )
    assert entry.entity_id == "binary_sensor.test_sensor"

    # Use a non-existent entity registry ID to trigger validation error
    non_existent_registry_id = "abcd1234abcd1234abcd1234abcd1234"

    await async_setup_component(
        hass,
        DOMAIN,
        {
            "intent_script": {
                "ChooseWithRegistryIdIntent": {
                    "action": [
                        {
                            "choose": [
                                {
                                    "conditions": [
                                        {
                                            "condition": "state",
                                            # Use entity registry ID
                                            # instead of entity_id.
                                            # async_validate_actions_config
                                            # resolves to actual entity_id
                                            "entity_id": entry.id,
                                            "state": "on",
                                        }
                                    ],
                                    "sequence": [
                                        {
                                            "action": "test.service",
                                            "data": {"result": "sensor_on"},
                                        }
                                    ],
                                }
                            ],
                            "default": [
                                {
                                    "action": "test.service",
                                    "data": {"result": "sensor_off"},
                                }
                            ],
                        }
                    ],
                    "speech": {"text": "Done"},
                },
                # This intent has an invalid entity registry ID
                # and should fail validation
                "InvalidIntent": {
                    "action": [
                        {
                            "choose": [
                                {
                                    "conditions": [
                                        {
                                            "condition": "state",
                                            "entity_id": non_existent_registry_id,
                                            "state": "on",
                                        }
                                    ],
                                    "sequence": [
                                        {"action": "test.service"},
                                    ],
                                }
                            ],
                        }
                    ],
                    "speech": {"text": "Invalid"},
                },
            }
        },
    )

    # Verify that the invalid intent logged an error
    assert (
        "Failed to validate actions for intent InvalidIntent: "
        f"Unknown entity registry entry {non_existent_registry_id} "
        "at 'action[0].choose[0].conditions[0]'"
    ) in caplog.text

    # The invalid intent should not be registered
    with pytest.raises(intent.UnknownIntent):
        await intent.async_handle(hass, "test", "InvalidIntent")

    # Test when condition is true (sensor is "on")
    hass.states.async_set("binary_sensor.test_sensor", "on")

    response = await intent.async_handle(hass, "test", "ChooseWithRegistryIdIntent")

    assert len(calls) == 1
    assert calls[0].data["result"] == "sensor_on"
    assert response.speech["plain"]["speech"] == "Done"

    calls.clear()

    # Test when condition is false (sensor is "off")
    hass.states.async_set("binary_sensor.test_sensor", "off")

    response = await intent.async_handle(hass, "test", "ChooseWithRegistryIdIntent")

    assert len(calls) == 1
    assert calls[0].data["result"] == "sensor_off"
    assert response.speech["plain"]["speech"] == "Done"


async def test_reload(hass: HomeAssistant) -> None:
    """Verify we can reload intent config."""

    config = {"intent_script": {"NewIntent1": {"speech": {"text": "HelloWorld123"}}}}

    await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    intents = hass.data.get(intent.DATA_KEY)

    assert len(intents) == 1
    assert intents.get("NewIntent1")

    yaml_path = get_fixture_path("configuration.yaml", "intent_script")

    with patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            DOMAIN,
            IntentScriptService.RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(intents) == 1

    assert intents.get("NewIntent1") is None
    assert intents.get("NewIntent2")

    yaml_path = get_fixture_path("configuration_no_entry.yaml", "intent_script")

    with patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            DOMAIN,
            IntentScriptService.RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    # absence of intent_script from the configuration.yaml should delete all intents.
    assert len(intents) == 0
    assert intents.get("NewIntent1") is None
    assert intents.get("NewIntent2") is None


async def test_reload_unloads_scripts(hass: HomeAssistant) -> None:
    """Test that reloading intent scripts unloads the action scripts."""
    await async_setup_component(
        hass,
        DOMAIN,
        {
            "intent_script": {
                "TestIntent": {
                    "action": {"service": "test.service"},
                }
            }
        },
    )

    existing_intents = hass.data[DOMAIN]
    action_script = existing_intents["TestIntent"][CONF_ACTION]
    assert isinstance(action_script, script.Script)

    yaml_path = get_fixture_path("configuration_no_entry.yaml", "intent_script")
    with (
        patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path),
        patch.object(
            action_script, "async_stop", wraps=action_script.async_stop
        ) as stop_mock,
        patch.object(
            action_script, "async_unload", wraps=action_script.async_unload
        ) as unload_mock,
    ):
        await hass.services.async_call(
            DOMAIN, IntentScriptService.RELOAD, blocking=True
        )
        await hass.async_block_till_done()

    stop_mock.assert_called_once()
    unload_mock.assert_called_once()


@pytest.fixture
def broken_condition(hass: HomeAssistant) -> None:
    """Mock a condition whose validator raises an unexpected exception."""
    validate = AsyncMock(side_effect=KeyError("subtype"))
    mock_integration(hass, MockModule("test"))
    hass.config.components.add("test")
    mock_platform(
        hass,
        "test.condition",
        Mock(
            async_get_conditions=AsyncMock(
                return_value={"_": Mock(async_validate_complete_config=validate)}
            )
        ),
    )


_CONFIG_WITH_BROKEN_VALIDATOR = {
    "intent_script": {
        "BadIntent": {
            "action": [{"condition": "test"}],
            "speech": {"text": "Bad"},
        },
        "GoodIntent": {
            "action": [{"action": "test.service"}],
            "speech": {"text": "Good"},
        },
    }
}


async def _assert_only_bad_intent_is_skipped(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Assert the bad intent is skipped with a logged exception, the good one works."""
    assert [
        (record.name, record.getMessage(), record.exc_info[0])
        for record in caplog.records
        if record.exc_info
    ] == [
        (
            "homeassistant.components.intent_script.helpers",
            "Unexpected error validating actions for intent BadIntent",
            KeyError,
        )
    ]

    with pytest.raises(intent.UnknownIntent):
        await intent.async_handle(hass, "test", "BadIntent")

    calls = async_mock_service(hass, "test", "service")
    response = await intent.async_handle(hass, "test", "GoodIntent")
    assert len(calls) == 1
    assert response.speech["plain"]["speech"] == "Good"


@pytest.mark.usefixtures("broken_condition")
async def test_intent_script_validator_unexpected_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a validator raising an unexpected exception only fails its intent."""
    assert await async_setup_component(hass, DOMAIN, _CONFIG_WITH_BROKEN_VALIDATOR)

    await _assert_only_bad_intent_is_skipped(hass, caplog)


@pytest.mark.usefixtures("broken_condition")
async def test_reload_validator_unexpected_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a validator raising an unexpected exception does not fail the reload."""
    assert await async_setup_component(
        hass, DOMAIN, {"intent_script": {"OldIntent": {"speech": {"text": "Old"}}}}
    )

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=_CONFIG_WITH_BROKEN_VALIDATOR,
    ):
        await hass.services.async_call(
            DOMAIN, IntentScriptService.RELOAD, blocking=True
        )

    await _assert_only_bad_intent_is_skipped(hass, caplog)
