"""Test selectors."""

from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext as does_not_raise
from enum import Enum
import math
from typing import Any

import probatio
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import DEGREE, PERCENTAGE, UnitOfTemperature
from homeassistant.helpers import selector
from homeassistant.util import yaml as yaml_util

FAKE_UUID = "a266a680b608c32770e6c45bfe6b8411"


@pytest.mark.parametrize(
    "schema",
    [
        {"device": None},
        {"entity": None},
    ],
)
def test_valid_base_schema(schema) -> None:
    """Test base schema validation."""
    selector.validate_selector(schema)


@pytest.mark.parametrize(
    "schema",
    [
        None,
        "not_a_dict",
        {},
        {"non_existing": {}},
        # Two keys
        {"device": {}, "entity": {}},
    ],
)
def test_invalid_base_schema(schema) -> None:
    """Test base schema validation."""
    with pytest.raises(probatio.Invalid):
        selector.validate_selector(schema)


@pytest.mark.parametrize(
    "selector_class",
    [
        pytest.param(selector.Selector, id="base"),
        pytest.param(selector.AttributeSelector, id="attribute"),
        pytest.param(selector.DeviceClassSelector, id="device_class"),
        pytest.param(selector.MediaSelector, id="media"),
        pytest.param(selector.StateSelector, id="state"),
        pytest.param(selector.UnitOfMeasurementSelector, id="unit_of_measurement"),
    ],
)
def test_allowed_context_keys_read_only(
    selector_class: type[selector.Selector],
) -> None:
    """Test allowed_context_keys cannot be modified."""
    with pytest.raises(RuntimeError, match="Cannot modify ReadOnlyDict"):
        selector_class.allowed_context_keys["some_key"] = frozenset()


@pytest.mark.parametrize(
    "selector_class",
    [
        pytest.param(selector.AttributeSelector, id="attribute"),
        pytest.param(selector.DeviceClassSelector, id="device_class"),
        pytest.param(selector.MediaSelector, id="media"),
        pytest.param(selector.StateSelector, id="state"),
        pytest.param(selector.UnitOfMeasurementSelector, id="unit_of_measurement"),
    ],
)
def test_allowed_context_keys_values_immutable(
    selector_class: type[selector.Selector],
) -> None:
    """Test allowed_context_keys values cannot be modified."""
    for allowed_types in selector_class.allowed_context_keys.values():
        assert isinstance(allowed_types, frozenset)


