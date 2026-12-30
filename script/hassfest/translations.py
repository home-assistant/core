"""Validate integration translation files."""

from collections.abc import Callable
from contextvars import ContextVar
from functools import cache
import json
import re
import string
from typing import Any

from hassfest.model import Config, Integration, IntegrationType
import probatio
from probatio.humanize import humanize_error

import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.issue_registry import FRONTEND_HANDLED_ISSUES

from .translation_data import generate_upload_data

UNDEFINED = 0
REQUIRED = 1
REMOVED = 2

RE_REFERENCE = r"\[\%key:(.+)\%\]"
RE_TRANSLATION_KEY = re.compile(r"^(?!.+[_-]{2})(?![_-])[a-z0-9-_]+(?<![_-])$")
RE_COMBINED_REFERENCE = re.compile(r"(.+\[%)|(%\].+)")
RE_PLACEHOLDER_IN_SINGLE_QUOTES = re.compile(r"'{\w+}'")
RE_URL = re.compile(
    r"(((ftp|ftps|scp|http|https|mqtt|mqtts|socket|socks5):\/\/|www\.)"
    r"[a-z0-9]+([\-\.]{1}[a-z0-9]+)*\.[a-z]{2,5}(:[0-9]{1,5})?(\/.*)?)",
    re.IGNORECASE,
)

# Only allow translation of integration names if they contain non-brand names
ALLOW_NAME_TRANSLATION = {
    "cert_expiry",
    "collection_image",
    "cpuspeed",
    "emulated_roku",
    "energenie_power_sockets",
    "faa_delays",
    "filesize",
    "garages_amsterdam",
    "generic",
    "google_travel_time",
    "holiday",
    "homekit_controller",
    "islamic_prayer_times",
    "local_calendar",
    "local_ip",
    "local_todo",
    "nmap_tracker",
    "remote_calendar",
    "rpi_power",
    "swiss_public_transport",
    "waze_travel_time",
    "zodiac",
}

REMOVED_TITLE_MSG = (
    "config.title key has been moved out of config and into the root of strings.json. "
    "Starting Home Assistant 0.109 you only need to define this key in the root "
    "if the title needs to be different than the name of your integration in the "
    "manifest."
)

MOVED_TRANSLATIONS_DIRECTORY_MSG = (
    "The '.translations' directory has been moved, the new name is 'translations', "
    "starting with Home Assistant 0.112 your translations will no longer "
    "load if you do not move/rename this "
)

# Schemas are shared between integrations, validators read the integration from here
_CURRENT_TRANSLATION: ContextVar[tuple[Config, Integration]] = ContextVar(
    "current_translation"
)


def allow_name_translation(integration: Integration) -> bool:
    """Validate that the translation name is not the same as the integration name."""
    # Only enforce for core because custom integrations can't be
    # added to allow list.
    return (
        not integration.core
        or integration.domain in ALLOW_NAME_TRANSLATION
        or integration.quality_scale == "internal"
    )


def check_translations_directory_name(integration: Integration) -> None:
    """Check that the correct name is used for the translations directory."""
    legacy_translations = integration.path / ".translations"
    translations = integration.path / "translations"

    if translations.is_dir():
        # No action required
        return

    if legacy_translations.is_dir():
        integration.add_error("translations", MOVED_TRANSLATIONS_DIRECTORY_MSG)


def find_references(
    strings: dict[str, Any],
    prefix: str,
    found: list[dict[str, str]],
) -> None:
    """Find references."""
    for key, value in strings.items():
        if isinstance(value, dict):
            find_references(value, f"{prefix}::{key}", found)
            continue

        if match := re.match(RE_REFERENCE, value):
            found.append({"source": f"{prefix}::{key}", "ref": match.group(1)})


def find_referenced_keys(strings: dict[str, Any], found: set[str]) -> None:
    """Find the keys that references point to."""
    for value in strings.values():
        if isinstance(value, dict):
            find_referenced_keys(value, found)
        elif isinstance(value, str) and (match := re.match(RE_REFERENCE, value)):
            found.add(match.group(1))


def _literal(value: Any) -> str | None:
    """Return a string value that is not a reference."""
    if isinstance(value, str) and value and not re.match(RE_REFERENCE, value):
        return value
    return None


