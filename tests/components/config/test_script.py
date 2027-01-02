"""Tests for config/script."""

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
from homeassistant.components.blueprint import BLUEPRINT_SCHEMA
from homeassistant.components.config import DOMAIN, script
from homeassistant.components.script import (
    async_get_blueprints,
    async_get_config_editor,
    config as script_validation,
)
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE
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

_BLOCK_KINDS: dict[str, BlockKind] = {"sequence": "actions"}


@pytest.fixture(autouse=True)
async def setup_script(hass: HomeAssistant, script_config: dict[str, Any]) -> None:
    """Set up script integration."""
    assert await async_setup_component(hass, "script", {"script": script_config})


@pytest.mark.parametrize("script_config", [{}])
async def test_get_script_config(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test getting script config."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    hass_config_store["scripts.yaml"] = {
        "sun": {"alias": "Sun"},
        "moon": {"alias": "Moon"},
    }

    resp = await client.get("/api/config/script/config/moon")

    assert resp.status == HTTPStatus.OK
    result = await resp.json()

    assert result == {"alias": "Moon"}


@pytest.mark.parametrize("script_config", [{}])
@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({}, id="no-fields"),
        pytest.param(
            {
                "cover": {
                    "selector": {
                        "entity": {
                            "filter": [
                                {
                                    "domain": "cover",
                                    "supported_features": [
                                        "cover.CoverEntityFeature.OPEN"
                                    ],
                                }
                            ]
                        }
                    }
                }
            },
            id="feature-selector",
        ),
    ],
)
async def test_update_script_config(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    fields: dict[str, Any],
) -> None:
    """Test updating script config."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("script")) == []

    client = await hass_client()

    orig_data = {"sun": {"alias": "Sun"}, "moon": {"alias": "Moon"}}
    hass_config_store["scripts.yaml"] = orig_data

    resp = await client.post(
        "/api/config/script/config/moon",
        data=json.dumps({"alias": "Moon updated", "sequence": [], "fields": fields}),
    )
    await hass.async_block_till_done()
    assert sorted(hass.states.async_entity_ids("script")) == [
        "script.moon",
        "script.sun",
    ]
    assert hass.states.get("script.moon").state == STATE_OFF
    assert hass.states.get("script.sun").state == STATE_UNAVAILABLE

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    new_data = hass_config_store["scripts.yaml"]
    assert list(new_data["moon"]) == ["alias", "sequence", "fields"]
    assert new_data["moon"] == {
        "alias": "Moon updated",
        "sequence": [],
        "fields": fields,
    }


@pytest.mark.parametrize("script_config", [{}])
async def test_update_script_config_keeps_legacy_service(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test the legacy key service of an action is stored as it was sent."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()
    hass_config_store["scripts.yaml"] = {"sun": {"alias": "Sun"}}
    updated_config = {
        "alias": "Moon",
        "sequence": [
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
        "/api/config/script/config/moon",
        data=json.dumps(updated_config),
    )
    await hass.async_block_till_done()

    assert resp.status == HTTPStatus.OK
    stored = hass_config_store["scripts.yaml"]["moon"]
    assert stored == updated_config
    assert list(stored["sequence"][0]) == ["service", "data"]
    assert hass.states.get("script.moon").state == STATE_OFF

    resp = await client.get("/api/config/script/config/moon")

    assert resp.status == HTTPStatus.OK
    assert await resp.json() == updated_config


@pytest.mark.parametrize("script_config", [{}])
@pytest.mark.parametrize(
    "updated_config",
    [
        pytest.param({"alias": "Turn on", "sequence": []}, id="script"),
        pytest.param(
            {
                "use_blueprint": {
                    "path": "test_service.yaml",
                    "input": {"service_to_call": "test.automation"},
                },
            },
            id="blueprint",
        ),
    ],
)
async def test_invalid_object_id(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    updated_config: dict[str, Any],
) -> None:
    """Test creating a script with an invalid object_id."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("script")) == []

    client = await hass_client()

    hass_config_store["scripts.yaml"] = {}

    resp = await client.post(
        "/api/config/script/config/turn_on",
        data=json.dumps(updated_config),
    )
    await hass.async_block_till_done()
    assert sorted(hass.states.async_entity_ids("script")) == []

    assert resp.status == HTTPStatus.BAD_REQUEST
    result = await resp.json()
    assert result == {
        "message": (
            "Message malformed: A script's object_id must not be one of "
            "reload, toggle, turn_off, turn_on"
        ),
        "errors": [
            {
                "message": (
                    "A script's object_id must not be one of "
                    "reload, toggle, turn_off, turn_on"
                ),
                "path": [],
                "code": "in_list",
                "translation_key": "value_not_one_of",
                "translation_domain": None,
                "translation_placeholders": {
                    "values": ["reload", "toggle", "turn_off", "turn_on"]
                },
            }
        ],
    }

    new_data = hass_config_store["scripts.yaml"]
    assert new_data == {}


