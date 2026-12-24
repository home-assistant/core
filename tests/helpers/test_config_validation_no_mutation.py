"""Test that validators do not change the value they are given.

A validator which changes a value returns a changed copy.

Every public validator of config_validation is also called with each of
_SAMPLES, see test_public_validator_keeps_samples.
"""

import ast
from collections.abc import Callable, Coroutine, Iterator
from contextlib import AbstractContextManager, nullcontext as does_not_raise, suppress
import copy
from datetime import timedelta
import inspect
from typing import Any, Literal, NamedTuple

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.automation import config as automation_config
from homeassistant.components.blueprint import schemas as blueprint_schemas
from homeassistant.components.script import config as script_config
from homeassistant.components.template import config as template_config
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    automation as automation_helper,
    condition,
    config_validation as cv,
    script,
    service,
    trigger,
)

type AsyncValidator = Callable[[HomeAssistant, Any], Coroutine[Any, Any, Any]]

_TRIGGER = {"trigger": "event", "event_type": "test_event"}
_LEGACY_TRIGGER = {"platform": "event", "event_type": "test_event"}
_CONDITION = {"condition": "state", "entity_id": "light.kitchen", "state": "on"}
_ACTION = {
    "action": "light.turn_on",
    "data": {"brightness": 1},
    "target": {"entity_id": ["light.kitchen"]},
}
_LEGACY_ACTION = {
    "service": "light.turn_on",
    "data": {"brightness": 1},
    "target": {"entity_id": ["light.kitchen"]},
}

# The blocks of actions an action can have, by how the action is nested
_NESTING: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "if/then": lambda action: {"if": [_CONDITION], "then": [action]},
    "if/then single": lambda action: {"if": [_CONDITION], "then": action},
    "if/else": lambda action: {
        "if": [_CONDITION],
        "then": [{"delay": 1}],
        "else": [action],
    },
    "choose/sequence": lambda action: {
        "choose": [{"conditions": [_CONDITION], "sequence": [action]}]
    },
    "choose/default": lambda action: {
        "choose": [{"conditions": [_CONDITION], "sequence": [{"delay": 1}]}],
        "default": [action],
    },
    "repeat/sequence": lambda action: {"repeat": {"count": 2, "sequence": [action]}},
    "parallel": lambda action: {"parallel": [action]},
    "parallel single": lambda action: {"parallel": action},
    "parallel/sequence": lambda action: {"parallel": [{"sequence": [action]}]},
    "sequence": lambda action: {"sequence": [action]},
    "all levels": lambda action: {
        "if": [_CONDITION],
        "then": [
            {
                "choose": [
                    {
                        "conditions": [_CONDITION],
                        "sequence": [
                            {
                                "repeat": {
                                    "count": 2,
                                    "sequence": [
                                        {"parallel": [{"sequence": [action]}]}
                                    ],
                                }
                            }
                        ],
                    }
                ]
            }
        ],
    },
}


def _nested(action: dict[str, Any]) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """Yield a list of actions with action in each of the nested blocks."""
    for name, nest in _NESTING.items():
        yield name, [nest(action)]


# Actions without a legacy service key, with legacy keys in triggers and conditions
_ACTIONS = [
    _ACTION,
    {"service_template": "light.turn_on", "data_template": {"brightness": "{{ 1 }}"}},
    {"delay": {"seconds": 1}},
    {"wait_template": "{{ true }}"},
    {"event": "test_event", "event_data": {"nested": {"value": "{{ 1 }}"}}},
    {"variables": {"nested": {"values": [1, "{{ 2 }}"]}}},
    {"stop": "done"},
    {"scene": "scene.kitchen"},
    {"set_conversation_response": "{{ 1 }}"},
    _CONDITION,
    {"and": [_CONDITION, {"or": [{"not": [_CONDITION]}]}]},
    {"condition": "{{ true }}"},
    {"wait_for_trigger": [_TRIGGER, _LEGACY_TRIGGER]},
    {"wait_for_trigger": _LEGACY_TRIGGER},
    {"if": "{{ true }}", "then": [{"delay": 1}]},
    {"repeat": {"sequence": [{"delay": 1}], "while": ["{{ true }}", _CONDITION]}},
]

_TRIGGERS = [
    _TRIGGER,
    _LEGACY_TRIGGER,
    {"triggers": [_TRIGGER, _LEGACY_TRIGGER]},
    {"triggers": _TRIGGER},
    {"trigger": "sun", "options": {"event": "sunset", "offset": "00:10:00"}},
    {"trigger": "sun", "event": "sunset"},
    {"trigger": "state", "entity_id": "light.kitchen", "variables": {"a": [1]}},
]

_CONDITIONS = [
    _CONDITION,
    "{{ true }}",
    {"and": [_CONDITION]},
    {"or": [{"not": [_CONDITION, "{{ true }}"]}]},
    {"condition": "and", "conditions": [{"or": [_CONDITION]}]},
    {"condition": "not", "conditions": _CONDITION},
    {"condition": "sun", "after": "sunset"},
    {"condition": "sun", "options": {"after": "sunset"}},
    {"condition": "numeric_state", "entity_id": "sensor.kitchen", "above": 1},
    {"condition": "state", "options": {"entity_id": "light.kitchen", "state": "on"}},
    {
        "or": [
            {
                "condition": "template",
                "enabled": "{{ true }}",
                "options": {"value_template": "{{ true }}"},
            }
        ]
    },
]

_AUTOMATION = {
    "id": "test",
    "alias": "Test",
    "triggers": [_TRIGGER, _LEGACY_TRIGGER],
    "conditions": [{"and": [_CONDITION]}],
    "actions": [_ACTION, {"if": [_CONDITION], "then": [_ACTION]}],
}
_AUTOMATION_LEGACY_ROOT = {
    "id": "test",
    "alias": "Test",
    "trigger": [_TRIGGER, _LEGACY_TRIGGER],
    "condition": [{"and": [_CONDITION]}],
    "action": [_ACTION, {"if": [_CONDITION], "then": [_ACTION]}],
}
_AUTOMATION_LEGACY_SERVICE = {
    "id": "test",
    "alias": "Test",
    "triggers": [_TRIGGER, _LEGACY_TRIGGER],
    "conditions": [{"and": [_CONDITION]}],
    "actions": [_LEGACY_ACTION, {"if": [_CONDITION], "then": [_LEGACY_ACTION]}],
}
_AUTOMATION_LEGACY = {
    "id": "test",
    "alias": "Test",
    "trigger": _LEGACY_TRIGGER,
    "condition": [{"and": [_CONDITION]}],
    "action": [_LEGACY_ACTION, {"if": [_CONDITION], "then": [_LEGACY_ACTION]}],
}

_AUTOMATION_BLUEPRINT = {
    "blueprint": {
        "name": "Test",
        "domain": "automation",
        "input": {"an_input": {"default": [1]}},
    },
    "triggers": [_TRIGGER],
    "conditions": [_CONDITION],
    "actions": [_LEGACY_ACTION],
}
_AUTOMATION_BLUEPRINT_LEGACY_ROOT = {
    "blueprint": {
        "name": "Test",
        "domain": "automation",
        "input": {"an_input": {"default": [1]}},
    },
    "trigger": [_TRIGGER],
    "condition": [_CONDITION],
    "action": [_LEGACY_ACTION],
}
_BLUEPRINT_INSTANCE = {
    "use_blueprint": {
        "path": "test_event_service.yaml",
        "input": {
            "trigger_event": "test_event",
            "service_to_call": "test.automation",
            "a_number": 5,
        },
    }
}

