"""Test automation helpers."""

from typing import Any

import probatio
import pytest

from homeassistant.helpers.automation import (
    get_absolute_description_key,
    get_relative_description_key,
    move_options_fields_to_top_level,
    move_top_level_schema_fields_to_options,
    validate_options_fields_at_top_level,
    validate_top_level_schema_fields_in_options,
)

_OPTIONS_SCHEMA_DICT: dict[probatio.Marker, Any] = {
    probatio.Required("number"): int,
    probatio.Optional("nested"): {"value": int},
    probatio.Optional("numbers"): [int],
}
_BASE_SCHEMA = probatio.Schema({probatio.Required("platform"): str})
_NEW_STYLE_SCHEMA = _BASE_SCHEMA.extend(
    {probatio.Required("options"): _OPTIONS_SCHEMA_DICT}
)
_LEGACY_SCHEMA = _BASE_SCHEMA.extend(_OPTIONS_SCHEMA_DICT)


@pytest.mark.parametrize(
    ("relative_key", "absolute_key"),
    [
        ("turned_on", "homeassistant.turned_on"),
        ("_", "homeassistant"),
        ("_state", "state"),
    ],
)
def test_absolute_description_key(relative_key: str, absolute_key: str) -> None:
    """Test absolute description key."""
    DOMAIN = "homeassistant"
    assert get_absolute_description_key(DOMAIN, relative_key) == absolute_key


@pytest.mark.parametrize(
    ("relative_key", "absolute_key"),
    [
        ("turned_on", "homeassistant.turned_on"),
        ("_", "homeassistant"),
        ("_state", "state"),
    ],
)
def test_relative_description_key(relative_key: str, absolute_key: str) -> None:
    """Test relative description key."""
    DOMAIN = "homeassistant"
    assert get_relative_description_key(DOMAIN, absolute_key) == relative_key


@pytest.mark.parametrize(
    ("config", "schema_dict", "expected_config"),
    [
        (
            {
                "platform": "test",
                "entity": "sensor.test",
                "from": "open",
                "to": "closed",
                "for": {"hours": 1},
                "attribute": "state",
                "value_template": "{{ value_json.val }}",
                "extra_field": "extra_value",
            },
            {},
            {
                "platform": "test",
                "entity": "sensor.test",
                "from": "open",
                "to": "closed",
                "for": {"hours": 1},
                "attribute": "state",
                "value_template": "{{ value_json.val }}",
                "extra_field": "extra_value",
                "options": {},
            },
        ),
        (
            {
                "platform": "test",
                "entity": "sensor.test",
                "from": "open",
                "to": "closed",
                "for": {"hours": 1},
                "attribute": "state",
                "value_template": "{{ value_json.val }}",
                "extra_field": "extra_value",
            },
            {
                probatio.Required("entity"): str,
                probatio.Optional("from"): str,
                probatio.Optional("to"): str,
                probatio.Optional("for"): dict,
                probatio.Optional("attribute"): str,
                probatio.Optional("value_template"): str,
            },
            {
                "platform": "test",
                "extra_field": "extra_value",
                "options": {
                    "entity": "sensor.test",
                    "from": "open",
                    "to": "closed",
                    "for": {"hours": 1},
                    "attribute": "state",
                    "value_template": "{{ value_json.val }}",
                },
            },
        ),
    ],
)
async def test_move_schema_fields_to_options(
    config, schema_dict, expected_config
) -> None:
    """Test moving schema fields to options."""
    assert (
        move_top_level_schema_fields_to_options(config, schema_dict) == expected_config
    )


