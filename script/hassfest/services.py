"""Validate dependencies."""

import contextlib
from graphlib import CycleError, TopologicalSorter
import json
import pathlib
import re
from typing import Any

from hassfest.model import Config, Integration
import probatio
from probatio.humanize import humanize_error

from homeassistant.const import CONF_SELECTOR
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, selector, service
from homeassistant.helpers.field_visibility import VISIBLE_SCHEMA
from homeassistant.util.yaml import load_yaml_dict


def exists(value: Any) -> Any:
    """Check if value exists."""
    if value is None:
        raise probatio.Invalid("Value cannot be None")
    return value


def unique_field_validator(fields: Any) -> Any:
    """Validate the inputs don't have duplicate keys under different sections."""
    all_fields = set()
    for key, value in fields.items():
        if value and "fields" in value:
            for key in value["fields"]:
                if key in all_fields:
                    raise probatio.Invalid(f"Duplicate use of field {key} in service.")
                all_fields.add(key)
        else:
            if key in all_fields:
                raise probatio.Invalid(f"Duplicate use of field {key} in service.")
            all_fields.add(key)

    return fields


def visible_field_validator(fields: Any) -> Any:
    """Validate visible conditions only refer to other fields of the service.

    A section cannot depend on its own fields, it could never be shown again
    once hidden. Fields cannot depend on each other in a loop either.
    """
    names = set()
    records: list[tuple[str, Any, set[str]]] = []
    for key, value in fields.items():
        if value and "fields" in value:
            records.append((key, value.get("visible"), set(value["fields"])))
            for field_key, field in value["fields"].items():
                names.add(field_key)
                records.append((field_key, (field or {}).get("visible"), {field_key}))
        else:
            names.add(key)
            records.append((key, (value or {}).get("visible"), {key}))

    depends_on: dict[str, set[str]] = {}
    for key, visible, own_fields in records:
        if not isinstance(visible, (dict, list)):
            continue
        for condition in visible if isinstance(visible, list) else [visible]:
            if condition["field"] in own_fields:
                raise probatio.Invalid(
                    f"Visible condition of {key} cannot refer to its own field"
                    f" {condition['field']}."
                )
            if condition["field"] not in names:
                raise probatio.Invalid(
                    f"Visible condition of {key} refers to unknown field"
                    f" {condition['field']}."
                )
            for own_field in own_fields:
                depends_on.setdefault(own_field, set()).add(condition["field"])

    try:
        TopologicalSorter(depends_on).prepare()
    except CycleError as err:
        raise probatio.Invalid(
            f"Visible conditions of {', '.join(sorted(set(err.args[1])))}"
            " depend on each other."
        ) from err

    return fields


CUSTOM_INTEGRATION_EXTRA_SCHEMA_DICT = {
    probatio.Optional("description"): str,
    probatio.Optional("name"): str,
}


CORE_INTEGRATION_NOT_TARGETED_FIELD_SCHEMA_DICT = {
    probatio.Optional("example"): exists,
    probatio.Optional("default"): exists,
    probatio.Optional("required"): bool,
    probatio.Optional("advanced"): bool,
    probatio.Optional(CONF_SELECTOR): selector.validate_selector,
    probatio.Optional("visible"): VISIBLE_SCHEMA,
}

FIELD_FILTER_SCHEMA_DICT = {
    probatio.Optional("filter"): {
        probatio.Exclusive("attribute", "field_filter"): {
            probatio.Required(str): [
                probatio.All(str, service.validate_attribute_option)
            ],
        },
        probatio.Exclusive("supported_features", "field_filter"): [
            probatio.All(str, service.validate_supported_feature)
        ],
    }
}


