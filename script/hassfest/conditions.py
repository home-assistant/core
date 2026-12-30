"""Validate conditions."""

import contextlib
import json
import pathlib
import re
from typing import Any

from hassfest.model import Config, Integration
import probatio
from probatio.humanize import humanize_error

from homeassistant.const import CONF_SELECTOR
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import condition, config_validation as cv, selector
from homeassistant.helpers.field_visibility import VISIBLE_SCHEMA
from homeassistant.util.yaml import load_yaml_dict

from .field_visibility import visible_field_validator


def exists(value: Any) -> Any:
    """Check if value exists."""
    if value is None:
        raise probatio.Invalid("Value cannot be None")
    return value


def validate_field_schema(condition_schema: dict[str, Any]) -> dict[str, Any]:
    """Validate a field schema including context references."""

    for field_name, field_schema in condition_schema.get("fields", {}).items():
        # Validate context if present
        if "context" in field_schema:
            if CONF_SELECTOR not in field_schema:
                raise probatio.Invalid(
                    f"Context defined without a selector in '{field_name}'"
                )

            context = field_schema["context"]
            if not isinstance(context, dict):
                raise probatio.Invalid(
                    f"Context must be a dictionary in '{field_name}'"
                )

            # Determine which selector type is being used
            selector_config = field_schema[CONF_SELECTOR]
            selector_class = selector.selector(selector_config)

            for context_key, field_ref in context.items():
                # Check if context key is allowed for this selector type
                allowed_keys = selector_class.allowed_context_keys
                if context_key not in allowed_keys:
                    allowed = (
                        ", ".join(sorted(allowed_keys)) if allowed_keys else "none"
                    )
                    raise probatio.Invalid(
                        f"Invalid context key '{context_key}'"
                        f" for selector type"
                        f" '{selector_class.selector_type}'."
                        f" Allowed keys: {allowed}"
                    )

                # Check if the referenced field exists in condition schema or target
                if not isinstance(field_ref, str):
                    raise probatio.Invalid(
                        f"Context value for '{context_key}'"
                        " must be a string field reference"
                    )

                # Check if field exists in condition schema fields or target
                condition_fields = condition_schema["fields"]
                field_exists = field_ref in condition_fields
                if field_exists and "selector" in condition_fields[field_ref]:
                    # Check if the selector type is allowed for this context key
                    field_selector_config = condition_fields[field_ref][CONF_SELECTOR]
                    field_selector_class = selector.selector(field_selector_config)
                    if field_selector_class.selector_type not in allowed_keys.get(
                        context_key, set()
                    ):
                        allowed_types = ", ".join(allowed_keys.get(context_key, set()))
                        sel_type = field_selector_class.selector_type
                        raise probatio.Invalid(
                            f"The context '{context_key}' for"
                            f" '{field_name}' references"
                            f" '{field_ref}', but"
                            f" '{context_key}' does not allow"
                            f" selectors of type '{sel_type}'."
                            f" Allowed types: {allowed_types}"
                        )
                if not field_exists and "target" in condition_schema:
                    # Target is a special field that always exists when defined
                    field_exists = field_ref == "target"
                    if field_exists and "target" not in allowed_keys.get(
                        context_key, set()
                    ):
                        allowed_types = ", ".join(allowed_keys.get(context_key, set()))
                        raise probatio.Invalid(
                            f"The context '{context_key}' for"
                            f" '{field_name}' references"
                            f" 'target', but '{context_key}'"
                            " does not allow 'target'."
                            f" Allowed types: {allowed_types}"
                        )

                if not field_exists:
                    raise probatio.Invalid(
                        f"Context reference '{field_ref}'"
                        f" for key '{context_key}' does"
                        " not exist in condition schema"
                        " fields or target"
                    )

    return condition_schema


FIELD_SCHEMA = probatio.Schema(
    {
        probatio.Optional("example"): exists,
        probatio.Optional("default"): exists,
        probatio.Optional("required"): bool,
        probatio.Optional(CONF_SELECTOR): selector.validate_selector,
        # key is context key, value is field name in schema
        # Validated in validate_field_schema
        probatio.Optional("context"): {str: str},
        probatio.Optional("visible"): VISIBLE_SCHEMA,
    }
)

CONDITION_SCHEMA = probatio.Any(
    probatio.All(
        probatio.Schema(
            {
                probatio.Optional("target"): selector.TargetSelector.CONFIG_SCHEMA,
                probatio.Optional("fields"): probatio.All(
                    probatio.Schema({str: FIELD_SCHEMA}), visible_field_validator
                ),
            }
        ),
        validate_field_schema,
    ),
    None,
)

CONDITIONS_SCHEMA = probatio.Schema(
    {
        probatio.Remove(probatio.All(str, condition.starts_with_dot)): object,
        cv.underscore_slug: CONDITION_SCHEMA,
    }
)

