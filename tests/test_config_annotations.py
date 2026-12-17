"""Test that YAML source annotations survive Home Assistant's config pipeline.

The loader (annotatedyaml), the validation engine (probatio) and the readers in
homeassistant.config are three separate packages, and what breaks in production
is their composition: a location the loader recorded is read back after a schema
has run. No single package's test suite covers that, so it lives here rather
than next to any one helper.
"""

from collections.abc import Callable, Generator
import os
from pathlib import Path
from typing import Any

from probatio import (
    Coerce,
    CompilePolicy,
    Schema,
    get_compile_policy,
    set_compile_policy,
)
import pytest
from pytest_homeassistant.common import MockModule, get_fixture_path, mock_integration

from homeassistant import config as config_util
from homeassistant.config import _get_annotation, find_annotation
from homeassistant.core import HomeAssistant
from homeassistant.util.yaml import load_yaml_dict
from homeassistant.util.yaml.objects import NodeDictClass

CONFIG_DIR = str(get_fixture_path("core/config/annotations/basic"))
CONFIGURATION_YAML = os.path.join(CONFIG_DIR, "configuration.yaml")
INCLUDED_YAML = os.path.join(CONFIG_DIR, "included.yaml")

CONTAINER_XFAIL = pytest.mark.xfail(
    strict=True,
    reason=(
        "probatio's mapping and sequence engines rebuild the container as a fresh "
        "instance of the input's class, so the __config_file__/__line__ slots "
        "annotatedyaml set on the original are never copied."
    ),
)


@pytest.fixture(
    params=[CompilePolicy.OFF, CompilePolicy.ON],
    ids=["interpreted", "generated"],
)
def probatio_compile_policy(request: pytest.FixtureRequest) -> Generator[None]:
    """Run the test against the interpreted and the generated validator.

    The generated validator bails back to the interpreted engine for anything
    that is not exactly a dict or a list, so a node class takes the same
    interpreted rebuild under either policy today. Running both is what guards
    that bail-out: if generated code ever handled dict subclasses inline without
    copying the slots, only the generated case would move.

    OFF and ON are pinned rather than the AUTO default because AUTO switches from
    one to the other after a call count probatio keeps internal and does not
    export.
    """
    original = get_compile_policy()
    set_compile_policy(request.param)
    yield
    set_compile_policy(original)


@pytest.fixture
async def annotated_config(hass: HomeAssistant) -> dict:
    """Load the annotations fixture directory the way Home Assistant loads it."""
    hass.config.config_dir = CONFIG_DIR
    return await config_util.async_hass_config_yaml(hass)


def _key(mapping: dict, name: str) -> Any:
    """Return the key object of mapping equal to name."""
    return next(key for key in mapping if key == name)


def _schema() -> Schema:
    """Return a schema for the fixture config, built fresh so the policy applies."""
    domain = {"mars": str, "servers": [{"port": int, "name": str}]}
    return Schema({"test_domain": domain, "included_domain": domain})


async def test_loader_annotates_every_container(annotated_config: dict) -> None:
    """Test the loader records a distinct file and line at each nesting depth.

    Precondition for the rest of the module: if this fails the fixture config is
    broken rather than the carry.
    """
    assert _get_annotation(annotated_config) == (CONFIGURATION_YAML, 1)
    assert _get_annotation(annotated_config["test_domain"]) == (CONFIGURATION_YAML, 2)
    assert _get_annotation(annotated_config["test_domain"]["servers"]) == (
        CONFIGURATION_YAML,
        4,
    )
    assert _get_annotation(annotated_config["test_domain"]["servers"][1]) == (
        CONFIGURATION_YAML,
        6,
    )
    assert _get_annotation(annotated_config["included_domain"]["servers"]) == (
        INCLUDED_YAML,
        3,
    )


@pytest.mark.usefixtures("probatio_compile_policy")
async def test_validation_keeps_the_node_class(annotated_config: dict) -> None:
    """Test a rebuilt container is still a node class; only the location is dropped.

    Pinning the class separately keeps the two halves of the bug apart: an
    annotation assertion that fails because the class changed would be a
    different defect than the one the xfails below describe.
    """
    validated = _schema()(annotated_config)

    assert type(validated) is NodeDictClass
    assert type(validated["test_domain"]) is NodeDictClass
    assert type(validated["test_domain"]["servers"][1]) is NodeDictClass
    assert type(validated["included_domain"]) is NodeDictClass