def _test_selector(
    selector_type: str,
    schema: dict | None,
    valid_selections: Iterable[Any],
    invalid_selections: Iterable[Any],
    converter: Callable[[Any], Any] | None = None,
):
    """Help test a selector."""

    def default_converter(x):
        return x

    if converter is None:
        converter = default_converter

    # Validate selector configuration
    config = {selector_type: schema}
    selector.validate_selector(config)
    selector_instance = selector.selector(config)
    assert selector_instance == selector.selector(config)
    assert selector_instance != 5
    # We do not allow enums in the config, as they cannot serialize
    assert not any(isinstance(val, Enum) for val in selector_instance.config.values())

    # Use selector in schema and validate
    validation_schema = probatio.Schema({"selection": selector_instance})
    for selection in valid_selections:
        assert validation_schema({"selection": selection}) == {
            "selection": converter(selection)
        }
    for selection in invalid_selections:
        with pytest.raises(probatio.Invalid):
            validation_schema({"selection": selection})

    # Serialize selector
    selector_instance = selector.selector({selector_type: schema})
    assert selector_instance.serialize() == {
        "selector": {selector_type: selector_instance.config}
    }
    # Test serialized selector can be dumped to YAML
    yaml_util.dump(selector_instance.serialize())


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (None, ("abc123",), (None,)),
        ({}, ("abc123",), (None,)),
        ({"integration": "zha"}, ("abc123",), (None,)),
        ({"manufacturer": "mock-manuf"}, ("abc123",), (None,)),
        ({"model": "mock-model"}, ("abc123",), (None,)),
        ({"manufacturer": "mock-manuf", "model": "mock-model"}, ("abc123",), (None,)),
        (
            {"integration": "zha", "manufacturer": "mock-manuf", "model": "mock-model"},
            ("abc123",),
            (None,),
        ),
        ({"entity": {"device_class": "motion"}}, ("abc123",), (None,)),
        ({"entity": {"device_class": ["motion", "temperature"]}}, ("abc123",), (None,)),
        (
            {
                "entity": [
                    {"domain": "light"},
                    {"domain": "binary_sensor", "device_class": "motion"},
                ]
            },
            ("abc123",),
            (None,),
        ),
        (
            {
                "integration": "zha",
                "manufacturer": "mock-manuf",
                "model": "mock-model",
                "entity": {"domain": "binary_sensor", "device_class": "motion"},
            },
            ("abc123",),
            (None,),
        ),
        (
            {"multiple": True},
            (["abc123", "def456"],),
            ("abc123", None, ["abc123", None]),
        ),
        (
            {
                "filter": {
                    "integration": "zha",
                    "manufacturer": "mock-manuf",
                    "model": "mock-model",
                    "model_id": "mock-model_id",
                }
            },
            ("abc123",),
            (None,),
        ),
        (
            {
                "filter": [
                    {
                        "integration": "zha",
                        "manufacturer": "mock-manuf",
                        "model": "mock-model",
                        "model_id": "mock-model_id",
                    },
                    {
                        "integration": "matter",
                        "manufacturer": "other-mock-manuf",
                        "model": "other-mock-model",
                        "model_id": "other-mock-model_id",
                    },
                ]
            },
            ("abc123",),
            (None,),
        ),
    ],
)
def test_device_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test device selector."""
    _test_selector("device", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    "schema",
    [
        # model_id should be used under the filter key
        {"model_id": "mock-model_id"},
    ],
)
def test_device_selector_schema_error(schema) -> None:
    """Test device selector."""
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"device": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        ({}, ("sensor.abc123", FAKE_UUID), (None, "abc123")),
        ({"integration": "zha"}, ("sensor.abc123", FAKE_UUID), (None, "abc123")),
        ({"domain": "light"}, ("light.abc123", FAKE_UUID), (None, "sensor.abc123")),
        (
            {"domain": ["light", "sensor"]},
            ("light.abc123", "sensor.abc123", FAKE_UUID),
            (None, "dog.abc123"),
        ),
        ({"device_class": "motion"}, ("sensor.abc123", FAKE_UUID), (None, "abc123")),
        (
            {"device_class": ["motion", "temperature"]},
            ("sensor.abc123", FAKE_UUID),
            (None, "abc123"),
        ),
        (
            {"integration": "zha", "domain": "light"},
            ("light.abc123", FAKE_UUID),
            (None, "sensor.abc123"),
        ),
        (
            {"integration": "zha", "domain": "binary_sensor", "device_class": "motion"},
            ("binary_sensor.abc123", FAKE_UUID),
            (None, "sensor.abc123"),
        ),
        (
            {"multiple": True, "domain": "sensor"},
            (["sensor.abc123", "sensor.def456"], ["sensor.abc123", FAKE_UUID]),
            (
                "sensor.abc123",
                FAKE_UUID,
                None,
                "abc123",
                ["sensor.abc123", "light.def456"],
            ),
        ),
        (
            {
                "include_entities": ["sensor.abc123", "sensor.def456", "sensor.ghi789"],
                "exclude_entities": ["sensor.ghi789", "sensor.jkl123"],
            },
            ("sensor.abc123", FAKE_UUID),
            ("sensor.ghi789", "sensor.jkl123"),
        ),
        (
            {
                "multiple": True,
                "include_entities": ["sensor.abc123", "sensor.def456", "sensor.ghi789"],
                "exclude_entities": ["sensor.ghi789", "sensor.jkl123"],
            },
            (["sensor.abc123", "sensor.def456"], ["sensor.abc123", FAKE_UUID]),
            (
                ["sensor.abc123", "sensor.jkl123"],
                ["sensor.abc123", "sensor.ghi789"],
            ),
        ),
        (
            {"multiple": True, "reorder": True},
            ((["sensor.abc123", "sensor.def456"],)),
            (None, "abc123", ["sensor.abc123", None]),
        ),
        (
            {"filter": {"domain": "light"}},
            ("light.abc123", FAKE_UUID),
            (None,),
        ),
        (
            {
                "filter": [
                    {"domain": "light"},
                    {"domain": "binary_sensor", "device_class": "motion"},
                ]
            },
            ("light.abc123", "binary_sensor.abc123", FAKE_UUID),
            (None,),
        ),
        (
            {
                "filter": [
                    {"supported_features": ["light.LightEntityFeature.EFFECT"]},
                ]
            },
            ("light.abc123", "blah.blah", FAKE_UUID),
            (None,),
        ),
        (
            {
                "filter": [
                    {
                        "supported_features": [
                            [
                                "light.LightEntityFeature.EFFECT",
                                "light.LightEntityFeature.TRANSITION",
                            ]
                        ]
                    },
                ]
            },
            ("light.abc123", "blah.blah", FAKE_UUID),
            (None,),
        ),
        (
            {
                "filter": [
                    {
                        "supported_features": [
                            "light.LightEntityFeature.EFFECT",
                            "light.LightEntityFeature.TRANSITION",
                        ]
                    },
                ]
            },
            ("light.abc123", "blah.blah", FAKE_UUID),
            (None,),
        ),
        (
            {
                "filter": [
                    {
                        "device": {
                            "manufacturer": "mock-manuf",
                            "model": "mock-model",
                            "model_id": "mock-model_id",
                        }
                    }
                ]
            },
            ("light.abc123", "blah.blah", FAKE_UUID),
            (None,),
        ),
        (
            {
                "filter": [
                    {
                        "domain": "binary_sensor",
                        "device": {
                            "integration": "zha",
                            "manufacturer": "mock-manuf",
                            "model": "mock-model",
                            "model_id": "mock-model_id",
                        },
                    },
                    {
                        "device": {
                            "integration": "matter",
                            "manufacturer": "other-mock-manuf",
                            "model": "other-mock-model",
                            "model_id": "other-mock-model_id",
                        },
                    },
                    {"unit_of_measurement": "baguette"},
                ]
            },
            ("light.abc123", "blah.blah", FAKE_UUID),
            (None,),
        ),
        (
            {
                "filter": [
                    {"unit_of_measurement": ["currywurst", "bratwurst"]},
                ]
            },
            ("light.abc123", "blah.blah", FAKE_UUID),
            (None,),
        ),
        (
            {
                "filter": [
                    {"capabilities": {"event_types": ["single_press", "press_start"]}},
                ]
            },
            ("event.abc123", "blah.blah", FAKE_UUID),
            (None,),
        ),
        (
            {
                "filter": [
                    {
                        "capabilities": {
                            "event_types": [["long_press_start", "long_press_end"]],
                            "hvac_modes": ["heat", ["cool", "dry"]],
                        }
                    },
                ]
            },
            ("event.abc123", "blah.blah", FAKE_UUID),
            (None,),
        ),
    ],
)
def test_entity_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test entity selector."""
    _test_selector("entity", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    "schema",
    [
        # Feature should be string specifying an enum member, not an int
        {"filter": [{"supported_features": [1]}]},
        # Invalid feature
        {"filter": [{"supported_features": ["blah"]}]},
        # Unknown feature enum
        {"filter": [{"supported_features": ["blah.FooEntityFeature.blah"]}]},
        # Unknown feature enum
        {"filter": [{"supported_features": ["light.FooEntityFeature.blah"]}]},
        # Unknown feature enum member
        {"filter": [{"supported_features": ["light.LightEntityFeature.blah"]}]},
        # supported_features should be used under the filter key
        {"supported_features": ["light.LightEntityFeature.EFFECT"]},
        # unit_of_measurement should be used under the filter key
        {"unit_of_measurement": ["currywurst", "bratwurst"]},
        # Invalid unit_of_measurement
        {"filter": [{"unit_of_measurement": 42}]},
        # capabilities should be used under the filter key
        {"capabilities": {"event_types": ["single_press"]}},
        # capabilities should map capability names to values
        {"filter": [{"capabilities": ["single_press"]}]},
        # Capability values should be a list
        {"filter": [{"capabilities": {"event_types": "single_press"}}]},
        # Invalid capability value
        {"filter": [{"capabilities": {"event_types": [42]}}]},
        # Device properties must be grouped under the device key
        {"filter": [{"manufacturer": "mock-manuf"}]},
        {"filter": [{"model": "mock-model"}]},
        {"filter": [{"model_id": "mock-model_id"}]},
        # reorder can only be used when multiple is true
        {"reorder": True},
        {"reorder": True, "multiple": False},
    ],
)
def test_entity_selector_schema_error(schema) -> None:
    """Test entity selector."""
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"entity": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        ({}, ("abc123",), (None,)),
        ({"entity": {}}, ("abc123",), (None,)),
        ({"entity": {"domain": "light"}}, ("abc123",), (None,)),
        (
            {"entity": {"domain": "binary_sensor", "device_class": "motion"}},
            ("abc123",),
            (None,),
        ),
        (
            {
                "entity": {
                    "domain": "binary_sensor",
                    "device_class": "motion",
                    "integration": "demo",
                }
            },
            ("abc123",),
            (None,),
        ),
        (
            {
                "entity": [
                    {"domain": "light"},
                    {"domain": "binary_sensor", "device_class": "motion"},
                ]
            },
            ("abc123",),
            (None,),
        ),
        (
            {"device": {"integration": "demo", "model": "mock-model"}},
            ("abc123",),
            (None,),
        ),
        (
            {
                "device": [
                    {"integration": "demo", "model": "mock-model"},
                    {"integration": "other-demo", "model": "other-mock-model"},
                ]
            },
            ("abc123",),
            (None,),
        ),
        (
            {
                "entity": {"domain": "binary_sensor", "device_class": "motion"},
                "device": {"integration": "demo", "model": "mock-model"},
            },
            ("abc123",),
            (None,),
        ),
        (
            {"multiple": True, "reorder": True},
            ((["abc123", "def456"],)),
            (None, "abc123", ["abc123", None]),
        ),
    ],
)
def test_area_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test area selector."""
    _test_selector("area", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    "schema",
    [
        # reorder can only be used when multiple is true
        {"reorder": True},
        {"reorder": True, "multiple": False},
    ],
)
def test_area_selector_schema_error(schema) -> None:
    """Test area selector."""
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"area": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("23ouih2iu23ou2", "2j4hp3uy4p87wyrpiuhk34"),
            (None, True, 1),
        ),
    ],
)
def test_assist_pipeline_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test assist pipeline selector."""
    _test_selector("assist_pipeline", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"min": 10, "max": 50},
            (
                10,
                50,
            ),
            (9, 51, math.nan, "nan", math.inf, -math.inf),
        ),
        ({"min": -100, "max": 100, "step": 5}, (), ()),
        ({"min": -20, "max": -10, "mode": "box"}, (), ()),
        (
            {
                "min": 0,
                "max": 100,
                "unit_of_measurement": "seconds",
                "mode": "slider",
                "translation_key": "foo",
            },
            (),
            (),
        ),
        ({"min": 10, "max": 1000, "mode": "slider", "step": 0.5}, (), ()),
        (
            {"mode": "box"},
            (10,),
            (math.nan, "nan", math.inf, -math.inf),
        ),
        ({"mode": "box", "step": "any"}, (), ()),
        ({"mode": "slider", "min": 0, "max": 1, "step": "any"}, (), ()),
        ({}, (), ()),
    ],
)
def test_number_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test number selector."""
    _test_selector("number", schema, valid_selections, invalid_selections)


def test_number_selector_schema_default_mode() -> None:
    """Test number selector default mode set on min/max."""
    assert selector.selector({"number": {"min": 10, "max": 50}}).config == {
        "mode": "slider",
        "min": 10.0,
        "max": 50.0,
        "step": 1.0,
    }
    assert selector.selector({"number": {}}).config == {
        "mode": "box",
        "step": "any",
    }
    assert selector.selector({"number": {"min": "10"}}).config == {
        "mode": "box",
        "min": 10.0,
        "step": "any",
    }
    assert selector.selector(
        {"number": {"min": 10, "max": 50, "mode": "box"}}
    ).config == {
        "mode": "box",
        "min": 10.0,
        "max": 50.0,
        "step": "any",
    }
    assert selector.selector({"number": {"mode": "box", "step": 0.5}}).config == {
        "mode": "box",
        "step": 0.5,
    }


@pytest.mark.parametrize(
    "schema",
    [
        {"mode": "slider"},  # Must have min+max in slider mode
    ],
)
def test_number_selector_schema_error(schema) -> None:
    """Test number selector."""
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"number": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"mode": "crossed"},
            (
                {"type": "above", "value": {"number": 10}},
                {"type": "below", "value": {"entity": "sensor.temperature"}},
                {
                    "type": "between",
                    "value_min": {"number": 10},
                    "value_max": {"number": 20},
                },
                {
                    "type": "outside",
                    "value_min": {"number": 10},
                    "value_max": {"entity": "sensor.max_temp"},
                },
                {
                    "type": "between",
                    "value_min": {"number": -math.inf},
                    "value_max": {"number": math.inf},
                },
            ),
            (
                None,
                "not_a_dict",
                {},
                {"type": "above"},  # Missing value
                {"type": "below"},  # Missing value
                {"type": "between", "value_min": {"number": 10}},  # Missing value_max
                {"type": "outside", "value_max": {"number": 20}},  # Missing value_min
                {"type": "above", "value": {}},  # Entry missing number and entity
                {"type": "above", "value": {"number": math.nan}},
                {"type": "above", "value": {"number": "nan"}},
                {
                    "type": "above",
                    "value": {
                        "active_choice": "number",
                        "number": math.nan,
                        "entity": "sensor.foo",
                    },
                },
                {
                    "type": "between",
                    "value_min": {"number": math.nan},
                    "value_max": {"number": 20},
                },
                {"type": "above", "value": {"number": 10}, "extra": "key"},
                {"type": "invalid_type", "value": {"number": 10}},
                {
                    "type": "above",
                    "value": {"active_choice": "invalid", "number": 10},
                },  # Invalid active_choice
                {
                    "type": "above",
                    "value": {"active_choice": "number", "entity": "sensor.foo"},
                },  # active_choice "number" but only entity key present
                {
                    "type": "above",
                    "value": {"active_choice": "entity", "number": 10},
                },  # active_choice "entity" but only number key present
                {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 10},
                },  # value_min > value_max
                {
                    "type": "above",
                    "value": {"number": 10, "entity": "sensor.foo"},
                },  # Both number and entity without active_choice
                {"type": "any"},  # "any" not allowed without mode "changed"
            ),
        ),
        (
            {"mode": "crossed", "unit_of_measurement": ["°C", "°F"]},
            (
                {
                    "type": "above",
                    "value": {"number": 10, "unit_of_measurement": "°C"},
                },
            ),
            (
                # Unit missing
                {
                    "type": "between",
                    "value_min": {"number": 10},
                    "value_max": {"number": 20},
                },
                # Unit not in allowed list
                {
                    "type": "above",
                    "value": {"number": 10, "unit_of_measurement": "K"},
                },
                {"type": "any"},  # "any" not allowed without mode "changed"
            ),
        ),
        (
            {"mode": "crossed", "number": {"min": 0, "max": 100}},
            ({"type": "above", "value": {"number": 50}},),
            (
                {"type": "above", "value": {"number": -1}},  # Below min
                {"type": "above", "value": {"number": 101}},  # Above max
                {"type": "any"},  # "any" not allowed without mode "changed"
            ),
        ),
        (
            {"mode": "crossed", "entity": {"domain": "sensor"}},
            ({"type": "above", "value": {"entity": "sensor.temperature"}},),
            (),
        ),
        (
            {
                "mode": "crossed",
                "entity": [{"domain": "sensor"}, {"domain": "input_number"}],
            },
            ({"type": "above", "value": {"entity": "sensor.temperature"}},),
            (),
        ),
        (
            {"mode": "crossed"},
            (
                {"type": "above", "value": {"number": 10}},
                {"type": "below", "value": {"number": 5}},
            ),
            ({"type": "any"},),  # "any" not allowed for mode "crossed"
        ),
        (
            {"mode": "changed"},
            (
                {"type": "above", "value": {"number": 10}},
                {"type": "any"},
            ),
            (),
        ),
        (
            {"mode": "is"},
            ({"type": "above", "value": {"number": 10}},),
            ({"type": "any"},),  # "any" not allowed for mode "is"
        ),
    ],
)
def test_numeric_threshold_selector_schema(
    schema: dict[str, Any],
    valid_selections: tuple[Any, ...],
    invalid_selections: tuple[Any, ...],
) -> None:
    """Test numeric threshold selector."""
    _test_selector("numeric_threshold", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("value", "path"),
    [
        pytest.param(
            {"type": "above", "value": {"number": math.nan}},
            ["value", "number"],
            id="above",
        ),
        pytest.param(
            {
                "type": "between",
                "value_min": {"number": math.nan},
                "value_max": {"number": 20},
            },
            ["value_min", "number"],
            id="between",
        ),
    ],
)
def test_numeric_threshold_selector_nan_error(
    value: dict[str, Any], path: list[str]
) -> None:
    """Test the error for a NaN threshold points to the number."""
    with pytest.raises(probatio.Invalid, match="must not be NaN") as exc_info:
        selector.selector({"numeric_threshold": {"mode": "is"}})(value)
    assert exc_info.value.path == path


def test_numeric_threshold_selector_invalid_config() -> None:
    """Test numeric threshold selector rejects an invalid or missing mode in config."""
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"numeric_threshold": {"mode": "invalid_mode"}})
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"numeric_threshold": {}})
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"numeric_threshold": None})


@pytest.mark.parametrize(
    ("value_in", "value_out"),
    [
        # No active_choice: pass through unchanged
        (
            {"type": "above", "value": {"number": 10}},
            {"type": "above", "value": {"number": 10.0}},
        ),
        (
            {"type": "below", "value": {"entity": "sensor.temperature"}},
            {"type": "below", "value": {"entity": "sensor.temperature"}},
        ),
        # active_choice "number": keep number + unit_of_measurement, drop rest
        (
            {"type": "above", "value": {"active_choice": "number", "number": 10}},
            {"type": "above", "value": {"number": 10.0}},
        ),
        (
            {
                "type": "above",
                "value": {
                    "active_choice": "number",
                    "number": 5,
                    "unit_of_measurement": "°C",
                },
            },
            {"type": "above", "value": {"number": 5.0, "unit_of_measurement": "°C"}},
        ),
        # active_choice "entity": keep only entity, drop number and unit_of_measurement
        (
            {
                "type": "below",
                "value": {
                    "active_choice": "entity",
                    "entity": "sensor.temperature",
                    "number": 10,
                    "unit_of_measurement": "°C",
                },
            },
            {"type": "below", "value": {"entity": "sensor.temperature"}},
        ),
        # active_choice "entity": the dropped number may be NaN
        (
            {
                "type": "below",
                "value": {
                    "active_choice": "entity",
                    "entity": "sensor.temperature",
                    "number": math.nan,
                },
            },
            {"type": "below", "value": {"entity": "sensor.temperature"}},
        ),
        # active_choice "entity": keep only entity, drop unit_of_measurement
        (
            {
                "type": "below",
                "value": {
                    "active_choice": "entity",
                    "entity": "sensor.temperature",
                    "unit_of_measurement": "°C",
                },
            },
            {"type": "below", "value": {"entity": "sensor.temperature"}},
        ),
        # active_choice in value_min / value_max
        (
            {
                "type": "between",
                "value_min": {"active_choice": "number", "number": 10},
                "value_max": {
                    "active_choice": "entity",
                    "entity": "sensor.max_temp",
                },
            },
            {
                "type": "between",
                "value_min": {"number": 10.0},
                "value_max": {"entity": "sensor.max_temp"},
            },
        ),
        # "any" type passes through unchanged (no value fields)
        (
            {"type": "any"},
            {"type": "any"},
        ),
    ],
)
def test_numeric_threshold_selector_active_choice_extraction(
    value_in: Any, value_out: Any
) -> None:
    """Test that active_choice is stripped and only the active field is kept."""
    validation_schema = probatio.Schema(
        {"selection": selector.selector({"numeric_threshold": {"mode": "changed"}})}
    )
    assert validation_schema({"selection": value_in}) == {"selection": value_out}


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [({}, ("abc123",), (None,))],
)
def test_addon_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test add-on selector."""
    _test_selector("addon", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [({}, ("abc123",), (None,))],
)
def test_app_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test app selector."""
    _test_selector("app", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [({}, ("abc123", "/backup"), (None, "abc@123", "abc 123", ""))],
)
def test_backup_location_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test backup location selector."""
    _test_selector("backup_location", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [({}, (1, "one", None), ())],  # Everything can be coerced to bool
)
def test_boolean_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test boolean selector."""
    _test_selector(
        "boolean",
        schema,
        valid_selections,
        invalid_selections,
        bool,
    )


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {
                "choices": {
                    "text_choice": {"selector": {"text": {}}},
                    "number_choice": {"selector": {"number": {"min": 0, "max": 100}}},
                }
            },
            (
                # Direct value matching text selector
                "some text",
                # Direct value matching number selector
                42,
                # Explicit choice with active_choice key
                {"active_choice": "text_choice", "text_choice": "hello world"},
                {"active_choice": "number_choice", "number_choice": 50},
            ),
            (
                # None doesn't match any selector
                None,
                # Missing active_choice key
                {"text_choice": "hello"},
                # Invalid active_choice key
                {"active_choice": "invalid", "invalid": "value"},
                # Missing value for active choice
                {"active_choice": "text_choice"},
                # Wrong value type for number selector
                {"active_choice": "number_choice", "number_choice": "not a number"},
            ),
        ),
        (
            {
                "choices": {
                    "entity": {"selector": {"entity": {}}},
                    "device": {"selector": {"device": {}}},
                    "text": {"selector": {"text": {}}},
                }
            },
            (
                # Direct value matching entity selector
                "sensor.abc123",
                FAKE_UUID,
                # Explicit choice
                {"active_choice": "entity", "entity": "light.bedroom"},
                {"active_choice": "device", "device": "device123"},
                {"active_choice": "text", "text": "some text"},
            ),
            (
                None,
                # List doesn't match any selector
                ["sensor.abc", "light.def"],
                # Missing active_choice key
                {"entity": "sensor.abc"},
                # Invalid active_choice
                {"active_choice": "area", "area": "area123"},
            ),
        ),
    ],
)
def test_choose_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test choose selector."""

    def get_selected_value(data):
        """Get the selected value from the input."""
        if isinstance(data, dict) and "active_choice" in data:
            return data[data["active_choice"]]
        return data

    _test_selector(
        "choose", schema, valid_selections, invalid_selections, get_selected_value
    )


