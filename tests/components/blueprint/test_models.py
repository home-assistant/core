"""Test blueprint models."""

from collections.abc import Callable
import logging
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import get_test_config_dir

from homeassistant.components.blueprint import BLUEPRINT_SCHEMA, errors, models
from homeassistant.config import _get_annotation
from homeassistant.core import HomeAssistant
from homeassistant.helpers.validation_errors import ValidationErrorInfo
from homeassistant.util import yaml as yaml_util
from homeassistant.util.yaml import Input
from homeassistant.util.yaml.objects import NodeDictClass, NodeListClass, NodeStrClass


def _error_info(
    message: str, path: tuple[str | int, ...], code: str | None = None
) -> ValidationErrorInfo:
    """Return a validation error at path."""
    return ValidationErrorInfo(probatio.Invalid(message, code=code), path)


VISIBLE_ADVANCED = {"field": "advanced", "value": True}

# A real blueprint in the test config dir, loaded from disk by DomainBlueprints.
BLUEPRINT_PATH = "test_event_sensor.yaml"
BLUEPRINT_FILE = get_test_config_dir("blueprints", "template", BLUEPRINT_PATH)

SUBSTITUTE_XFAIL = pytest.mark.xfail(
    strict=True,
    reason=(
        "annotatedyaml's substitute (input.py:51,54) rebuilds containers with "
        "comprehensions, so the node class and the __config_file__/__line__ slots "
        "are both dropped"
    ),
)


@pytest.fixture
def blueprint_1() -> models.Blueprint:
    """Blueprint fixture."""
    return models.Blueprint(
        {
            "blueprint": {
                "name": "Hello",
                "domain": "automation",
                "source_url": "https://github.com/balloob/home-assistant-config/blob/main/blueprints/automation/motion_light.yaml",
                "input": {"test-input": {"name": "Name", "description": "Description"}},
            },
            "example": Input("test-input"),
        },
        schema=BLUEPRINT_SCHEMA,
    )


@pytest.fixture(params=[False, True])
def blueprint_2(request: pytest.FixtureRequest) -> models.Blueprint:
    """Blueprint fixture with default inputs."""
    blueprint = {
        "blueprint": {
            "name": "Hello",
            "domain": "automation",
            "source_url": "https://github.com/balloob/home-assistant-config/blob/main/blueprints/automation/motion_light.yaml",
            "input": {
                "test-input": {"name": "Name", "description": "Description"},
                "test-input-default": {"default": "test"},
            },
        },
        "example": Input("test-input"),
        "example-default": Input("test-input-default"),
    }
    if request.param:
        # Replace the inputs with inputs in sections.
        # Test should otherwise behave the same.
        blueprint["blueprint"]["input"] = {
            "section-1": {
                "name": "Section 1",
                "input": {
                    "test-input": {"name": "Name", "description": "Description"},
                },
            },
            "section-2": {
                "input": {
                    "test-input-default": {"default": "test"},
                }
            },
        }
    return models.Blueprint(blueprint, schema=BLUEPRINT_SCHEMA)


@pytest.fixture
async def yaml_blueprint(hass: HomeAssistant) -> models.Blueprint:
    """Blueprint loaded from a real YAML file, so its nodes carry source annotations."""
    domain_bps = models.DomainBlueprints(
        hass,
        "template",
        logging.getLogger(__name__),
        None,
        AsyncMock(),
        BLUEPRINT_SCHEMA,
    )
    return await domain_bps.async_get_blueprint(BLUEPRINT_PATH)


@pytest.fixture
def yaml_blueprint_inputs(
    yaml_blueprint: models.Blueprint,
) -> models.BlueprintInputs:
    """Validated inputs for the YAML blueprint fixture."""
    inputs = models.BlueprintInputs(
        yaml_blueprint,
        {
            "use_blueprint": {
                "path": BLUEPRINT_PATH,
                "input": {
                    "event_type": "my_event",
                    "event_data": {"hello": "world"},
                },
            }
        },
    )
    inputs.validate()
    return inputs