@pytest.mark.parametrize(
    ("select", "expected"),
    [
        pytest.param(
            lambda config: _key(config, "test_domain"),
            (CONFIGURATION_YAML, 1),
            id="key_at_root",
        ),
        pytest.param(
            lambda config: _key(config["test_domain"], "servers"),
            (CONFIGURATION_YAML, 3),
            id="key_in_nested_dict",
        ),
        pytest.param(
            lambda config: _key(config["test_domain"]["servers"][1], "name"),
            (CONFIGURATION_YAML, 7),
            id="key_in_list_element",
        ),
        pytest.param(
            lambda config: _key(config["included_domain"], "servers"),
            (INCLUDED_YAML, 2),
            id="key_in_included_file",
        ),
        pytest.param(
            lambda config: config["test_domain"]["mars"],
            (CONFIGURATION_YAML, 2),
            id="scalar_value",
        ),
        pytest.param(
            lambda config: config,
            (CONFIGURATION_YAML, 1),
            marks=CONTAINER_XFAIL,
            id="root_dict",
        ),
        pytest.param(
            lambda config: config["test_domain"],
            (CONFIGURATION_YAML, 2),
            marks=CONTAINER_XFAIL,
            id="dict_in_dict",
        ),
        pytest.param(
            lambda config: config["test_domain"]["servers"],
            (CONFIGURATION_YAML, 4),
            marks=CONTAINER_XFAIL,
            id="list_in_dict",
        ),
        pytest.param(
            lambda config: config["test_domain"]["servers"][1],
            (CONFIGURATION_YAML, 6),
            marks=CONTAINER_XFAIL,
            id="dict_in_list",
        ),
        pytest.param(
            lambda config: config["included_domain"]["servers"],
            (INCLUDED_YAML, 3),
            marks=CONTAINER_XFAIL,
            id="list_in_included_file",
        ),
    ],
)
@pytest.mark.usefixtures("probatio_compile_policy")
async def test_annotation_survives_validation(
    annotated_config: dict,
    select: Callable[[dict], Any],
    expected: tuple[str, int],
) -> None:
    """Test a schema rebuild keeps the file and line the loader recorded.

    The key and scalar cases pass today because probatio stores the original key
    and value objects in the rebuilt mapping, which is why config error messages
    still carry locations at all; the container cases are the bug. The two
    included-file cases pin the file as well as the line, so an annotation that
    survives pointing at the including file would still fail.
    """
    validated = _schema()(annotated_config)

    assert _get_annotation(select(validated)) == expected


async def test_type_check_schema_returns_the_same_object(
    annotated_config: dict,
) -> None:
    """Test Schema(dict) checks the type and rebuilds nothing, so nothing is lost.

    This separates "the rebuild dropped the location" from "going through a
    schema dropped the location".
    """
    validated = Schema(dict)(annotated_config)

    assert validated is annotated_config
    assert _get_annotation(validated) == (CONFIGURATION_YAML, 1)


async def test_coerce_loses_the_annotation(annotated_config: dict) -> None:
    """Test Coerce builds a plain dict, which has no slot to hold a location.

    Asserted as it behaves rather than xfailed: this loss is inherent to the
    target type, so an upstream change that started preserving it is a surprise
    worth being told about.
    """
    validated = Schema(Coerce(dict))(annotated_config)

    assert type(validated) is dict
    assert _get_annotation(validated) is None