@pytest.mark.parametrize(
    ("schema", "raises"),
    [
        # Valid schemas
        (
            {
                "choices": {
                    "text": {"selector": {"text": {}}},
                    "number": {"selector": {"number": {}}},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "choices": {
                    "text": {"selector": selector.TextSelector()},
                    "number": {"selector": selector.NumberSelector()},
                }
            },
            does_not_raise(),
        ),
        # Invalid schemas
        (
            {},  # Missing required 'choices' key
            pytest.raises(probatio.Invalid),
        ),
        (
            {
                "choices": {}  # Empty choices dict
            },
            does_not_raise(),  # Empty dict is technically valid
        ),
        (
            {
                "choices": {
                    "text": {}  # Missing required 'selector' key in choice
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        (
            {
                "choices": {
                    "invalid": {"selector": {"not_exist": {}}}  # Invalid selector type
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        (
            {
                "choices": "not a dict"  # choices should be a dict
            },
            pytest.raises(probatio.Invalid),
        ),
        (
            {
                "choices": {
                    "invalid": {
                        "selector": {
                            "choose": {
                                "choices": {
                                    "text": {"selector": {"text": {}}},
                                    "number": {"selector": {"number": {}}},
                                }
                            }
                        }
                    }  # Nested choose is not allowed
                }
            },
            pytest.raises(probatio.Invalid),
        ),
    ],
)
def test_choose_selector_validate_schema(
    schema: dict, raises: AbstractContextManager
) -> None:
    """Test choose selector schema validation."""
    with raises:
        selector.validate_selector({"choose": schema})


def test_choose_selector_serialize(snapshot: SnapshotAssertion) -> None:
    """Test choose selector serialization."""
    # Test with dict-based selectors
    choose_selector = selector.ChooseSelector(
        {
            "choices": {
                "text_choice": {"selector": {"text": {"multiline": True}}},
                "number_choice": {"selector": {"number": {"min": 0, "max": 100}}},
                "entity_choice": {"selector": {"entity": {"domain": "light"}}},
                "object_choice": {
                    "selector": {
                        "object": {
                            "fields": {
                                "name": {
                                    "required": True,
                                    "selector": {"text": {}},
                                },
                                "percentage": {
                                    "selector": {"number": {}},
                                },
                            },
                            "multiple": False,
                            "label_field": "name",
                            "description_field": "percentage",
                        }
                    }
                },
            }
        }
    )
    assert choose_selector.serialize() == snapshot

    # Test with Selector object instances
    nested_choose = selector.ChooseSelector(
        {
            "choices": {
                "text_choice": {"selector": selector.TextSelector({"multiline": True})},
                "number_choice": {
                    "selector": selector.NumberSelector({"min": 0, "max": 100})
                },
            }
        }
    )
    nested_obj = selector.ObjectSelector(
        {
            "fields": {
                "choose": {
                    "required": True,
                    "selector": nested_choose,
                },
            }
        }
    )
    choose_selector_objects = selector.ChooseSelector(
        {
            "choices": {
                "text_choice": {
                    "selector": selector.TextSelector({"multiline": True}),
                },
                "number_choice": {
                    "selector": selector.NumberSelector({"min": 0, "max": 100}),
                },
                "object_choice": {
                    "selector": selector.ObjectSelector(
                        {
                            "fields": {
                                "name": {
                                    "required": True,
                                    "selector": selector.TextSelector({}),
                                },
                                "percentage": {
                                    "selector": selector.NumberSelector({}),
                                },
                                "object": {
                                    "selector": nested_obj,
                                },
                            },
                            "multiple": False,
                            "label_field": "name",
                            "description_field": "percentage",
                        }
                    )
                },
            }
        }
    )
    assert choose_selector_objects.serialize() == snapshot


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("6b68b250388cbe0d620c92dd3acc93ec", "76f2e8f9a6491a1b580b3a8967c27ddd"),
            (None, True, 1),
        ),
        (
            {"integration": "adguard"},
            ("6b68b250388cbe0d620c92dd3acc93ec", "76f2e8f9a6491a1b580b3a8967c27ddd"),
            (None, True, 1),
        ),
    ],
)
def test_config_entry_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test config entry selector."""
    _test_selector("config_entry", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("NL", "DE"),
            (None, True, 1),
        ),
        (
            {"countries": ["NL", "DE"]},
            ("NL", "DE"),
            (None, True, 1, "sv", "en"),
        ),
    ],
)
def test_country_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test country selector."""
    _test_selector("country", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [({}, ("00:00:00",), ("blah", None))],
)
def test_time_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test time selector."""
    _test_selector("time", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"entity_id": "sensor.abc"},
            ("on", "armed"),
            (None, True, 1, ["on"]),
        ),
        (
            {"entity_id": "sensor.abc", "multiple": True},
            (["on"], ["on", "off"], []),
            (None, True, 1, [True], [1], "on"),
        ),
        (
            {"hide_states": ["unknown", "unavailable"]},
            (),
            (),
        ),
        (
            {"attribute": "best_attribute"},
            (),
            (),
        ),
    ],
)
def test_state_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test state selector."""
    _test_selector("state", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (None, ("/dev/ttyUSB0", "/dev/ttyACM1", "COM3"), (None, 1, True)),
        ({}, ("/dev/ttyUSB0",), (None,)),
        (
            {
                "extra_recommended_domains": [
                    "homeassistant_yellow",
                    "homeassistant_sky_connect",
                ]
            },
            ("/dev/ttyUSB0",),
            (None,),
        ),
        ({"extra_recommended_domains": []}, ("/dev/ttyUSB0",), (None,)),
    ],
)
def test_serial_port_selector_schema(
    schema: dict | None,
    valid_selections: tuple[Any, ...],
    invalid_selections: tuple[Any, ...],
) -> None:
    """Test serial port selector."""
    _test_selector("serial_port", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        ({}, ({"entity_id": ["sensor.abc123"]},), ("abc123", None)),
        ({"entity": {}}, (), ()),
        ({"entity": {"domain": "light"}}, (), ()),
        ({"entity": {"domain": "binary_sensor", "device_class": "motion"}}, (), ()),
        (
            {
                "entity": [
                    {"domain": "light"},
                    {"domain": "binary_sensor", "device_class": "motion"},
                ]
            },
            (),
            (),
        ),
        (
            {
                "entity": {
                    "domain": "binary_sensor",
                    "device_class": "motion",
                    "integration": "demo",
                }
            },
            (),
            (),
        ),
        ({"device": {"integration": "demo", "model": "mock-model"}}, (), ()),
        (
            {
                "device": [
                    {"integration": "demo", "model": "mock-model"},
                    {"integration": "other-demo", "model": "other-mock-model"},
                ],
            },
            (),
            (),
        ),
        (
            {
                "entity": {"domain": "binary_sensor", "device_class": "motion"},
                "device": {"integration": "demo", "model": "mock-model"},
            },
            (),
            (),
        ),
        (
            {"primary_entities_only": True},
            (),
            (),
        ),
        (
            {"primary_entities_only": False},
            (),
            (),
        ),
        (
            {
                "entity": {"domain": "light"},
                "primary_entities_only": True,
            },
            (),
            (),
        ),
    ],
)
def test_target_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test target selector."""
    _test_selector("target", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [({}, ("abc123",), ())],
)
def test_action_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test action sequence selector."""
    _test_selector("action", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"mode": "trigger"},
            ("first", "all", "each"),
            ("last", "any", "invalid", None),
        ),
        (
            {"mode": "condition"},
            ("all", "any"),
            ("first", "each", "last", "invalid", None),
        ),
        (
            {"mode": "trigger", "translation_key": "trigger_behavior"},
            ("first", "all", "each"),
            ("last", "any", "invalid", None),
        ),
    ],
)
def test_automation_behavior_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test automation behavior selector."""
    _test_selector("automation_behavior", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    "schema",
    [
        {},
        {"mode": "invalid_mode"},
    ],
)
def test_automation_behavior_selector_schema_error(schema) -> None:
    """Test automation behavior selector config schema errors."""
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"automation_behavior": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        ({}, ("abc123", None, {"key": "value"}), ()),
        ({"multiple": False}, ("abc123", None, {"key": "value"}), ()),
        (
            {
                "fields": {
                    "name": {
                        "required": True,
                        "selector": {"text": {}},
                    },
                    "percentage": {
                        "selector": {"number": {}},
                    },
                },
                "multiple": False,
                "label_field": "name",
                "description_field": "percentage",
            },
            (
                {"name": "abc123", "percentage": 3},
                {"name": "abc123"},
            ),
            (
                "abc123",
                None,
                {"name": "abc123", "percentage": "nope"},
                [
                    {"name": "abc123", "percentage": 3},
                    {"name": "def987", "percentage": 5},
                ],
                [{"name": "abc123"}],
            ),
        ),
        (
            {
                "fields": {
                    "name": {
                        "required": True,
                        "selector": {"text": {}},
                    },
                    "percentage": {
                        "selector": {"number": {}},
                    },
                },
                "multiple": True,
                "label_field": "name",
                "description_field": "percentage",
            },
            (
                [
                    {"name": "abc123", "percentage": 3},
                    {"name": "def987", "percentage": 5},
                ],
                [{"name": "abc123"}],
            ),
            (
                "abc123",
                None,
                {"name": "abc123", "percentage": 3},
                [{"name": "abc123", "percentage": "nope"}],
                [{"name": "abc123", "percentage": 3, "not_exist": 5}],
            ),
        ),
    ],
)
def test_object_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test object selector."""
    _test_selector("object", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    "default",
    [
        pytest.param(0, id="zero"),
        pytest.param(False, id="false"),
        pytest.param("", id="empty-string"),
        pytest.param([], id="empty-list"),
        pytest.param({}, id="empty-dict"),
    ],
)
def test_object_selector_field_default(default: object) -> None:
    """Test object selector field default."""
    validated = selector.validate_selector(
        {
            "object": {
                "fields": {
                    "field": {
                        "selector": {"text": {}},
                        "default": default,
                    }
                }
            }
        }
    )
    assert validated["object"]["fields"]["field"]["default"] == default


