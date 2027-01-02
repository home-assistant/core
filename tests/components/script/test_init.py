"""The tests for the Script component."""

import asyncio
from collections.abc import Callable
import copy
from datetime import timedelta
import gc
import importlib
import logging
import threading
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockUser,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
    import_and_test_deprecated_constant_enum,
    mock_integration,
    mock_platform,
    mock_restore_cache,
)
from pytest_homeassistant.components.repairs import get_repairs
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import script
from homeassistant.components.script import DOMAIN, EVENT_SCRIPT_STARTED
from homeassistant.components.script.const import (
    ScriptEntityStateAttribute,
    ScriptService,
)
from homeassistant.components.script.entity import ScriptEntity
from homeassistant.config import async_hass_config_yaml
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_NAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import (
    Context,
    CoreState,
    Event,
    HomeAssistant,
    ServiceCall,
    State,
    callback,
    split_entity_id,
)
from homeassistant.exceptions import HomeAssistantError, ServiceNotFound, TemplateError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    selector,
)
from homeassistant.helpers.config_editor import ACTION_DELETE
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.script import (
    SCRIPT_MODE_CHOICES,
    SCRIPT_MODE_PARALLEL,
    SCRIPT_MODE_QUEUED,
    SCRIPT_MODE_RESTART,
    SCRIPT_MODE_SINGLE,
    _async_stop_scripts_at_shutdown,
)
from homeassistant.helpers.service import async_get_all_descriptions
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util, yaml as yaml_util

from tests.components.logbook.common import MockRow, mock_humanify, mock_recorder_loaded

ENTITY_ID = "script.test"


@pytest.fixture
def calls(hass: HomeAssistant) -> list[ServiceCall]:
    """Track calls to a mock service."""
    return async_mock_service(hass, "test", "script")


async def test_passing_variables(hass: HomeAssistant) -> None:
    """Test different ways of passing in variables."""
    mock_restore_cache(hass, ())
    calls = []
    context = Context()

    @callback
    def record_call(service):
        """Add recorded event to set."""
        calls.append(service)

    hass.services.async_register("test", "script", record_call)

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "test": {
                    "sequence": {
                        "action": "test.script",
                        "data_template": {"hello": "{{ greeting }}"},
                    }
                }
            }
        },
    )

    await hass.services.async_call(
        DOMAIN, "test", {"greeting": "world"}, context=context
    )

    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].context is context
    assert calls[0].data["hello"] == "world"

    await hass.services.async_call(
        DOMAIN, "test", {"greeting": "universe"}, context=context
    )

    await hass.async_block_till_done()

    assert len(calls) == 2
    assert calls[1].context is context
    assert calls[1].data["hello"] == "universe"


@pytest.mark.parametrize("toggle", [False, True])
@pytest.mark.parametrize("action_schema_variations", ["action", "service"])
async def test_turn_on_off_toggle(
    hass: HomeAssistant, toggle: bool, action_schema_variations: str
) -> None:
    """Verify turn_on, turn_off & toggle services.

    Ensures backward compatibility with the old service action schema is maintained.
    """
    event = "test_event"
    event_mock = Mock()

    hass.bus.async_listen(event, event_mock)

    was_on = False

    @callback
    def state_listener(event):
        nonlocal was_on
        if (new_state := event.data["new_state"]) and new_state.state == "on":
            was_on = True

    async_track_state_change_event(hass, ENTITY_ID, state_listener)

    if toggle:
        turn_off_step = {
            action_schema_variations: "script.toggle",
            "entity_id": ENTITY_ID,
        }
    else:
        turn_off_step = {
            action_schema_variations: "script.turn_off",
            "entity_id": ENTITY_ID,
        }
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "test": {
                    "sequence": [{"event": event}, turn_off_step, {"event": event}]
                }
            }
        },
    )

    assert not script.is_on(hass, ENTITY_ID)

    if toggle:
        await hass.services.async_call(
            DOMAIN, ScriptService.TOGGLE, {TargetKey.ENTITY_ID: ENTITY_ID}
        )
    else:
        await hass.services.async_call(DOMAIN, split_entity_id(ENTITY_ID)[1])
    await hass.async_block_till_done()

    assert not script.is_on(hass, ENTITY_ID)
    assert was_on
    assert event_mock.call_count == 1


invalid_configs = [
    {"test": {}},
    {"test hello world": {"sequence": [{"event": "bla"}]}},
    {"test": {"sequence": {"event": "test_event", "action": "homeassistant.turn_on"}}},
]


@pytest.mark.parametrize(
    ("config", "nbr_script_entities"),
    [
        ({"test": {}}, 1),
        # Invalid slug, entity can't be set up
        ({"test hello world": {"sequence": [{"event": "bla"}]}}, 0),
        (
            {
                "test": {
                    "sequence": {
                        "event": "test_event",
                        "action": "homeassistant.turn_on",
                    }
                }
            },
            1,
        ),
    ],
)
async def test_setup_with_invalid_configs(
    hass: HomeAssistant, config, nbr_script_entities
) -> None:
    """Test setup with invalid configs."""
    assert await async_setup_component(hass, DOMAIN, {"script": config})

    assert len(hass.states.async_entity_ids(DOMAIN)) == nbr_script_entities


async def test_valid_config_does_not_collect_errors(hass: HomeAssistant) -> None:
    """Test the errors of a config are only collected if it is not valid."""
    with patch(
        "homeassistant.components.script.config._async_collect_errors",
        wraps=script.config._async_collect_errors,
    ) as mock_collect_errors:
        assert await async_setup_component(
            hass,
            script.DOMAIN,
            {
                script.DOMAIN: {
                    "good_script": {
                        "sequence": [
                            {"condition": "template", "value_template": "1"},
                            {"action": "test.automation"},
                        ],
                    },
                }
            },
        )
        assert hass.states.get("script.good_script").state == STATE_OFF
        mock_collect_errors.assert_not_called()

        with patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value={script.DOMAIN: {"bad_script": {"sequence": [{}]}}},
        ):
            await hass.services.async_call(
                script.DOMAIN, ScriptService.RELOAD, blocking=True
            )
        assert hass.states.get("script.bad_script").state == STATE_UNAVAILABLE
        mock_collect_errors.assert_called_once()


def _error_messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the errors which were logged by the script integration."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == script.LOGGER.name and record.levelno == logging.ERROR
    ]


@pytest.mark.parametrize(
    ("object_id", "broken_config", "problem", "details"),
    [
        (
            "Bad Script",
            {},
            "has invalid object id",
            "invalid slug Bad Script",
        ),
        (
            "turn_on",
            {},
            "has invalid object id",
            (
                "A script's object_id must not be one of "
                "reload, toggle, turn_off, turn_on. Got 'turn_on'"
            ),
        ),
    ],
)
async def test_bad_config_validation_critical(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    object_id,
    broken_config,
    problem,
    details,
) -> None:
    """Test bad script configuration which can be detected during validation."""
    assert await async_setup_component(
        hass,
        script.DOMAIN,
        {
            script.DOMAIN: {
                object_id: {"alias": "bad_script", **broken_config},
                "good_script": {
                    "alias": "good_script",
                    "sequence": {
                        "action": "test.automation",
                        "entity_id": "hello.world",
                    },
                },
            }
        },
    )

    # Check we get the expected error message
    assert (
        f"Script with alias 'bad_script' {problem} and has been disabled: {details}"
        in caplog.text
    )

    # Make sure one bad script does not prevent other scripts from setting up
    assert hass.states.async_entity_ids(DOMAIN) == ["script.good_script"]