@pytest.fixture
def domain_bps(hass: HomeAssistant) -> models.DomainBlueprints:
    """Domain blueprints fixture."""
    return models.DomainBlueprints(
        hass,
        "automation",
        logging.getLogger(__name__),
        None,
        AsyncMock(),
        BLUEPRINT_SCHEMA,
    )


def test_blueprint_model_init() -> None:
    """Test constructor validation."""
    with pytest.raises(errors.InvalidBlueprint):
        models.Blueprint({}, schema=BLUEPRINT_SCHEMA)

    with pytest.raises(errors.InvalidBlueprint):
        models.Blueprint(
            {"blueprint": {"name": "Hello", "domain": "automation"}},
            expected_domain="not-automation",
            schema=BLUEPRINT_SCHEMA,
        )

    with pytest.raises(errors.InvalidBlueprint):
        models.Blueprint(
            {
                "blueprint": {
                    "name": "Hello",
                    "domain": "automation",
                    "input": {"something": None},
                },
                "trigger": {"platform": Input("non-existing")},
            },
            schema=BLUEPRINT_SCHEMA,
        )


def test_blueprint_properties(blueprint_1: models.Blueprint) -> None:
    """Test properties."""
    assert blueprint_1.metadata == {
        "name": "Hello",
        "domain": "automation",
        "source_url": "https://github.com/balloob/home-assistant-config/blob/main/blueprints/automation/motion_light.yaml",
        "input": {"test-input": {"name": "Name", "description": "Description"}},
    }
    assert blueprint_1.domain == "automation"
    assert blueprint_1.name == "Hello"
    assert blueprint_1.inputs == {
        "test-input": {"name": "Name", "description": "Description"}
    }


def test_blueprint_update_metadata() -> None:
    """Test update metadata."""
    bp = models.Blueprint(
        {
            "blueprint": {
                "name": "Hello",
                "domain": "automation",
            },
        },
        schema=BLUEPRINT_SCHEMA,
    )

    bp.update_metadata(source_url="http://bla.com")
    assert bp.metadata["source_url"] == "http://bla.com"


def test_blueprint_validate() -> None:
    """Test validate blueprint."""
    assert (
        models.Blueprint(
            {
                "blueprint": {
                    "name": "Hello",
                    "domain": "automation",
                },
            },
            schema=BLUEPRINT_SCHEMA,
        ).validate()
        is None
    )

    assert models.Blueprint(
        {
            "blueprint": {
                "name": "Hello",
                "domain": "automation",
                "homeassistant": {"min_version": "100000.0.0"},
            },
        },
        schema=BLUEPRINT_SCHEMA,
    ).validate() == ["Requires at least Home Assistant 100000.0.0"]


def test_blueprint_dump_preserves_original_data() -> None:
    """Test blueprint dump preserves original data.

    Blueprint validation resolves some values to types that are not supported
    by the schema, therefore dumping should keep the original values.
    """
    bp = models.Blueprint(
        {
            "blueprint": {
                "name": "Hello",
                "domain": "automation",
                "input": {
                    "light": {
                        "selector": {
                            "entity": {
                                "filter": [
                                    {
                                        "supported_features": [
                                            "light.LightEntityFeature.EFFECT"
                                        ]
                                    }
                                ]
                            }
                        }
                    }
                },
            },
        },
        schema=BLUEPRINT_SCHEMA,
    )

    bp.update_metadata(source_url="http://example.com/blueprint.yaml")
    dumped = bp.yaml()

    assert "light.LightEntityFeature.EFFECT" in dumped
    reloaded = models.Blueprint(yaml_util.parse_yaml(dumped), schema=BLUEPRINT_SCHEMA)
    assert reloaded.inputs == bp.inputs
    assert reloaded.metadata["source_url"] == "http://example.com/blueprint.yaml"


def test_blueprint_inputs(blueprint_2: models.Blueprint) -> None:
    """Test blueprint inputs."""
    inputs = models.BlueprintInputs(
        blueprint_2,
        {
            "use_blueprint": {
                "path": "bla",
                "input": {"test-input": 1, "test-input-default": 12},
            },
            "example-default": {"overridden": "via-config"},
        },
    )
    inputs.validate()
    assert inputs.inputs == {"test-input": 1, "test-input-default": 12}
    assert inputs.async_substitute() == {
        "example": 1,
        "example-default": {"overridden": "via-config"},
    }