@pytest.mark.parametrize(
    ("config", "expected_config"),
    [
        (
            {
                "platform": "test",
                "options": {
                    "entity": "sensor.test",
                    "from": "open",
                    "to": "closed",
                    "for": {"hours": 1},
                },
            },
            {
                "platform": "test",
                "entity": "sensor.test",
                "from": "open",
                "to": "closed",
                "for": {"hours": 1},
            },
        ),
        (
            {
                "platform": "test",
                "entity": "sensor.test",
                "from": "open",
                "to": "closed",
                "for": {"hours": 1},
            },
            {
                "platform": "test",
                "entity": "sensor.test",
                "from": "open",
                "to": "closed",
                "for": {"hours": 1},
            },
        ),
        (
            {
                "platform": "test",
                "options": 456,
            },
            {
                "platform": "test",
                "options": 456,
            },
        ),
        (
            {
                "platform": "test",
                "options": {
                    "entity": "sensor.test",
                },
                "extra_field": "extra_value",
            },
            {
                "platform": "test",
                "options": {
                    "entity": "sensor.test",
                },
                "extra_field": "extra_value",
            },
        ),
    ],
)
async def test_move_options_fields_to_top_level(config, expected_config) -> None:
    """Test moving options fields to top-level."""
    base_schema = probatio.Schema({probatio.Required("platform"): str})
    original_config = config.copy()
    assert move_options_fields_to_top_level(config, base_schema) == expected_config
    assert config == original_config  # Ensure original config is not modified


def test_move_options_fields_to_top_level_keeps_base_fields() -> None:
    """Test the base fields are not converted by the base schema."""
    base_schema = probatio.Schema(
        {
            probatio.Required("platform"): str,
            probatio.Optional("number"): probatio.Coerce(int),
            probatio.Remove("removed"): str,
        }
    )
    config = {
        "platform": "test",
        "number": "1",
        "removed": "value",
        "options": {"entity": "sensor.test"},
    }
    assert move_options_fields_to_top_level(config, base_schema) == {
        "platform": "test",
        "number": "1",
        "removed": "value",
        "entity": "sensor.test",
    }


@pytest.mark.parametrize(
    ("config", "expected_errors"),
    [
        pytest.param(
            {"platform": "test", "number": "bad"},
            [(["number"], "expected int at 'number'")],
            id="moved_field",
        ),
        pytest.param(
            {"platform": "test", "number": 1, "nested": {"value": "bad"}},
            [(["nested", "value"], "expected int at 'nested.value'")],
            id="moved_field_nested",
        ),
        pytest.param(
            {"platform": "test", "number": 1, "numbers": [1, "bad"]},
            [(["numbers", 1], "expected int at 'numbers[1]'")],
            id="moved_field_list_item",
        ),
        pytest.param(
            {"platform": "test", "number": "bad", "nested": {"value": "bad"}},
            [
                (["number"], "expected int at 'number'"),
                (["nested", "value"], "expected int at 'nested.value'"),
            ],
            id="multiple_moved_fields",
        ),
        pytest.param(
            {"platform": "test", "number": "bad", "unknown": 1},
            [
                (["unknown"], "not a valid option at 'unknown'"),
                (["number"], "expected int at 'number'"),
            ],
            id="moved_field_and_unknown_field",
        ),
        pytest.param(
            {"platform": "test", "nested": {"value": 1}},
            [(["number"], "required key not provided at 'number'")],
            id="missing_field",
        ),
        pytest.param(
            {"platform": "test", "options": {"number": "bad"}},
            [(["options", "number"], "expected int at 'options.number'")],
            id="field_in_options",
        ),
        pytest.param(
            {"platform": "test", "options": {"nested": {"value": 1}}},
            [(["options", "number"], "required key not provided at 'options.number'")],
            id="missing_field_in_options",
        ),
        pytest.param(
            {"platform": "test", "options": {"number": 1}, "nested": {"value": 1}},
            [(["nested"], "not a valid option at 'nested'")],
            id="options_and_top_level_field",
        ),
    ],
)
def test_validate_top_level_schema_fields_in_options_error_paths(
    config: dict[str, Any], expected_errors: list[tuple[list[Any], str]]
) -> None:
    """Test errors are reported at the top-level unless options was set."""
    original_config = config.copy()
    with (
        pytest.raises(probatio.MultipleInvalid) as exc_info,
        validate_top_level_schema_fields_in_options(
            config, _OPTIONS_SCHEMA_DICT
        ) as moved_config,
    ):
        _NEW_STYLE_SCHEMA(moved_config)

    assert [(err.path, str(err)) for err in exc_info.value.errors] == expected_errors
    assert config == original_config