_UNKNOWN_ENTITY_CONDITION = {
    "condition": "state",
    # The UUID will fail being resolved to an entity_id
    "entity_id": "abcdabcdabcdabcdabcdabcdabcdabcd",
    "state": "blah",
}

_INVALID_CONFIGS = [
    pytest.param({"sequence": [], "fields": []}, id="invalid-fields-type"),
    pytest.param(
        {"sequence": [], "fields": {"cover": {"selector": {"unknown_selector": {}}}}},
        id="invalid-field-selector",
    ),
    pytest.param({}, id="missing_key"),
    pytest.param({"sequence": _UNKNOWN_ENTITY_CONDITION}, id="single_action"),
    pytest.param(
        {
            "sequence": [{"delay": "abc"}, {"delay": 1, "bogus": 2}],
            "mode": "bogus",
        },
        id="schema_errors",
    ),
    pytest.param(
        {"sequence": [{"wait_for_trigger": [{"trigger": 5}]}]},
        id="trigger_not_string",
    ),
    pytest.param(
        {
            "sequence": [
                {"delay": 1},
                _UNKNOWN_ENTITY_CONDITION,
                {"wait_for_trigger": [{"trigger": "state"}]},
            ],
        },
        id="platform_errors",
    ),
    pytest.param(
        {"sequence": {"wait_for_trigger": {"trigger": "state"}}},
        id="single_items",
    ),
    pytest.param(
        {
            "sequence": [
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
                },
                {"parallel": [{"delay": 1}, [_UNKNOWN_ENTITY_CONDITION]]},
            ],
        },
        id="nested_blocks",
    ),
    pytest.param(
        {
            "sequence": [
                {"delay": "abc"},
                _UNKNOWN_ENTITY_CONDITION,
                {"wait_for_trigger": [{"trigger": "automation"}]},
            ],
        },
        id="schema_and_platform_errors",
    ),
    pytest.param(
        {
            "sequence": [_UNKNOWN_ENTITY_CONDITION],
            "mode": "bogus",
            "fields": {"brightness": {"required": "maybe"}},
        },
        id="schema_errors_outside_sequence_and_platform_error",
    ),
    pytest.param(
        {"alias": "Moon", "mode": "bogus"},
        id="missing_key_and_schema_error",
    ),
]
_INVALID_BLUEPRINT_CONFIGS = [
    pytest.param(
        {
            "use_blueprint": {
                "path": "test_service.yaml",
                "input": {"service_to_call": 5},
            },
        },
        id="blueprint_generated_config_error",
    ),
    pytest.param(
        {
            "alias": "Blueprint script",
            "mode": "bogus",
            "use_blueprint": {
                "path": "test_service.yaml",
                "input": {"service_to_call": "test.automation"},
            },
        },
        id="blueprint_instance_key_error",
    ),
    pytest.param(
        {
            "mode": "bogus",
            "use_blueprint": {
                "path": "test_service.yaml",
                "input": {"service_to_call": 5},
            },
        },
        id="blueprint_instance_key_and_generated_config_errors",
    ),
]
_INPUT_PATHS_BLUEPRINT = """
blueprint:
  name: Input paths
  domain: script
  input:
    my_actions:
      default: []
    my_conditions:
      default: []
    my_branch:
      default:
        - device_id: ""
          domain: light
    my_entity:
      default: light.kitchen
    first:
      default: test.first
    second:
      default: test.second
    my_name:
      default: test.name
sequence:
  - sequence: !input my_actions
  - if:
      - or: !input my_conditions
    then: []
  - parallel:
      - !input my_branch
      - delay: 1
  - condition: state
    entity_id: !input my_entity
    state: "on"
  - wait_for_trigger:
      trigger: state
      entity_id: !input my_entity
  - action: !input first
  - action: !input second
  - condition: state
    entity_id: !input my_name
    state: "on"
  - action: !input my_name
"""
_HIDDEN_INPUT_BLUEPRINT = """
blueprint:
  name: Hidden input
  domain: script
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
sequence: !input my_actions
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
        _input_paths_instance(
            {"my_actions": [{"delay": 1}, _UNKNOWN_ENTITY_CONDITION]}
        ),
        id="blueprint_list_input",
    ),
    pytest.param(
        _input_paths_instance({"my_actions": _UNKNOWN_ENTITY_CONDITION}),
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
            BLUEPRINT_SCHEMA,
        ),
        patch_blueprint(
            "hidden_input.yaml",
            _HIDDEN_INPUT_BLUEPRINT,
            BLUEPRINT_SCHEMA,
        ),
    ):
        yield


@pytest.mark.parametrize("script_config", [{}])
@pytest.mark.parametrize(
    "updated_config",
    [
        *_INVALID_CONFIGS,
        *_INVALID_BLUEPRINT_CONFIGS,
        *_INVALID_BLUEPRINT_INPUT_CONFIGS,
        pytest.param(
            {"use_blueprint": {"path": "test_service.yaml", "input": {}}},
            id="blueprint_missing_input",
        ),
        pytest.param(
            {"use_blueprint": {"path": "not_found.yaml", "input": {}}},
            id="blueprint_not_found",
        ),
    ],
)
@pytest.mark.usefixtures("input_paths_blueprint")
async def test_update_script_config_with_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    snapshot: SnapshotAssertion,
    updated_config: dict[str, Any],
) -> None:
    """Test updating script config with errors."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("script")) == []

    client = await hass_client()

    orig_data = {"sun": {}, "moon": {}}
    hass_config_store["scripts.yaml"] = orig_data

    resp = await client.post(
        "/api/config/script/config/moon",
        data=json.dumps(updated_config),
    )
    await hass.async_block_till_done()
    assert sorted(hass.states.async_entity_ids("script")) == []

    assert resp.status == HTTPStatus.BAD_REQUEST
    result = await resp.json()
    assert result == snapshot
    assert_error_paths_resolve(updated_config, result["errors"])
    assert hass_config_store["scripts.yaml"] == {"sun": {}, "moon": {}}
    # Assert the validation error is not logged
    assert result["message"].removeprefix("Message malformed: ") not in caplog.text


