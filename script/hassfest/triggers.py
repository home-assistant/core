"""Validate triggers."""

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
from homeassistant.helpers import config_validation as cv, selector, trigger
from homeassistant.helpers.field_visibility import VISIBLE_SCHEMA
from homeassistant.util.yaml import load_yaml_dict

from .field_visibility import visible_field_validator


def exists(value: Any) -> Any:
    """Check if value exists."""
    if value is None:
        raise probatio.Invalid("Value cannot be None")
    return value


def validate_field_schema(trigger_schema: dict[str, Any]) -> dict[str, Any]:
    """Validate a field schema including context references."""

    for field_name, field_schema in trigger_schema.get("fields", {}).items():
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

                # Check if the referenced field exists in trigger schema or target
                if not isinstance(field_ref, str):
                    raise probatio.Invalid(
                        f"Context value for '{context_key}'"
                        " must be a string field reference"
                    )

                # Check if field exists in trigger schema fields or target
                trigger_fields = trigger_schema["fields"]
                field_exists = field_ref in trigger_fields
                if field_exists and "selector" in trigger_fields[field_ref]:
                    # Check if the selector type is allowed for this context key
                    field_selector_config = trigger_fields[field_ref][CONF_SELECTOR]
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
                if not field_exists and "target" in trigger_schema:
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
                        " not exist in trigger schema"
                        " fields or target"
                    )

    return trigger_schema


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

TRIGGER_SCHEMA = probatio.Any(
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

TRIGGERS_SCHEMA = probatio.Schema(
    {
        probatio.Remove(probatio.All(str, trigger.starts_with_dot)): object,
        cv.underscore_slug: TRIGGER_SCHEMA,
    }
)

NON_MIGRATED_INTEGRATIONS = {
    "calendar",
    "conversation",
    "device_automation",
    "geo_location",
    "homeassistant",
    "lg_netcast",
    "litejet",
    "persistent_notification",
    "samsungtv",
    "sun",
    "tag",
    "template",
    "webhook",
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


def validate_triggers(config: Config, integration: Integration) -> None:  # noqa: C901
    """Validate triggers."""
    try:
        data = load_yaml_dict(str(integration.path / "triggers.yaml"))
    except FileNotFoundError:
        # Find if integration uses triggers
        has_triggers = grep_dir(
            integration.path,
            "**/trigger.py",
            r"async_attach_trigger|async_get_triggers",
        )

        if has_triggers and integration.domain not in NON_MIGRATED_INTEGRATIONS:
            integration.add_error(
                "triggers", "Registers triggers but has no triggers.yaml"
            )
        return
    except HomeAssistantError:
        integration.add_error("triggers", "Invalid triggers.yaml")
        return

    try:
        triggers = TRIGGERS_SCHEMA(data)
    except probatio.Invalid as err:
        integration.add_error(
            "triggers", f"Invalid triggers.yaml: {humanize_error(data, err)}"
        )
        return

    icons_file = integration.path / "icons.json"
    icons = {}
    if icons_file.is_file():
        with contextlib.suppress(ValueError):
            icons = json.loads(icons_file.read_text())
    trigger_icons = icons.get("triggers", {})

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

    # For each trigger in the integration:
    # 1. Check if the trigger description is set, if not,
    #    check if it's in the strings file else add an error.
    # 2. Check if the trigger has an icon set in icons.json.
    #    raise an error if not.,
    for trigger_name, trigger_schema in triggers.items():
        if integration.core and trigger_name not in trigger_icons:
            # This is enforced for Core integrations only
            integration.add_error(
                "triggers",
                f"Trigger {trigger_name} has no icon in icons.json.",
            )
        if trigger_schema is None:
            continue
        if "name" not in trigger_schema and integration.core:
            try:
                strings["triggers"][trigger_name]["name"]
            except KeyError:
                integration.add_error(
                    "triggers",
                    f"Trigger {trigger_name} has no name {error_msg_suffix}",
                )

        if "description" not in trigger_schema and integration.core:
            try:
                strings["triggers"][trigger_name]["description"]
            except KeyError:
                integration.add_error(
                    "triggers",
                    f"Trigger {trigger_name} has no description {error_msg_suffix}",
                )

        # The same check is done for each of the fields of the trigger schema,
        # except that we don't enforce that fields have a description.
        for field_name, field_schema in trigger_schema.get("fields", {}).items():
            if "fields" in field_schema:
                # This is a section
                continue
            if "name" not in field_schema and integration.core:
                try:
                    strings["triggers"][trigger_name]["fields"][field_name]["name"]
                except KeyError:
                    integration.add_error(
                        "triggers",
                        (
                            f"Trigger {trigger_name} has a field {field_name} with no "
                            f"name {error_msg_suffix}"
                        ),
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
                            "triggers",
                            f"Trigger {trigger_name}"
                            f" has a field"
                            f" {field_name} with a"
                            " selector with a"
                            " translation key"
                            f" {translation_key}"
                            " that is not in the"
                            " translations file",
                        )

        # The same check is done for the description in each of the sections of the
        # trigger schema.
        for section_name, section_schema in trigger_schema.get("fields", {}).items():
            if "fields" not in section_schema:
                # This is not a section
                continue
            if "name" not in section_schema and integration.core:
                try:
                    strings["triggers"][trigger_name]["sections"][section_name]["name"]
                except KeyError:
                    integration.add_error(
                        "triggers",
                        f"Trigger {trigger_name}"
                        f" has a section"
                        f" {section_name} with no"
                        f" name {error_msg_suffix}",
                    )


def validate(integrations: dict[str, Integration], config: Config) -> None:
    """Handle dependencies for integrations."""
    # check triggers.yaml is valid
    for integration in integrations.values():
        validate_triggers(config, integration)
