"""Tests for the device automation static schema checker."""

import astroid
from pylint.testutils import MessageTest, UnittestLinter
from pylint_home_assistant.checkers.device_automation_static_schema import (
    HassDeviceAutomationStaticSchemaChecker,
)
import pytest

from . import assert_adds_messages, assert_no_messages, walk_checker

_MSG_ID = "home-assistant-device-automation-static-schema-first"
_MSG_ID_VALIDATED_TWICE = "home-assistant-device-automation-validated-twice"
_MSG_ID_REVALIDATED_CONFIG = "home-assistant-device-automation-revalidated-config"


@pytest.fixture(name="checker")
def checker_fixture(linter: UnittestLinter) -> HassDeviceAutomationStaticSchemaChecker:
    """Fixture to provide the checker."""
    return HassDeviceAutomationStaticSchemaChecker(linter)


@pytest.mark.parametrize(
    ("module", "code"),
    [
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    \"\"\"Validate config.\"\"\"
    config = TRIGGER_SCHEMA(config)
    return config
""",
            id="assign_first",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_action",
            """
ACTION_SCHEMA = BASE.extend({})

async def async_validate_action_config(hass, config):
    return ACTION_SCHEMA(config)
""",
            id="return_schema",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_condition",
            """
CONDITION_SCHEMA = BASE.extend({})

async def async_validate_condition_config(hass, config):
    validated: ConfigType = CONDITION_SCHEMA(config)
    return validated
""",
            id="annotated_assign",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
async def async_validate_trigger_config(hass, config):
    return config
""",
            id="no_static_schema",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_action",
            """
_ACTION_SCHEMA = BASE.extend({})

async def async_validate_action_config(hass, config):
    return async_validate_entity_schema(hass, config, _ACTION_SCHEMA)
""",
            id="private_schema_entity_platform",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})
""",
            id="no_dynamic_validator",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.v2.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(bridge, device_entry, config):
    return config
""",
            id="nested_module_not_a_platform",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    return config
""",
            id="not_a_device_automation_module",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    validated = TRIGGER_SCHEMA(config)
    if not (schema := DEVICE_SCHEMAS.get(validated[CONF_DEVICE_ID])):
        _LOGGER.error("No schema for %s", config)
        return validated
    return schema(config)
""",
            id="device_schema_on_config_as_passed_in",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    validated = TRIGGER_SCHEMA(config)
    if validated[CONF_TYPE] in RUNTIME_TYPES:
        return RUNTIME_SCHEMA(config)
    return validated
""",
            id="second_schema_on_config_as_passed_in",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_condition",
            """
CONDITION_SCHEMA = BASE.extend({})

async def async_validate_condition_config(hass, config):
    config = CONDITION_SCHEMA(config)
    node = async_get_node_from_device_id(hass, config[CONF_DEVICE_ID])
    if config[CONF_TYPE] == VALUE_TYPE:
        get_zwave_value_from_config(node, config)
    return config
""",
            id="reads_only",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    config = TRIGGER_SCHEMA(config)
    device = get_device(config)
    if device is None:
        _LOGGER.error("Cannot validate trigger %s", config)
        _LOGGER.debug(config)
    return dict(config)
""",
            id="functions_and_logging",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_attach_trigger(hass, config, action, trigger_info):
    event_config = event_trigger.TRIGGER_SCHEMA({CONF_DEVICE_ID: config[CONF_DEVICE_ID]})
    return await event_trigger.async_attach_trigger(
        hass, event_config, action, trigger_info, platform_type="device"
    )
""",
            id="attach_validates_derived_config",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_action",
            """
async def async_call_action_from_config(hass, config, variables, context):
    config = ACTION_SCHEMA(config)
""",
            id="call_action_no_static_schema",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    validated = TRIGGER_SCHEMA(config)

    def _validate_device(validated):
        return DEVICE_SCHEMA(validated)

    return _validate_device(config)
""",
            id="nested_helper_own_parameter",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    config = TRIGGER_SCHEMA(config)

    def get_device(config):
        return config[CONF_DEVICE_ID]

    get_device(config)
    return config
""",
            id="local_function_reads",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_attach_trigger(hass, config, action, trigger_info):
    def _build(config):
        return TRIGGER_SCHEMA(config)

    return await attach(hass, _build(raw_config), action, trigger_info)
""",
            id="attach_nested_helper_own_parameter",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    validated = TRIGGER_SCHEMA(config)
    validated = config
    return RUNTIME_SCHEMA(validated)