@pytest.mark.parametrize(
    ("object_id", "broken_config", "problem", "details", "issue"),
    [
        (
            "bad_script",
            {},
            "could not be validated",
            "required key not provided at 'sequence'. Got None",
            "validation_failed_schema",
        ),
        (
            "bad_script",
            {
                "sequence": {
                    "condition": "state",
                    # The UUID will fail being resolved to en entity_id
                    "entity_id": "abcdabcdabcdabcdabcdabcdabcdabcd",
                    "state": "blah",
                },
            },
            "failed to setup sequence",
            "Unknown entity registry entry abcdabcdabcdabcdabcdabcdabcdabcd"
            " at 'sequence'. Got {'condition': 'state',"
            " 'entity_id': 'abcdabcdabcdabcdabcdabcdabcdabcd', 'state': 'blah'}",
            "validation_failed_sequence",
        ),
        (
            "bad_script",
            {
                "sequence": {
                    "wait_for_trigger": [
                        {"platform": "event", "event_type": "valid"},
                        {"platform": "not_a_platform"},
                    ],
                },
            },
            "failed to setup sequence",
            "Invalid trigger 'not_a_platform' specified"
            " at 'sequence.wait_for_trigger[1]'. Got {'platform': 'not_a_platform'}",
            "validation_failed_sequence",
        ),
        (
            # Several errors in the sequence
            "bad_script",
            {
                "sequence": [
                    {
                        "device_id": "unknown_device",
                        "domain": "light",
                        "type": "turn_on",
                        "entity_id": "light.kitchen",
                    },
                    {"delay": 1},
                    {
                        "wait_for_trigger": [
                            {"trigger": "event", "event_type": "valid"},
                            {"trigger": "not_a_platform"},
                        ],
                    },
                ],
            },
            "failed to setup sequence",
            "Unknown device 'unknown_device' at 'sequence[0]'."
            " Got {'device_id': 'unknown_device', 'domain': 'light',"
            " 'type': 'turn_on', 'entity_id': 'light.kitchen'}\n"
            "Invalid trigger 'not_a_platform' specified"
            " at 'sequence[2].wait_for_trigger[1]'. Got {'trigger': 'not_a_platform'}",
            "validation_failed_sequence",
        ),
        (
            # Errors of the schema and of the sequence
            "bad_script",
            {
                "fields": {"field": {"not_a_key": 1}},
                "sequence": [
                    {"not_an_action": 1},
                    {
                        "device_id": "unknown_device",
                        "domain": "light",
                        "type": "turn_on",
                        "entity_id": "light.kitchen",
                    },
                ],
            },
            "could not be validated",
            "not a valid option at 'fields.field.not_a_key'. Got 1\n"
            "Unable to determine action at 'sequence[0]'. Got {'not_an_action': 1}\n"
            "Unknown device 'unknown_device' at 'sequence[1]'."
            " Got {'device_id': 'unknown_device', 'domain': 'light',"
            " 'type': 'turn_on', 'entity_id': 'light.kitchen'}",
            "validation_failed_schema",
        ),
        (
            # The legacy key service is reported as it was written
            "bad_script",
            {
                "sequence": [
                    {"service": 5},
                    {"if": [], "then": [{"service": "not_a_service"}]},
                ],
            },
            "could not be validated",
            "Service 5 does not match format <domain>.<name> at"
            " 'sequence[0].service'. Got 5\n"
            "Service not_a_service does not match format <domain>.<name> at"
            " 'sequence[1].then[0].service'. Got 'not_a_service'",
            "validation_failed_schema",
        ),
        (
            # Old-style conditions with their fields in options
            "bad_script",
            {
                "sequence": [
                    {"condition": "state", "options": {"state": "on"}},
                    {
                        "if": [{"condition": "template", "options": {}}],
                        "then": [
                            {"condition": "time", "options": {"after": "invalid"}}
                        ],
                    },
                ],
            },
            "could not be validated",
            "required key not provided at 'sequence[0].options.entity_id'."
            " Got None\n"
            "required key not provided at"
            " 'sequence[1].if[0].options.value_template'. Got None\n"
            "Invalid time specified: invalid at"
            " 'sequence[1].then[0].options.after'. Got 'invalid'",
            "validation_failed_schema",
        ),
    ],
)
async def test_bad_config_validation(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    hass_admin_user: MockUser,
    object_id: str,
    broken_config: dict[str, Any],
    problem: str,
    details: str,
    issue: str,
) -> None:
    """Test bad script configuration which can be detected during validation."""
    assert await async_setup_component(
        hass,
        script.DOMAIN,
        {
            script.DOMAIN: {
                object_id: {"alias": "bad_script", **broken_config},
                "good_script": {
                    "alias": "good_script",
                    "sequence": {
                        "action": "test.automation",
                        "entity_id": "hello.world",
                    },
                },
            }
        },
    )

    # Check we get the expected error message and issue, with all errors
    assert _error_messages(caplog) == [
        f"Script with alias 'bad_script' {problem} and has been disabled: {details}"
    ]
    issues = await get_repairs(hass, hass_ws_client)
    assert len(issues) == 1
    assert issues[0]["issue_id"] == f"script.bad_script_{issue}"
    assert issues[0]["translation_key"] == issue
    assert issues[0]["translation_placeholders"] == {
        "edit": "/config/script/edit/bad_script",
        "entity_id": "script.bad_script",
        "error": details,
        "name": "bad_script",
    }

    # Make sure both scripts are setup
    assert set(hass.states.async_entity_ids(DOMAIN)) == {
        "script.bad_script",
        "script.good_script",
    }
    # The script failing validation should be unavailable
    assert hass.states.get("script.bad_script").state == STATE_UNAVAILABLE

    # Reloading the automation with fixed config should clear the issue
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            script.DOMAIN: {
                object_id: {
                    "alias": "bad_script",
                    "sequence": {
                        "action": "test.automation",
                        "entity_id": "hello.world",
                    },
                },
            }
        },
    ):
        await hass.services.async_call(
            script.DOMAIN,
            ScriptService.RELOAD,
            context=Context(user_id=hass_admin_user.id),
            blocking=True,
        )
    issues = await get_repairs(hass, hass_ws_client)
    assert len(issues) == 0


@pytest.fixture
def broken_items(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> dict[str, dict[str, str]]:
    """Mock an integration with validators raising an exception they must not raise.

    Return a trigger, condition or action for each validator.
    """
    validate = AsyncMock(side_effect=KeyError("subtype"))
    item_class = Mock(async_validate_complete_config=validate)
    mock_integration(hass, MockModule("test"))
    hass.config.components.add("test")
    mock_platform(
        hass,
        "test.trigger",
        Mock(
            spec=[
                "async_attach_trigger",
                "async_get_triggers",
                "async_validate_trigger_config",
            ],
            async_attach_trigger=AsyncMock(),
            async_get_triggers=AsyncMock(return_value={"new_style": item_class}),
            async_validate_trigger_config=validate,
        ),
    )
    mock_platform(
        hass,
        "test.condition",
        Mock(async_get_conditions=AsyncMock(return_value={"_": item_class})),
    )
    for platform, validator in (
        ("device_trigger", "async_validate_trigger_config"),
        ("device_condition", "async_validate_condition_config"),
        ("device_action", "async_validate_action_config"),
    ):
        mock_platform(
            hass, f"test.{platform}", Mock(spec=[validator], **{validator: validate})
        )

    config_entry = MockConfigEntry(domain="test")
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "device")}
    )
    device_item = {"domain": "test", "device_id": device.id}
    return {
        "device_trigger": {"trigger": "device", **device_item},
        "device_condition": {"condition": "device", **device_item},
        "device_action": device_item,
        "legacy_trigger": {"trigger": "test"},
        "trigger": {"trigger": "test.new_style"},
        "condition": {"condition": "test"},
    }


_GOOD_SCRIPT = {"sequence": [{"action": "test.script"}]}


def _wait_for_trigger(trigger: dict[str, str]) -> dict[str, Any]:
    """Return an action which waits for a trigger."""
    return {"wait_for_trigger": [trigger]}


async def _assert_only_bad_script_is_disabled(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    calls: list[ServiceCall],
    error: str,
) -> None:
    """Assert the bad script is disabled with the error, and the good one works."""
    assert (
        "Script with object id 'bad_script' failed to setup sequence and has been"
        f" disabled: {error}"
    ) in _error_messages(caplog)
    assert hass.states.get("script.bad_script").state == STATE_UNAVAILABLE
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, "script.bad_script_validation_failed_sequence"
    )
    assert issue.translation_placeholders["error"] == error

    await hass.services.async_call(DOMAIN, "good_script", blocking=True)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("item_name", "as_action", "path"),
    [
        pytest.param("device_action", dict, "sequence[0]", id="device_action"),
        pytest.param("device_condition", dict, "sequence[0]", id="device_condition"),
        pytest.param("condition", dict, "sequence[0]", id="condition"),
        pytest.param(
            "device_trigger",
            _wait_for_trigger,
            "sequence[0].wait_for_trigger[0]",
            id="device_trigger",
        ),
        pytest.param(
            "legacy_trigger",
            _wait_for_trigger,
            "sequence[0].wait_for_trigger[0]",
            id="legacy_trigger",
        ),
        pytest.param(
            "trigger",
            _wait_for_trigger,
            "sequence[0].wait_for_trigger[0]",
            id="trigger",
        ),
    ],
)
async def test_script_validator_unexpected_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    calls: list[ServiceCall],
    broken_items: dict[str, dict[str, str]],
    item_name: str,
    as_action: Callable[[dict[str, str]], dict[str, Any]],
    path: str,
) -> None:
    """Test a validator raising an unexpected exception only fails its script."""
    item = broken_items[item_name]

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "bad_script": {"sequence": [as_action(item)]},
                "good_script": _GOOD_SCRIPT,
            }
        },
    )

    await _assert_only_bad_script_is_disabled(
        hass,
        caplog,
        calls,
        f"Unexpected error during validation: KeyError('subtype') at '{path}'."
        f" Got {item}",
    )


async def test_reload_script_validator_unexpected_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    calls: list[ServiceCall],
    broken_items: dict[str, dict[str, str]],
) -> None:
    """Test a validator raising an unexpected exception does not fail the reload."""
    item = broken_items["device_action"]
    assert await async_setup_component(hass, DOMAIN, {})

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            DOMAIN: {"bad_script": {"sequence": [item]}, "good_script": _GOOD_SCRIPT}
        },
    ):
        await hass.services.async_call(DOMAIN, ScriptService.RELOAD, blocking=True)

    await _assert_only_bad_script_is_disabled(
        hass,
        caplog,
        calls,
        "Unexpected error during validation: KeyError('subtype') at 'sequence[0]'."
        f" Got {item}",
    )


def _logged_exceptions(
    caplog: pytest.LogCaptureFixture,
) -> list[tuple[str, str, type[BaseException] | None]]:
    """Return the logger, the message and the class of each logged exception."""
    return [
        (record.name, record.getMessage(), record.exc_info[0])
        for record in caplog.records
        if record.exc_info
    ]


@pytest.mark.parametrize(
    ("actions", "logged_items"),
    [
        pytest.param(
            [("device_action", dict), ("device_action", dict)],
            [("action", "device_action"), ("action", "device_action")],
            id="action",
        ),
        pytest.param(
            [("condition", dict), ("condition", dict)],
            [("action", "condition"), ("action", "condition")],
            id="condition",
        ),
        pytest.param(
            [
                ("device_trigger", _wait_for_trigger),
                ("device_trigger", _wait_for_trigger),
            ],
            [("trigger", "device_trigger"), ("trigger", "device_trigger")],
            id="trigger",
        ),
        pytest.param(
            [("invalid_delay", dict), ("device_action", dict)],
            [("action", "device_action")],
            id="after_schema_error",
        ),
    ],
)
async def test_script_validator_unexpected_error_logged_once(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    broken_items: dict[str, dict[str, str]],
    actions: list[tuple[str, Callable[[dict[str, str]], dict[str, Any]]]],
    logged_items: list[tuple[str, str]],
) -> None:
    """Test each unexpected exception is logged once each time the config is loaded."""
    known_items = {**broken_items, "invalid_delay": {"delay": "not a delay"}}
    sequence = [as_action(known_items[name]) for name, as_action in actions]
    config = {DOMAIN: {"bad_script": {"sequence": sequence}}}
    expected = [
        (
            "homeassistant.helpers.script",
            f"Unexpected error validating {item_kind}: {broken_items[name]}",
            KeyError,
        )
        for item_kind, name in logged_items
    ]

    assert await async_setup_component(hass, DOMAIN, config)

    # The script is validated again to collect all its errors
    assert _logged_exceptions(caplog) == expected

    caplog.clear()
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=config,
    ):
        await hass.services.async_call(DOMAIN, ScriptService.RELOAD, blocking=True)

    assert _logged_exceptions(caplog) == expected