def test_object_selector_uses_selectors(snapshot: SnapshotAssertion) -> None:
    """Test ObjectSelector serializer with Selector in ObjectSelectorField."""

    selector_type = "object"
    schema = {
        "fields": {
            "name": {
                "required": True,
                "selector": selector.TextSelector(),
            },
            "percentage": {
                "selector": selector.NumberSelector(
                    selector.NumberSelectorConfig(min=0, max=100)
                ),
                "default": 0,
            },
        },
        "multiple": True,
        "label_field": "name",
        "description_field": "percentage",
    }

    # Validate selector configuration
    config = {selector_type: schema}
    selector.validate_selector(config)
    selector_instance = selector.selector(config)
    selector_instance(
        [
            {"name": "Test 1", "percentage": 50},
            {"name": "Test 2", "percentage": 70},
        ]
    )

    # Serialize selector
    selector_instance = selector.selector({selector_type: schema})
    assert selector_instance.serialize() != {
        "selector": {selector_type: selector_instance.config}
    }
    assert selector_instance.serialize() == snapshot()

    # Test serialized selector can be dumped to YAML
    yaml_util.dump(selector_instance.serialize())


def test_nested_object_selectors(snapshot: SnapshotAssertion) -> None:
    """Test ObjectSelector custom serializer with nested ObjectSelectors."""

    selector_type = "object"
    schema = {
        "fields": {
            "name": {
                "required": True,
                "selector": selector.TextSelector(),
            },
            "object": {
                "selector": selector.ObjectSelector(
                    selector.ObjectSelectorConfig(
                        fields={
                            "no_name": {
                                "required": True,
                                "selector": selector.TextSelector(),
                            },
                            "other_name": {
                                "required": True,
                                "selector": selector.TextSelector(),
                            },
                            "new_object": {
                                "required": True,
                                "selector": selector.ObjectSelector(
                                    selector.ObjectSelectorConfig(
                                        fields={
                                            "title": {
                                                "required": True,
                                                "selector": selector.TextSelector(),
                                            },
                                            "description": {
                                                "required": True,
                                                "selector": selector.TextSelector(),
                                            },
                                        },
                                        multiple=False,
                                        label_field="title",
                                        description_field="description",
                                    )
                                ),
                            },
                        },
                        multiple=False,
                        label_field="no_name",
                        description_field="other_name",
                    )
                ),
            },
        },
        "multiple": True,
        "label_field": "name",
        "description_field": "percentage",
    }

    # Validate selector configuration
    config = {selector_type: schema}
    selector.validate_selector(config)
    selector_instance = selector.selector(config)

    # Serialize selector
    selector_instance = selector.selector({selector_type: schema})
    assert selector_instance.serialize() != {
        "selector": {selector_type: selector_instance.config}
    }
    assert selector_instance.serialize() == snapshot()

    # Test serialized selector can be dumped to YAML
    yaml_util.dump(selector_instance.serialize())