""",
            id="validated_name_rebound_to_config",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_attach_trigger(hass, config, action, trigger_info):
    config = {CONF_PLATFORM: "device", **config[CONF_EXTRA]}
    return TRIGGER_SCHEMA(config)
""",
            id="attach_config_name_rebound",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_attach_trigger(hass, config, /, action, trigger_info):
    return await attach(hass, TRIGGER_SCHEMA(trigger_info), action)
""",
            id="attach_positional_only_other_argument",
        ),
    ],
)
def test_no_message(
    linter: UnittestLinter,
    checker: HassDeviceAutomationStaticSchemaChecker,
    module: str,
    code: str,
) -> None:
    """Test cases which do not fire."""
    root_node = astroid.parse(code, module)
    with assert_no_messages(linter):
        walk_checker(linter, checker, root_node)


@pytest.mark.parametrize(
    ("module", "schema", "validator", "code"),
    [
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "async_validate_trigger_config",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    \"\"\"Validate config.\"\"\"
    device_id = config[CONF_DEVICE_ID]
    if not get_data(hass, device_id):
        return config
    return RUNTIME_SCHEMA(config)
""",
            id="never_applied",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "async_validate_trigger_config",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    _LOGGER.debug("Validating %s", config)
    return TRIGGER_SCHEMA(config)
""",
            id="applied_later",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_condition",
            "CONDITION_SCHEMA",
            "async_validate_condition_config",
            """
CONDITION_SCHEMA = BASE.extend({})

async def async_validate_condition_config(hass, config):
    config = OTHER_SCHEMA(config)
    return config
""",
            id="other_schema",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_action",
            "ACTION_SCHEMA",
            "async_validate_action_config",
            """
ACTION_SCHEMA = BASE.extend({})

async def async_validate_action_config(hass, config):
    config = ACTION_SCHEMA(other)
    return config
""",
            id="other_argument",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "async_validate_trigger_config",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config, /):
    return config
""",
            id="positional_only",
        ),
    ],
)
def test_message(
    linter: UnittestLinter,
    checker: HassDeviceAutomationStaticSchemaChecker,
    module: str,
    schema: str,
    validator: str,
    code: str,
) -> None:
    """Test cases which fire."""
    root_node = astroid.parse(code, module)
    func = next(root_node.nodes_of_class(astroid.nodes.FunctionDef))
    with assert_adds_messages(
        linter,
        MessageTest(
            msg_id=_MSG_ID,
            node=func,
            args=(validator, schema),
            line=func.lineno,
            col_offset=func.col_offset,
            end_line=func.position.end_lineno,
            end_col_offset=func.position.end_col_offset,
        ),
    ):
        walk_checker(linter, checker, root_node)


