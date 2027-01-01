"""Test Automation config panel."""

import asyncio
from collections.abc import Iterator
from http import HTTPStatus
import json
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockModule, mock_integration, mock_platform
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import config
from homeassistant.components.automation import (
    async_get_blueprints,
    async_get_config_editor,
    config as automation_validation,
)
from homeassistant.components.config import DOMAIN, automation
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.config_editor import ACTION_DELETE
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.validation_errors import ValidationErrors
from homeassistant.setup import async_setup_component
from homeassistant.util import yaml as yaml_util

from .common import (
    BlockKind,
    assert_block_schema_errors_match,
    assert_error_paths_resolve,
    patch_blueprint,
)

_BLOCK_KINDS: dict[str, BlockKind] = {
    "triggers": "triggers",
    "conditions": "conditions",
    "actions": "actions",
}


@pytest.fixture
async def setup_automation(
    hass: HomeAssistant,
    automation_config: dict[str, Any],
) -> None:
    """Set up automation integration."""
    assert await async_setup_component(
        hass, "automation", {"automation": automation_config}
    )


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.usefixtures("setup_automation")
async def test_get_automation_config(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test getting automation config."""
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    hass_config_store["automations.yaml"] = [{"id": "sun"}, {"id": "moon"}]

    resp = await client.get("/api/config/automation/config/moon")

    assert resp.status == HTTPStatus.OK
    result = await resp.json()

    assert result == {"id": "moon"}


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.parametrize(
    ("updated_config", "entity_id", "stored_keys"),
    [
        pytest.param(
            {"triggers": [], "actions": [], "conditions": []},
            "automation.automation_1",
            ["id", "triggers", "conditions", "actions"],
            id="plural_keys",
        ),
        pytest.param(
            {
                "action": [],
                "condition": [],
                "trigger": [],
                "description": "Written with singular keys",
                "alias": "Singular",
            },
            "automation.singular",
            ["id", "alias", "description", "trigger", "condition", "action"],
            id="singular_keys",
        ),
        pytest.param(
            {
                "use_blueprint": {
                    "path": "test_event_service.yaml",
                    "input": {
                        "trigger_event": "test_event",
                        "service_to_call": "test.automation",
                        "a_number": 5,
                    },
                },
                "trigger": [],
                "alias": "Blueprint",
            },
            "automation.blueprint",
            ["id", "alias", "trigger", "use_blueprint"],
            id="blueprint_singular_key",
        ),
    ],
)
@pytest.mark.usefixtures("setup_automation")
async def test_update_automation_config(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    updated_config: dict[str, Any],
    entity_id: str,
    stored_keys: list[str],
) -> None:
    """Test updating automation config stores the keys as they are written."""
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("automation")) == []

    client = await hass_client()

    orig_data = [{"id": "sun"}, {"id": "moon"}]
    hass_config_store["automations.yaml"] = orig_data

    resp = await client.post(
        "/api/config/automation/config/moon",
        data=json.dumps(updated_config),
    )
    await hass.async_block_till_done()
    assert sorted(hass.states.async_entity_ids("automation")) == [entity_id]
    assert hass.states.get(entity_id).state == STATE_ON

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    new_data = hass_config_store["automations.yaml"]
    assert list(new_data[1]) == stored_keys
    assert new_data[1] == {"id": "moon", **updated_config}


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.usefixtures("setup_automation")
async def test_update_automation_config_keeps_legacy_service(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test the legacy key service of an action is stored as it was sent."""
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()
    hass_config_store["automations.yaml"] = [{"id": "sun"}, {"id": "moon"}]
    updated_config = {
        "triggers": [],
        "conditions": [],
        "actions": [
            {"service": "test.automation", "data": {"brightness": 1}},
            {
                "if": [],
                "then": [{"service": "test.automation"}],
                "else": {"service": "test.automation"},
            },
            {"repeat": {"count": 2, "sequence": [{"service": "test.automation"}]}},
        ],
    }

    resp = await client.post(
        "/api/config/automation/config/moon",
        data=json.dumps(updated_config),
    )
    await hass.async_block_till_done()

    assert resp.status == HTTPStatus.OK
    stored = hass_config_store["automations.yaml"][1]
    assert stored == {"id": "moon", **updated_config}
    assert list(stored["actions"][0]) == ["service", "data"]
    assert hass.states.get("automation.automation_1").state == STATE_ON

    resp = await client.get("/api/config/automation/config/moon")

    assert resp.status == HTTPStatus.OK
    assert await resp.json() == {"id": "moon", **updated_config}


_EVENT_TRIGGER = {"trigger": "event", "event_type": "test_event"}
_UNKNOWN_ENTITY_CONDITION = {
    "condition": "state",
    # The UUID will fail being resolved to an entity_id
    "entity_id": "abcdabcdabcdabcdabcdabcdabcdabcd",
    "state": "blah",
}
_BLUEPRINT_INPUT = {
    "trigger_event": "test_event",
    "service_to_call": "test.automation",
    "a_number": 5,
}

_INVALID_CONFIGS = [
    pytest.param({"action": []}, id="missing_key"),
    pytest.param(
        {"trigger": {"trigger": "automation"}, "action": []},
        id="singular_key_single_trigger",
    ),
    pytest.param(
        {
            "trigger": _EVENT_TRIGGER,
            "condition": _UNKNOWN_ENTITY_CONDITION,
            "action": [],
        },
        id="singular_key_single_condition",
    ),
    pytest.param(
        {"trigger": _EVENT_TRIGGER, "action": _UNKNOWN_ENTITY_CONDITION},
        id="singular_key_single_action",
    ),
    pytest.param(
        {
            "triggers": [_EVENT_TRIGGER],
            "actions": [{"delay": "abc"}, {"delay": 1, "bogus": 2}],
            "mode": "bogus",
        },
        id="schema_errors",
    ),
    pytest.param(
        {
            "triggers": [{"trigger": 5}, {"triggers": [{"trigger": 5}]}],
            "actions": [{"wait_for_trigger": [{"trigger": 5}]}],
        },
        id="trigger_not_string",
    ),
    pytest.param(
        {
            "triggers": [
                _EVENT_TRIGGER,
                {"trigger": "state"},
                {"trigger": "automation"},
            ],
            "conditions": [_UNKNOWN_ENTITY_CONDITION],
            "actions": [_UNKNOWN_ENTITY_CONDITION],
        },
        id="platform_errors",
    ),
    pytest.param(
        {
            "triggers": [_EVENT_TRIGGER],
            "conditions": [{"or": [_UNKNOWN_ENTITY_CONDITION]}],
            "actions": [
                {
                    "if": [_UNKNOWN_ENTITY_CONDITION],
                    "then": [{"wait_for_trigger": [{"trigger": "state"}]}],
                    "else": {
                        "choose": [
                            {
                                "conditions": _UNKNOWN_ENTITY_CONDITION,
                                "sequence": [{"delay": "abc"}],
                            }
                        ]
                    },
                }
            ],
        },
        id="nested_blocks",
    ),
    pytest.param(
        {
            "trigger": [{"trigger": "event"}],
            "condition": {"condition": "state", "entity_id": "light.kitchen"},
            "action": [{"delay": "abc"}],
        },
        id="singular_keys_schema_errors",
    ),
    pytest.param(
        {
            "trigger": {"trigger": "state"},
            "condition": [_UNKNOWN_ENTITY_CONDITION],
            "action": [{"delay": 1}, _UNKNOWN_ENTITY_CONDITION],
        },
        id="singular_keys_platform_errors",
    ),
    pytest.param(
        {
            "triggers": [{"trigger": "event"}, {"trigger": "state"}],
            "actions": [
                {"delay": "abc"},
                _UNKNOWN_ENTITY_CONDITION,
                {"wait_for_trigger": [{"trigger": "automation"}]},
            ],
        },
        id="schema_and_platform_errors",
    ),
    pytest.param(
        {
            "triggers": [{"trigger": "state"}],
            "conditions": [_UNKNOWN_ENTITY_CONDITION],
            "actions": [{"delay": "abc"}],
        },
        id="schema_error_and_platform_errors_in_other_sections",
    ),
    pytest.param(
        {
            "trigger": {"trigger": "state"},
            "action": [],
            "mode": "bogus",
        },
        id="schema_error_at_root_and_platform_error_singular_key",
    ),
    pytest.param(
        {"actions": [_UNKNOWN_ENTITY_CONDITION]},
        id="missing_key_and_platform_error",
    ),
    pytest.param(
        {
            "triggers": [_EVENT_TRIGGER, 5],
            "conditions": [{"condition": "state", "entity_id": "light.kitchen"}],
            "actions": [{"delay": "abc"}],
        },
        id="schema_errors_in_all_sections",
    ),
    pytest.param(
        {
            "trigger": _EVENT_TRIGGER,
            "triggers": [{"trigger": "state"}],
            "actions": [],
        },
        id="singular_and_plural_trigger_keys",
    ),
    pytest.param(
        {
            "triggers": [_EVENT_TRIGGER],
            "condition": {"condition": "state", "entity_id": "light.kitchen"},
            "conditions": [_UNKNOWN_ENTITY_CONDITION],
            "actions": [],
        },
        id="singular_and_plural_condition_keys",
    ),
    pytest.param(
        {
            "triggers": [_EVENT_TRIGGER],
            "action": [],
            "actions": [_UNKNOWN_ENTITY_CONDITION],
        },
        id="singular_and_plural_action_keys",
    ),
    pytest.param(
        {
            "trigger": {"trigger": "state"},
            "action": [],
            "actions": [_UNKNOWN_ENTITY_CONDITION],
        },
        id="singular_trigger_key_and_singular_and_plural_action_keys",
    ),
    pytest.param(
        {
            "trigger": _EVENT_TRIGGER,
            "triggers": [{"trigger": "state"}],
            "condition": [_UNKNOWN_ENTITY_CONDITION],
            "action": [{"delay": "abc"}],
        },
        id="singular_and_plural_trigger_keys_and_singular_blocks",
    ),
    pytest.param(
        {"trigger": [], "triggers": [], "actions": [], "mode": "bogus"},
        id="singular_and_plural_trigger_keys_and_invalid_mode",
    ),
]
_INVALID_BLUEPRINT_CONFIGS = [
    pytest.param(
        {
            "use_blueprint": {
                "path": "test_event_service.yaml",
                "input": _BLUEPRINT_INPUT | {"service_to_call": 5},
            },
        },
        id="blueprint_generated_config_error",
    ),
    pytest.param(
        {
            "alias": "Blueprint automation",
            "mode": "bogus",
            "use_blueprint": {
                "path": "test_event_service.yaml",
                "input": _BLUEPRINT_INPUT,
            },
        },
        id="blueprint_instance_key_error",
    ),
    pytest.param(
        {
            "mode": "bogus",
            "use_blueprint": {
                "path": "test_event_service.yaml",
                "input": _BLUEPRINT_INPUT | {"service_to_call": 5},
            },
        },
        id="blueprint_instance_key_and_generated_config_errors",
    ),
]
_INPUT_PATHS_BLUEPRINT = """
blueprint:
  name: Input paths
  domain: automation
  input:
    my_triggers:
      default: []
    my_entity:
      default: light.kitchen
    my_conditions:
      default: []
    my_actions:
      default: []
    my_branch:
      default:
        - device_id: ""
          domain: light
    first:
      default: test.first
    second:
      default: test.second
    my_name:
      default: test.name
triggers:
  - triggers: !input my_triggers
  - trigger: state
    entity_id: !input my_entity
conditions:
  - or: !input my_conditions
  - condition: state
    entity_id: !input my_entity
    state: "on"
actions:
  - choose:
      conditions: "{{ true }}"
      sequence: !input my_actions
  - parallel:
      - !input my_branch
      - delay: 1
  - action: !input first
  - action: !input second
  - condition: state
    entity_id: !input my_name
    state: "on"
  - action: !input my_name
"""
_UNKNOWN_TRIGGER = {"trigger": "non_existing"}
_HIDDEN_INPUT_BLUEPRINT = """
blueprint:
  name: Hidden input
  domain: automation
  input:
    advanced:
      default: false
    my_actions:
      default:
        - delay: 1
        - delay: abc
      visible:
        field: advanced
        value: true
triggers:
  - trigger: event
    event_type: test_event
actions: !input my_actions
"""
_INVALID_DEVICE_ACTION = {"device_id": "", "domain": "light"}


def _input_paths_instance(
    blueprint_input: dict[str, Any], **instance_keys: Any
) -> dict[str, Any]:
    """Return an instance of the input paths blueprint, with a valid my_branch."""
    return instance_keys | {
        "use_blueprint": {
            "path": "input_paths.yaml",
            "input": {"my_branch": [{"delay": 1}]} | blueprint_input,
        }
    }


_INVALID_BLUEPRINT_INPUT_CONFIGS = [
    pytest.param(
        _input_paths_instance({"my_triggers": [_EVENT_TRIGGER, _UNKNOWN_TRIGGER]}),
        id="blueprint_list_input",
    ),
    pytest.param(
        _input_paths_instance({"my_triggers": _UNKNOWN_TRIGGER}),
        id="blueprint_single_item_input",
    ),
    pytest.param(
        _input_paths_instance({"my_conditions": {"or": [_UNKNOWN_ENTITY_CONDITION]}}),
        id="blueprint_input_below_shorthand",
    ),
    pytest.param(
        _input_paths_instance({"my_actions": [{"delay": 1}, {"delay": "abc"}]}),
        id="blueprint_input_schema_error",
    ),
    pytest.param(
        _input_paths_instance({"my_branch": [{"delay": 1}, _INVALID_DEVICE_ACTION]}),
        id="blueprint_input_used_as_parallel_branch",
    ),
    pytest.param(
        {"use_blueprint": {"path": "input_paths.yaml", "input": {}}},
        id="blueprint_default",
    ),
    pytest.param(
        # The error is at the condition, the input is its entity_id
        _input_paths_instance({"my_entity": "abcdabcdabcdabcdabcdabcdabcdabcd"}),
        id="blueprint_error_above_input",
    ),
    pytest.param(
        _input_paths_instance({"my_entity": "not an entity"}),
        id="blueprint_input_used_in_two_places",
    ),
    pytest.param(
        # An entity ID in one place and an action in the other
        _input_paths_instance({"my_name": 5}),
        id="blueprint_input_with_two_different_errors",
    ),
    pytest.param(
        _input_paths_instance({"first": 5}),
        id="blueprint_scalar_input",
    ),
    pytest.param(
        _input_paths_instance({"first": 5, "second": 5}),
        id="blueprint_two_inputs_with_same_error",
    ),
    pytest.param(
        _input_paths_instance({"first": 5}, mode="bogus"),
        id="blueprint_instance_key_and_input_errors",
    ),
    pytest.param(
        # The default replaces the value of an input which is hidden
        {"use_blueprint": {"path": "hidden_input.yaml", "input": {"my_actions": []}}},
        id="blueprint_default_of_hidden_input",
    ),
]


@pytest.fixture
def input_paths_blueprint() -> Iterator[None]:
    """Add the input paths and hidden input blueprints."""
    with (
        patch_blueprint(
            "input_paths.yaml",
            _INPUT_PATHS_BLUEPRINT,
            automation_validation.AUTOMATION_BLUEPRINT_SCHEMA,
        ),
        patch_blueprint(
            "hidden_input.yaml",
            _HIDDEN_INPUT_BLUEPRINT,
            automation_validation.AUTOMATION_BLUEPRINT_SCHEMA,
        ),
    ):
        yield


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.parametrize(
    "updated_config",
    [
        *_INVALID_CONFIGS,
        *_INVALID_BLUEPRINT_CONFIGS,
        *_INVALID_BLUEPRINT_INPUT_CONFIGS,
        pytest.param(
            {"use_blueprint": {"path": "test_event_service.yaml", "input": {}}},
            id="blueprint_missing_input",
        ),
        pytest.param(
            {"use_blueprint": {"path": "not_found.yaml", "input": {}}},
            id="blueprint_not_found",
        ),
        pytest.param(
            {
                "trigger": {"trigger": "automation"},
                "use_blueprint": {
                    "path": "test_event_service.yaml",
                    "input": _BLUEPRINT_INPUT,
                },
            },
            id="blueprint_singular_instance_key_error",
        ),
        pytest.param(
            {
                "trigger": [],
                "triggers": [],
                "use_blueprint": {
                    "path": "test_event_service.yaml",
                    "input": _BLUEPRINT_INPUT,
                },
            },
            id="blueprint_singular_and_plural_trigger_keys",
        ),
    ],
)
@pytest.mark.usefixtures("setup_automation", "input_paths_blueprint")
async def test_update_automation_config_with_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    snapshot: SnapshotAssertion,
    updated_config: dict[str, Any],
) -> None:
    """Test updating automation config with errors."""
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("automation")) == []

    client = await hass_client()

    orig_data = [{"id": "sun"}, {"id": "moon"}]
    hass_config_store["automations.yaml"] = orig_data

    resp = await client.post(
        "/api/config/automation/config/moon",
        data=json.dumps(updated_config),
    )
    await hass.async_block_till_done()
    assert sorted(hass.states.async_entity_ids("automation")) == []

    assert resp.status == HTTPStatus.BAD_REQUEST
    result = await resp.json()
    assert result == snapshot
    assert_error_paths_resolve(updated_config, result["errors"])
    assert hass_config_store["automations.yaml"] == [{"id": "sun"}, {"id": "moon"}]
    # Assert the validation error is not logged
    assert result["message"].removeprefix("Message malformed: ") not in caplog.text


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.usefixtures("setup_automation")
async def test_update_automation_config_validator_unexpected_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test updating automation config with a validator raising an unexpected error."""
    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass,
        "test.trigger",
        Mock(
            spec=["async_validate_trigger_config"],
            async_validate_trigger_config=AsyncMock(side_effect=KeyError("subtype")),
        ),
    )
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})
    client = await hass_client()
    hass_config_store["automations.yaml"] = [{"id": "moon"}]

    resp = await client.post(
        "/api/config/automation/config/moon",
        data=json.dumps(
            {
                "triggers": [
                    {"trigger": "event", "event_type": "test_event"},
                    {"trigger": "test"},
                ],
                "actions": [],
            }
        ),
    )

    assert resp.status == HTTPStatus.BAD_REQUEST
    assert await resp.json() == {
        "message": (
            "Message malformed: Unexpected error during validation:"
            " KeyError('subtype') at 'triggers[1]'"
        ),
        "errors": [
            {
                "message": "Unexpected error during validation: KeyError('subtype')",
                "path": ["triggers", 1],
                "code": None,
                "translation_key": None,
                "translation_domain": None,
                "translation_placeholders": {},
            }
        ],
    }
    assert hass_config_store["automations.yaml"] == [{"id": "moon"}]
    # The config is validated again to collect all its errors
    assert [
        (record.name, record.getMessage(), record.exc_info[0])
        for record in caplog.records
        if record.exc_info
    ] == [
        (
            "homeassistant.helpers.script",
            "Unexpected error validating trigger: {'trigger': 'test'}",
            KeyError,
        )
    ]


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.parametrize(
    ("updated_config", "expected_path"),
    [
        pytest.param(
            _input_paths_instance({"my_actions": [{"service": 5}]}),
            ["use_blueprint", "input", "my_actions", 0, "service"],
            id="input_with_legacy_service_action",
        ),
        pytest.param(
            {
                "use_blueprint": {
                    "path": "test_event_service.yaml",
                    "input": _BLUEPRINT_INPUT | {"service_to_call": 5},
                },
            },
            ["use_blueprint", "input", "service_to_call"],
            id="input_at_legacy_service_key",
        ),
        pytest.param(
            {
                "trigger": [],
                "action": [{"service": "test.automation"}, {"service": 5}],
            },
            ["action", 1, "service"],
            id="singular_key_legacy_service",
        ),
        pytest.param(
            {
                "triggers": [],
                "actions": [{"if": [], "then": [{"delay": 1}, {"service": 5}]}],
            },
            ["actions", 0, "then", 1, "service"],
            id="nested_legacy_service",
        ),
    ],
)
@pytest.mark.usefixtures("setup_automation", "input_paths_blueprint")
async def test_update_automation_config_with_legacy_service_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    updated_config: dict[str, Any],
    expected_path: list[str | int],
) -> None:
    """Test an error at the legacy key service is reported at the key or its input."""
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()
    hass_config_store["automations.yaml"] = [{"id": "sun"}, {"id": "moon"}]

    resp = await client.post(
        "/api/config/automation/config/moon",
        data=json.dumps(updated_config),
    )
    await hass.async_block_till_done()

    assert resp.status == HTTPStatus.BAD_REQUEST
    result = await resp.json()
    assert [(error["path"], error["message"]) for error in result["errors"]] == [
        (expected_path, "Service 5 does not match format <domain>.<name>")
    ]


@pytest.mark.parametrize("config", _INVALID_CONFIGS)
def test_block_schema_errors_match_automation_schema(config: dict[str, Any]) -> None:
    """Test the schema of a block gives the errors the automation schema gives for it.

    The errors of a block are reported once because they are the same.
    """
    assert_block_schema_errors_match(
        automation_validation.PLATFORM_SCHEMA, _BLOCK_KINDS, config
    )


@pytest.mark.parametrize("config", _INVALID_BLUEPRINT_CONFIGS)
async def test_block_schema_errors_match_automation_schema_blueprint(
    hass: HomeAssistant, config: dict[str, Any]
) -> None:
    """Test the same for the config which is generated from a blueprint."""
    blueprint_inputs = await async_get_blueprints(hass).async_inputs_from_config(config)

    assert_block_schema_errors_match(
        automation_validation.PLATFORM_SCHEMA,
        _BLOCK_KINDS,
        blueprint_inputs.async_substitute(),
    )


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.parametrize(
    ("updated_config", "validation_error"),
    [
        (
            {
                "use_blueprint": {
                    "path": "test_event_service.yaml",
                    "input": {
                        "trigger_event": "test_event",
                        "service_to_call": "test.automation",
                        "a_number": 5,
                    },
                },
            },
            "No substitution found for input blah",
        ),
    ],
)
@pytest.mark.usefixtures("setup_automation")
async def test_update_automation_config_with_blueprint_substitution_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    updated_config: Any,
    validation_error: str,
) -> None:
    """Test updating automation config with errors."""
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("automation")) == []

    client = await hass_client()

    orig_data = [{"id": "sun"}, {"id": "moon"}]
    hass_config_store["automations.yaml"] = orig_data

    with patch(
        "homeassistant.components.blueprint.models.BlueprintInputs.async_substitute",
        side_effect=yaml_util.UndefinedSubstitution("blah"),
    ):
        resp = await client.post(
            "/api/config/automation/config/moon",
            data=json.dumps(updated_config),
        )
        await hass.async_block_till_done()
    assert sorted(hass.states.async_entity_ids("automation")) == []

    assert resp.status != HTTPStatus.OK
    result = await resp.json()
    assert result == {
        "message": f"Message malformed: {validation_error}",
        "errors": [
            {
                "message": validation_error,
                "path": [],
                "code": None,
                "translation_key": None,
                "translation_domain": None,
                "translation_placeholders": {},
            }
        ],
    }
    # Assert the validation error is not logged
    assert validation_error not in caplog.text


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.usefixtures("setup_automation")
async def test_update_automation_config_error_not_found_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test the error is kept if validating again does not give any error."""
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    hass_config_store["automations.yaml"] = [{"id": "sun"}, {"id": "moon"}]

    with patch(
        "homeassistant.components.automation.config._async_collect_errors",
        return_value=[],
    ):
        resp = await client.post(
            "/api/config/automation/config/moon",
            data=json.dumps({"trigger": {"trigger": "automation"}, "action": []}),
        )

    assert resp.status == HTTPStatus.BAD_REQUEST
    # The path is the one in the validated config, except for a renamed key
    assert await resp.json() == {
        "message": (
            "Message malformed: Integration 'automation' does not provide trigger support at 'trigger[0]'"
        ),
        "errors": [
            {
                "message": "Integration 'automation' does not provide trigger support",
                "path": ["trigger", 0],
                "code": None,
                "translation_key": None,
                "translation_domain": None,
                "translation_placeholders": {},
            }
        ],
    }


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.usefixtures("setup_automation")
async def test_validate_config_item_clears_traceback(hass: HomeAssistant) -> None:
    """Test the traceback of the first error is cleared when other errors are raised."""
    fail_fast_error = probatio.Invalid("fail fast")

    with (
        patch(
            "homeassistant.components.automation.config._async_validate_config_item",
            side_effect=fail_fast_error,
        ),
        pytest.raises(ValidationErrors) as exc_info,
    ):
        await automation_validation.async_validate_config_item(
            hass, "moon", {"triggers": [{"trigger": "state"}], "actions": []}
        )

    assert fail_fast_error not in [info.exception for info in exc_info.value.errors]
    assert fail_fast_error.__traceback__ is None


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.usefixtures("setup_automation")
async def test_update_remove_key_automation_config(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test updating automation config while removing a key."""
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("automation")) == []

    client = await hass_client()

    orig_data = [{"id": "sun", "key": "value"}, {"id": "moon", "key": "value"}]
    hass_config_store["automations.yaml"] = orig_data

    resp = await client.post(
        "/api/config/automation/config/moon",
        data=json.dumps({"triggers": [], "actions": [], "conditions": []}),
    )
    await hass.async_block_till_done()
    assert sorted(hass.states.async_entity_ids("automation")) == [
        "automation.automation_1",
    ]
    assert hass.states.get("automation.automation_1").state == STATE_ON

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    new_data = hass_config_store["automations.yaml"]
    assert list(new_data[1]) == ["id", "triggers", "conditions", "actions"]
    assert new_data[1] == {
        "id": "moon",
        "triggers": [],
        "conditions": [],
        "actions": [],
    }


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.usefixtures("setup_automation")
async def test_bad_formatted_automations(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test that we handle automations without ID."""
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("automation")) == []

    client = await hass_client()

    orig_data = [
        {
            # No ID
            "action": {"event": "hello"}
        },
        {"id": "moon"},
    ]
    hass_config_store["automations.yaml"] = orig_data

    resp = await client.post(
        "/api/config/automation/config/moon",
        data=json.dumps({"triggers": [], "actions": [], "conditions": []}),
    )
    await hass.async_block_till_done()
    assert sorted(hass.states.async_entity_ids("automation")) == [
        "automation.automation_1",
    ]
    assert hass.states.get("automation.automation_1").state == STATE_ON

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    # Verify ID added
    new_data = hass_config_store["automations.yaml"]
    assert "id" in new_data[0]
    assert new_data[1] == {
        "id": "moon",
        "triggers": [],
        "conditions": [],
        "actions": [],
    }