_FILE_AND_LINE_YAML_FILES = {
    "configuration.yaml": """\
script: !include scripts.yaml
""",
    "scripts.yaml": """\
two_errors:
  alias: two_errors
  mode: not_a_mode
  sequence:
    - delay: 1
    - not_an_action: 1
    - repeat:
        count: 2
        sequence:
          - delay: not_a_delay

string_value:
  alias: string_value
  sequence:
    - wait_template: "{{ broken"

Bad Object Id:
  sequence: []

blueprint_instance:
  alias: blueprint_instance
  use_blueprint:
    path: bad_blueprint.yaml
    input:
      a_delay: not_a_delay

missing_key:
  alias: missing_key
  sequence:
    - repeat:
        sequence: []

missing_section:
  alias: missing_section

blueprint_inputs:
  alias: blueprint_inputs
  use_blueprint:
    path: input_blueprint.yaml
    input:
      a_delay: -1
      an_action:
        dict: not allowed

included_sequence:
  alias: included_sequence
  sequence: !include bad_action.yaml

blueprint_item:
  alias: blueprint_item
  use_blueprint:
    path: item_blueprint.yaml
""",
    "bad_action.yaml": """\
# An action
not_an_action: 1
""",
    "blueprints/script/bad_blueprint.yaml": """\
blueprint:
  name: Bad blueprint
  domain: script
  input:
    a_delay:
sequence:
  - delay: !input a_delay
  - not_an_action: 1
""",
    "blueprints/script/input_blueprint.yaml": """\
blueprint:
  name: Input blueprint
  domain: script
  input:
    a_delay:
    an_action:
    a_default:
      default: -1
sequence:
  - delay: !input a_delay
  - action: !input an_action
  - delay: !input a_default
""",
    "blueprints/script/item_blueprint.yaml": """\
blueprint:
  name: Item blueprint
  domain: script
sequence:
  - delay: 1
  - choose:
      - conditions: []
        sequence:
          - delay: 1
          - not_an_action: 1
""",
}


@pytest.mark.parametrize("hass_config_yaml_files", [_FILE_AND_LINE_YAML_FILES])
@pytest.mark.usefixtures("mock_hass_config_yaml")
async def test_bad_config_validation_file_and_line(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the errors of a config loaded from YAML have the file and the line."""
    config = await async_hass_config_yaml(hass)
    assert await async_setup_component(hass, script.DOMAIN, config)

    assert _error_messages(caplog) == snapshot(name="log")
    issues = await get_repairs(hass, hass_ws_client)
    assert {
        issue["issue_id"]: issue["translation_placeholders"]["error"]
        for issue in issues
    } == snapshot(name="issues")


_NOT_A_MAPPING_PARAMS = [
    pytest.param(None, "None", id="none"),
    pytest.param("abc", "'abc'", id="string"),
    pytest.param(["ab"], "['ab']", id="list_of_string"),
    pytest.param([1], "[1]", id="list_of_int"),
    pytest.param(5, "5", id="int"),
    pytest.param(True, "True", id="bool"),
]


@pytest.mark.parametrize(("broken_config", "got"), _NOT_A_MAPPING_PARAMS)
async def test_config_not_a_mapping(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    broken_config: Any,
    got: str,
) -> None:
    """Test a script which is not a mapping does not fail the others."""
    assert await async_setup_component(
        hass,
        script.DOMAIN,
        {script.DOMAIN: {"bad_script": broken_config, "good_script": {"sequence": []}}},
    )

    assert _error_messages(caplog) == [
        "Script with object id 'bad_script' could not be validated and has been"
        f" disabled: expected a mapping. Got {got}"
    ]
    assert await get_repairs(hass, hass_ws_client) == []
    assert hass.states.async_entity_ids(DOMAIN) == ["script.good_script"]
    assert hass.states.get("script.good_script").state == STATE_OFF


@pytest.mark.parametrize(
    "hass_config_yaml_files",
    [
        {
            "configuration.yaml": """\
script:
  empty_script:
  string_script: abc
  good_script:
    sequence: []
"""
        }
    ],
)
@pytest.mark.usefixtures("mock_hass_config_yaml")
async def test_empty_yaml_script(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an empty or string script in YAML does not fail the others."""
    config = await async_hass_config_yaml(hass)
    assert await async_setup_component(hass, script.DOMAIN, config)

    assert _error_messages(caplog) == [
        "Script with object id 'empty_script' could not be validated and has been"
        " disabled: expected a mapping. Got None",
        "Script with object id 'string_script' could not be validated and has been"
        " disabled: expected a mapping (configuration.yaml, line 3). Got 'abc'",
    ]
    assert await get_repairs(hass, hass_ws_client) == []
    assert hass.states.async_entity_ids(DOMAIN) == ["script.good_script"]
    assert hass.states.get("script.good_script").state == STATE_OFF


@pytest.mark.parametrize("running", ["no", "same", "different"])
async def test_reload_service(hass: HomeAssistant, running) -> None:
    """Verify the reload service."""
    event = "test_event"
    event_flag = asyncio.Event()

    @callback
    def event_handler(event):
        event_flag.set()

    hass.bus.async_listen_once(event, event_handler)
    hass.states.async_set("test.script", "off")

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "test": {
                    "sequence": [
                        {"event": event},
                        {"wait_template": "{{ is_state('test.script', 'on') }}"},
                    ]
                }
            }
        },
    )

    assert hass.states.get(ENTITY_ID) is not None
    assert hass.services.has_service(script.DOMAIN, "test")

    if running != "no":
        _, object_id = split_entity_id(ENTITY_ID)
        await hass.services.async_call(DOMAIN, object_id)
        await asyncio.wait_for(event_flag.wait(), 1)

        assert script.is_on(hass, ENTITY_ID)

    object_id = "test" if running == "same" else "test2"
    with patch(
        "homeassistant.config.load_yaml_config_file",
        return_value={"script": {object_id: {"sequence": [{"delay": {"seconds": 5}}]}}},
    ):
        await hass.services.async_call(DOMAIN, ScriptService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    if running != "same":
        state = hass.states.get(ENTITY_ID)
        assert state.attributes["restored"] is True
        assert not hass.services.has_service(script.DOMAIN, "test")

        assert hass.states.get("script.test2") is not None
        assert hass.services.has_service(script.DOMAIN, "test2")

    else:
        assert hass.states.get(ENTITY_ID) is not None
        assert hass.services.has_service(script.DOMAIN, "test")


async def test_reload_unchanged_does_not_stop(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test that reloading stops any running actions as appropriate."""
    test_entity = "test.entity"

    config = {
        script.DOMAIN: {
            "test": {
                "alias": "hello",
                "description": "world",
                "fields": {"variables": {"name": "field", "description": "text"}},
                "sequence": [
                    {"event": "running"},
                    {"wait_template": "{{ is_state('test.entity', 'goodbye') }}"},
                    {"action": "test.script"},
                ],
            }
        }
    }
    assert await async_setup_component(hass, script.DOMAIN, config)

    assert hass.states.get(ENTITY_ID) is not None
    assert hass.services.has_service(script.DOMAIN, "test")

    running = asyncio.Event()

    @callback
    def running_cb(event):
        running.set()

    hass.bus.async_listen_once("running", running_cb)
    hass.states.async_set(test_entity, "hello")

    # Start the script and wait for it to start
    _, object_id = split_entity_id(ENTITY_ID)
    await hass.services.async_call(DOMAIN, object_id)
    await running.wait()
    assert len(calls) == 0

    # A change of key order which can't affect execution is not a change
    reordered = {
        script.DOMAIN: {"test": dict(reversed(config[script.DOMAIN]["test"].items()))}
    }
    reordered[script.DOMAIN]["test"]["fields"] = {
        "variables": {"description": "text", "name": "field"}
    }
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=reordered,
    ):
        await hass.services.async_call(
            script.DOMAIN, ScriptService.RELOAD, blocking=True
        )

    hass.states.async_set(test_entity, "goodbye")
    await hass.async_block_till_done()

    assert len(calls) == 1


@pytest.mark.parametrize(
    "script_config",
    [
        {
            "test": {
                "sequence": [{"action": "test.script"}],
            }
        },
        # A script using templates
        {
            "test": {
                "sequence": [{"action": "{{ 'test.script' }}"}],
            }
        },
        # A script using blueprint
        {
            "test": {
                "use_blueprint": {
                    "path": "test_service.yaml",
                    "input": {
                        "service_to_call": "test.script",
                    },
                }
            }
        },
        # A script using blueprint with templated input
        {
            "test": {
                "use_blueprint": {
                    "path": "test_service.yaml",
                    "input": {
                        "service_to_call": "{{ 'test.script' }}",
                    },
                }
            }
        },
    ],
)
async def test_reload_unchanged_script(
    hass: HomeAssistant, calls: list[ServiceCall], script_config
) -> None:
    """Test an unmodified script is not reloaded."""
    with patch(
        "homeassistant.components.script.util.ScriptEntity", wraps=ScriptEntity
    ) as script_entity_init:
        config = {script.DOMAIN: [script_config]}
        assert await async_setup_component(hass, script.DOMAIN, config)
        assert hass.states.get(ENTITY_ID) is not None
        assert hass.services.has_service(script.DOMAIN, "test")

        assert script_entity_init.call_count == 1
        script_entity_init.reset_mock()

        # Start the script and wait for it to finish
        _, object_id = split_entity_id(ENTITY_ID)
        await hass.services.async_call(DOMAIN, object_id)
        await hass.async_block_till_done()
        assert len(calls) == 1

        # Reload the scripts without any change
        with patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value=config,
        ):
            await hass.services.async_call(
                script.DOMAIN, ScriptService.RELOAD, blocking=True
            )

        assert script_entity_init.call_count == 0
        script_entity_init.reset_mock()

        # Start the script and wait for it to start
        _, object_id = split_entity_id(ENTITY_ID)
        await hass.services.async_call(DOMAIN, object_id)
        await hass.async_block_till_done()
        assert len(calls) == 2


async def test_reload_script_after_removing_empty_fields(hass: HomeAssistant) -> None:
    """Test a script which is invalid because of empty fields can be fixed."""
    sequence = [{"action": "test.script"}]
    assert await async_setup_component(
        hass,
        script.DOMAIN,
        {script.DOMAIN: {"test": {"fields": None, "sequence": sequence}}},
    )
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={script.DOMAIN: {"test": {"sequence": sequence}}},
    ):
        await hass.services.async_call(
            script.DOMAIN, ScriptService.RELOAD, blocking=True
        )

    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_reload_script_with_reordered_variables(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test a script is reloaded when only the order of its variables changes."""

    def _config(variables: dict[str, Any]) -> dict[str, Any]:
        return {
            script.DOMAIN: {
                "test": {
                    "variables": variables,
                    "sequence": [
                        {"action": "test.script", "data": {"value": "{{ second }}"}}
                    ],
                }
            }
        }

    first = {"first": 1}
    second = {"second": "{{ first | default('undefined') }}"}
    assert await async_setup_component(
        hass, script.DOMAIN, _config({**second, **first})
    )
    await hass.services.async_call(DOMAIN, "test", blocking=True)
    assert calls[-1].data == {"value": "undefined"}

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=_config({**first, **second}),
    ):
        await hass.services.async_call(
            script.DOMAIN, ScriptService.RELOAD, blocking=True
        )

    await hass.services.async_call(DOMAIN, "test", blocking=True)
    assert calls[-1].data == {"value": 1}


@pytest.mark.parametrize(
    ("domain", "feature", "feature_value"),
    [
        pytest.param("cover", "CoverEntityFeature.OPEN", 1, id="cover"),
        pytest.param(
            "assist_satellite",
            "AssistSatelliteEntityFeature.START_CONVERSATION",
            2,
            id="assist-satellite",
        ),
    ],
)
async def test_field_selector_imports_run_in_executor(
    hass: HomeAssistant,
    calls: list[ServiceCall],
    domain: str,
    feature: str,
    feature_value: int,
) -> None:
    """Import field selector feature enums without blocking the event loop."""
    loop_thread = threading.get_ident()
    import_threads: list[int] = []

    def import_module(name: str) -> ModuleType:
        import_threads.append(threading.get_ident())
        return importlib.import_module(name)

    selector._entity_feature_flag.cache_clear()
    with patch(
        "homeassistant.helpers.selector.importlib",
        Mock(import_module=import_module),
    ):
        assert await async_setup_component(
            hass,
            DOMAIN,
            {
                DOMAIN: {
                    "test": {
                        "fields": {
                            "target": {
                                "selector": {
                                    "entity": {
                                        "filter": [
                                            {
                                                "domain": domain,
                                                "supported_features": [
                                                    f"{domain}.{feature}"
                                                ],
                                            }
                                        ]
                                    }
                                }
                            }
                        },
                        "variables": {"position": "{{ 42 }}"},
                        "sequence": [
                            {
                                "action": "test.script",
                                "data": {"position": "{{ position }}"},
                            }
                        ],
                    }
                }
            },
        )

    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    assert import_threads
    assert loop_thread not in import_threads
    await hass.services.async_call(DOMAIN, "test", blocking=True)
    assert len(calls) == 1
    assert calls[0].data == {"position": 42}
    descriptions = await async_get_all_descriptions(hass)
    assert descriptions[DOMAIN]["test"]["fields"]["target"]["selector"] == {
        "entity": {
            "filter": [{"domain": [domain], "supported_features": [feature_value]}],
            "multiple": False,
            "reorder": False,
        }
    }


async def test_service_descriptions(hass: HomeAssistant) -> None:
    """Test that service descriptions are loaded and reloaded correctly."""
    # Test 1: has "description" but no "fields"
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "test": {
                    "description": "test description",
                    "sequence": [{"delay": {"seconds": 5}}],
                }
            }
        },
    )

    descriptions = await async_get_all_descriptions(hass)

    assert descriptions[DOMAIN]["test"]["name"] == "test"
    assert descriptions[DOMAIN]["test"]["description"] == "test description"
    assert not descriptions[DOMAIN]["test"]["fields"]

    # Test 2: has "fields" but no "description"
    with patch(
        "homeassistant.config.load_yaml_config_file",
        return_value={
            "script": {
                "test": {
                    "fields": {
                        "test_param": {
                            "description": "test_param description",
                            "example": "test_param example",
                        }
                    },
                    "sequence": [{"delay": {"seconds": 5}}],
                }
            }
        },
    ):
        await hass.services.async_call(DOMAIN, ScriptService.RELOAD, blocking=True)

    descriptions = await async_get_all_descriptions(hass)

    assert descriptions[script.DOMAIN]["test"]["description"] == ""
    assert (
        descriptions[script.DOMAIN]["test"]["fields"]["test_param"]["description"]
        == "test_param description"
    )
    assert (
        descriptions[script.DOMAIN]["test"]["fields"]["test_param"]["example"]
        == "test_param example"
    )

    # Test 3: has "alias" that will be used as "name"
    with patch(
        "homeassistant.config.load_yaml_config_file",
        return_value={
            "script": {
                "test_name": {
                    "alias": "ABC",
                    "sequence": [{"delay": {"seconds": 5}}],
                }
            }
        },
    ):
        await hass.services.async_call(DOMAIN, ScriptService.RELOAD, blocking=True)

    descriptions = await async_get_all_descriptions(hass)

    assert descriptions[DOMAIN]["test_name"]["name"] == "ABC"