@pytest.mark.parametrize(
    ("module", "schema", "callee", "code"),
    [
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "schema",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    config = TRIGGER_SCHEMA(config)
    if not (schema := DEVICE_SCHEMAS.get(config[CONF_DEVICE_ID])):
        _LOGGER.error("No schema for %s", config)
        return config
    return schema(config)
""",
            id="device_schema_on_result",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "schema",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    validated: ConfigType = TRIGGER_SCHEMA(config)
    schema = DEVICE_SCHEMAS[validated[CONF_DEVICE_ID]]
    return schema(validated)
""",
            id="device_schema_on_result_other_name",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_condition",
            "CONDITION_SCHEMA",
            "RUNTIME_SCHEMA",
            """
CONDITION_SCHEMA = BASE.extend({})

async def async_validate_condition_config(hass, config):
    config = CONDITION_SCHEMA(config)
    return RUNTIME_SCHEMA(config)
""",
            id="second_schema_on_result",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_condition",
            "CONDITION_SCHEMA",
            "VALIDATORS[config[CONF_TYPE]]",
            """
CONDITION_SCHEMA = BASE.extend({})

async def async_validate_condition_config(hass, config):
    config = CONDITION_SCHEMA(config)
    return VALIDATORS[config[CONF_TYPE]](config)
""",
            id="looked_up_validator_on_result",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_action",
            "ACTION_SCHEMA",
            "async_validate_entity_schema",
            """
ACTION_SCHEMA = BASE.extend({})

async def async_validate_action_config(hass, config):
    config = ACTION_SCHEMA(config)
    return async_validate_entity_schema(hass, config, _ENTITY_ACTION_SCHEMA)
""",
            id="entity_schema_on_result",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "trigger.async_validate_trigger_config",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    config = TRIGGER_SCHEMA(config)
    return await trigger.async_validate_trigger_config(hass, config)
""",
            id="other_validator_on_result",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "RUNTIME_SCHEMA",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    config = validated = TRIGGER_SCHEMA(config)
    return RUNTIME_SCHEMA(config)
""",
            id="chained_assignment",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "RUNTIME_SCHEMA",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_validate_trigger_config(hass, config):
    validated = TRIGGER_SCHEMA(config)
    copied = validated
    return RUNTIME_SCHEMA(copied)
""",
            id="alias_of_result",
        ),
    ],
)
def test_validated_twice(
    linter: UnittestLinter,
    checker: HassDeviceAutomationStaticSchemaChecker,
    module: str,
    schema: str,
    callee: str,
    code: str,
) -> None:
    """Test a validator which validates the result of the static schema."""
    root_node = astroid.parse(code, module)
    call = next(
        node
        for node in root_node.nodes_of_class(astroid.nodes.Call)
        if node.func.as_string() == callee
    )
    with assert_adds_messages(
        linter,
        MessageTest(
            msg_id=_MSG_ID_VALIDATED_TWICE,
            node=call,
            args=(callee, schema),
            line=call.lineno,
            col_offset=call.col_offset,
            end_line=call.end_lineno,
            end_col_offset=call.end_col_offset,
        ),
    ):
        walk_checker(linter, checker, root_node)


@pytest.mark.parametrize(
    ("module", "schema", "function", "code"),
    [
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "async_attach_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_attach_trigger(hass, config, action, trigger_info):
    config = TRIGGER_SCHEMA(config)
    return await attach(hass, config[CONF_DEVICE_ID], action, trigger_info)
""",
            id="attach_trigger",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_condition",
            "CONDITION_SCHEMA",
            "async_condition_from_config",
            """
CONDITION_SCHEMA = BASE.extend({})

def async_condition_from_config(hass, config):
    device_id = CONDITION_SCHEMA(config)[CONF_DEVICE_ID]
    return make_checker(device_id)
""",
            id="condition_from_config",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_action",
            "ACTION_SCHEMA",
            "async_call_action_from_config",
            """
ACTION_SCHEMA = BASE.extend({})

async def async_call_action_from_config(hass, config, variables, context):
    config = ACTION_SCHEMA(config)
    await send(hass, config[CONF_DEVICE_ID])
""",
            id="call_action",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "async_attach_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_attach_trigger(hass, config, action, trigger_info):
    def _build():
        return TRIGGER_SCHEMA(config)

    return await attach(hass, _build(), action, trigger_info)
""",
            id="attach_closure",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "async_attach_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_attach_trigger(hass, config, action, trigger_info):
    conf = config
    conf = TRIGGER_SCHEMA(conf)
    return await attach(hass, conf[CONF_DEVICE_ID], action, trigger_info)
""",
            id="attach_alias_of_config",
        ),
        pytest.param(
            "homeassistant.components.pylint_test.device_trigger",
            "TRIGGER_SCHEMA",
            "async_attach_trigger",
            """
TRIGGER_SCHEMA = BASE.extend({})

async def async_attach_trigger(hass, config, /, action, trigger_info):
    config = TRIGGER_SCHEMA(config)
    return await attach(hass, config[CONF_DEVICE_ID], action, trigger_info)
""",
            id="attach_positional_only",
        ),
    ],
)
def test_revalidated_config(
    linter: UnittestLinter,
    checker: HassDeviceAutomationStaticSchemaChecker,
    module: str,
    schema: str,
    function: str,
    code: str,
) -> None:
    """Test a consumer which applies the static schema to its config."""
    root_node = astroid.parse(code, module)
    call = next(
        node
        for node in root_node.nodes_of_class(astroid.nodes.Call)
        if node.func.as_string() == schema
    )
    with assert_adds_messages(
        linter,
        MessageTest(
            msg_id=_MSG_ID_REVALIDATED_CONFIG,
            node=call,
            args=(function, schema),
            line=call.lineno,
            col_offset=call.col_offset,
            end_line=call.end_lineno,
            end_col_offset=call.end_col_offset,
        ),
    ):
        walk_checker(linter, checker, root_node)