@pytest.mark.parametrize(
    "automation_config",
    [
        [
            {
                "id": "sun",
                "trigger": {"trigger": "event", "event_type": "test_event"},
                "action": {"service": "test.automation"},
            },
            {
                "id": "moon",
                "trigger": {"trigger": "event", "event_type": "test_event"},
                "action": {"service": "test.automation"},
            },
        ],
    ],
)
@pytest.mark.usefixtures("setup_automation")
async def test_delete_automation(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    hass_config_store: dict[str, Any],
) -> None:
    """Test deleting an automation."""

    assert len(entity_registry.entities) == 2

    with patch.object(config, "SECTIONS", [automation]):
        assert await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("automation")) == [
        "automation.automation_0",
        "automation.automation_1",
    ]

    client = await hass_client()

    orig_data = [{"id": "sun"}, {"id": "moon"}]
    hass_config_store["automations.yaml"] = orig_data

    resp = await client.delete("/api/config/automation/config/sun")
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids("automation")) == [
        "automation.automation_1",
    ]

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    assert hass_config_store["automations.yaml"] == [{"id": "moon"}]

    assert len(entity_registry.entities) == 1


@pytest.mark.parametrize(
    "automation_config",
    [
        [
            {
                "id": "sun",
                "trigger": {"trigger": "event", "event_type": "test_event"},
                "action": {"service": "test.automation"},
            },
            {
                "id": "moon",
                "trigger": {"trigger": "event", "event_type": "test_event"},
                "action": {"service": "test.automation"},
            },
        ],
    ],
)
@pytest.mark.usefixtures("setup_automation")
async def test_delete_waits_for_entity_removal(hass: HomeAssistant) -> None:
    """Test the delete hook waits until the entity is removed."""
    release = asyncio.Event()

    async def _will_remove(self: Entity) -> None:
        await release.wait()

    with patch.object(Entity, "async_internal_will_remove_from_hass", _will_remove):
        task = hass.async_create_task(
            async_get_config_editor(hass).post_write_hook(ACTION_DELETE, "sun")
        )
        await asyncio.sleep(0)
        assert not task.done()

        release.set()
        await task

    assert hass.states.get("automation.automation_0") is None