async def test_shared_context(hass: HomeAssistant) -> None:
    """Test that the shared context is passed down the chain."""
    event = "test_event"
    context = Context()

    event_mock = Mock()
    run_mock = Mock()
    started_flag = asyncio.Event()

    @callback
    def event_started(event):
        event_mock(event)
        started_flag.set()

    hass.bus.async_listen(event, event_started)
    hass.bus.async_listen(EVENT_SCRIPT_STARTED, callback(run_mock))

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "test": {
                    "sequence": [
                        {"event": event},
                        {"wait_template": "{{ is_state('test.script', 'on') }}"},
                    ]
                }
            }
        },
    )

    await hass.services.async_call(
        DOMAIN, ScriptService.TURN_ON, {TargetKey.ENTITY_ID: ENTITY_ID}, context=context
    )
    await asyncio.wait_for(started_flag.wait(), 1)

    assert event_mock.call_count == 1
    assert run_mock.call_count == 1

    args, _kwargs = run_mock.call_args
    assert args[0].context == context
    # Ensure event data has all attributes set
    assert args[0].data.get(ATTR_NAME) == "test"
    assert args[0].data.get(ATTR_ENTITY_ID) == "script.test"

    # Ensure context carries through the event
    args, _kwargs = event_mock.call_args
    assert args[0].context == context

    # Ensure the script state shares the same context
    state = hass.states.get("script.test")
    assert state is not None
    assert state.context == context

    # Stopping the script is attributed to whoever asked for the stop
    stop_context = Context()
    await hass.services.async_call(
        DOMAIN,
        ScriptService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        context=stop_context,
    )
    await hass.async_block_till_done()

    assert not script.is_on(hass, ENTITY_ID)
    assert hass.states.get(ENTITY_ID).context is stop_context


@pytest.mark.parametrize(
    "callee_action",
    [
        pytest.param({"action": "script.callee"}, id="wait"),
        pytest.param(
            {"action": "script.turn_on", "target": {"entity_id": "script.callee"}},
            id="no_wait",
        ),
    ],
)
async def test_script_started_event_trace_ids(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    callee_action: dict[str, Any],
) -> None:
    """Test the script started event identifies the trace of its run."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "caller": {"sequence": [callee_action, callee_action]},
                "callee": {"sequence": {"event": "callee_event"}, "mode": "parallel"},
            }
        },
    )
    started_events = async_capture_events(hass, EVENT_SCRIPT_STARTED)
    context = Context()

    await hass.services.async_call(DOMAIN, "caller", blocking=True, context=context)
    await hass.async_block_till_done()

    client = await hass_ws_client()
    await client.send_json_auto_id({"type": "trace/list", "domain": DOMAIN})
    response = await client.receive_json()
    assert response["success"]
    traces = response["result"]
    assert [trace["item_id"] for trace in traces] == ["caller", "callee", "callee"]

    # All runs share one context, only the run id tells them apart
    assert [(event.context.id, event.data) for event in started_events] == [
        (
            context.id,
            {
                ATTR_NAME: "caller",
                ATTR_ENTITY_ID: "script.caller",
                "item_id": "caller",
                "run_id": traces[0]["run_id"],
            },
        ),
        (
            context.id,
            {
                ATTR_NAME: "callee",
                ATTR_ENTITY_ID: "script.callee",
                "item_id": "callee",
                "run_id": traces[1]["run_id"],
            },
        ),
        (
            context.id,
            {
                ATTR_NAME: "callee",
                ATTR_ENTITY_ID: "script.callee",
                "item_id": "callee",
                "run_id": traces[2]["run_id"],
            },
        ),
    ]


@pytest.mark.parametrize(
    ("script_mode", "script_executions"),
    [
        pytest.param({"mode": "single"}, ["finished", "failed_single"], id="single"),
        pytest.param(
            {"mode": "parallel", "max": 2},
            ["finished", "finished", "failed_max_runs"],
            id="max_runs",
        ),
        pytest.param({"mode": "queued"}, ["finished", "finished"], id="queued"),
        pytest.param({"mode": "restart"}, ["cancelled", "finished"], id="restart"),
    ],
)
async def test_script_started_event_script_modes(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    script_mode: dict[str, Any],
    script_executions: list[str],
) -> None:
    """Test every run fires a started event with its run id, also rejected runs."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test": {
                    "sequence": [
                        {"wait_template": "{{ is_state('switch.test', 'off') }}"},
                        {"event": "test_done"},
                    ],
                    **script_mode,
                }
            }
        },
    )
    started: list[tuple[str, str]] = []

    @callback
    def record_started(event: Event) -> None:
        # The script state shows whether the event fired before the run started
        started.append((event.data["run_id"], hass.states.get(ENTITY_ID).state))

    hass.bus.async_listen(EVENT_SCRIPT_STARTED, record_started)
    hass.states.async_set("switch.test", STATE_ON)

    for _ in script_executions:
        await hass.services.async_call(DOMAIN, "test")
    hass.states.async_set("switch.test", STATE_OFF)
    await hass.async_block_till_done()

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {"type": "trace/list", "domain": DOMAIN, "item_id": "test"}
    )
    response = await client.receive_json()
    assert response["success"]
    traces = response["result"]
    assert [trace["script_execution"] for trace in traces] == script_executions
    assert [run_id for run_id, _ in started] == [trace["run_id"] for trace in traces]
    # Only the first run found the script idle; its event fired before it started
    assert [state for _, state in started] == [STATE_OFF] + [STATE_ON] * (
        len(traces) - 1
    )


async def test_logging_script_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test logging script error."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {"script": {"hello": {"sequence": [{"action": "non.existing"}]}}},
    )
    with pytest.raises(ServiceNotFound) as err:
        await hass.services.async_call(DOMAIN, "hello", blocking=True)

    assert err.value.domain == "non"
    assert err.value.service == "existing"
    assert "Error executing script" in caplog.text