def find_duplicate_strings(
    integration: Integration,
    strings: dict[str, Any],
    referenced: set[str],
) -> None:
    """Find config and options flow strings that should be references."""
    copies: dict[tuple[str, ...], list[tuple[str, ...]]] = {}

    for flow in ("config", "options"):
        if not isinstance(flow_strings := strings.get(flow), dict):
            continue
        for step_id, step in flow_strings.get("step", {}).items():
            if value := _literal(step.get("description")):
                copies.setdefault(("description", value), []).append(
                    (flow, "step", step_id, "description")
                )
            for kind in ("data", "data_description"):
                for field, field_value in step.get(kind, {}).items():
                    if value := _literal(field_value):
                        copies.setdefault((kind, value), []).append(
                            (flow, "step", step_id, kind, field)
                        )
        for kind in ("abort", "error"):
            for key, message in flow_strings.get(kind, {}).items():
                if value := _literal(message):
                    copies.setdefault(("message", value), []).append((flow, kind, key))

    for paths in copies.values():
        source, *duplicates = sorted(
            paths, key=lambda path: (path[0] != "config", path[2] != "user", path)
        )
        for duplicate in duplicates:
            # Lokalise supports only one level of references
            if f"component::{integration.domain}::{'::'.join(duplicate)}" in referenced:
                continue
            integration.add_warning_or_error(
                not integration.core,
                "translations",
                f"{'.'.join(duplicate)} duplicates {'.'.join(source)}; use "
                f"[%key:component::{integration.domain}::{'::'.join(source)}%]",
            )


def removed_title_validator(value: Any) -> Any:
    """Mark removed title."""
    config, integration = _CURRENT_TRANSLATION.get()
    if not config.specific_integrations:
        raise probatio.Invalid(REMOVED_TITLE_MSG)

    # Don't mark it as an error yet for custom components to allow backwards compat.
    integration.add_warning("translations", REMOVED_TITLE_MSG)
    return value


def translation_key_validator(value: str) -> str:
    """Validate value is valid translation key."""
    if RE_TRANSLATION_KEY.match(value) is None:
        raise probatio.Invalid(
            f"Invalid translation key '{value}', need to be [a-z0-9-_]+ and"
            " cannot start or end with a hyphen or underscore."
        )

    return value


def validate_translation_value(
    value: Any, allow_placeholders: bool = True, allow_urls: bool = False
) -> str:
    """Validate that the value is a valid translation.

    - prevents string with HTML
    - prevents strings with single quoted placeholders
    - prevents strings with placeholders using invalid identifiers
    - prevents placeholders where they are not allowed
    - prevents combined translations
    """
    string_value = cv.string_with_no_html(value)
    string_value = string_no_single_quoted_placeholders(string_value)
    string_value = validate_placeholders(string_value, allow_placeholders)
    if RE_COMBINED_REFERENCE.search(string_value):
        raise probatio.Invalid("the string should not contain combined translations")
    if string_value != string_value.strip():
        raise probatio.Invalid(
            "the string should not contain leading or trailing spaces"
        )
    if not allow_urls and RE_URL.search(string_value):
        raise probatio.Invalid(
            "the string should not contain URLs, "
            "please use description placeholders instead"
        )
    return string_value


def translation_value_validator(value: Any) -> str:
    """Validate translation value with default options."""
    return validate_translation_value(value)


def custom_translation_value_validator(
    allow_placeholders: bool = True, allow_urls: bool = False
):
    """Validate translation value with custom options."""

    def _validator(value: Any) -> str:
        return validate_translation_value(value, allow_placeholders, allow_urls)

    return _validator


def overview_label_validator(value: Any) -> str:
    """Validate an object selector field overview label.

    The frontend only provides the formatted field value, so the translation
    must contain the {value} placeholder and no other placeholders.
    """
    string_value = translation_value_validator(value)
    placeholders = {
        field_name
        for _, field_name, _, _ in string.Formatter().parse(string_value)
        if field_name
    }
    if placeholders != {"value"}:
        raise probatio.Invalid(
            "the overview label must contain the {value} placeholder "
            "and no other placeholders"
        )
    return string_value


def string_no_single_quoted_placeholders(value: str) -> str:
    """Validate that the value does not contain placeholders inside single quotes."""
    if RE_PLACEHOLDER_IN_SINGLE_QUOTES.search(value):
        raise probatio.Invalid(
            "the string should not contain placeholders inside single quotes"
        )
    return value


