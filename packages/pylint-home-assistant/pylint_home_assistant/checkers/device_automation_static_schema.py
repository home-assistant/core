"""Checker for how device automation platforms apply their static schema.

Home Assistant validates a device automation with the static schema alone when
the config entry of the device is not loaded, so every config the dynamic
validator accepts must also be accepted by the static schema. Starting the
dynamic validator with the static schema guarantees that.

A schema is applied once. Validation converts values, for example `variables`
and a templated `enabled`, and the schema rejects the converted values.

``W7467`` (``home-assistant-device-automation-static-schema-first``)
``W7468`` (``home-assistant-device-automation-validated-twice``)
``W7469`` (``home-assistant-device-automation-revalidated-config``)
"""

from astroid import nodes
from pylint.checkers import BaseChecker
from pylint.lint import PyLinter

from pylint_home_assistant.helpers.module_info import parse_module

# Platform module: static schema, dynamic validator, consumer of validated config
_MODULES = {
    "device_action": (
        "ACTION_SCHEMA",
        "async_validate_action_config",
        "async_call_action_from_config",
    ),
    "device_condition": (
        "CONDITION_SCHEMA",
        "async_validate_condition_config",
        "async_condition_from_config",
    ),
    "device_trigger": (
        "TRIGGER_SCHEMA",
        "async_validate_trigger_config",
        "async_attach_trigger",
    ),
}
_VALIDATOR_PREFIXES = ("async_validate_", "validate_")
# homeassistant.components.<domain>.<platform>
_PLATFORM_MODULE_SEGMENTS = 4


def _is_name(node: nodes.NodeNG, name: str, scope: nodes.FunctionDef) -> bool:
    """Return if node is the name ``name`` bound in ``scope``.

    A nested function's own parameter of the same name is another value, while
    a closure reading the name of ``scope`` is the same value.
    """
    return (
        isinstance(node, nodes.Name)
        and node.name == name
        and node.lookup(name)[0] is scope
    )


def _is_schema_call(
    node: nodes.NodeNG | None, schema: str, arg: str, scope: nodes.FunctionDef
) -> bool:
    """Return if node is ``SCHEMA(arg)``."""
    return (
        isinstance(node, nodes.Call)
        and isinstance(node.func, nodes.Name)
        and node.func.name == schema
        and len(node.args) == 1
        and not node.keywords
        and _is_name(node.args[0], arg, scope)
    )


def _validates(call: nodes.Call, names: set[str], scope: nodes.FunctionDef) -> bool:
    """Return if the call looks like a validation of one of ``names``."""
    if not any(
        _is_name(arg, name, scope)
        for arg in (*call.args, *(keyword.value for keyword in call.keywords))
        for name in names
    ):
        return False
    func = call.func
    callee: str | None = None
    if isinstance(func, nodes.Name):
        callee = func.name
    elif isinstance(func, nodes.Attribute):
        callee = func.attrname
    if callee is not None and (
        "schema" in callee.lower() or callee.lstrip("_").startswith(_VALIDATOR_PREFIXES)
    ):
        return True
    if len(call.args) != 1 or call.keywords:
        return False
    # A schema held in a variable or a constant, or looked up in place:
    # `schema(config)`, `VALIDATORS[key](config)`. A function called by its
    # own name only reads the config.
    if isinstance(func, nodes.Name):
        return func.name.isupper() or any(
            isinstance(binding, nodes.AssignName)
            for binding in scope.locals.get(func.name, ())
        )
    return isinstance(func, (nodes.Call, nodes.Subscript))


def _module_function(node: nodes.Module, name: str) -> nodes.FunctionDef | None:
    """Return the module level function ``name``, if it takes (hass, config)."""
    for item in node.body:
        if isinstance(item, nodes.FunctionDef) and item.name == name:
            return item if len(item.args.args) >= 2 else None
    return None