async def test_rebuilding_validator_loses_the_annotation(
    annotated_config: dict,
) -> None:
    """Test a validator rebuilding via type(value)(...) keeps the class, not the location.

    Asserted as it behaves rather than xfailed: preserving the class is not
    preserving the annotation, and a validator that rebuilds has to carry the
    location itself.
    """

    def rebuild(value: NodeDictClass) -> NodeDictClass:
        return type(value)((key, item) for key, item in value.items())

    validated = Schema(rebuild)(annotated_config)

    assert type(validated) is NodeDictClass
    assert _get_annotation(validated) is None


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param(["test_domain", "mars"], (CONFIGURATION_YAML, 2), id="own_key"),
        pytest.param(
            ["test_domain", "servers"], (CONFIGURATION_YAML, 3), id="parent_key"
        ),
        pytest.param(
            ["included_domain", "servers"],
            (INCLUDED_YAML, 2),
            id="key_in_included_file",
        ),
        pytest.param([], (CONFIGURATION_YAML, 1), id="root_has_no_key"),
        pytest.param(
            ["test_domain", "servers", 0],
            (CONFIGURATION_YAML, 4),
            id="list_element_has_no_key",
        ),
        pytest.param(
            ["test_domain", "servers", 1],
            (CONFIGURATION_YAML, 6),
            id="second_list_element_has_no_key",
        ),
        pytest.param(
            ["test_domain", "servers", 1, "missing"],
            (CONFIGURATION_YAML, 6),
            id="missing_key_in_list_element",
        ),
    ],
)
@pytest.mark.usefixtures("probatio_compile_policy")
async def test_find_annotation_after_validation(
    annotated_config: dict, path: list[str | int], expected: tuple[str, int]
) -> None:
    """Test find_annotation does not need the annotation of a rebuilt container.

    It reads the key defining the container first, and the first key of a dict
    which has neither a defining key nor an annotation.
    """
    validated = _schema()(annotated_config)

    assert find_annotation(validated, path) == expected


INCLUDE_YAML_FILES = {
    "configuration.yaml": """\
same_file:
  option: 1
included_mapping: !include mapping.yaml
included_empty: !include empty.yaml
included_list: !include list.yaml
items:
  - option: 1
  - !include mapping.yaml
""",
    "mapping.yaml": """\
# A mapping
option: 1
nested:
  option: 2
""",
    "empty.yaml": "",
    "list.yaml": """\
# A list
- option: 1
- option: 2
""",
}


@pytest.mark.parametrize("hass_config_yaml_files", [INCLUDE_YAML_FILES])
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param(["same_file"], ("configuration.yaml", 1), id="same_file"),
        pytest.param(["included_mapping"], ("mapping.yaml", 2), id="included_mapping"),
        pytest.param(
            ["included_mapping", "missing"],
            ("mapping.yaml", 2),
            id="missing_key_in_included_mapping",
        ),
        pytest.param(
            ["included_mapping", "nested"],
            ("mapping.yaml", 3),
            id="nested_in_included_mapping",
        ),
        pytest.param(
            ["included_empty"], ("configuration.yaml", 4), id="included_empty"
        ),
        pytest.param(["included_list"], ("configuration.yaml", 5), id="included_list"),
        pytest.param(
            ["included_list", 1], ("list.yaml", 3), id="item_of_included_list"
        ),
        pytest.param(["items", 0], ("configuration.yaml", 7), id="same_file_item"),
        pytest.param(["items", 1], ("mapping.yaml", 2), id="included_item"),
    ],
)
@pytest.mark.usefixtures("mock_hass_config_yaml")
async def test_find_annotation_of_included_file(
    hass: HomeAssistant, path: list[str | int], expected: tuple[str, int]
) -> None:
    """Test an included mapping is located at its first key, not at the !include tag.

    The loader annotates the root of an included file with the file and line of
    the !include tag. An empty file has no key and a list is not a mapping, so
    both keep the location of the tag.
    """
    config = await config_util.async_hass_config_yaml(hass)

    annotation = find_annotation(config, path)

    assert annotation is not None
    assert (
        os.path.relpath(annotation[0], hass.config.config_dir),
        annotation[1],
    ) == expected