@pytest.mark.parametrize(
    ("path", "expected_path", "expected_message"),
    [
        pytest.param(["options", "number"], ["number"], "bad at 'number'", id="moved"),
        pytest.param(
            ["options", "nested"], ["nested"], "bad at 'nested'", id="not_written"
        ),
        pytest.param(["options"], [], "bad", id="options"),
        pytest.param(["number"], ["number"], "bad at 'number'", id="top_level"),
        pytest.param([], [], "bad", id="no_path"),
    ],
)
def test_validate_top_level_schema_fields_in_options_single_error(
    path: list[Any], expected_path: list[Any], expected_message: str
) -> None:
    """Test the path of a single error raised with fields moved to options."""
    with (
        pytest.raises(probatio.Invalid) as exc_info,
        validate_top_level_schema_fields_in_options(
            {"platform": "test", "number": 1}, _OPTIONS_SCHEMA_DICT
        ),
    ):
        raise probatio.Invalid("bad", path=path)

    assert exc_info.value.path == expected_path
    assert str(exc_info.value) == expected_message


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(["options", "number"], id="set"),
        pytest.param(["options", "nested"], id="not_written"),
        pytest.param(["options"], id="options"),
    ],
)
def test_validate_top_level_schema_fields_in_options_single_error_options_set(
    path: list[Any],
) -> None:
    """Test the path of a single error is kept when options was set."""
    with (
        pytest.raises(probatio.Invalid) as exc_info,
        validate_top_level_schema_fields_in_options(
            {"platform": "test", "options": {"number": 1}}, _OPTIONS_SCHEMA_DICT
        ),
    ):
        raise probatio.Invalid("bad", path=list(path))

    assert exc_info.value.path == path


def test_validate_top_level_schema_fields_in_options_nested_errors() -> None:
    """Test the paths of nested errors raised with fields moved to options."""
    errors = [
        probatio.Invalid("bad", path=path)
        for path in (["options", "number"], ["options", "nested", "value"], ["id"])
    ]
    with (
        pytest.raises(probatio.MultipleInvalid),
        validate_top_level_schema_fields_in_options(
            {"platform": "test", "number": 1, "nested": {}}, _OPTIONS_SCHEMA_DICT
        ),
    ):
        raise probatio.MultipleInvalid(
            [errors[0], probatio.MultipleInvalid(errors[1:])]
        )

    assert [err.path for err in errors] == [["number"], ["nested", "value"], ["id"]]


def test_validate_top_level_schema_fields_in_options_valid() -> None:
    """Test a valid config with fields moved to options."""
    config = {"platform": "test", "number": 1}
    with validate_top_level_schema_fields_in_options(
        config, _OPTIONS_SCHEMA_DICT
    ) as moved_config:
        validated_config = _NEW_STYLE_SCHEMA(moved_config)

    assert validated_config == {"platform": "test", "options": {"number": 1}}
    assert config == {"platform": "test", "number": 1}