def test_blueprint_inputs_validation(blueprint_1: models.Blueprint) -> None:
    """Test blueprint input validation."""
    inputs = models.BlueprintInputs(
        blueprint_1,
        {"use_blueprint": {"path": "bla", "input": {"non-existing-placeholder": 1}}},
    )
    with pytest.raises(errors.MissingInput):
        inputs.validate()


def test_blueprint_inputs_default(blueprint_2: models.Blueprint) -> None:
    """Test blueprint inputs."""
    inputs = models.BlueprintInputs(
        blueprint_2,
        {"use_blueprint": {"path": "bla", "input": {"test-input": 1}}},
    )
    inputs.validate()
    assert inputs.inputs == {"test-input": 1}
    assert inputs.inputs_with_default == {
        "test-input": 1,
        "test-input-default": "test",
    }
    assert inputs.async_substitute() == {"example": 1, "example-default": "test"}


def test_blueprint_inputs_override_default(blueprint_2: models.Blueprint) -> None:
    """Test blueprint inputs."""
    inputs = models.BlueprintInputs(
        blueprint_2,
        {
            "use_blueprint": {
                "path": "bla",
                "input": {"test-input": 1, "test-input-default": "custom"},
            }
        },
    )
    inputs.validate()
    assert inputs.inputs == {
        "test-input": 1,
        "test-input-default": "custom",
    }
    assert inputs.inputs_with_default == {
        "test-input": 1,
        "test-input-default": "custom",
    }
    assert inputs.async_substitute() == {"example": 1, "example-default": "custom"}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param(
            ("actions",),
            ("use_blueprint", "input", "given"),
            id="at_input",
        ),
        pytest.param(
            ("actions", 1, "delay"),
            ("use_blueprint", "input", "given", 1, "delay"),
            id="below_input",
        ),
        pytest.param(
            ("triggers", 0, "entity_id", 0),
            ("use_blueprint", "input", "given", 0),
            id="below_nested_input",
        ),
        pytest.param(
            ("triggers", 1, "entity_id"),
            ("use_blueprint", "input", "given", "entity_id"),
            id="below_input_used_as_item",
        ),
        pytest.param(
            ("conditions", "or", 0),
            ("use_blueprint", "input", "in_section", "or", 0),
            id="below_input_in_section",
        ),
        pytest.param(("triggers", 0), ("use_blueprint",), id="above_input"),
        pytest.param(
            ("triggers", 2, "triggers", 0),
            ("use_blueprint",),
            id="below_default_of_blueprint",
        ),
        pytest.param(
            ("trigger_variables", "given", 1),
            ("use_blueprint",),
            id="below_hidden_input",
        ),
        pytest.param(
            ("trigger_variables", "not_given"),
            ("use_blueprint",),
            id="below_default_of_hidden_input",
        ),
        pytest.param(("mode",), ("use_blueprint",), id="blueprint_key"),
        pytest.param(("mode", 0), ("use_blueprint",), id="below_scalar"),
        pytest.param(("triggers", 0, "for"), ("use_blueprint",), id="missing_key"),
        pytest.param(("triggers", 3), ("use_blueprint",), id="missing_index"),
        pytest.param(("triggers", "for"), ("use_blueprint",), id="key_of_list"),
        pytest.param(("bogus",), ("use_blueprint",), id="unknown_key"),
        pytest.param((), ("use_blueprint",), id="root"),
        pytest.param(("alias",), ("alias",), id="instance_key"),
        pytest.param(
            ("variables", "var"),
            ("variables", "var"),
            id="instance_key_overriding_input",
        ),
    ],
)
def test_blueprint_inputs_instance_path(
    path: tuple[str | int, ...], expected: tuple[str | int, ...]
) -> None:
    """Test mapping a path in the substituted config to the blueprint instance."""
    blueprint = models.Blueprint(
        {
            "blueprint": {
                "name": "Hello",
                "domain": "automation",
                "input": {
                    "given": None,
                    "with_default": {"default": []},
                    "section": {"input": {"in_section": None}},
                    "advanced": {"default": False},
                    "hidden_given": {"default": [], "visible": VISIBLE_ADVANCED},
                    "hidden_not_given": {"default": [], "visible": VISIBLE_ADVANCED},
                },
            },
            "mode": "single",
            "variables": Input("given"),
            "trigger_variables": {
                "given": Input("hidden_given"),
                "not_given": Input("hidden_not_given"),
            },
            "triggers": [
                {"trigger": "state", "entity_id": Input("given")},
                Input("given"),
                {"triggers": Input("with_default")},
            ],
            "conditions": Input("in_section"),
            "actions": Input("given"),
        },
        schema=BLUEPRINT_SCHEMA,
    )
    inputs = models.BlueprintInputs(
        blueprint,
        {
            "alias": "Instance",
            "variables": {"var": 1},
            "use_blueprint": {
                "path": "hello.yaml",
                "input": {
                    "given": "value",
                    "in_section": "value",
                    "hidden_given": ["value", "value"],
                },
            },
        },
    )
    _, hidden = inputs._resolve_inputs()

    assert hidden == {"hidden_given", "hidden_not_given"}
    assert inputs._instance_path(path, hidden) == expected
    assert inputs.async_instance_path(path) == (
        None if expected == ("use_blueprint",) else expected
    )