MERGE_YAML_FILES = {
    "configuration.yaml": """\
merged: !include_dir_merge_named merged
merged_one_file: !include_dir_merge_named merged_one_file
named: !include_dir_named named
homeassistant:
  packages: !include_dir_named packages
included_and_package: !include mapping.yaml
""",
    "merged/a.yaml": """\
# The first file
a_key:
  option: 1
""",
    "merged/b.yaml": """\
# The second file

b_key:
  option: 1
""",
    "merged_one_file/a.yaml": """\
# The only file
a_key:
  option: 1
""",
    "named/a.yaml": """\
# The first file
option: 1
""",
    "named/b.yaml": """\
# The second file

option: 1
""",
    "mapping.yaml": """\
# A mapping
option: 1
""",
    "packages/pack_1.yaml": """\
only_packages:
  pack_1_key: 1
included_and_package:
  pack_1_key: 1
""",
    "packages/pack_2.yaml": """\
# The second package
only_packages:
  pack_2_key: 1
""",
    "blueprint.yaml": """\
blueprint:
  name: A blueprint
mode: single
""",
    "instance.yaml": """\
alias: An instance
use_blueprint:
  path: blueprint.yaml
""",
}


@pytest.fixture
def merge_config_dir(hass: HomeAssistant, tmp_path: Path) -> Path:
    """Write MERGE_YAML_FILES to the config directory."""
    for name, content in MERGE_YAML_FILES.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(content, encoding="utf-8")
    hass.config.config_dir = str(tmp_path)
    return tmp_path


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param(["merged"], ("configuration.yaml", 1), id="merged"),
        pytest.param(
            ["merged", "missing"], ("configuration.yaml", 1), id="missing_key_in_merged"
        ),
        pytest.param(["merged", "a_key"], ("merged/a.yaml", 2), id="first_file_key"),
        pytest.param(["merged", "b_key"], ("merged/b.yaml", 3), id="second_file_key"),
        pytest.param(
            ["merged", "b_key", "missing"],
            ("merged/b.yaml", 3),
            id="missing_key_in_second_file",
        ),
        pytest.param(
            ["merged_one_file"], ("merged_one_file/a.yaml", 2), id="merged_one_file"
        ),
        pytest.param(["named"], ("configuration.yaml", 3), id="named"),
        pytest.param(
            ["named", "missing"], ("configuration.yaml", 3), id="missing_file_in_named"
        ),
        pytest.param(["named", "b"], ("named/b.yaml", 3), id="named_file"),
        pytest.param(
            ["named", "b", "missing"], ("named/b.yaml", 3), id="missing_key_in_named"
        ),
        pytest.param(
            ["only_packages"], ("packages/pack_1.yaml", 1), id="merged_packages"
        ),
        pytest.param(
            ["only_packages", "pack_2_key"],
            ("packages/pack_2.yaml", 3),
            id="second_package_key",
        ),
        pytest.param(
            ["included_and_package"],
            ("configuration.yaml", 6),
            id="included_mapping_merged_with_package",
        ),
        pytest.param(
            ["included_and_package", "pack_1_key"],
            ("packages/pack_1.yaml", 4),
            id="package_key_in_included_mapping",
        ),
    ],
)
@pytest.mark.usefixtures("merge_config_dir")
async def test_find_annotation_of_merged_mapping(
    hass: HomeAssistant, path: list[str], expected: tuple[str, int]
) -> None:
    """Test a mapping merged from several files is located where it is included.

    Its keys are annotated in the file each of them is written in, so the first
    key says nothing about an error which is about the mapping as a whole. The
    keys of an !include_dir_named mapping are file names, which are not annotated.
    """
    for domain in ("only_packages", "included_and_package"):
        mock_integration(hass, MockModule(domain))
    config = await config_util.async_hass_config_yaml(hass)

    annotation = find_annotation(config, path)

    assert annotation is not None
    assert (
        os.path.relpath(annotation[0], hass.config.config_dir),
        annotation[1],
    ) == expected


@pytest.mark.parametrize("path", [[], ["missing"]], ids=["root", "missing_key"])
def test_find_annotation_of_unannotated_merged_mapping(
    merge_config_dir: Path, path: list[str]
) -> None:
    """Test an unannotated mapping merged from two files is located at its first key.

    This is how a blueprint and its instance are combined. There is no better
    location for an error about the combined mapping.
    """
    blueprint = load_yaml_dict(str(merge_config_dir / "blueprint.yaml"))
    instance = load_yaml_dict(str(merge_config_dir / "instance.yaml"))
    config = {**blueprint, **instance}
    config.pop("blueprint")
    config.pop("use_blueprint")

    assert find_annotation(config, path) == (
        str(merge_config_dir / "blueprint.yaml"),
        3,
    )