def validate_placeholders(value: str, allow_placeholders: bool) -> str:
    """Validate that placeholders in translations use valid identifiers."""
    formatter = string.Formatter()

    for _, field_name, _, _ in formatter.parse(value):
        if field_name:  # skip literal text segments
            if not allow_placeholders:
                raise probatio.Invalid("placeholders are not supported in this value")
            if not field_name.isidentifier():
                raise probatio.Invalid(
                    "placeholders must be valid identifiers ([a-zA-Z_][a-zA-Z0-9_]*)"
                )
    return value


def gen_data_entry_schema(
    *,
    flow_title: int,
    require_step_title: bool,
    mandatory_description: str | None = None,
    subentry_flow: bool = False,
) -> probatio.All:
    """Generate a data entry schema.

    The schema must run through _with_integration. Its validators read the
    integration from _CURRENT_TRANSLATION and raise LookupError otherwise.
    """
    step_title_class = probatio.Required if require_step_title else probatio.Optional
    schema = {
        probatio.Optional("flow_title"): translation_value_validator,
        probatio.Required("step"): {
            str: {
                step_title_class("title"): translation_value_validator,
                probatio.Optional("description"): translation_value_validator,
                probatio.Optional("data"): {str: translation_value_validator},
                probatio.Optional("data_description"): {
                    str: translation_value_validator
                },
                probatio.Optional("menu_options"): {str: translation_value_validator},
                probatio.Optional("menu_option_descriptions"): {
                    str: translation_value_validator
                },
                probatio.Optional("submit"): translation_value_validator,
                probatio.Optional("sections"): {
                    str: {
                        probatio.Optional("data"): {str: translation_value_validator},
                        probatio.Optional("data_description"): {
                            str: translation_value_validator
                        },
                        probatio.Optional("description"): translation_value_validator,
                        probatio.Optional("name"): translation_value_validator,
                    },
                },
            }
        },
        probatio.Optional("error"): {str: translation_value_validator},
        probatio.Optional("abort"): {str: translation_value_validator},
        probatio.Optional("progress"): {str: translation_value_validator},
        probatio.Optional("create_entry"): {str: translation_value_validator},
    }
    if subentry_flow:
        schema[probatio.Required("entry_type")] = translation_value_validator
        schema[probatio.Required("initiate_flow")] = {
            probatio.Required("user"): translation_value_validator,
            str: translation_value_validator,
        }
    else:
        schema[probatio.Optional("initiate_flow")] = {
            probatio.Required("user"): translation_value_validator,
        }
    if flow_title == REQUIRED:
        schema[probatio.Required("title")] = translation_value_validator
    elif flow_title == REMOVED:
        schema[probatio.Optional("title", msg=REMOVED_TITLE_MSG)] = (
            removed_title_validator
        )

    def data_description_validator(value: dict[str, Any]) -> dict[str, Any]:
        """Validate data description."""
        for step_info in value["step"].values():
            if "data_description" not in step_info:
                continue

            for key in step_info["data_description"]:
                if key not in step_info["data"]:
                    raise probatio.Invalid(f"data_description key {key} is not in data")

        return value

    validators = [probatio.Schema(schema), data_description_validator]

    if mandatory_description is not None:

        def validate_description_set(value: dict[str, Any]) -> dict[str, Any]:
            """Validate description is set."""
            steps = value["step"]
            if mandatory_description not in steps:
                raise probatio.Invalid(f"{mandatory_description} needs to be defined")

            if "description" not in steps[mandatory_description]:
                raise probatio.Invalid(
                    f"Step {mandatory_description} needs a description"
                )

            return value

        validators.append(validate_description_set)

    def name_validator(value: dict[str, Any]) -> dict[str, Any]:
        """Validate name."""
        _, integration = _CURRENT_TRANSLATION.get()
        if allow_name_translation(integration):
            return value

        for step_id, info in value["step"].items():
            if info.get("title") == integration.name:
                raise probatio.Invalid(
                    f"Do not set title of step {step_id} if it's a brand name "
                    "or add exception to ALLOW_NAME_TRANSLATION"
                )

        return value

    validators.append(name_validator)

    return probatio.All(*validators)