@pytest.mark.parametrize("script_config", [{}])
async def test_update_script_config_validator_unexpected_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test updating script config with a validator raising an unexpected error."""
    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass,
        "test.trigger",
        Mock(
            spec=["async_validate_trigger_config"],
            async_validate_trigger_config=AsyncMock(side_effect=KeyError("subtype")),
        ),
    )
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})
    client = await hass_client()
    hass_config_store["scripts.yaml"] = {"moon": {}}

    resp = await client.post(
        "/api/config/script/config/moon",
        data=json.dumps(
            {
                "sequence": [
                    {"delay": 1},
                    {"wait_for_trigger": [{"trigger": "test"}]},
                ]
            }
        ),
    )

    assert resp.status == HTTPStatus.BAD_REQUEST
    assert await resp.json() == {
        "message": (
            "Message malformed: Unexpected error during validation:"
            " KeyError('subtype') at 'sequence[1].wait_for_trigger[0]'"
        ),
        "errors": [
            {
                "message": "Unexpected error during validation: KeyError('subtype')",
                "path": ["sequence", 1, "wait_for_trigger", 0],
                "code": None,
                "translation_key": None,
                "translation_domain": None,
                "translation_placeholders": {},
            }
        ],
    }
    assert hass_config_store["scripts.yaml"] == {"moon": {}}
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


@pytest.mark.parametrize("script_config", [{}])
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
                    "path": "test_service.yaml",
                    "input": {"service_to_call": 5},
                },
            },
            ["use_blueprint", "input", "service_to_call"],
            id="input_at_legacy_service_key",
        ),
        pytest.param(
            {"sequence": [{"service": "test.automation"}, {"service": 5}]},
            ["sequence", 1, "service"],
            id="legacy_service",
        ),
        pytest.param(
            {"sequence": [{"if": [], "then": [{"delay": 1}, {"service": 5}]}]},
            ["sequence", 0, "then", 1, "service"],
            id="nested_legacy_service",
        ),
    ],
)
@pytest.mark.usefixtures("input_paths_blueprint")
async def test_update_script_config_with_legacy_service_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    updated_config: dict[str, Any],
    expected_path: list[str | int],
) -> None:
    """Test an error at the legacy key service is reported at the key or its input."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()
    hass_config_store["scripts.yaml"] = {"sun": {}, "moon": {}}

    resp = await client.post(
        "/api/config/script/config/moon",
        data=json.dumps(updated_config),
    )
    await hass.async_block_till_done()

    assert resp.status == HTTPStatus.BAD_REQUEST
    result = await resp.json()
    assert [(error["path"], error["message"]) for error in result["errors"]] == [
        (expected_path, "Service 5 does not match format <domain>.<name>")
    ]


