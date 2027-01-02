"""Tests for the template option definitions."""

from typing import Any

import probatio
import pytest

from homeassistant.components.template import validators as tcv
from homeassistant.components.template.options import (
    Rule,
    TemplateOption,
    TemplatePlatformOptions,
)
from homeassistant.const import Platform
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv, selector
from homeassistant.helpers.schema_config_entry_flow import SchemaFlowError

_OPTIONS = TemplatePlatformOptions(
    domain=Platform.SWITCH,
    options={
        "first": TemplateOption(selector=selector.TemplateSelector()),
        "required_in_section": TemplateOption(
            selector=selector.ActionSelector(), required=True, section="required"
        ),
        "middle": TemplateOption(
            selector=selector.BooleanSelector(), reconfigurable=False
        ),
        "optional_in_section": TemplateOption(
            selector=selector.TemplateSelector(), section="optional"
        ),
        "also_required_in_section": TemplateOption(
            selector=selector.TemplateSelector(), section="required"
        ),
        "deprecated": TemplateOption(
            selector=selector.TemplateSelector(), section="optional", deprecated=True
        ),
        "yaml_only": TemplateOption(validator=cv.string),
    },
    rules=(
        Rule(
            validator=probatio.AtLeastOne("first", "middle"),
            error="first_or_middle_required",
            field="first",
        ),
        Rule(
            validator=probatio.AtLeastOne("first", "yaml_only"),
            error="first_or_yaml_only_required",
            field="first",
        ),
        Rule(
            validator=tcv.requires_option("optional_in_section", "first"),
            error="first_required",
            field="optional_in_section",
            flow_only=True,
        ),
    ),
)


@pytest.mark.parametrize(
    ("option", "error"),
    [
        pytest.param(
            {"selector": selector.TextSelector()},
            "A validator is required for this selector",
            id="selector_without_validator",
        ),
        pytest.param(
            {
                "selector": selector.TemplateSelector(),
                "required": True,
                "inclusive": "group",
            },
            "A required option cannot be in an inclusive group",
            id="required_and_inclusive",
        ),
    ],
)
def test_invalid_option(option: dict[str, Any], error: str) -> None:
    """Test options that cannot be turned into a schema are rejected."""
    with pytest.raises(ValueError, match=error):
        TemplateOption(**option)


@pytest.mark.parametrize(
    ("user_input", "stored_options", "expected_config"),
    [
        pytest.param(
            {},
            {"first": "{{ 1 }}", "optional_in_section": "{{ 2 }}"},
            {},
            id="shown_options",
        ),
        pytest.param({}, {"middle": True}, {"middle": True}, id="not_reconfigurable"),
        pytest.param(
            {}, {"yaml_only": "value"}, {"yaml_only": "value"}, id="yaml_only"
        ),
        pytest.param(
            {}, {"deprecated": "{{ 3 }}"}, {"deprecated": "{{ 3 }}"}, id="deprecated"
        ),
        pytest.param(
            {"deprecated": "{{ 4 }}"},
            {"deprecated": "{{ 3 }}"},
            {"deprecated": "{{ 4 }}"},
            id="input_replaces_stored",
        ),
    ],
)
def test_with_hidden_options(
    user_input: dict[str, str],
    stored_options: dict[str, str | bool],
    expected_config: dict[str, str | bool],
) -> None:
    """Test omitted options are only kept when the form does not send them."""
    assert _OPTIONS.with_hidden_options(user_input, stored_options) == expected_config


@pytest.mark.parametrize(
    ("user_input", "stored_options"),
    [
        pytest.param({"first": "{{ 1 }}"}, {}, id="shown_option"),
        pytest.param(
            {},
            {"middle": True, "yaml_only": "value"},
            id="stored_options_not_in_form",
        ),
    ],
)
def test_validate_flow_input(
    user_input: dict[str, str], stored_options: dict[str, str | bool]
) -> None:
    """Test the rules include stored options the options form does not show."""
    _OPTIONS.validate_flow_input(user_input, stored_options)