def gen_issues_schema(frontend_issues: frozenset[str]) -> dict[str, Any]:
    """Generate the issues schema."""
    issue_schema = probatio.All(
        cv.has_at_least_one_key("description", "fix_flow"),
        probatio.Schema(
            {
                probatio.Required("title"): translation_value_validator,
                probatio.Optional("short_title"): translation_value_validator,
                probatio.Exclusive(
                    "description", "fixable"
                ): translation_value_validator,
                probatio.Exclusive("fix_flow", "fixable"): gen_data_entry_schema(
                    flow_title=UNDEFINED,
                    require_step_title=False,
                ),
            },
        ),
    )

    frontend_issue_schema = probatio.Schema(
        {probatio.Required("title"): translation_value_validator}
    )

    schema: dict[str, Any] = {}
    for key in frontend_issues:
        schema[probatio.Optional(key)] = frontend_issue_schema
    schema[str] = issue_schema
    return schema


_EXCEPTIONS_SCHEMA = {
    probatio.Optional("exceptions"): cv.schema_with_slug_keys(
        {probatio.Optional("message"): translation_value_validator},
        slug_validator=cv.slug,
    ),
}


RELEASE_NOTES_MESSAGES_SCHEMA = cv.schema_with_slug_keys(
    translation_value_validator,
    slug_validator=translation_key_validator,
)


MANUAL_ACTIONS_SCHEMA = cv.schema_with_slug_keys(
    {
        probatio.Required("description"): translation_value_validator,
        probatio.Required("instruction"): translation_value_validator,
    },
    slug_validator=translation_key_validator,
)


def update_integration_only(value: Any) -> Any:
    """Validate shared release notes messages are only defined by update."""
    _, integration = _CURRENT_TRANSLATION.get()
    if integration.domain != "update":
        raise probatio.Invalid(
            "release notes messages of other integrations belong in "
            "entity::update::release_notes_messages"
        )
    return value


ENTITY_COMPONENT_TRANSLATION_SCHEMA = {
    probatio.Optional("name"): str,
    probatio.Optional("state"): cv.schema_with_slug_keys(
        custom_translation_value_validator(allow_placeholders=False),
        slug_validator=translation_key_validator,
    ),
    probatio.Optional("state_attributes"): cv.schema_with_slug_keys(
        {
            probatio.Optional("name"): str,
            probatio.Optional("state"): cv.schema_with_slug_keys(
                custom_translation_value_validator(allow_placeholders=False),
                slug_validator=translation_key_validator,
            ),
        },
        slug_validator=translation_key_validator,
    ),
}

ENTITY_TRANSLATION_SCHEMA = {
    probatio.Optional("name"): translation_value_validator,
    probatio.Optional("state"): cv.schema_with_slug_keys(
        custom_translation_value_validator(allow_placeholders=False),
        slug_validator=translation_key_validator,
    ),
    probatio.Optional("state_attributes"): cv.schema_with_slug_keys(
        {
            probatio.Optional("name"): custom_translation_value_validator(
                allow_placeholders=False
            ),
            probatio.Optional("state"): cv.schema_with_slug_keys(
                custom_translation_value_validator(allow_placeholders=False),
                slug_validator=translation_key_validator,
            ),
        },
        slug_validator=translation_key_validator,
    ),
    probatio.Optional("unit_of_measurement"): custom_translation_value_validator(
        allow_placeholders=False
    ),
}

ENTITY_COMPONENT_SCHEMA = probatio.Schema(
    {
        probatio.Optional("release_notes_messages"): probatio.All(
            update_integration_only, RELEASE_NOTES_MESSAGES_SCHEMA
        ),
        probatio.Any("_", cv.slug): ENTITY_COMPONENT_TRANSLATION_SCHEMA,
    }
)

ENTITY_SCHEMA = probatio.Schema(
    {
        probatio.Optional("update"): {
            probatio.Optional("manual_actions"): MANUAL_ACTIONS_SCHEMA,
            probatio.Optional("release_notes_messages"): RELEASE_NOTES_MESSAGES_SCHEMA,
            translation_key_validator: ENTITY_TRANSLATION_SCHEMA,
        },
        cv.slug: cv.schema_with_slug_keys(
            ENTITY_TRANSLATION_SCHEMA,
            slug_validator=translation_key_validator,
        ),
    }
)