@pytest.mark.parametrize("script_config", [{}])
@pytest.mark.parametrize("config", _INVALID_CONFIGS)
def test_block_schema_errors_match_script_schema(config: dict[str, Any]) -> None:
    """Test the schema of the sequence gives the errors the script schema gives for it.

    The errors of the sequence are reported once because they are the same.
    """
    assert_block_schema_errors_match(
        script_validation.SCRIPT_ENTITY_SCHEMA, _BLOCK_KINDS, config
    )


@pytest.mark.parametrize("script_config", [{}])
@pytest.mark.parametrize("config", _INVALID_BLUEPRINT_CONFIGS)
async def test_block_schema_errors_match_script_schema_blueprint(
    hass: HomeAssistant, config: dict[str, Any]
) -> None:
    """Test the same for the config which is generated from a blueprint."""
    blueprint_inputs = await async_get_blueprints(hass).async_inputs_from_config(config)

    assert_block_schema_errors_match(
        script_validation.SCRIPT_ENTITY_SCHEMA,
        _BLOCK_KINDS,
        blueprint_inputs.async_substitute(),
    )


@pytest.mark.parametrize("script_config", [{}])
@pytest.mark.parametrize(
    ("config_key", "data", "message"),
    [
        pytest.param("moon", "not json", "Invalid JSON specified", id="invalid_json"),
        pytest.param(
            "Bad Key",
            json.dumps({"sequence": [{"delay": "abc"}]}),
            "Key malformed: invalid slug Bad Key (try bad_key)",
            id="key_malformed",
        ),
    ],
)
async def test_update_script_config_error_without_errors(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    config_key: str,
    data: str,
    message: str,
) -> None:
    """Test the errors which are not about the config have no list of errors."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    resp = await client.post(f"/api/config/script/config/{config_key}", data=data)

    assert resp.status == HTTPStatus.BAD_REQUEST
    assert await resp.json() == {"message": message}


@pytest.mark.parametrize("script_config", [{}])
@pytest.mark.parametrize(
    ("updated_config", "validation_error"),
    [
        (
            {
                "use_blueprint": {
                    "path": "test_service.yaml",
                    "input": {
                        "service_to_call": "test.automation",
                    },
                },
            },
            "No substitution found for input blah",
        ),
    ],
)
async def test_update_script_config_with_blueprint_substitution_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    updated_config: Any,
    validation_error: str,
) -> None:
    """Test updating script config with errors."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("script")) == []

    client = await hass_client()

    orig_data = {"sun": {}, "moon": {}}
    hass_config_store["scripts.yaml"] = orig_data

    with patch(
        "homeassistant.components.blueprint.models.BlueprintInputs.async_substitute",
        side_effect=yaml_util.UndefinedSubstitution("blah"),
    ):
        resp = await client.post(
            "/api/config/script/config/moon",
            data=json.dumps(updated_config),
        )
        await hass.async_block_till_done()
    assert sorted(hass.states.async_entity_ids("script")) == []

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


@pytest.mark.parametrize("script_config", [{}])
async def test_update_script_config_error_not_found_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test the error is kept if validating again does not give any error."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    hass_config_store["scripts.yaml"] = {"sun": {}, "moon": {}}

    with patch(
        "homeassistant.components.script.config._async_collect_errors",
        return_value=[],
    ):
        resp = await client.post(
            "/api/config/script/config/moon",
            data=json.dumps(
                {"sequence": {"wait_for_trigger": {"trigger": "automation"}}}
            ),
        )

    assert resp.status == HTTPStatus.BAD_REQUEST
    # The path is the one in the validated config
    assert await resp.json() == {
        "message": (
            "Message malformed: Integration 'automation' does not provide trigger support at 'sequence[0].wait_for_trigger[0]'"
        ),
        "errors": [
            {
                "message": "Integration 'automation' does not provide trigger support",
                "path": ["sequence", 0, "wait_for_trigger", 0],
                "code": None,
                "translation_key": None,
                "translation_domain": None,
                "translation_placeholders": {},
            }
        ],
    }


