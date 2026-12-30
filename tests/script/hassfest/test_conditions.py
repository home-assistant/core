"""Tests for hassfest conditions."""

import io
import json
from pathlib import Path
from unittest.mock import patch

from hassfest.model import Config
import probatio
import pytest

from homeassistant.util.yaml.loader import parse_yaml
from script.hassfest import conditions

from . import get_integration

CONDITION_DESCRIPTION_FILENAME = "conditions.yaml"
CONDITION_ICONS_FILENAME = "icons.json"
CONDITION_STRINGS_FILENAME = "strings.json"

CONDITION_DESCRIPTIONS = {
    "valid": {
        CONDITION_DESCRIPTION_FILENAME: """
            _:
              target:
                entity:
                  domain: light
              fields:
                after:
                  example: sunrise
                  selector:
                    select:
                      options:
                        - sunrise
                        - sunset
                after_offset:
                  selector:
                    time: null
                after_offset_no_description:
                  selector:
                    time: null
        """,
        CONDITION_ICONS_FILENAME: {"conditions": {"_": {"condition": "mdi:flash"}}},
        CONDITION_STRINGS_FILENAME: {
            "conditions": {
                "_": {
                    "name": "Sun",
                    "description": "When the sun is above/below the horizon",
                    "fields": {
                        "after": {"name": "After event", "description": "The event."},
                        "after_offset": {
                            "name": "Offset",
                            "description": "The offset.",
                        },
                        "after_offset_no_description": {
                            "name": "Offset",
                        },
                    },
                }
            }
        },
        "errors": [],
    },
    "yaml_missing_colon": {
        CONDITION_DESCRIPTION_FILENAME: """
            test:
              fields
                entity:
                  selector:
                    entity:
        """,
        "errors": ["Invalid conditions.yaml"],
    },
    "invalid_conditions_schema": {
        CONDITION_DESCRIPTION_FILENAME: """
            invalid_condition:
              fields:
                entity:
                  selector:
                    invalid_selector: null
        """,
        "errors": ["Unknown selector type invalid_selector"],
    },
    "missing_strings_and_icons": {
        CONDITION_DESCRIPTION_FILENAME: """
            sun:
              fields:
                after:
                  example: sunrise
                  selector:
                    select:
                      options:
                        - sunrise
                        - sunset
                      translation_key: after
                after_offset:
                  selector:
                    time: null
        """,
        CONDITION_ICONS_FILENAME: {"conditions": {}},
        CONDITION_STRINGS_FILENAME: {
            "conditions": {
                "sun": {
                    "fields": {
                        "after_offset": {},
                    },
                }
            }
        },
        "errors": [
            "has no icon",
            "has no name",
            "has no description",
            "field after with no name",
            "field after with a selector with a translation key",
            "field after_offset with no name",
        ],
    },
}


@pytest.mark.usefixtures("mock_core_integration")
def test_validate(config: Config) -> None:
    """Test validate version with no key."""

    def _load_yaml(fname, secrets=None):
        domain, yaml_file = fname.split("/")
        assert yaml_file == CONDITION_DESCRIPTION_FILENAME

        condition_descriptions = CONDITION_DESCRIPTIONS[domain][yaml_file]
        with io.StringIO(condition_descriptions) as file:
            return parse_yaml(file)

    def _patched_path_read_text(path: Path):
        domain = path.parent.name
        filename = path.name

        return json.dumps(CONDITION_DESCRIPTIONS[domain][filename])

    integrations = {
        domain: get_integration(domain, config) for domain in CONDITION_DESCRIPTIONS
    }

    with (
        patch("script.hassfest.conditions.grep_dir", return_value=True),
        patch("pathlib.Path.is_file", return_value=True),
        patch("pathlib.Path.read_text", _patched_path_read_text),
        patch("annotatedyaml.loader.load_yaml", side_effect=_load_yaml),
    ):
        conditions.validate(integrations, config)

    assert not config.errors

    for domain, description in CONDITION_DESCRIPTIONS.items():
        assert len(integrations[domain].errors) == len(description["errors"]), (
            f"Domain '{domain}' has unexpected errors: {integrations[domain].errors}"
        )
        for error, expected_error in zip(
            integrations[domain].errors, description["errors"], strict=True
        ):
            assert expected_error in error.error


@pytest.mark.parametrize(
    "conditions_yaml",
    [
        pytest.param(
            """
            _:
              fields:
                mode:
                  selector:
                    select:
                      options:
                        - fixed
                        - custom
                duration:
                  visible:
                    field: mode
                    value: custom
                  selector:
                    duration:
            """,
            id="field",
        ),
        pytest.param(
            """
            _:
              fields:
                mode:
                  visible: false
                  selector:
                    text:
            """,
            id="boolean",
        ),
    ],
)
def test_valid_visible(conditions_yaml: str) -> None:
    """Test valid visible conditions."""
    conditions.CONDITIONS_SCHEMA(parse_yaml(conditions_yaml))


@pytest.mark.parametrize(
    ("conditions_yaml", "match"),
    [
        pytest.param(
            """
            _:
              fields:
                duration:
                  visible:
                    field: mode
                    value: custom
                  selector:
                    duration:
            """,
            "Visible condition of duration refers to unknown field mode",
            id="unknown_field",
        ),
        pytest.param(
            """
            _:
              fields:
                duration:
                  visible:
                    field: duration
                    operator: exists
                  selector:
                    duration:
            """,
            "Visible condition of duration cannot refer to its own field duration",
            id="itself",
        ),
        pytest.param(
            """
            _:
              fields:
                mode:
                  visible:
                    field: duration
                    operator: exists
                  selector:
                    text:
                duration:
                  visible:
                    field: mode
                    operator: exists
                  selector:
                    duration:
            """,
            "Visible conditions of duration, mode depend on each other",
            id="loop",
        ),
        pytest.param(
            """
            _:
              fields:
                mode:
                  selector:
                    text:
                duration:
                  visible:
                    field: mode
                    operator: greater_than
                    value: 1
                  selector:
                    duration:
            """,
            "value must be one of .* at '_.fields.duration.visible.operator'",
            id="unknown_operator",
        ),
    ],
)
def test_invalid_visible(conditions_yaml: str, match: str) -> None:
    """Test invalid visible conditions are rejected."""
    with pytest.raises(probatio.Invalid, match=match):
        conditions.CONDITIONS_SCHEMA(parse_yaml(conditions_yaml))