_SCRIPT = {
    "alias": "Test",
    "sequence": [_ACTION, {"if": [_CONDITION], "then": [_ACTION]}],
    "fields": {"a_field": {"selector": {"text": None}}},
    "variables": {"nested": {"values": [1, "{{ 2 }}"]}},
}
_SCRIPT_LEGACY_SERVICE = {
    "alias": "Test",
    "sequence": [_LEGACY_ACTION, {"if": [_CONDITION], "then": [_LEGACY_ACTION]}],
    "fields": {"a_field": {"selector": {"text": None}}},
    "variables": {"nested": {"values": [1, "{{ 2 }}"]}},
}

_TEMPLATE_SECTION = {
    "triggers": [_TRIGGER],
    "conditions": [_CONDITION],
    "actions": [_ACTION],
    "sensor": [{"name": "Test", "state": "{{ 1 }}"}],
}
_TEMPLATE_SECTION_LEGACY_ROOT = {
    "trigger": [_TRIGGER],
    "condition": [_CONDITION],
    "action": [_ACTION],
    "sensor": [{"name": "Test", "state": "{{ 1 }}"}],
}
_TEMPLATE_SECTION_LEGACY_SERVICE = {
    "triggers": [_TRIGGER],
    "conditions": [_CONDITION],
    "actions": [_LEGACY_ACTION],
    "sensor": [{"name": "Test", "state": "{{ 1 }}"}],
}

_SUN_OPTIONS_SCHEMA: dict[probatio.Marker, Any] = {
    probatio.Required("event"): str,
    probatio.Optional("offset"): str,
}


def _move_options_fields_to_top_level(config: dict[str, Any]) -> dict[str, Any]:
    """Move the options of a trigger to the top level."""
    return automation_helper.move_options_fields_to_top_level(
        config, cv.TRIGGER_BASE_SCHEMA
    )


def _move_top_level_schema_fields_to_options(config: dict[str, Any]) -> dict[str, Any]:
    """Move the fields of a sun trigger to options."""
    return automation_helper.move_top_level_schema_fields_to_options(
        config, _SUN_OPTIONS_SCHEMA
    )


def _collect_errors(
    kind: Literal["triggers", "conditions", "actions"],
) -> AsyncValidator:
    """Return a validator of a block which collects all errors."""

    async def validator(hass: HomeAssistant, block: Any) -> Any:
        return await script.async_validate_block_collect_errors(hass, kind, block)

    return validator


async def _automation_config_item(hass: HomeAssistant, config: Any) -> Any:
    """Validate the config of an automation, as the config API does."""
    return await automation_config.async_validate_config_item(hass, "test", config)


async def _script_config_item(hass: HomeAssistant, config: Any) -> Any:
    """Validate the config of a script, as the config API does."""
    return await script_config.async_validate_config_item(hass, "test", config)


async def _prepare_call(hass: HomeAssistant, config: Any) -> Any:
    """Prepare a service call from a config which is validated first."""
    return service.async_prepare_call_from_config(hass, config, validate_config=True)


def _containers(value: Any) -> list[dict[Any, Any] | list[Any]]:
    """Return the dicts and lists in value, value included."""
    if isinstance(value, dict):
        return [value, *(c for item in value.values() for c in _containers(item))]
    if isinstance(value, list):
        return [value, *(c for item in value for c in _containers(item))]
    return []


def _copy_containers(value: Any) -> Any:
    """Return a copy of the dicts and lists in value, with the same leaves.

    The output of a schema has templates, and a template is not equal to a
    deep copy of it.
    """
    if isinstance(value, dict):
        return {key: _copy_containers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy_containers(item) for item in value]
    return value


def _typed(value: Any) -> Any:
    """Return value with the type of each dict, list and leaf next to it.

    A value which is equal to another can have a different type, such as 1
    and 1.0 or True.
    """
    if isinstance(value, dict):
        return type(value), [(_typed(key), _typed(item)) for key, item in value.items()]
    if isinstance(value, list):
        return type(value), [_typed(item) for item in value]
    return type(value), value