@pytest.mark.parametrize(
    ("user_input", "stored_options", "error"),
    [
        pytest.param({"middle": True}, {}, "first_or_yaml_only_required", id="missing"),
        pytest.param(
            {"middle": True, "optional_in_section": "{{ 1 }}"},
            {"yaml_only": "value"},
            "first_required",
            id="flow_only_rule",
        ),
        pytest.param(
            {},
            {"first": "{{ 1 }}", "yaml_only": "value"},
            "first_or_middle_required",
            id="stored_option_removed_in_form",
        ),
    ],
)
def test_validate_flow_input_error(
    user_input: dict[str, bool],
    stored_options: dict[str, str],
    error: str,
) -> None:
    """Test the flow raises the error of the rule the input breaks."""
    with pytest.raises(SchemaFlowError, match=error):
        _OPTIONS.validate_flow_input(user_input, stored_options)


@pytest.mark.parametrize(
    ("user_input", "stored_options", "expected_errors"),
    [
        pytest.param({"first": "{{ 1 }}"}, {}, {}, id="valid"),
        pytest.param(
            {},
            {"middle": True},
            {"first": "at least one of ['first', 'yaml_only'] is required"},
            id="invalid",
        ),
    ],
)
def test_preview_errors(
    user_input: dict[str, str],
    stored_options: dict[str, bool],
    expected_errors: dict[str, str],
) -> None:
    """Test the preview shows the errors of the rules on their field."""
    assert _OPTIONS.preview_errors(user_input, stored_options) == expected_errors


@pytest.mark.parametrize(
    ("flow_type", "expected_fields"),
    [
        pytest.param(
            "config", ["first", "required", "middle", "optional"], id="config"
        ),
        pytest.param("options", ["first", "required", "optional"], id="options"),
    ],
)
def test_flow_schema(flow_type: str, expected_fields: list[str]) -> None:
    """Test sections keep the position of their first option."""
    schema = _OPTIONS.flow_schema(flow_type, {})

    assert [key.schema for key in schema] == expected_fields
    required_section = schema[probatio.Required("required")]
    assert isinstance(required_section, section)
    assert not required_section.options["collapsed"]
    assert [key.schema for key in required_section.schema.schema] == [
        "required_in_section",
        "also_required_in_section",
    ]
    optional_section = schema[probatio.Optional("optional")]
    assert optional_section.options["collapsed"]


@pytest.mark.parametrize(
    ("stored_options", "expected_fields"),
    [
        pytest.param({}, ["optional_in_section"], id="not_stored"),
        pytest.param(
            {"deprecated": "{{ 1 }}"},
            ["optional_in_section", "deprecated"],
            id="stored",
        ),
    ],
)
def test_flow_schema_deprecated_option(
    stored_options: dict[str, str], expected_fields: list[str]
) -> None:
    """Test a deprecated option is only shown when it is stored."""
    schema = _OPTIONS.flow_schema("options", stored_options)

    optional_section = schema[probatio.Optional("optional")]
    assert [key.schema for key in optional_section.schema.schema] == expected_fields


def test_flow_schema_deprecated_option_read_only() -> None:
    """Test a stored deprecated option is read only in the form."""
    schema = _OPTIONS.flow_schema("options", {"deprecated": "{{ 1 }}"})

    optional_section = schema[probatio.Optional("optional")]
    assert optional_section.schema.schema[
        probatio.Optional("deprecated")
    ] == selector.TemplateSelector({"read_only": True})
    assert _OPTIONS.options["deprecated"].selector == selector.TemplateSelector()


@pytest.mark.usefixtures("hass")
async def test_config_entry_schema_validates_all_options() -> None:
    """Test the config entry schema includes options that are not in the UI.

    Flow only rules are not applied.
    """
    config = _OPTIONS.config_entry_schema()(
        {
            "name": "Test",
            "required_in_section": [],
            "middle": "on",
            "optional_in_section": "{{ 1 }}",
            "yaml_only": 1,
        }
    )

    assert config["middle"] is True
    assert config["yaml_only"] == "1"