def _field_schema(targeted: bool, custom: bool) -> probatio.Schema:
    """Return the field schema."""
    schema_dict = CORE_INTEGRATION_NOT_TARGETED_FIELD_SCHEMA_DICT.copy()

    # Filters are only allowed for targeted services because they rely on the presence
    # of a `target` field to determine the scope of the service call. Non-targeted
    # services do not have a `target` field, making filters inapplicable.
    if targeted:
        schema_dict |= FIELD_FILTER_SCHEMA_DICT

    if custom:
        schema_dict |= CUSTOM_INTEGRATION_EXTRA_SCHEMA_DICT

    return probatio.Schema(schema_dict)


def _section_schema(targeted: bool, custom: bool) -> probatio.Schema:
    """Return the section schema."""
    schema_dict = {
        probatio.Optional("collapsed"): bool,
        probatio.Optional("visible"): VISIBLE_SCHEMA,
        probatio.Required("fields"): probatio.Schema(
            {
                str: _field_schema(targeted, custom),
            }
        ),
    }

    if custom:
        schema_dict |= CUSTOM_INTEGRATION_EXTRA_SCHEMA_DICT

    return probatio.Schema(schema_dict)


def _service_schema(targeted: bool, custom: bool) -> probatio.Schema:
    """Return the service schema."""
    schema_dict = {
        probatio.Optional("fields"): probatio.All(
            probatio.Schema(
                {
                    str: probatio.Any(
                        _field_schema(targeted, custom),
                        _section_schema(targeted, custom),
                    ),
                }
            ),
            unique_field_validator,
            visible_field_validator,
        )
    }

    def raise_on_target_device_filter(value: dict[str, Any]) -> dict[str, Any]:
        """Raise error if target has a device filter."""
        if "device" in value:
            raise probatio.Invalid(
                "Services do not support device filters on target, use a device "
                "selector instead"
            )
        return value

    if targeted:
        schema_dict[probatio.Required("target")] = probatio.All(
            selector.TargetSelector.CONFIG_SCHEMA,
            raise_on_target_device_filter,
        )

    if custom:
        schema_dict |= CUSTOM_INTEGRATION_EXTRA_SCHEMA_DICT

    return probatio.Schema(schema_dict)


CORE_INTEGRATION_SERVICE_SCHEMA = probatio.Any(
    _service_schema(targeted=True, custom=False),
    _service_schema(targeted=False, custom=False),
    None,
)

CUSTOM_INTEGRATION_SERVICE_SCHEMA = probatio.Any(
    _service_schema(targeted=True, custom=True),
    _service_schema(targeted=False, custom=True),
    None,
)


CORE_INTEGRATION_SERVICES_SCHEMA = probatio.Schema(
    {
        probatio.Remove(probatio.All(str, service.starts_with_dot)): object,
        cv.slug: CORE_INTEGRATION_SERVICE_SCHEMA,
    }
)

CUSTOM_INTEGRATION_SERVICES_SCHEMA = probatio.Schema(
    {cv.slug: CUSTOM_INTEGRATION_SERVICE_SCHEMA}
)


VALIDATE_AS_CUSTOM_INTEGRATION = {
    # Adding translations would be a breaking change
    "foursquare",
}


def check_extraneous_translation_fields(
    integration: Integration,
    service_name: str,
    strings: dict[str, Any],
    service_schema: dict[str, Any],
) -> None:
    """Check for extraneous translation fields."""
    if integration.core and "services" in strings:
        section_fields = set()
        for field in service_schema.get("fields", {}).values():
            if "fields" in field:
                # This is a section
                section_fields.update(field["fields"].keys())
        translation_fields = {
            field
            for field in strings["services"][service_name].get("fields", {})
            if field not in service_schema.get("fields", {})
        }
        for field in translation_fields - section_fields:
            integration.add_error(
                "services",
                f"Service {service_name} has a field"
                f" {field} in the translations file"
                " that is not in the schema",
            )


def grep_dir(path: pathlib.Path, glob_pattern: str, search_pattern: str) -> bool:
    """Recursively go through a dir and it's children and find the regex."""
    pattern = re.compile(search_pattern)

    for fil in path.glob(glob_pattern):
        if not fil.is_file():
            continue

        if pattern.search(fil.read_text()):
            return True

    return False