@pytest.mark.parametrize(
    ("validator", "config", "expectation"),
    [
        pytest.param(
            cv.renamed("old", "new"),
            {"old": [1], "other": {"a": 1}},
            does_not_raise(),
            id="renamed, old key",
        ),
        pytest.param(
            cv.renamed("old", "new"),
            {"new": [1], "other": {"a": 1}},
            does_not_raise(),
            id="renamed, new key",
        ),
        pytest.param(
            cv.renamed("old", "new"),
            {"old": [1], "new": [2]},
            pytest.raises(probatio.Invalid),
            id="renamed, both keys",
        ),
        pytest.param(
            cv.renamed("old", "new"),
            [{"old": 1}],
            does_not_raise(),
            id="renamed, not a dict",
        ),
        pytest.param(
            cv.deprecated("old"),
            {"old": [1], "other": {"a": 1}},
            does_not_raise(),
            id="deprecated, old key",
        ),
        pytest.param(
            cv.deprecated("old"),
            {"other": {"a": 1}},
            does_not_raise(),
            id="deprecated, no key",
        ),
        pytest.param(
            cv.deprecated("old", default=3),
            {"other": {"a": 1}},
            does_not_raise(),
            id="deprecated with default, no key",
        ),
        pytest.param(
            cv.deprecated("old", raise_if_present=True),
            {"old": [1], "other": {"a": 1}},
            pytest.raises(probatio.Invalid),
            id="deprecated raising, old key",
        ),
        pytest.param(
            cv.deprecated("old", replacement_key="new"),
            {"old": [1], "other": {"a": 1}},
            does_not_raise(),
            id="deprecated with replacement, old key",
        ),
        pytest.param(
            cv.deprecated("old", replacement_key="new"),
            {"old": [1], "new": [2]},
            does_not_raise(),
            id="deprecated with replacement, both keys",
        ),
        pytest.param(
            cv.deprecated("old", replacement_key="new"),
            {"new": [1], "other": {"a": 1}},
            does_not_raise(),
            id="deprecated with replacement, new key",
        ),
        pytest.param(
            cv.deprecated("old", replacement_key="new"),
            {"other": {"a": 1}},
            does_not_raise(),
            id="deprecated with replacement, no key",
        ),
        pytest.param(
            cv.deprecated("old", replacement_key="new", default=3),
            {"other": {"a": 1}},
            does_not_raise(),
            id="deprecated with replacement and default, no key",
        ),
        pytest.param(
            cv.deprecated("old", replacement_key="new", raise_if_present=True),
            {"old": [1], "other": {"a": 1}},
            pytest.raises(probatio.Invalid),
            id="deprecated with replacement raising, old key",
        ),
        pytest.param(
            cv.removed("old"),
            {"old": [1], "other": {"a": 1}},
            pytest.raises(probatio.Invalid),
            id="removed, old key",
        ),
        pytest.param(
            cv.removed("old"),
            {"other": {"a": 1}},
            does_not_raise(),
            id="removed, no key",
        ),
        pytest.param(
            cv.removed("old", raise_if_present=False),
            {"old": [1], "other": {"a": 1}},
            does_not_raise(),
            id="removed not raising, old key",
        ),
        pytest.param(
            cv.removed("old", raise_if_present=False),
            {"other": {"a": 1}},
            does_not_raise(),
            id="removed not raising, no key",
        ),
        pytest.param(
            cv.SERVICE_SCHEMA, _ACTION, does_not_raise(), id="SERVICE_SCHEMA, action"
        ),
        pytest.param(
            cv.SERVICE_SCHEMA,
            _LEGACY_ACTION,
            does_not_raise(),
            id="SERVICE_SCHEMA, legacy service",
        ),
        pytest.param(
            cv.SERVICE_SCHEMA,
            {"service_template": "light.turn_on", "data_template": {"a": "{{ 1 }}"}},
            does_not_raise(),
            id="SERVICE_SCHEMA, legacy service_template",
        ),
        pytest.param(
            cv.SERVICE_SCHEMA,
            {"action": 5, "data": {"brightness": 1}},
            pytest.raises(probatio.Invalid),
            id="SERVICE_SCHEMA, invalid action",
        ),
        pytest.param(
            cv.SERVICE_SCHEMA,
            {"service": 5, "data": {"brightness": 1}},
            pytest.raises(probatio.Invalid),
            id="SERVICE_SCHEMA, invalid legacy service",
        ),
        pytest.param(
            cv.SERVICE_SCHEMA,
            {"service": "light.turn_on", "data": {"brightness": "{{ 1"}},
            pytest.raises(probatio.Invalid),
            id="SERVICE_SCHEMA, legacy service with invalid data",
        ),
        pytest.param(
            cv.SERVICE_SCHEMA,
            {"service": "light.turn_on", "action": "light.turn_off"},
            pytest.raises(probatio.Invalid),
            id="SERVICE_SCHEMA, both keys",
        ),
        pytest.param(
            cv.script_action, _ACTION, does_not_raise(), id="script_action, action"
        ),
        pytest.param(
            cv.script_action,
            _LEGACY_ACTION,
            does_not_raise(),
            id="script_action, legacy service",
        ),
        pytest.param(
            cv.script_action,
            {"service": 5},
            pytest.raises(probatio.Invalid),
            id="script_action, invalid legacy service",
        ),
        pytest.param(
            cv.script_action,
            {"unknown": {"a": 1}},
            pytest.raises(probatio.Invalid),
            id="script_action, unknown action",
        ),
        *(
            pytest.param(
                cv.script_action,
                action,
                does_not_raise(),
                id=f"script_action, {next(iter(action))}",
            )
            for action in _ACTIONS[1:]
        ),
        pytest.param(cv.SCRIPT_SCHEMA, _ACTIONS, does_not_raise(), id="SCRIPT_SCHEMA"),
        pytest.param(
            cv.SCRIPT_SCHEMA,
            _ACTION,
            does_not_raise(),
            id="SCRIPT_SCHEMA, single action",
        ),
        pytest.param(
            cv.SCRIPT_SCHEMA,
            _LEGACY_ACTION,
            does_not_raise(),
            id="SCRIPT_SCHEMA, single legacy service",
        ),
        pytest.param(
            cv.SCRIPT_SCHEMA,
            [*_ACTIONS, _LEGACY_ACTION],
            does_not_raise(),
            id="SCRIPT_SCHEMA, legacy service last",
        ),
        pytest.param(
            cv.SCRIPT_SCHEMA,
            [*_ACTIONS, {"unknown": 1}],
            pytest.raises(probatio.Invalid),
            id="SCRIPT_SCHEMA, invalid item",
        ),
        pytest.param(
            cv.SCRIPT_SCHEMA,
            [{"unknown": 1}, _ACTION],
            pytest.raises(probatio.Invalid),
            id="SCRIPT_SCHEMA, action after invalid item",
        ),
        pytest.param(
            cv.SCRIPT_SCHEMA,
            [{"unknown": 1}, _LEGACY_ACTION],
            pytest.raises(probatio.Invalid),
            id="SCRIPT_SCHEMA, legacy service after invalid item",
        ),
        pytest.param(
            cv.SCRIPT_SCHEMA,
            [_LEGACY_ACTION, {"unknown": 1}],
            pytest.raises(probatio.Invalid),
            id="SCRIPT_SCHEMA, legacy service before invalid item",
        ),
        *(
            pytest.param(
                cv.SCRIPT_SCHEMA,
                actions,
                does_not_raise(),
                id=f"SCRIPT_SCHEMA, action in {name}",
            )
            for name, actions in _nested(_ACTION)
        ),
        *(
            pytest.param(
                cv.SCRIPT_SCHEMA,
                actions,
                does_not_raise(),
                id=f"SCRIPT_SCHEMA, legacy service in {name}",
            )
            for name, actions in _nested(_LEGACY_ACTION)
        ),
        *(
            pytest.param(
                cv.SCRIPT_SCHEMA,
                actions,
                pytest.raises(probatio.Invalid),
                id=f"SCRIPT_SCHEMA, invalid legacy service in {name}",
            )
            for name, actions in _nested({"service": 5})
        ),
        *(
            pytest.param(
                cv.SCRIPT_SCHEMA,
                actions,
                pytest.raises(probatio.Invalid),
                id=f"SCRIPT_SCHEMA, invalid action in {name}",
            )
            for name, actions in _nested({"action": 5})
        ),
        pytest.param(
            cv.TRIGGER_SCHEMA, _TRIGGERS, does_not_raise(), id="TRIGGER_SCHEMA"
        ),
        pytest.param(
            cv.TRIGGER_SCHEMA,
            _TRIGGER,
            does_not_raise(),
            id="TRIGGER_SCHEMA, single trigger",
        ),
        pytest.param(
            cv.TRIGGER_SCHEMA,
            _LEGACY_TRIGGER,
            does_not_raise(),
            id="TRIGGER_SCHEMA, single legacy platform",
        ),
        pytest.param(
            cv.TRIGGER_SCHEMA,
            {"triggers": [_TRIGGER, _LEGACY_TRIGGER]},
            does_not_raise(),
            id="TRIGGER_SCHEMA, single sublist",
        ),
        pytest.param(
            cv.TRIGGER_SCHEMA,
            [{"event_type": "test_event"}, *_TRIGGERS],
            pytest.raises(probatio.Invalid),
            id="TRIGGER_SCHEMA, triggers after invalid item",
        ),
        pytest.param(
            cv.TRIGGER_SCHEMA,
            [{"triggers": [_TRIGGER, {"event_type": "test_event"}, _TRIGGER]}],
            pytest.raises(probatio.Invalid),
            id="TRIGGER_SCHEMA, invalid item in sublist",
        ),
        pytest.param(
            cv.TRIGGER_SCHEMA,
            [{"trigger": "event", "platform": "event", "event_type": "test_event"}],
            pytest.raises(probatio.Invalid),
            id="TRIGGER_SCHEMA, both keys",
        ),
        pytest.param(
            cv.CONDITIONS_SCHEMA, _CONDITIONS, does_not_raise(), id="CONDITIONS_SCHEMA"
        ),
        pytest.param(
            cv.CONDITIONS_SCHEMA,
            {"and": [_CONDITION]},
            does_not_raise(),
            id="CONDITIONS_SCHEMA, single condition",
        ),
        pytest.param(
            cv.CONDITIONS_SCHEMA,
            [{"condition": "state"}, *_CONDITIONS],
            pytest.raises(probatio.Invalid),
            id="CONDITIONS_SCHEMA, conditions after invalid item",
        ),
        pytest.param(
            cv.CONDITIONS_SCHEMA,
            [{"and": [{"or": [_CONDITION, {"condition": "state"}]}]}],
            pytest.raises(probatio.Invalid),
            id="CONDITIONS_SCHEMA, invalid item in shorthand",
        ),
        *(
            pytest.param(
                cv.CONDITION_SCHEMA,
                item,
                does_not_raise(),
                id=f"CONDITION_SCHEMA, {index}",
            )
            for index, item in enumerate(_CONDITIONS)
        ),
        pytest.param(
            cv.CONDITION_SCHEMA,
            {"and": [_CONDITION], "condition": "and"},
            pytest.raises(probatio.Invalid),
            id="CONDITION_SCHEMA, shorthand and condition key",
        ),
        pytest.param(
            cv.CONDITION_ACTION_SCHEMA,
            {"condition": "{{ true }}"},
            does_not_raise(),
            id="CONDITION_ACTION_SCHEMA, template shorthand",
        ),
        pytest.param(
            cv.template_complex,
            {"a": "{{ 1 }}", "b": ["{{ 2 }}", {"c": "{{ 3 }}"}]},
            does_not_raise(),
            id="template_complex",
        ),
        pytest.param(
            cv.template_complex,
            {"a": "{{ 1 }}", "b": ["{{ 2 }}", {"c": "{{ 3"}]},
            pytest.raises(probatio.Invalid),
            id="template_complex, invalid template",
        ),
        pytest.param(
            cv.SCRIPT_VARIABLES_SCHEMA,
            {"a": {"b": ["{{ 1 }}", {"c": 2}]}},
            does_not_raise(),
            id="SCRIPT_VARIABLES_SCHEMA",
        ),
        pytest.param(
            cv.SCRIPT_VARIABLES_SCHEMA,
            {"a": {"b": ["{{ 1", {"c": 2}]}},
            pytest.raises(probatio.Invalid),
            id="SCRIPT_VARIABLES_SCHEMA, invalid template",
        ),
        pytest.param(
            automation_config.PLATFORM_SCHEMA,
            _AUTOMATION,
            does_not_raise(),
            id="automation",
        ),
        pytest.param(
            automation_config.PLATFORM_SCHEMA,
            _AUTOMATION_LEGACY_ROOT,
            does_not_raise(),
            id="automation, legacy root keys",
        ),
        pytest.param(
            automation_config.PLATFORM_SCHEMA,
            _AUTOMATION_LEGACY_SERVICE,
            does_not_raise(),
            id="automation, legacy service",
        ),
        pytest.param(
            automation_config.PLATFORM_SCHEMA,
            _AUTOMATION_LEGACY,
            does_not_raise(),
            id="automation, legacy root keys and service",
        ),
        pytest.param(
            automation_config.PLATFORM_SCHEMA,
            _AUTOMATION | {"mode": "unknown"},
            pytest.raises(probatio.Invalid),
            id="automation, invalid",
        ),
        pytest.param(
            automation_config.PLATFORM_SCHEMA,
            _AUTOMATION_LEGACY_ROOT | {"mode": "unknown"},
            pytest.raises(probatio.Invalid),
            id="automation, invalid with legacy root keys",
        ),
        pytest.param(
            automation_config.PLATFORM_SCHEMA,
            _AUTOMATION_LEGACY_SERVICE | {"mode": "unknown"},
            pytest.raises(probatio.Invalid),
            id="automation, invalid with legacy service",
        ),
        pytest.param(
            automation_config.PLATFORM_SCHEMA,
            _AUTOMATION | {"trigger": [_TRIGGER]},
            pytest.raises(probatio.Invalid),
            id="automation, both trigger keys",
        ),
        pytest.param(
            automation_config.AUTOMATION_BLUEPRINT_SCHEMA,
            _AUTOMATION_BLUEPRINT,
            does_not_raise(),
            id="automation blueprint",
        ),
        pytest.param(
            automation_config.AUTOMATION_BLUEPRINT_SCHEMA,
            _AUTOMATION_BLUEPRINT_LEGACY_ROOT,
            does_not_raise(),
            id="automation blueprint, legacy root keys",
        ),
        pytest.param(
            automation_config.AUTOMATION_BLUEPRINT_SCHEMA,
            _AUTOMATION_BLUEPRINT_LEGACY_ROOT | {"blueprint": {"name": "Test"}},
            pytest.raises(probatio.Invalid),
            id="automation blueprint, invalid with legacy root keys",
        ),
        pytest.param(
            blueprint_schemas.BLUEPRINT_SCHEMA,
            {
                "blueprint": {
                    "name": "Test",
                    "domain": "script",
                    "input": {"an_input": {"default": [1]}},
                },
                "sequence": [_LEGACY_ACTION],
            },
            does_not_raise(),
            id="blueprint",
        ),
        pytest.param(
            blueprint_schemas.BLUEPRINT_INSTANCE_FIELDS,
            _BLUEPRINT_INSTANCE,
            does_not_raise(),
            id="blueprint instance",
        ),
        pytest.param(
            script_config.SCRIPT_ENTITY_SCHEMA, _SCRIPT, does_not_raise(), id="script"
        ),
        pytest.param(
            script_config.SCRIPT_ENTITY_SCHEMA,
            _SCRIPT_LEGACY_SERVICE,
            does_not_raise(),
            id="script, legacy service",
        ),
        pytest.param(
            script_config.SCRIPT_ENTITY_SCHEMA,
            {"sequence": _LEGACY_ACTION},
            does_not_raise(),
            id="script, single legacy service",
        ),
        pytest.param(
            script_config.SCRIPT_ENTITY_SCHEMA,
            _SCRIPT | {"mode": "unknown"},
            pytest.raises(probatio.Invalid),
            id="script, invalid",
        ),
        pytest.param(
            script_config.SCRIPT_ENTITY_SCHEMA,
            _SCRIPT_LEGACY_SERVICE | {"mode": "unknown"},
            pytest.raises(probatio.Invalid),
            id="script, invalid with legacy service",
        ),
        pytest.param(
            template_config.CONFIG_SECTION_SCHEMA,
            _TEMPLATE_SECTION,
            does_not_raise(),
            id="template section",
        ),
        pytest.param(
            template_config.CONFIG_SECTION_SCHEMA,
            _TEMPLATE_SECTION_LEGACY_ROOT,
            does_not_raise(),
            id="template section, legacy root keys",
        ),
        pytest.param(
            template_config.CONFIG_SECTION_SCHEMA,
            _TEMPLATE_SECTION_LEGACY_SERVICE,
            does_not_raise(),
            id="template section, legacy service",
        ),
        pytest.param(
            template_config.CONFIG_SECTION_SCHEMA,
            _TEMPLATE_SECTION_LEGACY_ROOT | {"unknown": 1},
            pytest.raises(probatio.Invalid),
            id="template section, invalid with legacy root keys",
        ),
        pytest.param(
            _move_options_fields_to_top_level,
            {"platform": "sun", "options": {"event": "sunset", "nested": {"a": 1}}},
            does_not_raise(),
            id="move_options_fields_to_top_level",
        ),
        pytest.param(
            _move_options_fields_to_top_level,
            {"platform": "sun", "event": "sunset", "nested": {"a": 1}},
            does_not_raise(),
            id="move_options_fields_to_top_level, no options",
        ),
        pytest.param(
            _move_options_fields_to_top_level,
            {"platform": "sun", "options": {"event": "sunset"}, "nested": {"a": 1}},
            does_not_raise(),
            id="move_options_fields_to_top_level, extra key",
        ),
        pytest.param(
            _move_top_level_schema_fields_to_options,
            {"platform": "sun", "event": "sunset", "nested": {"a": 1}},
            does_not_raise(),
            id="move_top_level_schema_fields_to_options",
        ),
        pytest.param(
            _move_top_level_schema_fields_to_options,
            {"platform": "sun", "event": "sunset", "options": {"offset": "1"}},
            does_not_raise(),
            id="move_top_level_schema_fields_to_options, options",
        ),
    ],
)
@pytest.mark.usefixtures("hass")
async def test_validator_keeps_input(
    validator: Callable[[Any], Any],
    config: Any,
    expectation: AbstractContextManager[Any],
) -> None:
    """Test a validator does not change its input, also when it raises."""
    value = copy.deepcopy(config)
    containers = _containers(value)

    with expectation:
        validator(value)

    assert _typed(value) == _typed(config)
    # The dicts and lists in the value are also not replaced
    assert [id(item) for item in _containers(value)] == [
        id(item) for item in containers
    ]