def test_blueprint_inputs_instance_errors() -> None:
    """Test locating errors in the blueprint instance drops identical errors."""
    blueprint = models.Blueprint(
        {
            "blueprint": {
                "name": "Hello",
                "domain": "automation",
                "input": {
                    "given": None,
                    "advanced": {"default": False},
                    "hidden_given": {"default": [], "visible": VISIBLE_ADVANCED},
                    "hidden_not_given": {"default": [], "visible": VISIBLE_ADVANCED},
                },
            },
            "mode": "single",
            "actions": [
                {"action": Input("given")},
                {"action": Input("given")},
                {"delay": Input("given")},
                {"sequence": Input("hidden_given")},
                {"sequence": Input("hidden_not_given")},
            ],
        },
        schema=BLUEPRINT_SCHEMA,
    )
    inputs = models.BlueprintInputs(
        blueprint,
        {
            "alias": "Instance",
            "use_blueprint": {
                "path": "hello.yaml",
                "input": {"given": "value", "hidden_given": ["value"]},
            },
        },
    )
    at_input = ("use_blueprint", "input", "given")
    errors_and_expected: list[tuple[ValidationErrorInfo, tuple[str, ...] | None]] = [
        (_error_info("bad", ("actions", 0, "action")), at_input),
        # Same message at the same input
        (_error_info("bad", ("actions", 1, "action")), None),
        # Another message at the same input
        (_error_info("other", ("actions", 2, "delay")), at_input),
        # Same message, another code
        (_error_info("bad", ("actions", 1, "action"), code="invalid"), at_input),
        # Same message at a key of the instance
        (_error_info("bad", ("alias",)), ("alias",)),
        (_error_info("bad", ("alias",)), None),
        (_error_info("bad", ("mode",)), ("use_blueprint",)),
        # In the default which replaces the value of a hidden input
        (_error_info("hidden", ("actions", 3, "sequence", 0)), ("use_blueprint",)),
        (_error_info("hidden", ("actions", 4, "sequence", 0)), None),
        # Same message, also in the blueprint
        (_error_info("bad", ("actions", 0)), None),
    ]

    located = inputs.async_instance_errors(
        [info for info, _ in errors_and_expected], {"alias", "use_blueprint"}
    )

    assert [(info.exception, info.path) for info in located] == [
        (info.exception, path) for info, path in errors_and_expected if path is not None
    ]


def test_yaml_blueprint_keeps_annotations_through_the_schema(
    yaml_blueprint: models.Blueprint,
) -> None:
    """Test the blueprint schema hands the config through with its annotations.

    BLUEPRINT_SCHEMA allows extra keys, and probatio stores the original value
    object for those, so anything missing after async_substitute was dropped by
    the substitution rather than by the schema.
    """
    data = yaml_blueprint.data

    assert type(data["triggers"]) is NodeListClass
    assert _get_annotation(data["triggers"]) == (BLUEPRINT_FILE, 18)
    assert _get_annotation(data["triggers"][0]) == (BLUEPRINT_FILE, 18)
    assert _get_annotation(data["sensor"]) == (BLUEPRINT_FILE, 24)
    assert _get_annotation(data["sensor"]["attributes"]) == (BLUEPRINT_FILE, 27)