@pytest.mark.parametrize(
    ("script_config", "mock_service_kwargs", "error_message"),
    [
        pytest.param(
            {"sequence": [{"action": "test.script"}]},
            {"schema": probatio.Schema({probatio.Required("volume_level"): float})},
            "test: Error executing script. Invalid data for call_service at pos 1: "
            "required key not provided at 'volume_level'",
            id="invalid_action_data",
        ),
        pytest.param(
            {"sequence": [{"action": "test.script"}]},
            {"raise_exception": ValueError("Boom")},
            "test: Error executing script. Unexpected error for call_service "
            "at pos 1: Boom",
            id="unexpected_action_error",
        ),
        pytest.param(
            {
                "variables": {"value": "{{ 1 / 0 }}"},
                "sequence": [{"action": "test.script"}],
            },
            {},
            "test: Error rendering variables: ZeroDivisionError: division by zero",
            id="variables_error",
        ),
    ],
)
async def test_turn_on_logs_error_of_run_once(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    script_config: dict[str, Any],
    mock_service_kwargs: dict[str, Any],
    error_message: str,
) -> None:
    """Test only the script logs the error of a run script.turn_on doesn't wait for."""
    async_mock_service(hass, "test", "script", **mock_service_kwargs)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"test": script_config}})

    async with asyncio.timeout(1):
        await hass.services.async_call(
            DOMAIN,
            ScriptService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    await hass.async_block_till_done()
    # The exception of a task is reported when the task is garbage collected
    gc.collect()
    await asyncio.sleep(0)

    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
    ] == [error_message]


@pytest.mark.parametrize(
    ("script_config", "runs", "warning_msg"),
    [
        pytest.param({"mode": "single"}, 1, "Already running", id="single"),
        pytest.param(
            {"mode": "parallel", "max": 2},
            2,
            "Maximum number of runs exceeded",
            id="parallel",
        ),
        pytest.param(
            {"mode": "queued", "max": 2},
            2,
            "Maximum number of runs exceeded",
            id="queued",
        ),
    ],
)
async def test_turn_on_does_not_wait_for_running_script(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    script_config: dict[str, Any],
    runs: int,
    warning_msg: str,
) -> None:
    """Test script.turn_on returns when the script mode does not allow a new run."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test": {
                    **script_config,
                    "sequence": [{"wait_template": "{{ false }}"}],
                }
            }
        },
    )

    for _ in range(runs):
        await hass.services.async_call(
            DOMAIN,
            ScriptService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert (
        hass.states.get(ENTITY_ID).attributes[ScriptEntityStateAttribute.CURRENT]
        == runs
    )

    async with asyncio.timeout(1):
        await hass.services.async_call(
            DOMAIN,
            ScriptService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert warning_msg in caplog.text
    assert (
        hass.states.get(ENTITY_ID).attributes[ScriptEntityStateAttribute.CURRENT]
        == runs
    )

    await hass.services.async_call(
        DOMAIN, ScriptService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_turning_no_scripts_off(hass: HomeAssistant) -> None:
    """Test it is possible to turn two scripts off."""
    assert await async_setup_component(hass, DOMAIN, {})

    # Testing it doesn't raise
    await hass.services.async_call(
        DOMAIN, ScriptService.TURN_OFF, {"entity_id": []}, blocking=True
    )


async def test_async_get_descriptions_script(hass: HomeAssistant) -> None:
    """Test async_set_service_schema for the script integration."""
    script_config = {
        DOMAIN: {
            "test1": {"sequence": [{"action": "homeassistant.restart"}]},
            "test2": {
                "description": "test2",
                "fields": {
                    "param": {
                        "description": "param_description",
                        "example": "param_example",
                    }
                },
                "sequence": [{"action": "homeassistant.restart"}],
            },
        }
    }

    await async_setup_component(hass, DOMAIN, script_config)
    descriptions = await async_get_all_descriptions(hass)

    assert descriptions[DOMAIN]["test1"]["description"] == ""
    assert not descriptions[DOMAIN]["test1"]["fields"]

    assert descriptions[DOMAIN]["test2"]["description"] == "test2"
    assert (
        descriptions[DOMAIN]["test2"]["fields"]["param"]["description"]
        == "param_description"
    )
    assert (
        descriptions[DOMAIN]["test2"]["fields"]["param"]["example"] == "param_example"
    )


async def test_extraction_functions_not_setup(hass: HomeAssistant) -> None:
    """Test extraction functions when script is not setup."""
    assert script.scripts_with_area(hass, "area-in-both") == []
    assert script.areas_in_script(hass, "script.test") == []
    assert script.scripts_with_blueprint(hass, "blabla.yaml") == []
    assert script.blueprint_in_script(hass, "script.test") is None
    assert script.scripts_with_device(hass, "device-in-both") == []
    assert script.devices_in_script(hass, "script.test") == []
    assert script.scripts_with_entity(hass, "light.in_both") == []
    assert script.entities_in_script(hass, "script.test") == []
    assert script.scripts_with_floor(hass, "floor-in-both") == []
    assert script.floors_in_script(hass, "script.test") == []
    assert script.scripts_with_label(hass, "label-in-both") == []
    assert script.labels_in_script(hass, "script.test") == []


async def test_extraction_functions_unknown_script(hass: HomeAssistant) -> None:
    """Test extraction functions for an unknown script."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert script.labels_in_script(hass, "script.unknown") == []
    assert script.floors_in_script(hass, "script.unknown") == []
    assert script.areas_in_script(hass, "script.unknown") == []
    assert script.blueprint_in_script(hass, "script.unknown") is None
    assert script.devices_in_script(hass, "script.unknown") == []
    assert script.entities_in_script(hass, "script.unknown") == []


async def test_extraction_functions_unavailable_script(hass: HomeAssistant) -> None:
    """Test extraction functions for an unknown automation."""
    entity_id = "script.test1"
    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"test1": {}}},
    )
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert script.scripts_with_area(hass, "area-in-both") == []
    assert script.areas_in_script(hass, entity_id) == []
    assert script.scripts_with_blueprint(hass, "blabla.yaml") == []
    assert script.blueprint_in_script(hass, entity_id) is None
    assert script.scripts_with_device(hass, "device-in-both") == []
    assert script.devices_in_script(hass, entity_id) == []
    assert script.scripts_with_entity(hass, "light.in_both") == []
    assert script.entities_in_script(hass, entity_id) == []
    assert script.scripts_with_floor(hass, "floor-in-both") == []
    assert script.floors_in_script(hass, entity_id) == []
    assert script.scripts_with_label(hass, "label-in-both") == []
    assert script.labels_in_script(hass, entity_id) == []


async def test_extraction_functions(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test extraction functions."""
    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)

    device_in_both = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:02")},
    )
    device_in_last = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:03")},
    )

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test1": {
                    "sequence": [
                        {
                            "action": "test.script",
                            "data": {"entity_id": "light.in_both"},
                        },
                        {
                            "action": "test.script",
                            "data": {"entity_id": "light.in_first"},
                        },
                        {
                            "entity_id": "light.device_in_both",
                            "domain": "light",
                            "type": "turn_on",
                            "device_id": device_in_both.id,
                        },
                        {
                            "action": "test.test",
                            "target": {"area_id": "area-in-both"},
                        },
                        {
                            "action": "test.test",
                            "target": {"floor_id": "floor-in-both"},
                        },
                        {
                            "action": "test.test",
                            "target": {"label_id": "label-in-both"},
                        },
                    ]
                },
                "test2": {
                    "sequence": [
                        {
                            "action": "test.script",
                            "data": {"entity_id": "light.in_both"},
                        },
                        {
                            "condition": "state",
                            "entity_id": "sensor.condition",
                            "state": "100",
                        },
                        {"scene": "scene.hello"},
                        {
                            "entity_id": "light.device_in_both",
                            "domain": "light",
                            "type": "turn_on",
                            "device_id": device_in_both.id,
                        },
                        {
                            "entity_id": "light.device_in_last",
                            "domain": "light",
                            "type": "turn_on",
                            "device_id": device_in_last.id,
                        },
                    ],
                },
                "test3": {
                    "sequence": [
                        {
                            "action": "test.script",
                            "data": {"entity_id": "light.in_both"},
                        },
                        {
                            "condition": "state",
                            "entity_id": "sensor.condition",
                            "state": "100",
                        },
                        {"scene": "scene.hello"},
                        {
                            "action": "test.test",
                            "target": {"area_id": "area-in-both"},
                        },
                        {
                            "action": "test.test",
                            "target": {"area_id": "area-in-last"},
                        },
                        {
                            "action": "test.test",
                            "target": {"floor_id": "floor-in-both"},
                        },
                        {
                            "action": "test.test",
                            "target": {"floor_id": "floor-in-last"},
                        },
                        {
                            "action": "test.test",
                            "target": {"label_id": "label-in-both"},
                        },
                        {
                            "action": "test.test",
                            "target": {"label_id": "label-in-last"},
                        },
                    ],
                },
            }
        },
    )

    assert set(script.scripts_with_entity(hass, "light.in_both")) == {
        "script.test1",
        "script.test2",
        "script.test3",
    }
    assert set(script.entities_in_script(hass, "script.test1")) == {
        "light.device_in_both",
        "light.in_both",
        "light.in_first",
    }
    assert set(script.scripts_with_device(hass, device_in_both.id)) == {
        "script.test1",
        "script.test2",
    }
    assert set(script.devices_in_script(hass, "script.test2")) == {
        device_in_both.id,
        device_in_last.id,
    }
    assert set(script.scripts_with_area(hass, "area-in-both")) == {
        "script.test1",
        "script.test3",
    }
    assert set(script.areas_in_script(hass, "script.test3")) == {
        "area-in-both",
        "area-in-last",
    }
    assert set(script.scripts_with_floor(hass, "floor-in-both")) == {
        "script.test1",
        "script.test3",
    }
    assert set(script.floors_in_script(hass, "script.test3")) == {
        "floor-in-both",
        "floor-in-last",
    }
    assert set(script.scripts_with_label(hass, "label-in-both")) == {
        "script.test1",
        "script.test3",
    }
    assert set(script.labels_in_script(hass, "script.test3")) == {
        "label-in-both",
        "label-in-last",
    }
    assert script.blueprint_in_script(hass, "script.test3") is None


async def test_extraction_functions_exclude(hass: HomeAssistant) -> None:
    """Test extraction functions report IDs in a target exclude block."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test1": {
                    "sequence": [
                        {
                            "action": "test.test",
                            "target": {
                                "area_id": "area-targeted",
                                "exclude": {
                                    "entity_id": "light.excluded",
                                    "device_id": "device-excluded",
                                    "area_id": "area-excluded",
                                    "floor_id": "floor-excluded",
                                    "label_id": "label-excluded",
                                },
                            },
                        },
                    ]
                },
            }
        },
    )

    assert script.entities_in_script(hass, "script.test1") == ["light.excluded"]
    assert script.devices_in_script(hass, "script.test1") == ["device-excluded"]
    assert set(script.areas_in_script(hass, "script.test1")) == {
        "area-targeted",
        "area-excluded",
    }
    assert script.floors_in_script(hass, "script.test1") == ["floor-excluded"]
    assert script.labels_in_script(hass, "script.test1") == ["label-excluded"]
    assert script.scripts_with_entity(hass, "light.excluded") == ["script.test1"]
    assert script.scripts_with_device(hass, "device-excluded") == ["script.test1"]
    assert script.scripts_with_area(hass, "area-excluded") == ["script.test1"]
    assert script.scripts_with_floor(hass, "floor-excluded") == ["script.test1"]
    assert script.scripts_with_label(hass, "label-excluded") == ["script.test1"]