@pytest.mark.parametrize(
    ("validator", "config", "expectation"),
    [
        pytest.param(
            trigger.async_validate_trigger_config,
            [
                {"platform": "event", "event_type": "test_event"},
                {"platform": "sun", "event": "sunset"},
                {"platform": "sun", "options": {"event": "sunset"}},
                {"platform": "state", "entity_id": "light.kitchen"},
            ],
            does_not_raise(),
            id="triggers",
        ),
        pytest.param(
            trigger.async_validate_trigger_config,
            [
                {"platform": "sun", "event": "sunset"},
                {"platform": "sun", "event": "unknown"},
                {"platform": "sun", "event": "sunset"},
            ],
            pytest.raises(probatio.Invalid),
            id="triggers, invalid item",
        ),
        pytest.param(
            trigger.async_validate_trigger_config,
            [{"platform": "unknown"}, {"platform": "sun", "event": "sunset"}],
            pytest.raises(probatio.Invalid),
            id="triggers, unknown platform",
        ),
        pytest.param(
            condition.async_validate_conditions_config,
            [
                _CONDITION,
                {"condition": "numeric_state", "entity_id": "sensor.a", "above": 1},
                {"condition": "sun", "after": "sunset"},
                {"condition": "sun", "options": {"after": "sunset"}},
                {"condition": "template", "value_template": "{{ true }}"},
            ],
            does_not_raise(),
            id="conditions",
        ),
        pytest.param(
            condition.async_validate_conditions_config,
            [_CONDITION, {"condition": "unknown"}],
            pytest.raises(HomeAssistantError),
            id="conditions, unknown condition",
        ),
        *(
            pytest.param(
                condition.async_validate_conditions_config,
                [{"condition": key, "conditions": [_CONDITION]}],
                does_not_raise(),
                id=f"conditions, {key}",
            )
            for key in ("and", "or", "not")
        ),
        pytest.param(
            condition.async_validate_conditions_config,
            [
                {
                    "condition": "and",
                    "conditions": [
                        {
                            "condition": "or",
                            "conditions": [
                                {"condition": "not", "conditions": [_CONDITION]}
                            ],
                        }
                    ],
                }
            ],
            does_not_raise(),
            id="conditions, nested and, or and not",
        ),
        pytest.param(
            condition.async_validate_conditions_config,
            [
                {
                    "condition": "and",
                    "conditions": [
                        {"condition": "or", "conditions": [_CONDITION]},
                        {"condition": "unknown"},
                    ],
                }
            ],
            pytest.raises(HomeAssistantError),
            id="conditions, invalid item after or",
        ),
        pytest.param(
            condition.async_validate_conditions_config,
            [{"condition": "and", "conditions": [{"condition": "unknown"}]}],
            pytest.raises(HomeAssistantError),
            id="conditions, invalid item in and",
        ),
        pytest.param(
            condition.async_validate_condition_config,
            _CONDITION,
            does_not_raise(),
            id="condition",
        ),
        pytest.param(
            condition.async_validate_condition_config,
            {"condition": "and", "conditions": [_CONDITION]},
            does_not_raise(),
            id="condition, and",
        ),
        pytest.param(
            script.async_validate_actions_config,
            [
                _ACTION,
                _LEGACY_ACTION,
                {"delay": {"seconds": 1}},
                {"event": "test_event", "event_data": {"nested": {"a": 1}}},
                {"variables": {"nested": {"values": [1, 2]}}},
                _CONDITION,
            ],
            does_not_raise(),
            id="actions",
        ),
        pytest.param(
            script.async_validate_actions_config,
            [{"condition": "and", "conditions": [_CONDITION]}],
            does_not_raise(),
            id="actions, and condition",
        ),
        pytest.param(
            script.async_validate_actions_config,
            [{"wait_for_trigger": [{"platform": "sun", "event": "sunset"}]}],
            does_not_raise(),
            id="actions, wait_for_trigger",
        ),
        pytest.param(
            script.async_validate_actions_config,
            [
                {
                    "repeat": {
                        "sequence": [_ACTION],
                        "while": [_CONDITION],
                        "until": [_CONDITION],
                    }
                }
            ],
            does_not_raise(),
            id="actions, repeat conditions",
        ),
        pytest.param(
            script.async_validate_actions_config,
            [{"if": [{"condition": "unknown"}], "then": [_ACTION]}, _ACTION],
            pytest.raises(HomeAssistantError),
            id="actions, invalid condition in if",
        ),
        pytest.param(
            script.async_validate_actions_config,
            [{"if": [_CONDITION], "then": [{"condition": "unknown"}]}],
            pytest.raises(HomeAssistantError),
            id="actions, invalid action after if",
        ),
        *(
            pytest.param(
                script.async_validate_actions_config,
                actions,
                does_not_raise(),
                id=f"actions, action in {name}",
            )
            for name, actions in _nested(_ACTION)
            if name not in ("if/then single", "parallel", "parallel single")
        ),
        pytest.param(
            script.async_validate_action_config,
            _ACTION,
            does_not_raise(),
            id="action",
        ),
        pytest.param(
            script.async_validate_action_config,
            {"if": [_CONDITION], "then": [_ACTION]},
            does_not_raise(),
            id="action, if/then",
        ),
        pytest.param(
            _collect_errors("triggers"),
            _TRIGGERS,
            does_not_raise(),
            id="collect errors, triggers",
        ),
        pytest.param(
            _collect_errors("triggers"),
            _LEGACY_TRIGGER,
            does_not_raise(),
            id="collect errors, single legacy platform",
        ),
        pytest.param(
            _collect_errors("triggers"),
            [{"event_type": "test_event"}, *_TRIGGERS, {"platform": "unknown"}],
            pytest.raises(HomeAssistantError),
            id="collect errors, invalid triggers",
        ),
        pytest.param(
            _collect_errors("conditions"),
            _CONDITIONS,
            does_not_raise(),
            id="collect errors, conditions",
        ),
        pytest.param(
            _collect_errors("conditions"),
            {"and": [_CONDITION]},
            does_not_raise(),
            id="collect errors, single condition",
        ),
        pytest.param(
            _collect_errors("conditions"),
            [{"condition": "state"}, *_CONDITIONS, {"and": [{"condition": "unknown"}]}],
            pytest.raises(HomeAssistantError),
            id="collect errors, invalid conditions",
        ),
        pytest.param(
            _collect_errors("actions"),
            _ACTIONS,
            does_not_raise(),
            id="collect errors, actions",
        ),
        pytest.param(
            _collect_errors("actions"),
            _ACTION,
            does_not_raise(),
            id="collect errors, single action",
        ),
        pytest.param(
            _collect_errors("actions"),
            _LEGACY_ACTION,
            does_not_raise(),
            id="collect errors, single legacy service",
        ),
        pytest.param(
            _collect_errors("actions"),
            [{"unknown": 1}, *_ACTIONS, {"condition": "unknown"}],
            pytest.raises(HomeAssistantError),
            id="collect errors, invalid actions",
        ),
        pytest.param(
            _collect_errors("actions"),
            [{"unknown": 1}, _LEGACY_ACTION],
            pytest.raises(HomeAssistantError),
            id="collect errors, legacy service after invalid item",
        ),
        pytest.param(
            _collect_errors("actions"),
            [_LEGACY_ACTION, {"condition": "unknown"}],
            pytest.raises(HomeAssistantError),
            id="collect errors, legacy service before invalid condition",
        ),
        *(
            pytest.param(
                _collect_errors("actions"),
                actions,
                does_not_raise(),
                id=f"collect errors, action in {name}",
            )
            for name, actions in _nested(_ACTION)
        ),
        *(
            pytest.param(
                _collect_errors("actions"),
                actions,
                does_not_raise(),
                id=f"collect errors, legacy service in {name}",
            )
            for name, actions in _nested(_LEGACY_ACTION)
        ),
        *(
            pytest.param(
                _collect_errors("actions"),
                actions,
                pytest.raises(HomeAssistantError),
                id=f"collect errors, invalid legacy service in {name}",
            )
            for name, actions in _nested({"service": 5})
        ),
        pytest.param(
            _automation_config_item,
            _AUTOMATION,
            does_not_raise(),
            id="automation config item",
        ),
        pytest.param(
            _automation_config_item,
            _AUTOMATION_LEGACY_ROOT,
            does_not_raise(),
            id="automation config item, legacy root keys",
        ),
        pytest.param(
            _automation_config_item,
            _AUTOMATION_LEGACY_SERVICE,
            does_not_raise(),
            id="automation config item, legacy service",
        ),
        pytest.param(
            _automation_config_item,
            _AUTOMATION_LEGACY,
            does_not_raise(),
            id="automation config item, legacy root keys and service",
        ),
        pytest.param(
            _automation_config_item,
            _AUTOMATION | {"actions": [_ACTION, {"delay": "unknown"}]},
            pytest.raises(HomeAssistantError),
            id="automation config item, invalid",
        ),
        pytest.param(
            _automation_config_item,
            _AUTOMATION_LEGACY_ROOT | {"action": [_ACTION, {"delay": "unknown"}]},
            pytest.raises(HomeAssistantError),
            id="automation config item, invalid with legacy root keys",
        ),
        pytest.param(
            _automation_config_item,
            _AUTOMATION | {"actions": [{"delay": "unknown"}, _LEGACY_ACTION]},
            pytest.raises(HomeAssistantError),
            id="automation config item, legacy service after invalid item",
        ),
        pytest.param(
            _automation_config_item,
            _AUTOMATION | {"conditions": [{"condition": "unknown"}]},
            pytest.raises(HomeAssistantError),
            id="automation config item, unknown condition",
        ),
        pytest.param(
            _automation_config_item,
            _AUTOMATION_LEGACY_ROOT | {"condition": [{"condition": "unknown"}]},
            pytest.raises(HomeAssistantError),
            id="automation config item, unknown condition with legacy root keys",
        ),
        pytest.param(
            _automation_config_item,
            _AUTOMATION | {"trigger": [_TRIGGER]},
            pytest.raises(HomeAssistantError),
            id="automation config item, both trigger keys",
        ),
        pytest.param(
            _automation_config_item,
            _BLUEPRINT_INSTANCE,
            does_not_raise(),
            id="automation config item, blueprint",
        ),
        pytest.param(
            _script_config_item,
            _SCRIPT,
            does_not_raise(),
            id="script config item",
        ),
        pytest.param(
            _script_config_item,
            _SCRIPT_LEGACY_SERVICE,
            does_not_raise(),
            id="script config item, legacy service",
        ),
        pytest.param(
            _script_config_item,
            {"sequence": _LEGACY_ACTION},
            does_not_raise(),
            id="script config item, single legacy service",
        ),
        pytest.param(
            _script_config_item,
            _SCRIPT | {"sequence": [_ACTION, {"delay": "unknown"}]},
            pytest.raises(HomeAssistantError),
            id="script config item, invalid",
        ),
        pytest.param(
            _script_config_item,
            _SCRIPT | {"sequence": [{"delay": "unknown"}, _LEGACY_ACTION]},
            pytest.raises(HomeAssistantError),
            id="script config item, legacy service after invalid item",
        ),
        pytest.param(
            _script_config_item,
            _SCRIPT | {"sequence": [_LEGACY_ACTION, {"condition": "unknown"}]},
            pytest.raises(HomeAssistantError),
            id="script config item, legacy service before unknown condition",
        ),
        pytest.param(_prepare_call, _ACTION, does_not_raise(), id="prepare call"),
        pytest.param(
            _prepare_call,
            _LEGACY_ACTION,
            does_not_raise(),
            id="prepare call, legacy service",
        ),
    ],
)
async def test_async_validator_keeps_input(
    hass: HomeAssistant,
    validator: AsyncValidator,
    config: Any,
    expectation: AbstractContextManager[Any],
) -> None:
    """Test a validator does not change its input, also when it raises."""
    value = copy.deepcopy(config)
    containers = _containers(value)

    with expectation:
        await validator(hass, value)

    assert _typed(value) == _typed(config)
    # The dicts and lists in the value are also not replaced
    assert [id(item) for item in _containers(value)] == [
        id(item) for item in containers
    ]