@pytest.mark.parametrize(
    ("select", "expected_type", "expected_annotation"),
    [
        pytest.param(
            lambda config: next(key for key in config if key == "triggers"),
            NodeStrClass,
            (BLUEPRINT_FILE, 17),
            id="key_at_root",
        ),
        pytest.param(
            lambda config: next(
                key for key in config["triggers"][0] if key == "trigger"
            ),
            NodeStrClass,
            (BLUEPRINT_FILE, 18),
            id="key_in_list_element",
        ),
        pytest.param(
            lambda config: config["triggers"],
            NodeListClass,
            (BLUEPRINT_FILE, 18),
            marks=SUBSTITUTE_XFAIL,
            id="list_in_dict",
        ),
        pytest.param(
            lambda config: config["triggers"][0],
            NodeDictClass,
            (BLUEPRINT_FILE, 18),
            marks=SUBSTITUTE_XFAIL,
            id="dict_in_list",
        ),
        pytest.param(
            lambda config: config["sensor"],
            NodeDictClass,
            (BLUEPRINT_FILE, 24),
            marks=SUBSTITUTE_XFAIL,
            id="dict_in_dict",
        ),
        pytest.param(
            lambda config: config["sensor"]["attributes"],
            NodeDictClass,
            (BLUEPRINT_FILE, 27),
            marks=SUBSTITUTE_XFAIL,
            id="dict_in_dict_in_dict",
        ),
    ],
)
def test_substituted_blueprint_keeps_annotations(
    yaml_blueprint_inputs: models.BlueprintInputs,
    select: Callable[[dict], Any],
    expected_type: type,
    expected_annotation: tuple[str, int],
) -> None:
    """Test the substituted config keeps the node classes and their locations.

    The keys pass today because substitute's dict comprehension hands them
    through unchanged, which is the only reason a blueprint-backed config still
    reports where an error came from. The result's top level is deliberately not
    asserted: async_substitute merges it into a fresh dict literal, so it can
    never carry an annotation.
    """
    config = yaml_blueprint_inputs.async_substitute()
    node = select(config)

    assert type(node) is expected_type
    assert _get_annotation(node) == expected_annotation


async def test_domain_blueprints_get_blueprint_errors(
    hass: HomeAssistant, domain_bps: models.DomainBlueprints
) -> None:
    """Test domain blueprints."""
    assert hass.data["blueprint"]["automation"] is domain_bps

    with (
        pytest.raises(errors.FailedToLoad),
        patch("homeassistant.util.yaml.load_yaml", side_effect=FileNotFoundError),
    ):
        await domain_bps.async_get_blueprint("non-existing-path")

    with (
        patch(
            "homeassistant.util.yaml.load_yaml", return_value={"blueprint": "invalid"}
        ),
        pytest.raises(errors.FailedToLoad),
    ):
        await domain_bps.async_get_blueprint("non-existing-path")


async def test_domain_blueprints_caching(domain_bps: models.DomainBlueprints) -> None:
    """Test domain blueprints cache blueprints."""
    obj = object()
    with patch.object(domain_bps, "_load_blueprint", return_value=obj):
        assert await domain_bps.async_get_blueprint("something") is obj

    # Now we hit cache
    assert await domain_bps.async_get_blueprint("something") is obj

    obj_2 = object()
    await domain_bps.async_reset_cache()

    # Now we call this method again.
    with patch.object(domain_bps, "_load_blueprint", return_value=obj_2):
        assert await domain_bps.async_get_blueprint("something") is obj_2