async def test_config_basic(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test passing info in config."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "test_script": {
                    "alias": "Script Name",
                    "icon": "mdi:party",
                    "sequence": [],
                }
            }
        },
    )

    test_script = hass.states.get("script.test_script")
    assert test_script.name == "Script Name"
    assert test_script.attributes["icon"] == "mdi:party"

    entry = entity_registry.async_get("script.test_script")
    assert entry
    assert entry.unique_id == "test_script"


async def test_config_multiple_domains(hass: HomeAssistant) -> None:
    """Test splitting configuration over multiple domains."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "first_script": {
                    "alias": "Main domain",
                    "sequence": [],
                }
            },
            "script second": {
                "second_script": {
                    "alias": "Secondary domain",
                    "sequence": [],
                }
            },
        },
    )

    test_script = hass.states.get("script.first_script")
    assert test_script
    assert test_script.name == "Main domain"

    test_script = hass.states.get("script.second_script")
    assert test_script
    assert test_script.name == "Secondary domain"


async def test_logbook_humanify_script_started_event(hass: HomeAssistant) -> None:
    """Test humanifying script started event."""
    mock_recorder_loaded(hass)
    await async_setup_component(hass, DOMAIN, {})
    await async_setup_component(hass, "logbook", {})
    await hass.async_block_till_done()

    event1, event2 = mock_humanify(
        hass,
        [
            MockRow(
                EVENT_SCRIPT_STARTED,
                {ATTR_ENTITY_ID: "script.hello", ATTR_NAME: "Hello Script"},
            ),
            MockRow(
                EVENT_SCRIPT_STARTED,
                {
                    ATTR_ENTITY_ID: "script.bye",
                    ATTR_NAME: "Bye Script",
                    "item_id": "bye",
                    "run_id": "0123456789abcdef0123456789abcdef",
                },
            ),
        ],
    )

    assert event1["name"] == "Hello Script"
    assert event1["domain"] == "script"
    assert event1["message"] == "started"
    assert event1["entity_id"] == "script.hello"
    assert "item_id" not in event1
    assert "run_id" not in event1

    assert event2["name"] == "Bye Script"
    assert event2["domain"] == "script"
    assert event2["message"] == "started"
    assert event2["entity_id"] == "script.bye"
    assert event2["item_id"] == "bye"
    assert event2["run_id"] == "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize("concurrently", [False, True])
async def test_concurrent_script(hass: HomeAssistant, concurrently) -> None:
    """Test calling script concurrently or not."""
    if concurrently:
        call_script_2 = {
            "action": "script.turn_on",
            "data": {"entity_id": "script.script2"},
        }
    else:
        call_script_2 = {"action": "script.script2"}
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "script1": {
                    "mode": "parallel",
                    "sequence": [
                        call_script_2,
                        {
                            "wait_template": (
                                "{{ is_state('input_boolean.test1', 'on') }}"
                            )
                        },
                        {"action": "test.script", "data": {"value": "script1"}},
                    ],
                },
                "script2": {
                    "mode": "parallel",
                    "sequence": [
                        {"action": "test.script", "data": {"value": "script2a"}},
                        {
                            "wait_template": (
                                "{{ is_state('input_boolean.test2', 'on') }}"
                            )
                        },
                        {"action": "test.script", "data": {"value": "script2b"}},
                    ],
                },
            }
        },
    )

    service_called = asyncio.Event()
    service_values = []

    async def async_service_handler(service):
        nonlocal service_values
        service_values.append(service.data.get("value"))
        service_called.set()

    hass.services.async_register("test", "script", async_service_handler)
    hass.states.async_set("input_boolean.test1", "off")
    hass.states.async_set("input_boolean.test2", "off")

    await hass.services.async_call(DOMAIN, "script1")
    await asyncio.wait_for(service_called.wait(), 1)
    service_called.clear()

    assert service_values[-1] == "script2a"
    assert script.is_on(hass, "script.script1")
    assert script.is_on(hass, "script.script2")

    if not concurrently:
        hass.states.async_set("input_boolean.test2", "on")
        await asyncio.wait_for(service_called.wait(), 1)
        service_called.clear()

        assert service_values[-1] == "script2b"

    hass.states.async_set("input_boolean.test1", "on")
    await asyncio.wait_for(service_called.wait(), 1)
    service_called.clear()

    assert service_values[-1] == "script1"
    assert concurrently == script.is_on(hass, "script.script2")

    if concurrently:
        hass.states.async_set("input_boolean.test2", "on")
        await asyncio.wait_for(service_called.wait(), 1)
        service_called.clear()

        assert service_values[-1] == "script2b"

    await hass.async_block_till_done()

    assert not script.is_on(hass, "script.script1")
    assert not script.is_on(hass, "script.script2")


async def test_script_variables(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test defining scripts."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "script1": {
                    "variables": {
                        "this_variable": "{{this.entity_id}}",
                        "test_var": "from_config",
                        "templated_config_var": (
                            "{{ var_from_service | default('config-default') }}"
                        ),
                    },
                    "sequence": [
                        {
                            "action": "test.script",
                            "data": {
                                "value": "{{ test_var }}",
                                "templated_config_var": "{{ templated_config_var }}",
                                "this_template": "{{this.entity_id}}",
                                "this_variable": "{{this_variable}}",
                            },
                        },
                    ],
                },
                "script2": {
                    "variables": {
                        "test_var": "from_config",
                    },
                    "sequence": [
                        {
                            "action": "test.script",
                            "data": {
                                "value": "{{ test_var }}",
                            },
                        },
                    ],
                },
                "script3": {
                    "variables": {
                        "test_var": "{{ break + 1 }}",
                    },
                    "sequence": [
                        {
                            "action": "test.script",
                            "data": {
                                "value": "{{ test_var }}",
                            },
                        },
                    ],
                },
            }
        },
    )

    mock_calls = async_mock_service(hass, "test", "script")

    await hass.services.async_call(
        DOMAIN, "script1", {"var_from_service": "hello"}, blocking=True
    )

    assert len(mock_calls) == 1
    assert mock_calls[0].data["value"] == "from_config"
    assert mock_calls[0].data["templated_config_var"] == "hello"
    # Verify this available to all templates
    assert mock_calls[0].data.get("this_template") == "script.script1"
    # Verify this available during trigger variables rendering
    assert mock_calls[0].data.get("this_variable") == "script.script1"

    await hass.services.async_call(
        DOMAIN, "script1", {"test_var": "from_service"}, blocking=True
    )

    assert len(mock_calls) == 2
    assert mock_calls[1].data["value"] == "from_service"
    assert mock_calls[1].data["templated_config_var"] == "config-default"

    # Call script with vars but no templates in it
    await hass.services.async_call(
        DOMAIN, "script2", {"test_var": "from_service"}, blocking=True
    )

    assert len(mock_calls) == 3
    assert mock_calls[2].data["value"] == "from_service"

    assert "Error rendering variables" not in caplog.text
    with pytest.raises(TemplateError):
        await hass.services.async_call(DOMAIN, "script3", blocking=True)
    assert "Error rendering variables" in caplog.text
    assert len(mock_calls) == 3

    await hass.services.async_call(DOMAIN, "script3", {"break": 0}, blocking=True)

    assert len(mock_calls) == 4
    assert mock_calls[3].data["value"] == 1


async def test_script_this_var_always(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test script has reference to this even without variables."""

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "script1": {
                    "sequence": [
                        {
                            "action": "test.script",
                            "data": {
                                "this_template": "{{this.entity_id}}",
                            },
                        },
                    ],
                },
            },
        },
    )
    mock_calls = async_mock_service(hass, "test", "script")

    await hass.services.async_call(DOMAIN, "script1", blocking=True)

    assert len(mock_calls) == 1
    # Verify this available to all templates
    assert mock_calls[0].data.get("this_template") == "script.script1"
    assert "Error rendering variables" not in caplog.text


async def test_script_restore_last_triggered(hass: HomeAssistant) -> None:
    """Test if last triggered is restored on start."""
    time = dt_util.utcnow()
    mock_restore_cache(
        hass,
        (
            State("script.no_last_triggered", STATE_OFF),
            State("script.last_triggered", STATE_OFF, {"last_triggered": time}),
        ),
    )
    hass.set_state(CoreState.starting)

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "no_last_triggered": {
                    "sequence": [{"delay": {"seconds": 5}}],
                },
                "last_triggered": {
                    "sequence": [{"delay": {"seconds": 5}}],
                },
            },
        },
    )

    state = hass.states.get("script.no_last_triggered")
    assert state
    assert state.attributes[ScriptEntityStateAttribute.LAST_TRIGGERED] is None

    state = hass.states.get("script.last_triggered")
    assert state
    assert state.attributes[ScriptEntityStateAttribute.LAST_TRIGGERED] == time