@pytest.mark.parametrize(
    ("schema", "validator", "config"),
    [
        pytest.param(
            cv.TRIGGER_SCHEMA,
            trigger.async_validate_trigger_config,
            _TRIGGERS,
            id="triggers",
        ),
        pytest.param(
            cv.CONDITIONS_SCHEMA,
            condition.async_validate_conditions_config,
            [
                _CONDITION,
                "{{ true }}",
                {"condition": "sun", "after": "sunset"},
                {"condition": "sun", "options": {"after": "sunset"}},
            ],
            id="conditions",
        ),
        pytest.param(
            cv.CONDITIONS_SCHEMA,
            condition.async_validate_conditions_config,
            _CONDITIONS,
            id="conditions, and, or and not",
        ),
        pytest.param(
            cv.SCRIPT_SCHEMA,
            script.async_validate_actions_config,
            [
                _ACTION,
                {"delay": {"seconds": 1}},
                {"event": "test_event", "event_data": {"nested": {"a": 1}}},
                {"variables": {"nested": {"values": [1, 2]}}},
                _CONDITION,
            ],
            id="actions",
        ),
        pytest.param(
            cv.SCRIPT_SCHEMA,
            script.async_validate_actions_config,
            [{"and": [_CONDITION]}],
            id="actions, and condition",
        ),
        pytest.param(
            cv.SCRIPT_SCHEMA,
            script.async_validate_actions_config,
            [{"wait_for_trigger": [_TRIGGER, {"trigger": "sun", "event": "sunset"}]}],
            id="actions, wait_for_trigger",
        ),
        *(
            pytest.param(
                cv.SCRIPT_SCHEMA,
                script.async_validate_actions_config,
                actions,
                id=f"actions, action in {name}",
            )
            for name, actions in _nested(_ACTION)
        ),
    ],
)
async def test_async_validator_keeps_schema_output(
    hass: HomeAssistant,
    schema: Callable[[Any], Any],
    validator: AsyncValidator,
    config: Any,
) -> None:
    """Test a validator does not change the output of the schema it is given."""
    value = schema(copy.deepcopy(config))
    before = _copy_containers(value)
    containers = _containers(value)

    await validator(hass, value)

    assert _typed(value) == _typed(before)
    # The dicts and lists in the value are also not replaced
    assert [id(item) for item in _containers(value)] == [
        id(item) for item in containers
    ]


