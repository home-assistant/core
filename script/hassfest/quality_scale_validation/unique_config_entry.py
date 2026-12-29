"""Enforce that the integration prevents duplicates from being configured.

https://contributors.home-assistant.io/core/quality-scale/unique-config-entry/
"""

import ast

from hassfest import ast_parse_module
from hassfest.model import Config, Integration

from . import has_base_class


def _has_method_call(module: ast.Module, name: str) -> bool:
    """Test if the module calls a specific method."""
    return any(
        type(item.func) is ast.Attribute and item.func.attr == name
        for item in ast.walk(module)
        if isinstance(item, ast.Call)
    )


def _has_abort_entries_match(module: ast.Module) -> bool:
    """Test if the module calls `_async_abort_entries_match`."""
    return _has_method_call(module, "_async_abort_entries_match")


# Consumer config flow base classes, and the method that does their duplicate check
_CONSUMER_FLOW_DUPLICATE_CHECKS = {
    "InfraredConsumerConfigFlow": "_async_abort_infrared_entities_match",
    "RadioFrequencyConsumerConfigFlow": "_async_abort_rf_entities_match",
}


def _has_consumer_duplicate_check(module: ast.Module) -> bool:
    """Test if the module relies on the duplicate check of a consumer config flow.

    The default user step of the infrared and radio frequency consumer config
    flows does the check, so a module that defines its own user step must call it.
    """
    if not has_base_class(module, set(_CONSUMER_FLOW_DUPLICATE_CHECKS)):
        return False
    defines_step_user = any(
        isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and item.name == "async_step_user"
        for item in ast.walk(module)
    )
    if not defines_step_user:
        return True
    return any(
        _has_method_call(module, name)
        for name in _CONSUMER_FLOW_DUPLICATE_CHECKS.values()
    )


def _has_abort_unique_id_configured(module: ast.Module) -> bool:
    """Test if the module calls defines (and checks for) a unique_id."""
    return _has_method_call(module, "async_set_unique_id") and _has_method_call(
        module, "_abort_if_unique_id_configured"
    )


def validate(
    config: Config, integration: Integration, *, rules_done: set[str]
) -> list[str] | None:
    """Validate that the integration prevents duplicate devices."""

    if integration.manifest.get("single_config_entry"):
        return None

    config_flow_file = integration.path / "config_flow.py"
    if not config_flow_file.exists():
        return ["Integration is missing config_flow.py"]

    config_flow = ast_parse_module(config_flow_file)

    if not (
        _has_abort_entries_match(config_flow)
        or _has_consumer_duplicate_check(config_flow)
        or _has_abort_unique_id_configured(config_flow)
    ):
        return [
            "Integration doesn't prevent the same device or service from being "
            f"set up twice in {config_flow_file}"
        ]
    return None