@pytest.mark.parametrize(
    ("script_mode", "warning_msg"),
    [
        (SCRIPT_MODE_PARALLEL, "Maximum number of runs exceeded"),
        (SCRIPT_MODE_QUEUED, "Disallowed recursion detected"),
        (SCRIPT_MODE_RESTART, "Disallowed recursion detected"),
        (SCRIPT_MODE_SINGLE, "Already running"),
    ],
)
async def test_recursive_script(
    hass: HomeAssistant, script_mode, warning_msg, caplog: pytest.LogCaptureFixture
) -> None:
    """Test recursive script calls does not deadlock."""
    # Make sure we cover all script modes
    assert [
        SCRIPT_MODE_PARALLEL,
        SCRIPT_MODE_QUEUED,
        SCRIPT_MODE_RESTART,
        SCRIPT_MODE_SINGLE,
    ] == SCRIPT_MODE_CHOICES

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "script1": {
                    "mode": script_mode,
                    "sequence": [
                        {"action": "script.script1"},
                        {"action": "test.script"},
                    ],
                },
            }
        },
    )

    service_called = asyncio.Event()

    async def async_service_handler(service):
        service_called.set()

    hass.services.async_register("test", "script", async_service_handler)

    await hass.services.async_call(DOMAIN, "script1")
    await asyncio.wait_for(service_called.wait(), 1)

    assert warning_msg in caplog.text


@pytest.mark.parametrize(
    ("script_mode", "warning_msg"),
    [
        (SCRIPT_MODE_PARALLEL, "Maximum number of runs exceeded"),
        (SCRIPT_MODE_QUEUED, "Disallowed recursion detected"),
        (SCRIPT_MODE_RESTART, "Disallowed recursion detected"),
        (SCRIPT_MODE_SINGLE, "Already running"),
    ],
)
async def test_recursive_script_indirect(
    hass: HomeAssistant, script_mode, warning_msg, caplog: pytest.LogCaptureFixture
) -> None:
    """Test recursive script calls does not deadlock."""
    # Make sure we cover all script modes
    assert [
        SCRIPT_MODE_PARALLEL,
        SCRIPT_MODE_QUEUED,
        SCRIPT_MODE_RESTART,
        SCRIPT_MODE_SINGLE,
    ] == SCRIPT_MODE_CHOICES

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "script1": {
                    "mode": script_mode,
                    "sequence": [
                        {"action": "script.script2"},
                    ],
                },
                "script2": {
                    "mode": script_mode,
                    "sequence": [
                        {"action": "script.script3"},
                    ],
                },
                "script3": {
                    "mode": script_mode,
                    "sequence": [
                        {"action": "script.script4"},
                    ],
                },
                "script4": {
                    "mode": script_mode,
                    "sequence": [
                        {"action": "script.script1"},
                        {"action": "test.script"},
                    ],
                },
            }
        },
    )

    service_called = asyncio.Event()

    async def async_service_handler(service):
        service_called.set()

    hass.services.async_register("test", "script", async_service_handler)

    await hass.services.async_call(DOMAIN, "script1")
    await asyncio.wait_for(service_called.wait(), 1)

    assert warning_msg in caplog.text


@pytest.mark.parametrize(
    "script_mode", [SCRIPT_MODE_PARALLEL, SCRIPT_MODE_QUEUED, SCRIPT_MODE_RESTART]
)
@pytest.mark.parametrize("wait_for_stop_scripts_after_shutdown", [True])
async def test_recursive_script_turn_on(
    hass: HomeAssistant, script_mode, caplog: pytest.LogCaptureFixture
) -> None:
    """Test script turning itself on.

    - Illegal recursion detection should not be triggered
    - Home Assistant should not hang on shut down
    - SCRIPT_MODE_SINGLE is not relevant because suca script can't turn itself on
    """
    # Make sure we cover all script modes
    assert [
        SCRIPT_MODE_PARALLEL,
        SCRIPT_MODE_QUEUED,
        SCRIPT_MODE_RESTART,
        SCRIPT_MODE_SINGLE,
    ] == SCRIPT_MODE_CHOICES
    stop_scripts_at_shutdown_called = asyncio.Event()
    real_stop_scripts_at_shutdown = _async_stop_scripts_at_shutdown

    async def stop_scripts_at_shutdown(*args):
        await real_stop_scripts_at_shutdown(*args)
        stop_scripts_at_shutdown_called.set()

    with patch(
        "homeassistant.helpers.script._async_stop_scripts_at_shutdown",
        wraps=stop_scripts_at_shutdown,
    ):
        assert await async_setup_component(
            hass,
            script.DOMAIN,
            {
                script.DOMAIN: {
                    "script1": {
                        "mode": script_mode,
                        "sequence": [
                            {
                                "choose": {
                                    "conditions": {
                                        "condition": "template",
                                        "value_template": "{{ request == 'step_2' }}",
                                    },
                                    "sequence": {"action": "test.script_done"},
                                },
                                "default": {
                                    "action": "script.turn_on",
                                    "data": {
                                        "entity_id": "script.script1",
                                        "variables": {"request": "step_2"},
                                    },
                                },
                            },
                            {
                                "action": "script.turn_on",
                                "data": {"entity_id": "script.script1"},
                            },
                        ],
                    }
                }
            },
        )

        service_called = asyncio.Event()

        async def async_service_handler(service):
            if service.service == "script_done":
                service_called.set()

        hass.services.async_register("test", "script_done", async_service_handler)

        await hass.services.async_call(DOMAIN, "script1")
        await asyncio.wait_for(service_called.wait(), 1)

        # Trigger 1st stage script shutdown
        hass.set_state(CoreState.stopping)
        hass.bus.async_fire("homeassistant_stop")
        await asyncio.wait_for(stop_scripts_at_shutdown_called.wait(), 1)

        # Trigger 2nd stage script shutdown
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=90))
        await hass.async_block_till_done()

        assert "Disallowed recursion detected" not in caplog.text


async def test_setup_with_duplicate_scripts(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test setup with duplicate configs."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script one": {
                "duplicate": {
                    "sequence": [],
                },
            },
            "script two": {
                "duplicate": {
                    "sequence": [],
                },
            },
        },
    )
    assert "Duplicate script detected with name: 'duplicate'" in caplog.text
    assert len(hass.states.async_entity_ids(DOMAIN)) == 1


@pytest.mark.parametrize(
    "sequence",
    [
        pytest.param([{"action": "light.turn_on"}], id="action"),
        pytest.param(
            [
                {"service": "light.turn_on"},
                {"if": [], "then": [{"service": "light.turn_on"}]},
            ],
            id="legacy_service",
        ),
    ],
)
async def test_websocket_config(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, sequence: list[Any]
) -> None:
    """Test config command gives the config as it was written."""
    config = {
        "alias": "hello",
        "sequence": sequence,
    }
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "hello": copy.deepcopy(config),
            },
        },
    )
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 5,
            "type": "script/config",
            "entity_id": "script.hello",
        }
    )

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"config": config}

    await client.send_json(
        {
            "id": 6,
            "type": "script/config",
            "entity_id": "script.not_exist",
        }
    )

    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "not_found"


async def test_websocket_config_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test config command requires admin."""
    config = {
        "alias": "hello",
        "sequence": [{"action": "light.turn_on"}],
    }
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "hello": config,
            },
        },
    )
    client = await hass_ws_client(hass, hass_read_only_access_token)
    await client.send_json(
        {
            "id": 5,
            "type": "script/config",
            "entity_id": "script.hello",
        }
    )

    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"


async def test_script_service_changed_entity_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the script service works for scripts with overridden entity_id."""
    entry = entity_registry.async_get_or_create("script", "script", "test")
    entry = entity_registry.async_update_entity(
        entry.entity_id, new_entity_id="script.custom_entity_id"
    )
    assert entry.entity_id == "script.custom_entity_id"

    calls = []
    called = asyncio.Event()

    @callback
    def record_call(service):
        """Add recorded event to set."""
        calls.append(service)
        called.set()

    hass.services.async_register("test", "script", record_call)

    # Make sure the service of a script with overridden entity_id works
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "test": {
                    "sequence": [
                        {
                            "action": "test.script",
                            "data_template": {"entity_id": "{{ this.entity_id }}"},
                        },
                        {"wait_for_trigger": {"trigger": "event", "event_type": "go"}},
                        {"action": "test.script"},
                    ]
                }
            }
        },
    )

    await hass.services.async_call(
        DOMAIN, ScriptService.TURN_ON, {TargetKey.ENTITY_ID: "script.custom_entity_id"}
    )
    # Can't block till done while the script is waiting
    await asyncio.wait_for(called.wait(), 1)

    assert len(calls) == 1
    assert calls[0].data["entity_id"] == "script.custom_entity_id"
    assert hass.states.get("script.custom_entity_id").state == "on"

    # Change entity while the script is running, and make sure the run is
    # not stopped and the service still works
    entry = entity_registry.async_update_entity(
        entry.entity_id, new_entity_id="script.custom_entity_id_2"
    )
    assert entry.entity_id == "script.custom_entity_id_2"

    assert hass.states.get("script.custom_entity_id") is None
    assert hass.states.get("script.custom_entity_id_2").state == "on"

    hass.bus.async_fire("go")
    await hass.async_block_till_done()

    assert len(calls) == 2
    assert hass.states.get("script.custom_entity_id_2").state == "off"

    called.clear()
    await hass.services.async_call(DOMAIN, "test", {"greeting": "world"})
    await asyncio.wait_for(called.wait(), 1)
    hass.bus.async_fire("go")
    await hass.async_block_till_done()

    assert len(calls) == 4
    assert calls[2].data["entity_id"] == "script.custom_entity_id_2"


async def test_unavailable_script_changed_entity_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the repair issue of a broken script follows its entity_id."""
    assert await async_setup_component(
        hass, script.DOMAIN, {script.DOMAIN: {"bad_script": {"alias": "bad_script"}}}
    )
    assert issue_registry.async_get_issue(
        DOMAIN, "script.bad_script_validation_failed_schema"
    )

    entity_registry.async_update_entity(
        "script.bad_script", new_entity_id="script.renamed"
    )
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        DOMAIN, "script.bad_script_validation_failed_schema"
    )
    issue = issue_registry.async_get_issue(
        DOMAIN, "script.renamed_validation_failed_schema"
    )
    assert issue
    assert issue.translation_placeholders["entity_id"] == "script.renamed"

    # The moved issue is deleted when the script is removed
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={script.DOMAIN: {}},
    ):
        await hass.services.async_call(DOMAIN, ScriptService.RELOAD, blocking=True)

    assert not issue_registry.async_get_issue(
        DOMAIN, "script.renamed_validation_failed_schema"
    )


BROKEN_SCRIPT_ISSUE_ID = "script.bad_script_validation_failed_schema"


async def test_reload_keeps_ignored_validation_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test an ignored issue survives a reload replacing a still broken script."""
    assert await async_setup_component(
        hass, script.DOMAIN, {script.DOMAIN: {"bad_script": {"alias": "bad_script"}}}
    )
    ir.async_ignore_issue(hass, DOMAIN, BROKEN_SCRIPT_ISSUE_ID, True)
    issue = issue_registry.async_get_issue(DOMAIN, BROKEN_SCRIPT_ISSUE_ID)
    assert issue.dismissed_version is not None
    old_state = hass.states.get("script.bad_script")
    events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)

    # The changed config makes the reload replace the still broken script
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            script.DOMAIN: {
                "bad_script": {"alias": "bad_script", "description": "Still broken"}
            }
        },
    ):
        await hass.services.async_call(DOMAIN, ScriptService.RELOAD, blocking=True)
    await hass.async_block_till_done()

    assert hass.states.get("script.bad_script") is not old_state
    assert events == []
    assert issue_registry.async_get_issue(DOMAIN, BROKEN_SCRIPT_ISSUE_ID) == issue