def validate_services(config: Config, integration: Integration) -> None:  # noqa: C901
    """Validate services."""
    try:
        data = load_yaml_dict(str(integration.path / "services.yaml"))
    except FileNotFoundError:
        # Find if integration uses services
        has_services = grep_dir(
            integration.path,
            "**/*.py",
            r"(hass\.services\.(register|async_register))|async_register_entity_service|async_register_admin_service",
        )

        if has_services:
            integration.add_error(
                "services", "Registers services but has no services.yaml"
            )
        return
    except HomeAssistantError:
        integration.add_error("services", "Invalid services.yaml")
        return

    try:
        if (
            integration.core
            and integration.domain not in VALIDATE_AS_CUSTOM_INTEGRATION
        ):
            services = CORE_INTEGRATION_SERVICES_SCHEMA(data)
        else:
            services = CUSTOM_INTEGRATION_SERVICES_SCHEMA(data)
    except probatio.Invalid as err:
        integration.add_error(
            "services", f"Invalid services.yaml: {humanize_error(data, err)}"
        )
        return

    icons_file = integration.path / "icons.json"
    icons = {}
    if icons_file.is_file():
        with contextlib.suppress(ValueError):
            icons = json.loads(icons_file.read_text())
    service_icons = icons.get("services", {})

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

    # For each service in the integration:
    # 1. Check if the service description is set, if not,
    #    check if it's in the strings file else add an error.
    # 2. Check if the service has an icon set in icons.json.
    #    raise an error if not.,
    for service_name, service_schema in services.items():
        if integration.core and service_name not in service_icons:
            # This is enforced for Core integrations only
            integration.add_error(
                "services",
                f"Service {service_name} has no icon in icons.json.",
            )
        if service_schema is None:
            continue
        if "name" not in service_schema and integration.core:
            try:
                strings["services"][service_name]["name"]
            except KeyError:
                integration.add_error(
                    "services",
                    f"Service {service_name} has no name {error_msg_suffix}",
                )

        if "description" not in service_schema and integration.core:
            try:
                strings["services"][service_name]["description"]
            except KeyError:
                integration.add_error(
                    "services",
                    f"Service {service_name} has no description {error_msg_suffix}",
                )

        check_extraneous_translation_fields(
            integration, service_name, strings, service_schema
        )

        # The same check is done for each field in the service schema,
        # except that we don't require fields to have a description.
        for field_name, field_schema in service_schema.get("fields", {}).items():
            if "fields" in field_schema:
                # This is a section
                continue
            if "name" not in field_schema and integration.core:
                try:
                    strings["services"][service_name]["fields"][field_name]["name"]
                except KeyError:
                    integration.add_error(
                        "services",
                        f"Service {service_name} has a"
                        f" field {field_name} with"
                        f" no name {error_msg_suffix}",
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
                            "services",
                            f"Service {service_name}"
                            f" has a field"
                            f" {field_name} with a"
                            " selector with a"
                            " translation key"
                            f" {translation_key}"
                            " that is not in the"
                            " translations file",
                        )

        # The same check is done for the description in each of the sections of the
        # service schema.
        for section_name, section_schema in service_schema.get("fields", {}).items():
            if "fields" not in section_schema:
                # This is not a section
                continue
            if "name" not in section_schema and integration.core:
                try:
                    strings["services"][service_name]["sections"][section_name]["name"]
                except KeyError:
                    integration.add_error(
                        "services",
                        f"Service {service_name}"
                        f" has a section"
                        f" {section_name} with no"
                        f" name {error_msg_suffix}",
                    )


def validate(integrations: dict[str, Integration], config: Config) -> None:
    """Handle dependencies for integrations."""
    # check services.yaml is cool
    for integration in integrations.values():
        validate_services(config, integration)