async def test_template_entry_setup_keeps_options(hass: HomeAssistant) -> None:
    """Test setting up a template entry does not change its stored options."""
    options = {
        "name": "Test",
        "template_type": "button",
        "press": [_LEGACY_ACTION, {"if": [_CONDITION], "then": [_LEGACY_ACTION]}],
    }
    entry = MockConfigEntry(
        domain="template", options=copy.deepcopy(options), title="Test"
    )
    entry.add_to_hass(hass)
    containers = _containers(entry.options["press"])

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert _typed(entry.as_dict()["options"]) == _typed(options)
    # The dicts and lists in the options are also not replaced
    assert [id(item) for item in _containers(entry.options["press"])] == [
        id(item) for item in containers
    ]


# The values each public validator of config_validation is called with
_SAMPLES: dict[str, Any] = {
    "action": _ACTION,
    "legacy action": _LEGACY_ACTION,
    "actions": _ACTIONS,
    "legacy actions": [_LEGACY_ACTION, {"if": [_CONDITION], "then": [_LEGACY_ACTION]}],
    "event action": {"event": "test_event", "event_data": {"nested": {"a": [1]}}},
    "device action": {"device_id": "abc", "domain": "light", "type": "turn_on"},
    "device action base": {"device_id": "abc", "domain": "light"},
    "trigger": _TRIGGER,
    "legacy trigger": _LEGACY_TRIGGER,
    "triggers": _TRIGGERS,
    "trigger base": {"platform": "event", "variables": {"a": [1]}},
    "condition": _CONDITION,
    "conditions": _CONDITIONS,
    "and condition": {"condition": "and", "conditions": [_CONDITION]},
    "or condition": {"condition": "or", "conditions": [_CONDITION]},
    "not condition": {"condition": "not", "conditions": [_CONDITION]},
    "and shorthand": {"and": [_CONDITION]},
    "or shorthand": {"or": [_CONDITION]},
    "not shorthand": {"not": [_CONDITION]},
    "condition shorthand": {"condition": [_CONDITION]},
    "numeric state condition": {
        "condition": "numeric_state",
        "entity_id": ["sensor.kitchen"],
        "above": 1,
    },
    "template condition": {"condition": "template", "value_template": "{{ true }}"},
    "template condition action": {"condition": "{{ true }}"},
    "time condition": {"condition": "time", "after": "10:00", "weekday": ["mon"]},
    "trigger condition": {"condition": "trigger", "id": ["a"]},
    "device condition": {"condition": "device", "device_id": "abc", "domain": "light"},
    "automation": _AUTOMATION,
    "legacy automation": _AUTOMATION_LEGACY,
    "legacy script": _SCRIPT_LEGACY_SERVICE,
    "platform": {"platform": "test", "scan_interval": 5, "entity_namespace": "a"},
    "integration config": {"test": {"host": "a", "ports": [1]}},
    "target": {"entity_id": ["light.kitchen"], "area_id": ["kitchen"]},
    "target with exclude": {
        "entity_id": ["light.kitchen"],
        "exclude": {"entity_id": ["light.oven"]},
    },
    "time period": {"days": 1, "hours": "2"},
    "nested": {"a": {"b": [1, {"c": "{{ 2 }}"}]}},
    "empty dict": {},
    "empty list": [],
    "strings": ["a", "b"],
    "entity ids": ["light.kitchen", "light.oven"],
    "one entity id": ["light.kitchen"],
    "weekdays": ["mon", "tue"],
    "gps": [1.0, 2.0],
    "none": None,
    "int": 1,
    "float": 0.5,
    "string": "a",
    "entity id": "light.kitchen",
    "template": "{{ 1 }}",
    "whitespace": " ",
    "sun event": "sunset",
    "icon": "mdi:home",
    "color": "#aabbcc",
    "time": "10:00:00",
    "date": "2026-01-01",
    "datetime": "2026-01-01 10:00:00",
    "timedelta": timedelta(minutes=1),
    "time zone": "UTC",
    "temperature unit": "C",
    "enum member": "running",
    "url": "http://example.com",
    "url with path": "homeassistant://config/test",
    "x10 address": "a1",
    "uuid": "0123456789abcdef0123456789abcdef",
    "uuid4": "0123456789ab4def8123456789abcdef",
    "currency": "EUR",
    "historic currency": "DEM",
    "country": "SE",
    "language": "en",
    "file": __file__,
    "directory": "/",
}