def _with_integration(
    schema: probatio.Schema, config: Config, integration: Integration
) -> Callable[[Any], Any]:
    """Return a validator that runs the schema for the integration."""

    def validate(value: Any) -> Any:
        """Validate value."""
        token = _CURRENT_TRANSLATION.set((config, integration))
        try:
            return schema(value)
        finally:
            _CURRENT_TRANSLATION.reset(token)

    return validate


def _frontend_issues(integration: Integration) -> frozenset[str]:
    """Return the issues the frontend handles for the integration."""
    return frozenset(FRONTEND_HANDLED_ISSUES.get(integration.domain, ()))


def gen_strings_schema(
    config: Config, integration: Integration
) -> Callable[[Any], Any]:
    """Generate a strings schema."""
    return _with_integration(
        _gen_strings_schema(
            integration.integration_type == IntegrationType.HELPER,
            _frontend_issues(integration),
        ),
        config,
        integration,
    )


@cache
def _gen_strings_schema(
    is_helper: bool, frontend_issues: frozenset[str]
) -> probatio.Schema:
    """Generate a strings schema, shared by integrations of the same kind."""
    return probatio.Schema(
        {
            probatio.Optional("title"): translation_value_validator,
            probatio.Optional("config"): gen_data_entry_schema(
                flow_title=REMOVED,
                require_step_title=False,
                mandatory_description="user" if is_helper else None,
            ),
            probatio.Optional("config_subentries"): cv.schema_with_slug_keys(
                gen_data_entry_schema(
                    flow_title=REMOVED,
                    require_step_title=False,
                    subentry_flow=True,
                ),
                slug_validator=probatio.Any("_", cv.slug),
            ),
            probatio.Optional("options"): gen_data_entry_schema(
                flow_title=UNDEFINED,
                require_step_title=False,
            ),
            probatio.Optional("preview_features"): cv.schema_with_slug_keys(
                {
                    probatio.Required("name"): translation_value_validator,
                    probatio.Required(
                        "description"
                    ): custom_translation_value_validator(
                        allow_placeholders=False,
                        allow_urls=True,
                    ),
                    probatio.Optional(
                        "enable_confirmation"
                    ): translation_value_validator,
                    probatio.Optional(
                        "disable_confirmation"
                    ): translation_value_validator,
                },
                slug_validator=translation_key_validator,
            ),
            probatio.Optional("selector"): cv.schema_with_slug_keys(
                {
                    probatio.Optional("choices"): cv.schema_with_slug_keys(
                        translation_value_validator,
                        slug_validator=translation_key_validator,
                    ),
                    probatio.Optional("options"): cv.schema_with_slug_keys(
                        translation_value_validator,
                        slug_validator=translation_key_validator,
                    ),
                    probatio.Optional("unit_of_measurement"): cv.schema_with_slug_keys(
                        translation_value_validator,
                        slug_validator=translation_key_validator,
                    ),
                    probatio.Optional("fields"): probatio.Any(
                        # Old format:
                        # "key": "translation"
                        cv.schema_with_slug_keys(str),
                        # New format:
                        # "key": {
                        #   "name": "translated field name",
                        #   "description": "translated field description",
                        #   "overview_label": "translated label: {value}"
                        # }
                        cv.schema_with_slug_keys(
                            {
                                probatio.Required("name"): str,
                                probatio.Optional(
                                    "description"
                                ): translation_value_validator,
                                probatio.Optional(
                                    "overview_label"
                                ): overview_label_validator,
                            },
                            slug_validator=translation_key_validator,
                        ),
                    ),
                },
                slug_validator=probatio.Any("_", cv.slug),
            ),
            probatio.Optional("device_automation"): {
                probatio.Optional("action_type"): {str: translation_value_validator},
                probatio.Optional("condition_type"): {str: translation_value_validator},
                probatio.Optional("trigger_type"): {str: translation_value_validator},
                probatio.Optional("trigger_subtype"): {
                    str: translation_value_validator
                },
                probatio.Optional("extra_fields"): {str: translation_value_validator},
                probatio.Optional("extra_fields_descriptions"): {
                    str: translation_value_validator
                },
            },
            probatio.Optional("system_health"): {
                probatio.Optional("info"): cv.schema_with_slug_keys(
                    translation_value_validator,
                    slug_validator=translation_key_validator,
                ),
            },
            probatio.Optional("config_panel"): probatio.Schema(
                probatio.Any(
                    {probatio.Any(translation_key_validator, "_"): probatio.Self},
                    translation_value_validator,
                )
            ),
            probatio.Optional("application_credentials"): {
                probatio.Optional("description"): translation_value_validator,
            },
            probatio.Optional("issues"): gen_issues_schema(frontend_issues),
            probatio.Optional("entity_component"): ENTITY_COMPONENT_SCHEMA,
            probatio.Optional("device"): cv.schema_with_slug_keys(
                {
                    probatio.Optional("name"): translation_value_validator,
                },
                slug_validator=translation_key_validator,
            ),
            probatio.Optional("entity"): ENTITY_SCHEMA,
            **_EXCEPTIONS_SCHEMA,
            probatio.Optional("services"): cv.schema_with_slug_keys(
                {
                    probatio.Required("name"): translation_value_validator,
                    probatio.Required("description"): translation_value_validator,
                    probatio.Optional("fields"): cv.schema_with_slug_keys(
                        {
                            probatio.Required("name"): str,
                            probatio.Optional(
                                "description"
                            ): translation_value_validator,
                            probatio.Optional("example"): translation_value_validator,
                        },
                        slug_validator=translation_key_validator,
                    ),
                    probatio.Optional("sections"): cv.schema_with_slug_keys(
                        {
                            probatio.Required("name"): str,
                            probatio.Optional(
                                "description"
                            ): translation_value_validator,
                        },
                        slug_validator=translation_key_validator,
                    ),
                },
                slug_validator=translation_key_validator,
            ),
            probatio.Optional("conditions"): cv.schema_with_slug_keys(
                {
                    probatio.Required("name"): translation_value_validator,
                    probatio.Required("description"): translation_value_validator,
                    probatio.Optional("fields"): cv.schema_with_slug_keys(
                        {
                            probatio.Required("name"): str,
                            probatio.Optional(
                                "description"
                            ): translation_value_validator,
                            probatio.Optional("example"): translation_value_validator,
                        },
                        slug_validator=translation_key_validator,
                    ),
                },
                slug_validator=cv.underscore_slug,
            ),
            probatio.Optional("triggers"): cv.schema_with_slug_keys(
                {
                    probatio.Required("name"): translation_value_validator,
                    probatio.Required("description"): translation_value_validator,
                    probatio.Optional("fields"): cv.schema_with_slug_keys(
                        {
                            probatio.Required("name"): str,
                            probatio.Optional(
                                "description"
                            ): translation_value_validator,
                            probatio.Optional("example"): translation_value_validator,
                        },
                        slug_validator=translation_key_validator,
                    ),
                },
                slug_validator=cv.underscore_slug,
            ),
            probatio.Optional("conversation"): {
                probatio.Required("agent"): {
                    probatio.Required("done"): translation_value_validator,
                },
            },
            probatio.Optional("common"): probatio.Schema(
                {cv.slug: translation_value_validator}
            ),
        }
    )