@pytest.mark.parametrize(
    "new_config",
    [
        pytest.param(
            {"bad_script": {"alias": "bad_script", "sequence": []}}, id="fixed"
        ),
        pytest.param({}, id="removed"),
    ],
)
async def test_reload_deletes_resolved_validation_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    new_config: dict[str, Any],
) -> None:
    """Test the issue is deleted when a broken script is fixed or removed."""
    assert await async_setup_component(
        hass, script.DOMAIN, {script.DOMAIN: {"bad_script": {"alias": "bad_script"}}}
    )
    ir.async_ignore_issue(hass, DOMAIN, BROKEN_SCRIPT_ISSUE_ID, True)

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={script.DOMAIN: new_config},
    ):
        await hass.services.async_call(DOMAIN, ScriptService.RELOAD, blocking=True)
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(DOMAIN, BROKEN_SCRIPT_ISSUE_ID)


async def test_failed_reload_deletes_issue_of_removed_script(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test the issue of a removed script is deleted if adding new ones fails."""
    assert await async_setup_component(
        hass, script.DOMAIN, {script.DOMAIN: {"bad_script": {"alias": "bad_script"}}}
    )
    ir.async_ignore_issue(hass, DOMAIN, BROKEN_SCRIPT_ISSUE_ID, True)

    with (
        patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value={
                script.DOMAIN: {
                    "bad_script": {"alias": "bad_script", "description": "Still broken"}
                }
            },
        ),
        patch(
            "homeassistant.components.script.util._create_script_entities",
            side_effect=HomeAssistantError("Boom"),
        ),
        pytest.raises(HomeAssistantError, match="Boom"),
    ):
        await hass.services.async_call(DOMAIN, ScriptService.RELOAD, blocking=True)
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(DOMAIN, BROKEN_SCRIPT_ISSUE_ID)


async def test_blueprint_script(hass: HomeAssistant, calls: list[ServiceCall]) -> None:
    """Test blueprint script."""
    assert await async_setup_component(
        hass,
        script.DOMAIN,
        {
            script.DOMAIN: {
                "test_script": {
                    "use_blueprint": {
                        "path": "test_service.yaml",
                        "input": {
                            "service_to_call": "test.script",
                        },
                    }
                }
            }
        },
    )
    await hass.services.async_call(
        DOMAIN, "test_script", {"var_from_service": "hello"}, blocking=True
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert script.blueprint_in_script(hass, "script.test_script") == "test_service.yaml"
    assert script.scripts_with_blueprint(hass, "test_service.yaml") == [
        "script.test_script"
    ]


@pytest.mark.parametrize(
    ("blueprint_inputs", "problem", "details"),
    [
        (
            # No input
            {},
            "Failed to generate script from blueprint",
            "Missing input service_to_call",
        ),
        (
            # Missing input
            {"a_number": 5},
            "Failed to generate script from blueprint",
            "Missing input service_to_call",
        ),
        (
            # Wrong input
            {
                "trigger_event": "blueprint_event",
                "service_to_call": {"dict": "not allowed"},
                "a_number": 5,
            },
            "Blueprint 'Call service' generated invalid script with inputs"
            " {'trigger_event': 'blueprint_event',"
            " 'service_to_call': {'dict': 'not allowed'}, 'a_number': 5}",
            "value should be a string at 'sequence.service'"
            " (blueprints/script/test_service.yaml, line 7)."
            " Got {'dict': 'not allowed'}",
        ),
    ],
)
async def test_blueprint_script_bad_config(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    blueprint_inputs: dict[str, Any],
    problem: str,
    details: str,
) -> None:
    """Test blueprint script with bad inputs."""
    assert await async_setup_component(
        hass,
        script.DOMAIN,
        {
            script.DOMAIN: {
                "test_script": {
                    "use_blueprint": {
                        "path": "test_service.yaml",
                        "input": blueprint_inputs,
                    }
                }
            }
        },
    )
    assert _error_messages(caplog) == [f"{problem}: {details}"]

    issues = await get_repairs(hass, hass_ws_client)
    assert len(issues) == 1
    issue = "validation_failed_blueprint"
    assert issues[0]["issue_id"] == f"script.test_script_{issue}"
    assert issues[0]["translation_key"] == issue
    assert issues[0]["translation_placeholders"] == {
        "edit": "/config/script/edit/test_script",
        "entity_id": "script.test_script",
        "error": details,
        "name": "test_script",
    }

    # The script is broken, but still listed under its blueprint
    assert script.scripts_with_blueprint(hass, "test_service.yaml") == [
        "script.test_script"
    ]


async def test_blueprint_script_fails_substitution(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test blueprint script with bad inputs."""
    with patch(
        "homeassistant.components.blueprint.models.BlueprintInputs.async_substitute",
        side_effect=yaml_util.UndefinedSubstitution("blah"),
    ):
        assert await async_setup_component(
            hass,
            script.DOMAIN,
            {
                script.DOMAIN: {
                    "test_script": {
                        "use_blueprint": {
                            "path": "test_service.yaml",
                            "input": {
                                "service_to_call": "test.automation",
                            },
                        }
                    }
                }
            },
        )
    assert (
        "Blueprint 'Call service' failed to generate script with inputs "
        "{'service_to_call': 'test.automation'}: No substitution found for input blah"
        in caplog.text
    )

    issues = await get_repairs(hass, hass_ws_client)
    assert len(issues) == 1
    issue = "validation_failed_blueprint"
    assert issues[0]["issue_id"] == f"script.test_script_{issue}"
    assert issues[0]["translation_key"] == issue
    assert issues[0]["translation_placeholders"] == {
        "edit": "/config/script/edit/test_script",
        "entity_id": "script.test_script",
        "error": "No substitution found for input blah",
        "name": "test_script",
    }


@pytest.mark.parametrize("response", [{"value": 5}, '{"value": 5}'])
async def test_responses(hass: HomeAssistant, response: Any) -> None:
    """Test we can get responses."""
    mock_restore_cache(hass, ())
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "test": {
                    "sequence": [
                        {
                            "variables": {"test_var": {"response": response}},
                        },
                        {
                            "stop": "done",
                            "response_variable": "test_var",
                        },
                    ]
                }
            }
        },
    )

    assert await hass.services.async_call(
        DOMAIN, "test", {"greeting": "world"}, blocking=True, return_response=True
    ) == {"response": response}
    # Validate we can also call it without return_response
    assert (
        await hass.services.async_call(
            DOMAIN, "test", {"greeting": "world"}, blocking=True, return_response=False
        )
        is None
    )


async def test_responses_no_response(hass: HomeAssistant) -> None:
    """Test response variable not set."""
    mock_restore_cache(hass, ())
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "script": {
                "test": {
                    "sequence": [
                        {
                            "stop": "done",
                            "response_variable": "test_var",
                        },
                    ]
                }
            }
        },
    )

    # Validate we can call it with return_response
    assert (
        await hass.services.async_call(
            DOMAIN, "test", {"greeting": "world"}, blocking=True, return_response=True
        )
        == {}
    )
    # Validate we can also call it without return_response
    assert (
        await hass.services.async_call(
            DOMAIN, "test", {"greeting": "world"}, blocking=True, return_response=False
        )
        is None
    )


async def test_script_queued_mode(hass: HomeAssistant) -> None:
    """Test calling a queued mode script called in parallel."""
    calls = 0

    async def async_service_handler(*args, **kwargs) -> None:
        """Service that simulates doing background I/O."""
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)

    hass.services.async_register("test", "simulated_remote", async_service_handler)
    assert await async_setup_component(
        hass,
        script.DOMAIN,
        {
            script.DOMAIN: {
                "test_main": {
                    "sequence": [
                        {
                            "parallel": [
                                {"action": "script.test_sub"},
                                {"action": "script.test_sub"},
                                {"action": "script.test_sub"},
                                {"action": "script.test_sub"},
                            ]
                        }
                    ]
                },
                "test_sub": {
                    "mode": "queued",
                    "sequence": [
                        {"action": "test.simulated_remote"},
                    ],
                },
            }
        },
    )
    await hass.async_block_till_done()

    await hass.services.async_call(DOMAIN, "test_main", blocking=True)
    assert calls == 4


async def test_remove_script_entity_unloads_script(hass: HomeAssistant) -> None:
    """Test that removing a script entity unloads its underlying script."""
    assert await async_setup_component(
        hass,
        script.DOMAIN,
        {
            script.DOMAIN: {
                "test_script": {
                    "sequence": [{"event": "test_event"}],
                }
            }
        },
    )

    entity = hass.data[script.DOMAIN].get_entity("script.test_script")
    assert entity is not None
    assert isinstance(entity, ScriptEntity)

    # Reload with empty config to remove the script
    with (
        patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value={script.DOMAIN: {}},
        ),
        patch.object(
            entity.script,
            "async_unload",
            wraps=entity.script.async_unload,
        ) as script_unload,
    ):
        await hass.services.async_call(
            script.DOMAIN, ScriptService.RELOAD, blocking=True
        )
        await hass.async_block_till_done()

    script_unload.assert_called_once()


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(script, id="script"),
        pytest.param(script.const, id="script.const"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture, module: ModuleType
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog,
        module,
        ScriptEntityStateAttribute.LAST_TRIGGERED,
        "ATTR_",
        "2028.2.0",
    )


async def test_config_editor_delete_without_integration(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the delete hook removes the entity when script is not set up."""
    entry = entity_registry.async_get_or_create(DOMAIN, DOMAIN, "moon")

    await script.async_get_config_editor(hass).post_write_hook(ACTION_DELETE, "moon")

    assert entity_registry.async_get(entry.entity_id) is None