@pytest.mark.parametrize(
    ("schema", "raises"),
    [
        ({}, does_not_raise()),
        ({"multiple": False}, does_not_raise()),
        (
            {
                "fields": {
                    "name": {
                        "required": True,
                        "selector": {"text": {}},
                    },
                    "percentage": {
                        "selector": {"number": {}},
                    },
                },
                "multiple": True,
                "label_field": "name",
                "description_field": "percentage",
            },
            does_not_raise(),
        ),
        (
            {
                "fields": {
                    "name": {
                        "required": True,
                        "selector": selector.TextSelector(),
                    },
                    "percentage": {
                        "selector": selector.NumberSelector(),
                    },
                },
                "multiple": True,
                "label_field": "name",
                "description_field": "percentage",
            },
            does_not_raise(),
        ),
        (
            {
                "fields": {
                    "name": {
                        "required": True,
                        "selector": {"not_exist": {}},
                    },
                    "percentage": {
                        "selector": {"number": {}},
                    },
                },
                "multiple": True,
                "label_field": "name",
                "description_field": "percentage",
            },
            pytest.raises(probatio.Invalid),
        ),
        ({"multiple": "False"}, pytest.raises(probatio.Invalid)),
    ],
)
def test_object_selector_validate_schema(
    schema: dict, raises: AbstractContextManager
) -> None:
    """Test object selector schemas."""
    # Validate selector configuration

    with raises:
        selector.validate_selector({"object": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        ({}, ("abc123",), (None,)),
        ({"multiline": True}, (), ()),
        ({"multiline": False, "type": "email"}, (), ()),
        ({"prefix": "before", "suffix": "after"}, (), ()),
        (
            {"multiple": True},
            (["abc123", "def456"],),
            ("abc123", None, ["abc123", None]),
        ),
    ],
)
def test_text_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test text selector."""
    _test_selector("text", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"options": ["red", "green", "blue"]},
            ("red", "green", "blue"),
            ("cat", 0, None, ["red"]),
        ),
        (
            {
                "options": [
                    {"value": "red", "label": "Ruby Red"},
                    {"value": "green", "label": "Emerald Green"},
                ]
            },
            ("red", "green"),
            ("cat", 0, None, ["red"]),
        ),
        (
            {
                "options": ["red", "green", "blue"],
                "translation_key": "color",
            },
            ("red", "green", "blue"),
            ("cat", 0, None, ["red"]),
        ),
        (
            {
                "options": [
                    {"value": "red", "label": "Ruby Red"},
                    {"value": "green", "label": "Emerald Green"},
                ],
                "translation_key": "color",
            },
            ("red", "green"),
            ("cat", 0, None, ["red"]),
        ),
        (
            {"options": ["red", "green", "blue"], "multiple": True},
            (["red"], ["green", "blue"], []),
            ("cat", 0, None, "red"),
        ),
        (
            {
                "options": ["red", "green", "blue"],
                "multiple": True,
                "custom_value": True,
            },
            (["red"], ["green", "blue"], ["red", "cat"], []),
            ("cat", 0, None, "red"),
        ),
        (
            {"options": ["red", "green", "blue"], "custom_value": True},
            ("red", "green", "blue", "cat"),
            (0, None, ["red"]),
        ),
        (
            {"options": [], "custom_value": True},
            ("red", "cat"),
            (0, None, ["red"]),
        ),
        (
            {"options": [], "custom_value": True, "multiple": True, "mode": "list"},
            (["red"], ["green", "blue"], []),
            (0, None, "red"),
        ),
        (
            {"options": ["red", "green", "blue"], "sort": True},
            ("red", "blue"),
            (0, None, ["red"]),
        ),
    ],
)
def test_select_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test select selector."""
    _test_selector("select", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    "schema",
    [
        {},  # Must have options
        {"options": {"hello": "World"}},  # Options must be a list
        # Options must be strings or value / label pairs
        {"options": [{"hello": "World"}]},
        # Options must all be of the same type
        {"options": ["red", {"value": "green", "label": "Emerald Green"}]},
    ],
)
def test_select_selector_schema_error(schema) -> None:
    """Test select selector."""
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"select": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"domain": "sensor"},
            ("battery", "humidity", "temperature"),
            ("cat", 0, None, ["temperature"]),
        ),
        (
            {"domain": "binary_sensor"},
            ("door", "smoke", "gas"),
            ("cat", 0, None, ["gas"]),
        ),
        (
            {"domain": "switch"},
            ("outlet", "switch"),
            ("cat", 0, None, ["outlet"]),
        ),
        (
            {"domain": "sensor", "multiple": True},
            (["temperature"], ["temperature", "humidity"], []),
            ("battery", "beer", 0, None, "temperature", ["dog"]),
        ),
        pytest.param(
            {
                "domain": "sensor",
                "context": {"filter_unit_of_measurement": "unit_of_measurement"},
            },
            ("battery", "humidity", "temperature"),
            ("cat", 0, None, ["temperature"]),
            id="context_does_not_limit_selection",
        ),
    ],
)
def test_device_class_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test device class selector."""
    _test_selector("device_class", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "raises"),
    [
        pytest.param({"domain": "sensor"}, does_not_raise(), id="no_context"),
        pytest.param(
            {"domain": "sensor", "context": {}}, does_not_raise(), id="empty_context"
        ),
        pytest.param(
            {
                "domain": "sensor",
                "context": {"filter_unit_of_measurement": "unit_of_measurement"},
            },
            does_not_raise(),
            id="unit_of_measurement_context",
        ),
        pytest.param(
            {"domain": "sensor", "context": {"filter_entity": "entity_id"}},
            pytest.raises(probatio.Invalid),
            id="unknown_context_key",
        ),
        pytest.param(
            {"domain": "sensor", "context": {"filter_unit_of_measurement": 1}},
            pytest.raises(probatio.Invalid),
            id="context_value_not_a_string",
        ),
        pytest.param(
            {"domain": "sensor", "context": "unit_of_measurement"},
            pytest.raises(probatio.Invalid),
            id="context_not_a_dict",
        ),
    ],
)
def test_device_class_selector_validate_schema(
    schema: dict[str, Any], raises: AbstractContextManager
) -> None:
    """Test device class selector schemas."""
    with raises:
        selector.validate_selector({"device_class": schema})


def test_device_class_selector_context_in_config() -> None:
    """Test the device class selector context is kept in the selector config."""
    context = {"filter_unit_of_measurement": "unit_of_measurement"}
    device_class_selector = selector.selector(
        {"device_class": {"domain": "sensor", "context": context}}
    )

    assert device_class_selector.serialize() == {
        "selector": {
            "device_class": {"domain": "sensor", "multiple": False, "context": context}
        }
    }
    assert device_class_selector == selector.DeviceClassSelector(
        selector.DeviceClassSelectorConfig(domain="sensor", context=context)
    )
    assert device_class_selector != selector.DeviceClassSelector(
        selector.DeviceClassSelectorConfig(domain="sensor")
    )


def test_device_class_selector_allowed_context_keys() -> None:
    """Test device class selector allows unit of measurement context."""
    # The module uses a string literal for it, so compare with the real selector type
    assert selector.DeviceClassSelector.allowed_context_keys == {
        "filter_unit_of_measurement": {
            selector.UnitOfMeasurementSelector.selector_type
        },
    }


@pytest.mark.parametrize(
    ("schema", "raises"),
    [
        (None, does_not_raise()),
        ({}, does_not_raise()),
        ({"multiple": False}, does_not_raise()),
        ({"multiple": True}, does_not_raise()),
        ({"state_classes": "total"}, does_not_raise()),
        ({"state_classes": ["total"]}, does_not_raise()),
        ({"state_classes": ["total", "measurement"]}, does_not_raise()),
        ({"state_classes": ["cat"]}, pytest.raises(probatio.Invalid)),
        ({"state_classes": ["total", "beer"]}, pytest.raises(probatio.Invalid)),
        ({"state_classes": ["cat", "total"]}, pytest.raises(probatio.Invalid)),
    ],
)
def test_state_class_selector_validate_schema(
    schema: dict, raises: AbstractContextManager
) -> None:
    """Test state class selector schemas."""
    # Validate selector configuration

    with raises:
        selector.validate_selector({"state_class": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("measurement", "total", "total_increasing", "measurement_angle"),
            ("cat", 0, None, ["measurement"]),
        ),
        (
            None,
            ("measurement", "total", "total_increasing", "measurement_angle"),
            ("cat", 0, None, ["measurement"]),
        ),
        (
            {"multiple": True},
            (["measurement"], ["total", "total_increasing", "measurement_angle"]),
            ("measurement", 0, None, ["cat"]),
        ),
        (
            {
                "state_classes": ["measurement", "total", "total_increasing"],
                "multiple": True,
            },
            (["measurement"], ["total", "total_increasing"]),
            ("measurement", 0, None, ["cat"], ["measurement_angle"]),
        ),
        (
            {
                "state_classes": ["measurement", "total", "total_increasing"],
            },
            ("measurement", "total", "total_increasing"),
            (["measurement"], 0, None, "dog", "measurement_angle"),
        ),
    ],
)
def test_state_class_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test state class selector."""
    _test_selector("state_class", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "raises"),
    [
        (None, does_not_raise()),
        ({}, does_not_raise()),
        ({"state_classes": "total"}, does_not_raise()),
        ({"state_classes": None}, does_not_raise()),
        ({"state_classes": "invalid"}, pytest.raises(probatio.Invalid)),
        ({"state_classes": ["total"]}, does_not_raise()),
        ({"state_classes": ["invalid"]}, pytest.raises(probatio.Invalid)),
        ({"device_classes": None}, does_not_raise()),
        ({"device_classes": "date"}, does_not_raise()),
        ({"device_classes": "enum"}, does_not_raise()),
        ({"device_classes": "temperature"}, does_not_raise()),
        ({"device_classes": "invalid"}, pytest.raises(probatio.Invalid)),
        ({"device_classes": ["temperature", "humidity"]}, does_not_raise()),
        ({"device_classes": ["invalid"]}, pytest.raises(probatio.Invalid)),
        ({"context": {}}, does_not_raise()),
        ({"context": {"filter_device_class": "device_class"}}, does_not_raise()),
        (
            {
                "context": {
                    "filter_device_class": "device_class",
                    "filter_state_class": "state_class",
                }
            },
            does_not_raise(),
        ),
        ({"context": {"filter_entity": "entity_id"}}, pytest.raises(probatio.Invalid)),
        ({"context": {"filter_device_class": 1}}, pytest.raises(probatio.Invalid)),
        ({"context": "device_class"}, pytest.raises(probatio.Invalid)),
        (
            {
                "device_classes": "temperature",
                "context": {"filter_state_class": "state_class"},
            },
            does_not_raise(),
        ),
        (
            {
                "state_classes": "measurement",
                "context": {"filter_device_class": "device_class"},
            },
            does_not_raise(),
        ),
        (
            {"device_classes": None, "context": {"filter_device_class": "dc"}},
            does_not_raise(),
        ),
        (
            {"state_classes": [], "context": {"filter_state_class": "sc"}},
            does_not_raise(),
        ),
        (
            {
                "device_classes": "temperature",
                "context": {"filter_device_class": "device_class"},
            },
            pytest.raises(probatio.Invalid, match="filter_device_class"),
        ),
        (
            {
                "state_classes": ["measurement"],
                "context": {"filter_state_class": "state_class"},
            },
            pytest.raises(probatio.Invalid, match="filter_state_class"),
        ),
    ],
)
def test_uom_selector_validate_schema(
    schema: dict, raises: AbstractContextManager
) -> None:
    """Test unit of measurement class selector schemas."""
    with raises:
        selector.validate_selector({"unit_of_measurement": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            (
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
                "cats",
                None,
            ),
            (5, ["cats"]),
        ),
        (
            None,
            (
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
                "cats",
                None,
            ),
            (5, ["cats"]),
        ),
        (
            {"device_classes": "temperature"},
            (
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
            ),
            ("cats", "dogs", DEGREE),
        ),
        (
            {"device_classes": "enum"},
            (None,),
            (
                "cats",
                "dogs",
                DEGREE,
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
            ),
        ),
        (
            {"device_classes": "date"},
            (None,),
            (
                "cats",
                "dogs",
                DEGREE,
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
            ),
        ),
        (
            {"state_classes": "measurement"},
            (
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
                "cats",
                "dogs",
            ),
            (),
        ),
        (
            {"state_classes": "measurement_angle"},
            (DEGREE,),
            (
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
                "cats",
                "dogs",
            ),
        ),
        (
            {"device_classes": "wind_direction", "state_classes": "measurement_angle"},
            (DEGREE,),
            (
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
                "cats",
                "dogs",
            ),
        ),
        (
            {"device_classes": "temperature", "state_classes": "measurement"},
            (
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
            ),
            ("cats", "dogs", DEGREE),
        ),
        (
            {"device_classes": "temperature", "state_classes": "measurement_angle"},
            (),
            (
                "cats",
                "dogs",
                DEGREE,
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
            ),
        ),
        (
            {
                "device_classes": ["battery", "humidity"],
                "state_classes": ["measurement_angle", "measurement"],
            },
            (PERCENTAGE,),
            (
                "cats",
                "dogs",
                DEGREE,
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
            ),
        ),
        (
            {
                "device_classes": ["battery", "humidity"],
                "state_classes": ["measurement"],
            },
            (PERCENTAGE,),
            (
                "cats",
                "dogs",
                DEGREE,
                UnitOfTemperature.KELVIN,
                UnitOfTemperature.CELSIUS,
                UnitOfTemperature.FAHRENHEIT,
            ),
        ),
        pytest.param(
            {"device_classes": ["temperature", "humidity"]},
            (UnitOfTemperature.CELSIUS, PERCENTAGE),
            ("cats", DEGREE, None),
            id="device_classes_union",
        ),
        pytest.param(
            {"device_classes": "aqi"},
            (None,),
            ("cats", PERCENTAGE),
            id="device_class_without_unit",
        ),
        pytest.param(
            {"device_classes": "monetary"},
            ("EUR", "USD", None),
            (5,),
            id="device_class_without_unit_limit",
        ),
        pytest.param(
            {"device_classes": ["temperature", "monetary"]},
            (UnitOfTemperature.CELSIUS, "EUR"),
            (5,),
            id="device_classes_mixed_unrestricted",
        ),
        pytest.param(
            {"device_classes": ["temperature", "enum"]},
            (UnitOfTemperature.CELSIUS, None),
            ("cats",),
            id="device_classes_mixed_non_numeric",
        ),
        pytest.param(
            {"state_classes": "measurement_angle"},
            (),
            (None,),
            id="state_class_limited_rejects_none",
        ),
        pytest.param(
            {"state_classes": ["measurement_angle", "measurement"]},
            (DEGREE, PERCENTAGE, "cats", None),
            (5,),
            id="state_classes_mixed_unrestricted",
        ),
    ],
)
def test_uom_selector_schema(
    schema: dict[str, Any] | None,
    valid_selections: tuple[Any, ...],
    invalid_selections: tuple[Any, ...],
) -> None:
    """Test uom class selector."""
    _test_selector("unit_of_measurement", schema, valid_selections, invalid_selections)