class HassDeviceAutomationStaticSchemaChecker(BaseChecker):
    """Checker for dynamic device automation validators."""

    name = "home_assistant_device_automation_static_schema"
    priority = -1
    msgs = {
        "W7467": (
            "`%s` must start by applying `%s` to its config",
            "home-assistant-device-automation-static-schema-first",
            "Used when a device automation platform defines both a static "
            "schema (`TRIGGER_SCHEMA`, `CONDITION_SCHEMA` or `ACTION_SCHEMA`) "
            "and a dynamic validator (`async_validate_trigger_config`, "
            "`async_validate_condition_config` or "
            "`async_validate_action_config`), and the dynamic validator does "
            "not start by passing its config through the static schema. Every "
            "config the dynamic validator accepts must also be accepted by the "
            "static schema, because the static schema is used alone when the "
            "config entry is not loaded.",
        ),
        "W7468": (
            "`%s` validates the result of `%s` again; apply any further schema "
            "to the config as passed in",
            "home-assistant-device-automation-validated-twice",
            "Used when the dynamic validator of a device automation platform "
            "passes the result of the static schema to another schema or "
            "validator. Validation converts values, for example `variables` "
            "and a templated `enabled`, and a schema rejects values which are "
            "already converted. Keep the result of the static schema in "
            "another name, and apply any further schema to the config as "
            "passed in.",
        ),
        "W7469": (
            "`%s` must not apply `%s` to its config, which is already validated",
            "home-assistant-device-automation-revalidated-config",
            "Used when `async_attach_trigger`, `async_condition_from_config` "
            "or `async_call_action_from_config` of a device automation "
            "platform applies the static schema of the platform to its config. "
            "The config is already validated, and a schema rejects values it "
            "has already converted, for example `variables` and a templated "
            "`enabled`.",
        ),
    }
    options = ()

    def visit_module(self, node: nodes.Module) -> None:
        """Check the dynamic validator of a device automation platform module."""
        # Only the platform module itself, not e.g. hue.v2.device_trigger
        if (
            (parsed := parse_module(node.name)) is None
            or len(node.name.split(".")) != _PLATFORM_MODULE_SEGMENTS
            or parsed.module not in _MODULES
        ):
            return
        schema, validator_name, consumer_name = _MODULES[parsed.module]
        if schema not in node.locals:
            return
        if (consumer := _module_function(node, consumer_name)) is not None:
            self._check_consumer(consumer, schema)
        if (validator := _module_function(node, validator_name)) is not None:
            self._check_validator(validator, schema)

    def _check_consumer(self, consumer: nodes.FunctionDef, schema: str) -> None:
        """Check that the consumer does not validate its config."""
        config_arg = consumer.args.args[1].name
        for call in consumer.nodes_of_class(nodes.Call):
            if _is_schema_call(call, schema, config_arg, consumer):
                self.add_message(
                    "home-assistant-device-automation-revalidated-config",
                    node=call,
                    args=(consumer.name, schema),
                )

    def _check_validator(self, validator: nodes.FunctionDef, schema: str) -> None:
        """Check that the validator applies the static schema first, and once."""
        config_arg = validator.args.args[1].name
        # astroid keeps the docstring out of body
        first = validator.body[0] if validator.body else None
        value: nodes.NodeNG | None = None
        if isinstance(first, (nodes.Assign, nodes.AnnAssign, nodes.Return)):
            value = first.value
        if not _is_schema_call(value, schema, config_arg, validator):
            self.add_message(
                "home-assistant-device-automation-static-schema-first",
                node=validator,
                args=(validator.name, schema),
            )
            return
        if isinstance(first, nodes.Assign):
            targets = first.targets
        elif isinstance(first, nodes.AnnAssign):
            targets = [first.target]
        else:
            return
        # The config as passed in can still be validated when the result of
        # the static schema is kept in another name
        validated = {
            target.name for target in targets if isinstance(target, nodes.AssignName)
        }
        if not validated:
            return
        for call in validator.nodes_of_class(nodes.Call):
            if call is not value and _validates(call, validated, validator):
                self.add_message(
                    "home-assistant-device-automation-validated-twice",
                    node=call,
                    args=(call.func.as_string(), schema),
                )


def register(linter: PyLinter) -> None:
    """Register the checker."""
    linter.register_checker(HassDeviceAutomationStaticSchemaChecker(linter))