@pytest.mark.parametrize("script_config", [{}])
async def test_validate_config_item_clears_traceback(hass: HomeAssistant) -> None:
    """Test the traceback of the first error is cleared when other errors are raised."""
    fail_fast_error = probatio.Invalid("fail fast")

    with (
        patch(
            "homeassistant.components.script.config._async_validate_config_item",
            side_effect=fail_fast_error,
        ),
        pytest.raises(ValidationErrors) as exc_info,
    ):
        await script_validation.async_validate_config_item(
            hass, "moon", {"sequence": [{"wait_for_trigger": [{"trigger": "state"}]}]}
        )

    assert fail_fast_error not in [info.exception for info in exc_info.value.errors]
    assert fail_fast_error.__traceback__ is None


@pytest.mark.parametrize("script_config", [{}])
async def test_update_remove_key_script_config(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test updating script config while removing a key."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("script")) == []

    client = await hass_client()

    orig_data = {"sun": {"key": "value"}, "moon": {"key": "value"}}
    hass_config_store["scripts.yaml"] = orig_data

    resp = await client.post(
        "/api/config/script/config/moon",
        data=json.dumps({"sequence": []}),
    )
    await hass.async_block_till_done()
    assert sorted(hass.states.async_entity_ids("script")) == [
        "script.moon",
        "script.sun",
    ]
    assert hass.states.get("script.moon").state == STATE_OFF
    assert hass.states.get("script.sun").state == STATE_UNAVAILABLE

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    new_data = hass_config_store["scripts.yaml"]
    assert list(new_data["moon"]) == ["sequence"]
    assert new_data["moon"] == {"sequence": []}


@pytest.mark.parametrize(
    "script_config",
    [
        {
            "one": {"alias": "Light on", "sequence": []},
            "two": {"alias": "Light off", "sequence": []},
        },
    ],
)
async def test_delete_script(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    hass_config_store: dict[str, Any],
) -> None:
    """Test deleting a script."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("script")) == [
        "script.one",
        "script.two",
    ]

    assert len(entity_registry.entities) == 2

    client = await hass_client()

    orig_data = {"one": {}, "two": {}}
    hass_config_store["scripts.yaml"] = orig_data

    resp = await client.delete("/api/config/script/config/two")
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids("script")) == [
        "script.one",
    ]

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    assert hass_config_store["scripts.yaml"] == {"one": {}}

    assert len(entity_registry.entities) == 1


@pytest.mark.parametrize(
    "script_config",
    [
        {
            "one": {"alias": "Light on", "sequence": []},
            "two": {"alias": "Light off", "sequence": []},
        },
    ],
)
async def test_delete_waits_for_entity_removal(hass: HomeAssistant) -> None:
    """Test the delete hook waits until the entity is removed."""
    release = asyncio.Event()

    async def _will_remove(self: Entity) -> None:
        await release.wait()

    with patch.object(Entity, "async_internal_will_remove_from_hass", _will_remove):
        task = hass.async_create_task(
            async_get_config_editor(hass).post_write_hook(ACTION_DELETE, "two")
        )
        await asyncio.sleep(0)
        assert not task.done()

        release.set()
        await task

    assert hass.states.get("script.two") is None


@pytest.mark.parametrize("script_config", [{}])
async def test_api_calls_require_admin(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
    hass_config_store: dict[str, Any],
) -> None:
    """Test script APIs endpoints do not work as a normal user."""
    with patch.object(config, "SECTIONS", [script]):
        await async_setup_component(hass, DOMAIN, {})

    hass_config_store["scripts.yaml"] = {
        "moon": {"alias": "Moon"},
    }

    client = await hass_client(hass_read_only_access_token)

    # Get
    resp = await client.get("/api/config/script/config/moon")
    assert resp.status == HTTPStatus.UNAUTHORIZED

    # Update
    resp = await client.post(
        "/api/config/script/config/moon",
        data=json.dumps({"sequence": []}),
    )
    assert resp.status == HTTPStatus.UNAUTHORIZED

    # Delete
    resp = await client.delete("/api/config/script/config/moon")
    assert resp.status == HTTPStatus.UNAUTHORIZED