@pytest.mark.parametrize(
    ("config", "expected_errors"),
    [
        pytest.param(
            {"platform": "test", "options": {"number": "bad"}},
            [(["options", "number"], "expected int at 'options.number'")],
            id="moved_field",
        ),
        pytest.param(
            {"platform": "test", "options": {"number": 1, "nested": {"value": "bad"}}},
            [
                (
                    ["options", "nested", "value"],
                    "expected int at 'options.nested.value'",
                )
            ],
            id="moved_field_nested",
        ),
        pytest.param(
            {"platform": "test", "options": {"number": 1, "numbers": [1, "bad"]}},
            [(["options", "numbers", 1], "expected int at 'options.numbers[1]'")],
            id="moved_field_list_item",
        ),
        pytest.param(
            {
                "platform": "test",
                "options": {"number": "bad", "nested": {"value": "bad"}},
            },
            [
                (["options", "number"], "expected int at 'options.number'"),
                (
                    ["options", "nested", "value"],
                    "expected int at 'options.nested.value'",
                ),
            ],
            id="multiple_moved_fields",
        ),
        pytest.param(
            {"platform": "test", "options": {"number": 1, "unknown": 1}},
            [(["options", "unknown"], "not a valid option at 'options.unknown'")],
            id="moved_unknown_field",
        ),
        pytest.param(
            {"platform": "test", "options": {"nested": {"value": 1}}},
            [
                (
                    ["options", "number"],
                    "required key not provided at 'options.number'",
                )
            ],
            id="missing_field",
        ),
        pytest.param(
            {"platform": "test", "number": "bad"},
            [(["number"], "expected int at 'number'")],
            id="field_at_top_level",
        ),
        pytest.param(
            {"platform": "test", "options": {"nested": {}}, "number": "bad"},
            [
                (["options"], "not a valid option at 'options'"),
                (["number"], "expected int at 'number'"),
            ],
            id="options_and_top_level_field",
        ),
    ],
)
def test_validate_options_fields_at_top_level_error_paths(
    config: dict[str, Any], expected_errors: list[tuple[list[Any], str]]
) -> None:
    """Test errors are reported in options unless the field was set at the top-level."""
    original_config = config.copy()
    with (
        pytest.raises(probatio.MultipleInvalid) as exc_info,
        validate_options_fields_at_top_level(config, _BASE_SCHEMA) as moved_config,
    ):
        _LEGACY_SCHEMA(moved_config)

    assert [(err.path, str(err)) for err in exc_info.value.errors] == expected_errors
    assert config == original_config


@pytest.mark.parametrize(
    ("path", "expected_path", "expected_message"),
    [
        pytest.param(
            ["number"], ["options", "number"], "bad at 'options.number'", id="moved"
        ),
        pytest.param(
            ["nested"],
            ["options", "nested"],
            "bad at 'options.nested'",
            id="not_written",
        ),
        pytest.param(["platform"], ["platform"], "bad at 'platform'", id="top_level"),
        pytest.param([], [], "bad", id="no_path"),
    ],
)
def test_validate_options_fields_at_top_level_single_error(
    path: list[Any], expected_path: list[Any], expected_message: str
) -> None:
    """Test the path of a single error raised with options moved to the top-level."""
    with (
        pytest.raises(probatio.Invalid) as exc_info,
        validate_options_fields_at_top_level(
            {"platform": "test", "options": {"number": 1}}, _BASE_SCHEMA
        ),
    ):
        raise probatio.Invalid("bad", path=path)

    assert exc_info.value.path == expected_path
    assert str(exc_info.value) == expected_message


def test_validate_options_fields_at_top_level_nested_errors() -> None:
    """Test the paths of nested errors raised with options moved to the top-level."""
    errors = [
        probatio.Invalid("bad", path=path)
        for path in (["number"], ["nested", "value"], ["platform"])
    ]
    with (
        pytest.raises(probatio.MultipleInvalid),
        validate_options_fields_at_top_level(
            {"platform": "test", "options": {"number": 1, "nested": {}}}, _BASE_SCHEMA
        ),
    ):
        raise probatio.MultipleInvalid(
            [errors[0], probatio.MultipleInvalid(errors[1:])]
        )

    assert [err.path for err in errors] == [
        ["options", "number"],
        ["options", "nested", "value"],
        ["platform"],
    ]


def test_validate_options_fields_at_top_level_valid() -> None:
    """Test a valid config with options moved to the top-level."""
    config = {"platform": "test", "options": {"number": 1}}
    with validate_options_fields_at_top_level(config, _BASE_SCHEMA) as moved_config:
        validated_config = _LEGACY_SCHEMA(moved_config)

    assert validated_config == {"platform": "test", "number": 1}
    assert config == {"platform": "test", "options": {"number": 1}}