async def test_delete_without_integration(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the delete hook removes the entity when the integration is not set up."""
    entry = entity_registry.async_get_or_create("automation", "automation", "sun")

    await async_get_config_editor(hass).post_write_hook(ACTION_DELETE, "sun")

    assert entity_registry.async_get(entry.entity_id) is None


@pytest.mark.parametrize("automation_config", [{}])
@pytest.mark.usefixtures("setup_automation")
async def test_api_calls_require_admin(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
    hass_config_store: dict[str, Any],
) -> None:
    """Test cloud APIs endpoints do not work as a normal user."""
    with patch.object(config, "SECTIONS", [automation]):
        await async_setup_component(hass, DOMAIN, {})

    hass_config_store["automations.yaml"] = [{"id": "sun"}, {"id": "moon"}]

    client = await hass_client(hass_read_only_access_token)

    # Get
    resp = await client.get("/api/config/automation/config/moon")
    assert resp.status == HTTPStatus.UNAUTHORIZED

    # Update
    resp = await client.post(
        "/api/config/automation/config/moon",
        data=json.dumps({"trigger": [], "action": [], "condition": []}),
    )
    assert resp.status == HTTPStatus.UNAUTHORIZED

    # Delete
    resp = await client.delete("/api/config/automation/config/sun")
    assert resp.status == HTTPStatus.UNAUTHORIZED