def gen_auth_schema(config: Config, integration: Integration) -> Callable[[Any], Any]:
    """Generate auth schema."""
    schema = probatio.Schema(
        {
            probatio.Optional("mfa_setup"): {
                str: gen_data_entry_schema(
                    flow_title=REQUIRED,
                    require_step_title=True,
                )
            },
            probatio.Optional("issues"): gen_issues_schema(
                _frontend_issues(integration)
            ),
            **_EXCEPTIONS_SCHEMA,
        }
    )
    return _with_integration(schema, config, integration)


def gen_ha_hardware_schema(
    config: Config, integration: Integration
) -> Callable[[Any], Any]:
    """Generate ha_hardware schema."""
    schema = probatio.Schema(
        {
            str: {
                probatio.Optional("options"): gen_data_entry_schema(
                    flow_title=UNDEFINED,
                    require_step_title=False,
                )
            }
        }
    )
    return _with_integration(schema, config, integration)


def gen_homeassistant_schema(
    config: Config, integration: Integration
) -> Callable[[Any], Any]:
    """Generate the strings schema for the homeassistant integration."""
    schema = _gen_strings_schema(False, _frontend_issues(integration)).extend(
        {
            # The integration categories shared by the website, the
            # frontend and the Marketplace.
            probatio.Optional("integration_category"): cv.schema_with_slug_keys(
                {
                    probatio.Required("name"): translation_value_validator,
                    probatio.Required("description"): translation_value_validator,
                    probatio.Optional("subcategory"): cv.schema_with_slug_keys(
                        {probatio.Required("name"): translation_value_validator},
                        slug_validator=translation_key_validator,
                    ),
                },
                slug_validator=translation_key_validator,
            ),
            # The protocols Home Assistant uses to reach the devices or
            # service of an integration.
            probatio.Optional("integration_connectivity"): cv.schema_with_slug_keys(
                {
                    probatio.Required("name"): translation_value_validator,
                    probatio.Required("description"): translation_value_validator,
                },
                slug_validator=translation_key_validator,
            ),
        }
    )
    return _with_integration(schema, config, integration)