async def test_domain_blueprints_inputs_from_config(
    domain_bps: models.DomainBlueprints, blueprint_1: models.Blueprint
) -> None:
    """Test DomainBlueprints.async_inputs_from_config."""
    with pytest.raises(errors.InvalidBlueprintInputs):
        await domain_bps.async_inputs_from_config({"not-referencing": "use_blueprint"})

    with (
        pytest.raises(errors.MissingInput),
        patch.object(domain_bps, "async_get_blueprint", return_value=blueprint_1),
    ):
        await domain_bps.async_inputs_from_config(
            {"use_blueprint": {"path": "bla.yaml", "input": {}}}
        )

    with patch.object(domain_bps, "async_get_blueprint", return_value=blueprint_1):
        inputs = await domain_bps.async_inputs_from_config(
            {"use_blueprint": {"path": "bla.yaml", "input": {"test-input": None}}}
        )
    assert inputs.blueprint is blueprint_1
    assert inputs.inputs == {"test-input": None}


async def test_domain_blueprints_add_blueprint(
    domain_bps: models.DomainBlueprints, blueprint_1: models.Blueprint
) -> None:
    """Test DomainBlueprints.async_add_blueprint."""
    with patch.object(domain_bps, "_create_file") as create_file_mock:
        await domain_bps.async_add_blueprint(blueprint_1, "something.yaml")
        assert create_file_mock.call_args[0][1] == "something.yaml"

    # Should be in cache.
    with patch.object(domain_bps, "_load_blueprint") as mock_load:
        assert await domain_bps.async_get_blueprint("something.yaml") == blueprint_1
        assert not mock_load.mock_calls


_PATHS_OUTSIDE_FOLDER = [
    pytest.param("../script/test_service.yaml", id="parent"),
    pytest.param("in_folder/../../script/test_service.yaml", id="nested_parent"),
    pytest.param("/etc/hosts.yaml", id="absolute"),
    pytest.param("", id="empty"),
    pytest.param(".", id="folder"),
    pytest.param("in_folder/..", id="folder_through_subfolder"),
]


@pytest.mark.parametrize("blueprint_path", _PATHS_OUTSIDE_FOLDER)
async def test_domain_blueprints_load_only_in_folder(
    domain_bps: models.DomainBlueprints, blueprint_path: str
) -> None:
    """Test a blueprint is not loaded from outside the blueprint folder."""
    with (
        patch(
            "homeassistant.components.blueprint.models.yaml_util.load_yaml_dict"
        ) as load_yaml,
        pytest.raises(errors.FailedToLoad, match="not in the blueprint folder"),
    ):
        await domain_bps.async_get_blueprint(blueprint_path)
    load_yaml.assert_not_called()


@pytest.mark.parametrize("blueprint_path", _PATHS_OUTSIDE_FOLDER)
async def test_domain_blueprints_write_only_in_folder(
    hass: HomeAssistant, blueprint_1: models.Blueprint, blueprint_path: str
) -> None:
    """Test a blueprint is not written or removed outside the blueprint folder."""
    domain_bps = models.DomainBlueprints(
        hass,
        "automation",
        logging.getLogger(__name__),
        Mock(return_value=False),
        AsyncMock(),
        BLUEPRINT_SCHEMA,
    )

    with (
        patch("pathlib.Path.write_text") as write_text,
        pytest.raises(errors.BlueprintException, match="not in the blueprint folder"),
    ):
        await domain_bps.async_add_blueprint(blueprint_1, blueprint_path)
    write_text.assert_not_called()

    with (
        patch("pathlib.Path.unlink") as unlink,
        pytest.raises(errors.BlueprintException, match="not in the blueprint folder"),
    ):
        await domain_bps.async_remove_blueprint(blueprint_path)
    unlink.assert_not_called()


async def test_domain_blueprints_load_in_subfolder(
    domain_bps: models.DomainBlueprints,
) -> None:
    """Test a blueprint in a subfolder of the blueprint folder still loads."""
    blueprint = await domain_bps.async_get_blueprint(
        "in_folder/../in_folder/in_folder_blueprint.yaml"
    )
    assert blueprint.name == "In Folder Blueprint"


async def test_inputs_from_config_nonexisting_blueprint(
    domain_bps: models.DomainBlueprints,
) -> None:
    """Test referring non-existing blueprint."""
    with pytest.raises(errors.FailedToLoad):
        await domain_bps.async_inputs_from_config(
            {"use_blueprint": {"path": "non-existing.yaml"}}
        )