# The public callables of config_validation which do not validate a value
_NOT_VALIDATORS: dict[str, str] = {
    "MustValidateInExecutor": "exception",
    "UrlProtocolSchema": "enum",
    "async_validate": "calls the validator it is given",
    "custom_serializer": "serializes a schema",
    "is_entity_service_schema": "checks a schema",
    "not_async_friendly": "decorator",
}

# Validators made by the public callables of config_validation which make validators
_FACTORY_VALIDATORS: dict[str, dict[str, Callable[[Any], Any]]] = {
    "config_entry_only_config_schema": {
        "config_entry_only_config_schema()": cv.config_entry_only_config_schema("test")
    },
    "deprecated": {
        "deprecated()": cv.deprecated("service"),
        "deprecated(replacement_key)": cv.deprecated(
            "service", replacement_key="action"
        ),
    },
    "empty_config_schema": {"empty_config_schema()": cv.empty_config_schema("test")},
    "entities_domain": {"entities_domain()": cv.entities_domain("light")},
    "entity_domain": {"entity_domain()": cv.entity_domain("light")},
    "enum": {"enum()": cv.enum(CoreState)},
    "has_at_least_one_key": {
        "has_at_least_one_key()": cv.has_at_least_one_key("action", "service")
    },
    "has_at_most_one_key": {
        "has_at_most_one_key()": cv.has_at_most_one_key("action", "service")
    },
    "key_dependency": {"key_dependency()": cv.key_dependency("target", "action")},
    "key_value_schemas": {
        "key_value_schemas()": cv.key_value_schemas(
            "condition", {"state": cv.STATE_CONDITION_SCHEMA}
        )
    },
    "make_entity_service_schema": {
        "make_entity_service_schema()": cv.make_entity_service_schema({})
    },
    "matches_regex": {"matches_regex()": cv.matches_regex("^light")},
    "multi_select": {"multi_select()": cv.multi_select(["a", "b", "c"])},
    "platform_only_config_schema": {
        "platform_only_config_schema()": cv.platform_only_config_schema("test")
    },
    "removed": {
        "removed()": cv.removed("service"),
        "removed(raise_if_present=False)": cv.removed(
            "service", raise_if_present=False
        ),
    },
    "renamed": {"renamed()": cv.renamed("service", "action")},
    "schema_with_slug_keys": {
        "schema_with_slug_keys()": cv.schema_with_slug_keys(cv.match_all)
    },
}