ONBOARDING_SCHEMA = probatio.Schema(
    {
        probatio.Required("area"): {str: translation_value_validator},
        probatio.Required("dashboard"): {str: {"title": translation_value_validator}},
    }
)


def validate_translation_file(
    config: Config,
    integration: Integration,
    all_strings: dict[str, Any] | None,
    referenced: set[str],
) -> None:
    """Validate translation files for integration."""
    if config.specific_integrations:
        check_translations_directory_name(integration)

    strings_files = [integration.path / "strings.json"]

    # Also validate translations for custom integrations
    if config.specific_integrations:
        # Only English needs to be always complete
        strings_files.append(integration.path / "translations/en.json")

    references: list[dict[str, str]] = []

    if integration.domain == "auth":
        strings_schema = gen_auth_schema(config, integration)
    elif integration.domain == "onboarding":
        strings_schema = ONBOARDING_SCHEMA
    elif integration.domain == "homeassistant_hardware":
        strings_schema = gen_ha_hardware_schema(config, integration)
    elif integration.domain == "homeassistant":
        strings_schema = gen_homeassistant_schema(config, integration)
    else:
        strings_schema = gen_strings_schema(config, integration)

    for strings_file in strings_files:
        if not strings_file.is_file():
            continue

        name = str(strings_file.relative_to(integration.path))

        try:
            strings = json.loads(strings_file.read_text())
        except ValueError as err:
            integration.add_error("translations", f"Invalid JSON in {name}: {err}")
            continue

        try:
            strings_schema(strings)
        except probatio.Invalid as err:
            integration.add_error(
                "translations", f"Invalid {name}: {humanize_error(strings, err)}"
            )
        else:
            if strings_file.name == "strings.json":
                find_references(strings, name, references)
                find_duplicate_strings(
                    integration,
                    strings,
                    referenced | {reference["ref"] for reference in references},
                )

                if (title := strings.get("title")) is not None:
                    integration.translated_name = True
                    if title == integration.name and not allow_name_translation(
                        integration
                    ):
                        integration.add_error(
                            "translations",
                            "Don't specify title in translation strings if it's "
                            "a brand name or add exception to ALLOW_NAME_TRANSLATION",
                        )

    if config.specific_integrations:
        return

    if not all_strings:  # Nothing to validate against
        return

    # Validate references
    for reference in references:
        parts = reference["ref"].split("::")
        search = all_strings
        key = parts.pop(0)
        while parts and key in search:
            search = search[key]
            key = parts.pop(0)

        if parts or key not in search:
            integration.add_error(
                "translations",
                f"{reference['source']} contains invalid reference"
                f"{reference['ref']}: Could not find {key}",
            )
        elif match := re.match(RE_REFERENCE, search[key]):
            integration.add_error(
                "translations",
                "Lokalise supports only one level of references: "
                f'"{reference["source"]}" should point to directly '
                f'to "{match.group(1)}"',
            )


def validate(integrations: dict[str, Integration], config: Config) -> None:
    """Handle JSON files inside integrations."""
    referenced: set[str] = set()
    if config.specific_integrations:
        all_strings = None
    else:
        all_strings = generate_upload_data(config.root)
        find_referenced_keys(all_strings, referenced)

    for integration in integrations.values():
        validate_translation_file(config, integration, all_strings, referenced)