def _visible_blueprint(inputs: dict[str, Any]) -> models.Blueprint:
    return models.Blueprint(
        {
            "blueprint": {"name": "Hello", "domain": "automation", "input": inputs},
            "dim_mode": Input("dim_mode"),
            "brightness": Input("brightness"),
        },
        schema=BLUEPRINT_SCHEMA,
    )


def _resolve(blueprint: models.Blueprint, values: dict[str, Any]) -> dict[str, Any]:
    inputs = models.BlueprintInputs(
        blueprint, {"use_blueprint": {"path": "bla", "input": values}}
    )
    inputs.validate()
    return inputs.async_substitute()


VISIBLE_BRIGHTNESS = {"field": "dim_mode", "value": "fixed"}


@pytest.mark.parametrize(
    ("brightness", "values", "expected"),
    [
        pytest.param(
            {"visible": VISIBLE_BRIGHTNESS},
            {"dim_mode": "none"},
            {"dim_mode": "none", "brightness": None},
            id="hidden_without_default",
        ),
        pytest.param(
            {"default": 50, "visible": VISIBLE_BRIGHTNESS},
            {"dim_mode": "none", "brightness": 80},
            {"dim_mode": "none", "brightness": 50},
            id="hidden_uses_default",
        ),
        pytest.param(
            {"default": 50, "visible": VISIBLE_BRIGHTNESS},
            {"dim_mode": "fixed", "brightness": 80},
            {"dim_mode": "fixed", "brightness": 80},
            id="visible",
        ),
    ],
)
def test_blueprint_inputs_visible(
    brightness: dict[str, Any], values: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Test a hidden input resolves to its default, or None without one."""
    blueprint = _visible_blueprint({"dim_mode": None, "brightness": brightness})
    assert _resolve(blueprint, values) == expected


@pytest.mark.parametrize(
    "inputs",
    [
        pytest.param({"dim_mode": {}, "brightness": {}}, id="top_level"),
        pytest.param(
            {"dim_mode": {}, "dimming": {"input": {"brightness": {}}}},
            id="in_section",
        ),
    ],
)
def test_blueprint_inputs_empty_definition(inputs: dict[str, Any]) -> None:
    """Test empty input definitions have no visible condition."""
    blueprint = _visible_blueprint(inputs)
    assert _resolve(blueprint, {"dim_mode": "none", "brightness": 80}) == {
        "dim_mode": "none",
        "brightness": 80,
    }


def test_blueprint_inputs_visible_missing() -> None:
    """Test a visible input without a value or default is still required."""
    blueprint = _visible_blueprint(
        {"dim_mode": None, "brightness": {"visible": VISIBLE_BRIGHTNESS}}
    )
    inputs = models.BlueprintInputs(
        blueprint, {"use_blueprint": {"path": "bla", "input": {"dim_mode": "fixed"}}}
    )
    with pytest.raises(errors.MissingInput):
        inputs.validate()


def test_blueprint_inputs_visible_section() -> None:
    """Test inputs of a hidden section resolve like hidden inputs."""
    blueprint = _visible_blueprint(
        {
            "dim_mode": None,
            "dimming": {
                "visible": VISIBLE_BRIGHTNESS,
                "input": {"brightness": None},
            },
        }
    )
    assert _resolve(blueprint, {"dim_mode": "none"}) == {
        "dim_mode": "none",
        "brightness": None,
    }
    assert _resolve(blueprint, {"dim_mode": "fixed", "brightness": 80}) == {
        "dim_mode": "fixed",
        "brightness": 80,
    }


@pytest.mark.parametrize(
    "visible",
    [{"value": 1}, {"field": "dim_mode", "operator": "gt"}, "yes"],
)
def test_blueprint_invalid_visible(visible: Any) -> None:
    """Test an invalid visible condition is rejected."""
    with pytest.raises(errors.InvalidBlueprint):
        _visible_blueprint({"dim_mode": None, "brightness": {"visible": visible}})
    with pytest.raises(errors.InvalidBlueprint):
        _visible_blueprint(
            {
                "dim_mode": None,
                "dimming": {"visible": visible, "input": {"brightness": None}},
            }
        )