# Validators which take no list or dict, so there is nothing they could change
_SCALAR_ONLY = frozenset(
    {
        "boolean",
        "byte",
        "color_hex",
        "configuration_url",
        "country",
        "currency",
        "date",
        "datetime",
        "domain_key",
        "dynamic_template",
        "dynamic_template_condition",
        "entity_id",
        "entity_id_or_uuid",
        "enum()",
        "fake_uuid4_hex",
        "historic_currency",
        "icon",
        "is_regex",
        "isdevice",
        "isdir",
        "isfile",
        "language",
        "latitude",
        "longitude",
        "matches_regex()",
        "NUMERIC_STATE_THRESHOLD_SCHEMA",
        "path",
        "port",
        "positive_float",
        "positive_int",
        "positive_timedelta",
        "SCRIPT_CONVERSATION_RESPONSE_SCHEMA",
        "service",
        "slug",
        "small_float",
        "socket_timeout",
        "strict_entity_id",
        "string",
        "string_with_no_html",
        "sun_event",
        "temperature_unit",
        "template",
        "time",
        "time_period_seconds",
        "time_period_str",
        "time_zone",
        "underscore_slug",
        "url",
        "url_no_path",
        "uuid4_hex",
        "whitespace",
        "x10_address",
    }
)

# A validator rejects a value of a type it does not expect with any of these
_REJECTIONS = (probatio.Invalid, AttributeError, TypeError, ValueError)


class _SweepResult(NamedTuple):
    """What a validator did with _SAMPLES, each a list of sample names."""

    accepted: list[str]
    changed: list[str]
    made_callable: list[str]


def _public_callables() -> dict[str, Callable[..., Any]]:
    """Return the public callables which config_validation defines."""
    defined: list[str] = []
    for node in ast.parse(inspect.getsource(cv)).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.append(node.name)
        elif isinstance(node, ast.Assign):
            defined.extend(
                name.id
                for target in node.targets
                for name in ast.walk(target)
                if isinstance(name, ast.Name)
            )
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined.append(node.target.id)
    return {
        name: value
        for name in defined
        if not name.startswith("_") and callable(value := getattr(cv, name))
    }


def _swept_validators() -> dict[str, Callable[[Any], Any]]:
    """Return the validators to call with _SAMPLES, by the id of their case."""
    validators: dict[str, Callable[[Any], Any]] = {
        name: validator
        for name, validator in _public_callables().items()
        if name not in _NOT_VALIDATORS and name not in _FACTORY_VALIDATORS
    }
    for made in _FACTORY_VALIDATORS.values():
        validators.update(made)
    return validators


def _sweep(validator: Callable[[Any], Any]) -> _SweepResult:
    """Call validator with each of _SAMPLES."""
    result = _SweepResult([], [], [])
    for name, sample in _SAMPLES.items():
        value = copy.deepcopy(sample)
        containers = _containers(value)
        with suppress(*_REJECTIONS):
            if callable(validator(value)):
                result.made_callable.append(name)
            result.accepted.append(name)
        if _typed(value) != _typed(sample) or [
            id(item) for item in _containers(value)
        ] != [id(item) for item in containers]:
            result.changed.append(name)
    return result


def _rename_platform(value: Any) -> Any:
    """Rename platform to trigger in place."""
    if isinstance(value, dict) and "platform" in value:
        value["trigger"] = value.pop("platform")
    return value


def _replace_variables(value: Any) -> Any:
    """Replace the variables dict with a copy."""
    if isinstance(value, dict) and "variables" in value:
        value["variables"] = dict(value["variables"])
    return value


def _coerce_scan_interval(value: Any) -> Any:
    """Change the int scan interval to an equal float in place."""
    if isinstance(value, dict) and "scan_interval" in value:
        value["scan_interval"] = float(value["scan_interval"])
    return value


@pytest.mark.parametrize(
    ("validator", "sample"),
    [
        pytest.param(_rename_platform, "platform", id="renamed key"),
        pytest.param(_replace_variables, "trigger base", id="replaced dict"),
        pytest.param(_coerce_scan_interval, "platform", id="changed type"),
    ],
)
def test_sweep_finds_changes(validator: Callable[[Any], Any], sample: str) -> None:
    """Test the sweep reports a validator which changes a sample."""
    assert sample in _sweep(validator).changed


@pytest.mark.parametrize(
    ("validator", "takes_containers"),
    [
        pytest.param(validator, name not in _SCALAR_ONLY, id=name)
        for name, validator in _swept_validators().items()
    ],
)
@pytest.mark.usefixtures("hass")
async def test_public_validator_keeps_samples(
    validator: Callable[[Any], Any], takes_containers: bool
) -> None:
    """Test a public validator of config_validation changes none of _SAMPLES.

    A new public callable of config_validation is tested here, the messages say
    what to add to this file when that is not enough.
    """
    result = _sweep(validator)

    assert not result.changed, (
        f"It changed the samples {result.changed} it was given. A validator which"
        " changes a value returns a changed copy and never changes its input"
    )
    assert not result.made_callable, (
        "It returned a callable, so it makes validators and is not one. Add a"
        " validator made with it to _FACTORY_VALIDATORS, or add it to"
        " _NOT_VALIDATORS if what it makes is not a validator"
    )
    assert result.accepted, (
        "It accepted none of _SAMPLES, so this test says nothing about it. Add a"
        " value it accepts to _SAMPLES. If it makes validators, add a validator"
        " made with it to _FACTORY_VALIDATORS. If it does not validate a value,"
        " add it to _NOT_VALIDATORS"
    )
    assert (
        any(isinstance(_SAMPLES[name], (dict, list)) for name in result.accepted)
        is takes_containers
    ), (
        "It must accept a list or dict of _SAMPLES, so the test covers what it does"
        " with one: add a list or dict it accepts to _SAMPLES. If it takes no list"
        " or dict, add it to _SCALAR_ONLY. If it is in _SCALAR_ONLY and accepts a"
        " list or dict, remove it from _SCALAR_ONLY"
    )


def test_sweep_lists_are_not_stale() -> None:
    """Test the lists of the sweep name public callables of config_validation."""
    public = set(_public_callables())

    assert set(_NOT_VALIDATORS) - public == set(), (
        "Not a public callable of config_validation, remove from _NOT_VALIDATORS"
    )
    assert set(_FACTORY_VALIDATORS) - public == set(), (
        "Not a public callable of config_validation, remove from _FACTORY_VALIDATORS"
    )
    assert set(_NOT_VALIDATORS) & set(_FACTORY_VALIDATORS) == set(), (
        "In both _NOT_VALIDATORS and _FACTORY_VALIDATORS, remove from one"
    )
    assert [name for name, made in _FACTORY_VALIDATORS.items() if not made] == [], (
        "No validator in _FACTORY_VALIDATORS, add one made with the factory"
    )
    assert _SCALAR_ONLY - set(_swept_validators()) == set(), (
        "Not the id of a sweep case, remove from _SCALAR_ONLY"
    )