def test_uom_selector_context_in_config() -> None:
    """Test the uom selector context is kept in the selector config."""
    context = {
        "filter_device_class": "device_class",
        "filter_state_class": "state_class",
    }
    uom_selector = selector.selector({"unit_of_measurement": {"context": context}})

    assert uom_selector.serialize() == {
        "selector": {"unit_of_measurement": {"context": context}}
    }
    assert uom_selector == selector.UnitOfMeasurementSelector(
        selector.UnitOfMeasurementSelectorConfig(context=context)
    )
    assert uom_selector != selector.UnitOfMeasurementSelector()


def test_uom_selector_allowed_context_keys() -> None:
    """Test uom selector allows device class and state class context."""
    assert selector.UnitOfMeasurementSelector().allowed_context_keys == {
        "filter_device_class": {"device_class"},
        "filter_state_class": {"state_class"},
    }


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"entity_id": "sensor.abc"},
            ("friendly_name", "device_class"),
            (None,),
        ),
        (
            {"entity_id": "sensor.abc", "hide_attributes": ["friendly_name"]},
            ("device_class", "state_class"),
            (None,),
        ),
    ],
)
def test_attribute_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test attribute selector."""
    _test_selector("attribute", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            (
                {
                    "seconds": 10
                },  # Seconds is allowed also if `enable_second` is not set
                {"days": 10},  # Days is allowed also if `enable_day` is not set
                {"milliseconds": 500},
            ),
            (None, {}, {"seconds": -1}),
        ),
        (
            {"enable_day": True, "enable_millisecond": True, "enable_second": True},
            ({"seconds": 10}, {"days": 10}, {"milliseconds": 500}),
            (None, {}, {"seconds": -1}),
        ),
        (
            {"mode": "positive"},
            ({"seconds": 10},),
            (None, {}, {"seconds": -1}),
        ),
        (
            {"allow_negative": True},
            ({"seconds": 10}, {"seconds": -1}),
            (None, {}),
        ),
        (
            {"mode": "signed"},
            ({"seconds": 10}, {"seconds": -1}, {"hours": -1, "minutes": -30}),
            (None, {}),
        ),
        (
            {"mode": "offset", "enable_day": True},
            (
                {"seconds": 10},
                {"hours": -1, "minutes": -30},
                {"days": 0, "hours": 0, "minutes": 0, "seconds": 0},
            ),
            (None, {}),
        ),
    ],
)
def test_duration_selector_schema(
    schema: dict[str, Any],
    valid_selections: tuple[Any, ...],
    invalid_selections: tuple[Any, ...],
) -> None:
    """Test duration selector."""
    _test_selector("duration", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    "schema",
    [
        {"mode": "sideways"},
        {"mode": "positive", "allow_negative": True},
        {"mode": "signed", "allow_negative": False},
        {"mode": "offset", "allow_negative": False},
    ],
)
def test_duration_selector_invalid_config(schema: dict[str, Any]) -> None:
    """Test duration selector rejects an unknown mode or a conflicting alias."""
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"duration": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("mdi:abc",),
            (None,),
        ),
    ],
)
def test_icon_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test icon selector."""
    _test_selector("icon", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("abc",),
            (None,),
        ),
        (
            {"include_default": True},
            ("abc",),
            (None,),
        ),
    ],
)
def test_theme_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test theme selector."""
    _test_selector("theme", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            (
                {
                    "entity_id": "sensor.abc",
                    "media_content_id": "abc",
                    "media_content_type": "def",
                },
                {
                    "entity_id": "sensor.abc",
                    "media_content_id": "abc",
                    "media_content_type": "def",
                    "metadata": {},
                },
            ),
            (
                None,
                "abc",
                {},
                # We require entity_id when accept is not set
                {
                    "media_content_id": "abc",
                    "media_content_type": "def",
                },
            ),
        ),
        (
            {
                "accept": ["image/*"],
            },
            (
                {
                    "media_content_id": "abc",
                    "media_content_type": "def",
                },
                {
                    "media_content_id": "abc",
                    "media_content_type": "def",
                    "metadata": {},
                },
            ),
            (
                None,
                "abc",
                {},
                {
                    # We do not allow entity_id when accept is set
                    "entity_id": "sensor.abc",
                    "media_content_id": "abc",
                    "media_content_type": "def",
                    "metadata": {},
                },
            ),
        ),
        (
            {
                "accept": ["image/*"],
                "image_upload": True,
            },
            (
                {
                    "media_content_id": "abc",
                    "media_content_type": "def",
                },
                {
                    "media_content_id": "abc",
                    "media_content_type": "def",
                    "metadata": {},
                },
            ),
            (
                None,
                "abc",
                {},
                {
                    # We do not allow entity_id when accept is set
                    "entity_id": "sensor.abc",
                    "media_content_id": "abc",
                    "media_content_type": "def",
                    "metadata": {},
                },
            ),
        ),
    ],
)
def test_media_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test media selector."""
    _test_selector("media", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    "schema",
    [
        # image_upload can only be used when accept is not empty
        {"image_upload": True},
        {"image_upload": True, "accept": []},
    ],
)
def test_media_selector_schema_error(
    schema: dict[str, bool | list[str]],
) -> None:
    """Test media selector with invalid config."""
    with pytest.raises(
        probatio.Invalid, match="image_upload can only be used when accept is not empty"
    ):
        selector.validate_selector({"media": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"multiple": True},
            (
                [
                    {
                        "entity_id": "sensor.abc",
                        "media_content_id": "abc",
                        "media_content_type": "def",
                        "metadata": {},
                    },
                    {
                        "entity_id": "sensor.def",
                        "media_content_id": "ghi",
                        "media_content_type": "jkl",
                    },
                ],
                # Not a list is automatically converted to a list
                {
                    "entity_id": "sensor.abc",
                    "media_content_id": "abc",
                    "media_content_type": "def",
                    "metadata": {},
                },
            ),
            (
                None,
                # Missing required key in one item
                [
                    {
                        "entity_id": "sensor.abc",
                        "media_content_id": "abc",
                        "media_content_type": "def",
                    },
                    {
                        "entity_id": "sensor.def",
                        "media_content_id": "ghi",
                    },
                ],
            ),
        ),
        (
            {"multiple": True, "accept": ["image/*"]},
            (
                [
                    {
                        "media_content_id": "abc",
                        "media_content_type": "def",
                    },
                    {
                        "media_content_id": "ghi",
                        "media_content_type": "jkl",
                        "metadata": {},
                    },
                ],
            ),
            (
                None,
                # entity_id not allowed when accept is set
                [
                    {
                        "entity_id": "sensor.abc",
                        "media_content_id": "abc",
                        "media_content_type": "def",
                    }
                ],
            ),
        ),
    ],
)
def test_media_selector_schema_multiple(
    schema, valid_selections, invalid_selections
) -> None:
    """Test media selector with multiple selections."""

    def ensure_list(data):
        if isinstance(data, list):
            return data
        # Multiple=true wraps single values in list.
        return [data] if schema.get("multiple") else data

    _test_selector(
        "media",
        schema,
        valid_selections,
        invalid_selections,
        ensure_list,
    )


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("nl", "fr"),
            (None, True, 1),
        ),
        (
            {"languages": ["nl", "fr"]},
            ("nl", "fr"),
            (None, True, 1, "de", "en"),
        ),
    ],
)
def test_language_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test language selector."""
    _test_selector("language", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            (
                {
                    "latitude": 1.0,
                    "longitude": 2.0,
                },
                {
                    "latitude": 1.0,
                    "longitude": 2.0,
                    "radius": 3.0,
                },
                {
                    "latitude": 1,
                    "longitude": 2,
                    "radius": 3,
                },
            ),
            (
                None,
                "abc",
                {},
                {"latitude": 1.0},
                {"longitude": 1.0},
                {
                    "latitude": 91.0,
                    "longitude": 1.0,
                },
                {
                    "latitude": -91.0,
                    "longitude": 1.0,
                },
                {
                    "latitude": 1.0,
                    "longitude": 181.0,
                },
                {
                    "latitude": 1.0,
                    "longitude": -181.0,
                },
            ),
        ),
    ],
)
def test_location_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test location selector."""

    _test_selector("location", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ([0, 0, 0], [255, 255, 255], [0.0, 0.0, 0.0], [255.0, 255.0, 255.0]),
            (None, "abc", [0, 0, "nil"], (255, 255, 255)),
        ),
    ],
)
def test_rgb_color_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test color_rgb selector."""

    _test_selector("color_rgb", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            (100, 100.0),
            (None, "abc", [100]),
        ),
        (
            {"min_mireds": 100, "max_mireds": 200},
            (100, 200),
            (99, 201),
        ),
        (
            {"unit": "mired", "min": 100, "max": 200},
            (100, 200),
            (99, 201),
        ),
        (
            {"unit": "kelvin", "min": 1000, "max": 2000},
            (1000, 2000),
            (999, 2001),
        ),
    ],
)
def test_color_tempselector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test color_temp selector."""

    _test_selector("color_temp", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("2022-03-24",),
            (None, "abc", "00:00", "2022-03-24 00:00", "2022-03-32"),
        ),
    ],
)
def test_date_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test date selector."""

    _test_selector("date", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("2022-03-24 00:00", "2022-03-24"),
            (None, "abc", "00:00", "2022-03-24 24:01"),
        ),
    ],
)
def test_datetime_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test datetime selector."""

    _test_selector("datetime", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [({}, ("abc123", "{{ now() }}"), (None, "{{ incomplete }", "{% if True %}Hi!"))],
)
@pytest.mark.usefixtures("hass")
def test_template_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test template selector."""
    _test_selector("template", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"accept": "image/*"},
            ("0182a1b99dbc5ae24aecd90c346605fa",),
            (None, "not-a-uuid", "abcd", 1),
        ),
    ],
)
def test_file_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test file selector."""

    _test_selector("file", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"value": True, "label": "Blah"},
            (True, 1),
            (None, False, 0, "abc", "def"),
        ),
        (
            {"value": False},
            (False, 0),
            (None, True, 1, "abc", "def"),
        ),
        (
            {"value": 0},
            (0, False),
            (None, True, 1, "abc", "def"),
        ),
        (
            {"value": 1},
            (1, True),
            (None, False, 0, "abc", "def"),
        ),
        (
            {"value": 4},
            (4,),
            (None, False, True, 0, 1, "abc", "def"),
        ),
        (
            {"value": "dog"},
            ("dog",),
            (None, False, True, 0, 1, "abc", "def"),
        ),
    ],
)
def test_constant_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test constant selector."""
    _test_selector("constant", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    "schema",
    [
        None,  # Value is mandatory
        {},  # Value is mandatory
        {"value": []},  # Value must be str, int or bool
        {"value": 123, "label": 123},  # Label must be str
    ],
)
def test_constant_selector_schema_error(schema) -> None:
    """Test constant selector."""
    with pytest.raises(probatio.Invalid):
        selector.validate_selector({"constant": schema})


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("home_assistant", "2j4hp3uy4p87wyrpiuhk34"),
            (None, True, 1),
        ),
        (
            {"language": "nl"},
            ("home_assistant", "2j4hp3uy4p87wyrpiuhk34"),
            (None, True, 1),
        ),
    ],
)
def test_conversation_agent_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test conversation agent selector."""
    _test_selector("conversation_agent", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            (
                [
                    {
                        "condition": "numeric_state",
                        "entity_id": ["sensor.temperature"],
                        "below": 20,
                    }
                ],
                [],
            ),
            ("abc"),
        ),
    ],
)
def test_condition_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test condition sequence selector."""
    _test_selector("condition", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            (
                [
                    {
                        "platform": "numeric_state",
                        "entity_id": ["sensor.temperature"],
                        "below": 20,
                    }
                ],
                [
                    {
                        "platform": "numeric_state",
                        "entity_id": ["sensor.temperature"],
                        "below": 20,
                    }
                ],
                [],
            ),
            ("abc"),
        ),
    ],
)
def test_trigger_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test trigger sequence selector."""

    def _custom_trigger_serializer(
        triggers: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        res = []
        for trigger in triggers:
            if "trigger" in trigger:
                trigger["platform"] = trigger.pop("trigger")
            res.append(trigger)
        return res

    _test_selector(
        "trigger",
        schema,
        valid_selections,
        invalid_selections,
        _custom_trigger_serializer,
    )


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {"data": "test", "scale": 5},
            ("test",),
            (False, 0, []),
        ),
        (
            {"data": "test"},
            ("test",),
            (True, 1, []),
        ),
        (
            {
                "data": "test",
                "scale": 5,
                "error_correction_level": selector.QrErrorCorrectionLevel.HIGH,
            },
            ("test",),
            (True, 1, []),
        ),
    ],
)
def test_qr_code_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test QR code selector."""
    _test_selector("qr_code", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        ({}, ("abc123",), (None,)),
        (
            {"multiple": True},
            ((["abc123", "def456"],)),
            (None, "abc123", ["abc123", None]),
        ),
    ],
)
def test_label_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test label selector."""
    _test_selector("label", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        ({}, ("abc123",), (None,)),
        ({"entity": {}}, ("abc123",), (None,)),
        ({"entity": {"domain": "light"}}, ("abc123",), (None,)),
        (
            {"entity": {"domain": "binary_sensor", "device_class": "motion"}},
            ("abc123",),
            (None,),
        ),
        (
            {
                "entity": {
                    "domain": "binary_sensor",
                    "device_class": "motion",
                    "integration": "demo",
                }
            },
            ("abc123",),
            (None,),
        ),
        (
            {
                "entity": [
                    {"domain": "light"},
                    {"domain": "binary_sensor", "device_class": "motion"},
                ]
            },
            ("abc123",),
            (None,),
        ),
        (
            {"device": {"integration": "demo", "model": "mock-model"}},
            ("abc123",),
            (None,),
        ),
        (
            {
                "device": [
                    {"integration": "demo", "model": "mock-model"},
                    {"integration": "other-demo", "model": "other-mock-model"},
                ]
            },
            ("abc123",),
            (None,),
        ),
        (
            {
                "entity": {"domain": "binary_sensor", "device_class": "motion"},
                "device": {"integration": "demo", "model": "mock-model"},
            },
            ("abc123",),
            (None,),
        ),
        (
            {"multiple": True},
            ((["abc123", "def456"],)),
            (None, "abc123", ["abc123", None]),
        ),
    ],
)
def test_floor_selector_schema(schema, valid_selections, invalid_selections) -> None:
    """Test floor selector."""
    _test_selector("floor", schema, valid_selections, invalid_selections)


@pytest.mark.parametrize(
    ("schema", "valid_selections", "invalid_selections"),
    [
        (
            {},
            ("sensor.temperature",),
            (None, ["sensor.temperature"]),
        ),
        (
            {"multiple": True},
            (["sensor.temperature", "sensor:external_temperature"], []),
            ("sensor.temperature",),
        ),
        (
            {"multiple": False},
            ("sensor.temperature",),
            (None, ["sensor.temperature"]),
        ),
    ],
)
def test_statistic_selector_schema(
    schema, valid_selections, invalid_selections
) -> None:
    """Test statistic selector."""
    _test_selector("statistic", schema, valid_selections, invalid_selections)