NON_MIGRATED_INTEGRATIONS = {
    "device_automation",
    "sun",
    "zone",
}


def grep_dir(path: pathlib.Path, glob_pattern: str, search_pattern: str) -> bool:
    """Recursively go through a dir and it's children and find the regex."""
    pattern = re.compile(search_pattern)

    for fil in path.glob(glob_pattern):
        if not fil.is_file():
            continue

        if pattern.search(fil.read_text()):
            return True

    return False


def validate_conditions(config: Config, integration: Integration) -> None:  # noqa: C901
    """Validate conditions."""
    try:
        data = load_yaml_dict(str(integration.path / "conditions.yaml"))
    except FileNotFoundError:
        # Find if integration uses conditions
        has_conditions = grep_dir(
            integration.path,
            "**/condition.py",
            r"async_get_conditions",
        )

        if has_conditions and integration.domain not in NON_MIGRATED_INTEGRATIONS:
            integration.add_error(
                "conditions", "Registers conditions but has no conditions.yaml"
            )
        return
    except HomeAssistantError:
        integration.add_error("conditions", "Invalid conditions.yaml")
        return

    try:
        conditions = CONDITIONS_SCHEMA(data)
    except probatio.Invalid as err:
        integration.add_error(
            "conditions", f"Invalid conditions.yaml: {humanize_error(data, err)}"
        )
        return

    icons_file = integration.path / "icons.json"
    icons = {}
    if icons_file.is_file():
        with contextlib.suppress(ValueError):
            icons = json.loads(icons_file.read_text())
    condition_icons = icons.get("conditions", {})

    # Try loading translation strings
    if integration.core:
        strings_file = integration.path / "strings.json"
    else:
        # For custom integrations, use the en.json file
        strings_file = integration.path / "translations/en.json"

    strings = {}
    if strings_file.is_file():
        with contextlib.suppress(ValueError):
            strings = json.loads(strings_file.read_text())

    error_msg_suffix = "in the translations file"
    if not integration.core:
        error_msg_suffix = f"and is not {error_msg_suffix}"

    # For each condition in the integration:
    # 1. Check if the condition description is set, if not,
    #    check if it's in the strings file else add an error.
    # 2. Check if the condition has an icon set in icons.json.
    #    raise an error if not.,
    for condition_name, condition_schema in conditions.items():
        if integration.core and condition_name not in condition_icons:
            # This is enforced for Core integrations only
            integration.add_error(
                "conditions",
                f"Condition {condition_name} has no icon in icons.json.",
            )
        if condition_schema is None:
            continue
        if "name" not in condition_schema and integration.core:
            try:
                strings["conditions"][condition_name]["name"]
            except KeyError:
                integration.add_error(
                    "conditions",
                    f"Condition {condition_name} has no name {error_msg_suffix}",
                )

        if "description" not in condition_schema and integration.core:
            try:
                strings["conditions"][condition_name]["description"]
            except KeyError:
                integration.add_error(
                    "conditions",
                    f"Condition {condition_name} has no description {error_msg_suffix}",
                )

        # The same check is done for each of the fields of the condition schema,
        # except that we don't enforce that fields have a description.
        for field_name, field_schema in condition_schema.get("fields", {}).items():
            if "fields" in field_schema:
                # This is a section
                continue
            if "name" not in field_schema and integration.core:
                try:
                    strings["conditions"][condition_name]["fields"][field_name]["name"]
                except KeyError:
                    integration.add_error(
                        "conditions",
                        f"Condition {condition_name} has a"
                        f" field {field_name} with no"
                        f" name {error_msg_suffix}",
                    )

            if "selector" in field_schema:
                with contextlib.suppress(KeyError):
                    translation_key = field_schema["selector"]["select"][
                        "translation_key"
                    ]
                    try:
                        strings["selector"][translation_key]
                    except KeyError:
                        integration.add_error(
                            "conditions",
                            f"Condition {condition_name}"
                            f" has a field"
                            f" {field_name} with a"
                            " selector with a"
                            " translation key"
                            f" {translation_key}"
                            " that is not in the"
                            " translations file",
                        )

        # The same check is done for the description in each of the sections of the
        # condition schema.
        for section_name, section_schema in condition_schema.get("fields", {}).items():
            if "fields" not in section_schema:
                # This is not a section
                continue
            if "name" not in section_schema and integration.core:
                try:
                    strings["conditions"][condition_name]["sections"][section_name][
                        "name"
                    ]
                except KeyError:
                    integration.add_error(
                        "conditions",
                        f"Condition {condition_name}"
                        f" has a section"
                        f" {section_name} with no"
                        f" name {error_msg_suffix}",
                    )


def validate(integrations: dict[str, Integration], config: Config) -> None:
    """Handle dependencies for integrations."""
    # check conditions.yaml is valid
    for integration in integrations.values():
        validate_conditions(config, integration)
