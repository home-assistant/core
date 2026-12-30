"""Test the Matter child device names from semantic tags and vendor labels."""

from typing import Any
from unittest.mock import MagicMock, patch

from chip.clusters import Objects as clusters
from chip.clusters.Types import NullValue
from matter_server.client.models.device_types import OnOffLight, OnOffPlugInUnit
import pytest

from homeassistant.components.matter.helpers import (
    get_child_device_names,
    invalidate_child_device_names,
)
from homeassistant.components.matter.semantic_tags import (
    ChildDeviceName,
    resolve_group_names,
)

from .common import TAPO_STRIP_NUMBER_TAG_ATTRIBUTES, create_node_from_fixture

# The Tapo Smart Wi-Fi Outlet has two On/Off Plug-in Unit endpoints (1 and 2)
# without semantic tags, from a vendor that isn't in the vendor labeling list.
NODE_FIXTURE = "tapo_smart_wi_fi_outlet"
TAPO_STRIP_FIXTURE = "tapo_smart_wi_fi_power_strip"

NAMESPACE_COMMON_NUMBER = 0x07
NAMESPACE_COMMON_POSITION = 0x08
NAMESPACE_ELECTRICAL_MEASUREMENT = 0x0A
LEFT, RIGHT, TOP, BOTTOM, MIDDLE, ROW, COLUMN = range(7)
DC, AC, AC_PHASE_1, AC_PHASE_2, AC_PHASE_3 = range(5)

TP_LINK_DUAL_OUTDOOR_PLUG = {"0/40/2": 4488, "0/40/4": 259}


def _tag(
    namespace: int, tag: int, label: str | None = None, mfg_code: int | None = None
) -> dict[str, Any]:
    """Return a raw semantic tag struct."""
    return {"0": mfg_code, "1": namespace, "2": tag, "3": label}


def _position(*tags: int) -> list[dict[str, Any]]:
    """Return a raw tag list of Common Position tags."""
    return [_tag(NAMESPACE_COMMON_POSITION, tag) for tag in tags]


def _number(*numbers: int) -> list[dict[str, Any]]:
    """Return a raw tag list of Common Number tags."""
    return [_tag(NAMESPACE_COMMON_NUMBER, number) for number in numbers]


def _phase(*tags: int) -> list[dict[str, Any]]:
    """Return a raw tag list of Electrical Measurement tags."""
    return [_tag(NAMESPACE_ELECTRICAL_MEASUREMENT, tag) for tag in tags]


def _fixed_label(label: str, value: str) -> list[dict[str, Any]]:
    """Return a raw FixedLabel list with a single label."""
    return [{"0": label, "1": value}]


def _key(translation_key: str, **translation_placeholders: str) -> ChildDeviceName:
    """Return a translated child device name."""
    return ChildDeviceName(
        translation_key=translation_key,
        translation_placeholders=tuple(sorted(translation_placeholders.items()))
        or None,
    )


def _channel(number: str) -> ChildDeviceName:
    """Return a channel child device name."""
    return _key("channel", number=number)


def _phase_name(number: str) -> ChildDeviceName:
    """Return a phase child device name."""
    return _key("phase", number=number)


def _total_name() -> ChildDeviceName:
    """Return the total child device name."""
    return _key("total")


@pytest.mark.parametrize(
    ("tags", "sibling", "expected"),
    [
        pytest.param([TOP], BOTTOM, "position_top", id="top"),
        pytest.param([BOTTOM], TOP, "position_bottom", id="bottom"),
        pytest.param([LEFT], TOP, "position_left", id="left"),
        pytest.param([RIGHT], TOP, "position_right", id="right"),
        pytest.param([MIDDLE], TOP, "position_middle", id="middle"),
        pytest.param([TOP, LEFT], BOTTOM, "position_top_left", id="top_left"),
        pytest.param([TOP, MIDDLE], BOTTOM, "position_top_middle", id="top_middle"),
        pytest.param([TOP, RIGHT], BOTTOM, "position_top_right", id="top_right"),
        pytest.param([MIDDLE, LEFT], TOP, "position_middle_left", id="middle_left"),
        pytest.param([MIDDLE, RIGHT], TOP, "position_middle_right", id="middle_right"),
        pytest.param([BOTTOM, LEFT], TOP, "position_bottom_left", id="bottom_left"),
        pytest.param(
            [BOTTOM, MIDDLE], TOP, "position_bottom_middle", id="bottom_middle"
        ),
        pytest.param([BOTTOM, RIGHT], TOP, "position_bottom_right", id="bottom_right"),
    ],
)
def test_position_names(tags: list[int], sibling: int, expected: str) -> None:
    """Test Common Position spatial tags map to one translation key."""
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            "1/29/4": _position(*tags),
            "2/29/4": _position(sibling),
        },
    )
    names = get_child_device_names(node)
    assert names[1] == _key(expected)


@pytest.mark.parametrize(
    "tags",
    [
        pytest.param([TOP, BOTTOM], id="top_bottom"),
        pytest.param([LEFT, RIGHT], id="left_right"),
        pytest.param([TOP, LEFT, MIDDLE], id="top_left_middle"),
    ],
)
def test_invalid_position_combination(tags: list[int]) -> None:
    """Test a set of position tags that isn't a grid cell gives no name."""
    node = create_node_from_fixture(
        NODE_FIXTURE, {"1/29/4": _position(*tags), "2/29/4": _position(TOP)}
    )
    assert get_child_device_names(node) == {}


@pytest.mark.parametrize(
    ("tags_1", "tags_2", "expected"),
    [
        pytest.param(
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "1")],
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "2")],
            {1: _key("row", row="1"), 2: _key("row", row="2")},
            id="row",
        ),
        pytest.param(
            [_tag(NAMESPACE_COMMON_POSITION, COLUMN, "1")],
            [_tag(NAMESPACE_COMMON_POSITION, COLUMN, "12")],
            {1: _key("column", column="1"), 2: _key("column", column="12")},
            id="column",
        ),
        pytest.param(
            [
                _tag(NAMESPACE_COMMON_POSITION, ROW, "1"),
                _tag(NAMESPACE_COMMON_POSITION, COLUMN, "2"),
            ],
            [
                _tag(NAMESPACE_COMMON_POSITION, ROW, "2"),
                _tag(NAMESPACE_COMMON_POSITION, COLUMN, "1"),
            ],
            {
                1: _key("row_column", row="1", column="2"),
                2: _key("row_column", row="2", column="1"),
            },
            id="row_column",
        ),
        pytest.param(
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "0")],
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "1")],
            {},
            id="row_zero",
        ),
        pytest.param(
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "01")],
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "2")],
            {},
            id="row_leading_zero",
        ),
        pytest.param(
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "first")],
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "2")],
            {},
            id="row_not_a_number",
        ),
        pytest.param(
            [_tag(NAMESPACE_COMMON_POSITION, ROW)],
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "2")],
            {},
            id="row_without_label",
        ),
        pytest.param(
            [
                _tag(NAMESPACE_COMMON_POSITION, ROW, "1"),
                _tag(NAMESPACE_COMMON_POSITION, ROW, "3"),
            ],
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "2")],
            {},
            id="several_rows",
        ),
        pytest.param(
            [_tag(NAMESPACE_COMMON_POSITION, ROW, "1\x00\x00")],
            [_tag(NAMESPACE_COMMON_POSITION, ROW, " 2 ")],
            {1: _key("row", row="1"), 2: _key("row", row="2")},
            id="row_padded_label",
        ),
    ],
)
def test_row_column_names(
    tags_1: list[dict[str, Any]],
    tags_2: list[dict[str, Any]],
    expected: dict[int, ChildDeviceName],
) -> None:
    """Test Common Position Row and Column tags."""
    node = create_node_from_fixture(NODE_FIXTURE, {"1/29/4": tags_1, "2/29/4": tags_2})
    assert get_child_device_names(node) == expected


@pytest.mark.parametrize(
    ("tags_1", "tags_2", "expected"),
    [
        pytest.param(
            _number(1),
            _number(2),
            {1: _channel("1"), 2: _channel("2")},
            id="one_number_each",
        ),
        pytest.param(
            _number(0),
            _number(30),
            {1: _channel("0"), 2: _channel("30")},
            id="zero_and_thirty",
        ),
        pytest.param(_number(1, 3), _number(2), {}, id="several_numbers"),
        pytest.param(_number(31), _number(2), {}, id="above_thirty"),
        pytest.param(_number(1), _number(1), {}, id="duplicate_numbers"),
        pytest.param(_number(1), [], {}, id="one_endpoint_unnamed"),
    ],
)
def test_number_names(
    tags_1: list[dict[str, Any]],
    tags_2: list[dict[str, Any]],
    expected: dict[int, ChildDeviceName],
) -> None:
    """Test Common Number tags."""
    node = create_node_from_fixture(NODE_FIXTURE, {"1/29/4": tags_1, "2/29/4": tags_2})
    assert get_child_device_names(node) == expected


@pytest.mark.parametrize(
    ("tags_1", "tags_2", "expected"),
    [
        pytest.param(
            _phase(AC_PHASE_1),
            _phase(AC_PHASE_2),
            {1: _phase_name("1"), 2: _phase_name("2")},
            id="phase_1_and_2",
        ),
        pytest.param(
            _phase(AC_PHASE_1),
            _phase(AC_PHASE_3),
            {1: _phase_name("1"), 2: _phase_name("3")},
            id="phase_1_and_3",
        ),
        pytest.param(
            _phase(AC_PHASE_1, AC_PHASE_2), _phase(AC_PHASE_3), {}, id="several_tags"
        ),
        pytest.param(_phase(AC_PHASE_1), _phase(AC_PHASE_1), {}, id="duplicate_phase"),
        # The DC tag doesn't number a sibling; the (single-phase or collective)
        # AC tag instead names it as the total of its phase siblings.
        pytest.param(_phase(DC), _phase(AC_PHASE_1), {}, id="dc_not_numbered"),
        pytest.param(_phase(DC), _phase(AC), {}, id="dc_and_total_not_numbered"),
        pytest.param(
            _phase(AC),
            _phase(AC_PHASE_1),
            {1: _total_name(), 2: _phase_name("1")},
            id="total_and_phase",
        ),
        pytest.param(_phase(AC), _phase(AC), {}, id="duplicate_total"),
        pytest.param(_phase(AC_PHASE_1), [], {}, id="one_endpoint_unnamed"),
    ],
)
def test_phase_names(
    tags_1: list[dict[str, Any]],
    tags_2: list[dict[str, Any]],
    expected: dict[int, ChildDeviceName],
) -> None:
    """Test Electrical Measurement AC phase tags."""
    node = create_node_from_fixture(NODE_FIXTURE, {"1/29/4": tags_1, "2/29/4": tags_2})
    assert get_child_device_names(node) == expected


@pytest.mark.parametrize(
    ("tags_1", "tags_2", "expected"),
    [
        pytest.param(
            [*_position(LEFT), *_number(1)],
            _number(2),
            {1: _channel("1"), 2: _channel("2")},
            id="position_on_one_endpoint",
        ),
        pytest.param(
            [*_position(LEFT), *_number(1)],
            [*_position(RIGHT), *_number(2)],
            {1: _key("position_left"), 2: _key("position_right")},
            id="position_on_both_endpoints",
        ),
    ],
)
def test_source_precedence(
    tags_1: list[dict[str, Any]],
    tags_2: list[dict[str, Any]],
    expected: dict[int, ChildDeviceName],
) -> None:
    """Test the first source naming every endpoint is used for the whole group.

    When only endpoint 1 has a position tag, the position source doesn't name
    the whole group, and the Common Number tags name both endpoints instead.
    """
    node = create_node_from_fixture(NODE_FIXTURE, {"1/29/4": tags_1, "2/29/4": tags_2})
    assert get_child_device_names(node) == expected


def test_position_tags_before_vendor_labels() -> None:
    """Test position tags win over vendor labels when both name the group."""
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            **TP_LINK_DUAL_OUTDOOR_PLUG,
            "1/29/4": _position(TOP),
            "2/29/4": _position(BOTTOM),
            "1/64/0": _fixed_label("Position", "1"),
            "2/64/0": _fixed_label("Position", "2"),
        },
    )
    assert get_child_device_names(node) == {
        1: _key("position_top"),
        2: _key("position_bottom"),
    }


@pytest.mark.parametrize(
    ("specification_version", "expected"),
    [
        pytest.param(
            0,
            {1: _key("position_top"), 2: _key("position_bottom")},
            id="unknown_version",
        ),
        pytest.param(
            0x01020000,
            {1: _key("position_top"), 2: _key("position_bottom")},
            id="matter_1_2",
        ),
        pytest.param(0x01030000, {1: _channel("1"), 2: _channel("2")}, id="matter_1_3"),
        pytest.param(
            0x01040200, {1: _channel("1"), 2: _channel("2")}, id="matter_1_4_2"
        ),
    ],
)
def test_vendor_labels_before_matter_1_3(
    specification_version: int, expected: dict[int, ChildDeviceName]
) -> None:
    """Test curated vendor labels are only used before Matter 1.3.

    Before 1.3 they win over Common Number tags; from 1.3 they are ignored.
    """
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            **TP_LINK_DUAL_OUTDOOR_PLUG,
            "0/40/21": specification_version,
            "1/29/4": _number(1),
            "2/29/4": _number(2),
            "1/64/0": _fixed_label("Position", "Top"),
            "2/64/0": _fixed_label("Position", "Bottom"),
        },
    )
    assert get_child_device_names(node) == expected


@pytest.mark.parametrize(
    ("specification_version", "expected"),
    [
        pytest.param(
            0x01020000,
            {1: _channel("1"), 2: _channel("2")},
            id="matter_1_2",
        ),
        pytest.param(0x01030000, {}, id="matter_1_3"),
    ],
)
def test_vendor_labels_ignored_without_tags_from_matter_1_3(
    specification_version: int, expected: dict[int, ChildDeviceName]
) -> None:
    """Test a Matter 1.3 device with only vendor labels doesn't split."""
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            **TP_LINK_DUAL_OUTDOOR_PLUG,
            "0/40/21": specification_version,
            "1/64/0": _fixed_label("Position", "1"),
            "2/64/0": _fixed_label("Position", "2"),
        },
    )
    assert get_child_device_names(node) == expected


def test_position_and_row_not_combined() -> None:
    """Test positions and rows are not combined to name a grid."""
    node = create_node_from_fixture(
        "tapo_smart_wi_fi_power_strip",
        {
            f"{endpoint_id}/29/4": [
                *_position(position),
                _tag(NAMESPACE_COMMON_POSITION, ROW, row),
            ]
            for endpoint_id, position, row in (
                (1, LEFT, "1"),
                (2, RIGHT, "1"),
                (3, LEFT, "2"),
                (4, RIGHT, "2"),
                (5, LEFT, "3"),
                (6, RIGHT, "3"),
            )
        },
    )
    assert get_child_device_names(node) == {}


@pytest.mark.parametrize(
    ("label_1", "label_2", "expected"),
    [
        pytest.param(
            " Kitchen ",
            "Hall",
            {1: ChildDeviceName(name="Kitchen"), 2: ChildDeviceName(name="Hall")},
            id="labels",
        ),
        pytest.param(None, None, {}, id="no_labels"),
    ],
)
def test_manufacturer_namespace_tags(
    label_1: str | None,
    label_2: str | None,
    expected: dict[int, ChildDeviceName],
) -> None:
    """Test tags from a manufacturer namespace.

    Their namespace id isn't matched against the standard namespaces, but their
    label is used as a literal name.
    """
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            "1/29/4": [_tag(NAMESPACE_COMMON_POSITION, TOP, label_1, 0xFFF1)],
            "2/29/4": [_tag(NAMESPACE_COMMON_POSITION, BOTTOM, label_2, 0xFFF1)],
        },
    )
    assert get_child_device_names(node) == expected


def test_standard_label_not_used_as_name() -> None:
    """Test the label of a standard namespace tag isn't used as a name."""
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            "1/29/4": [_tag(NAMESPACE_COMMON_NUMBER, 1, "Kitchen"), *_number(2)],
            "2/29/4": [_tag(NAMESPACE_COMMON_NUMBER, 3, "Hall"), *_number(4)],
        },
    )
    assert get_child_device_names(node) == {}


@pytest.mark.parametrize(
    ("value_1", "value_2", "expected"),
    [
        pytest.param("1", "2", {1: _channel("1"), 2: _channel("2")}, id="numbers"),
        pytest.param(
            "Top",
            " bottom ",
            {1: _key("position_top"), 2: _key("position_bottom")},
            id="position_words",
        ),
        pytest.param(
            "1",
            "top",
            {1: ChildDeviceName(name="1"), 2: ChildDeviceName(name="top")},
            id="mixed_number_and_word",
        ),
        pytest.param(
            "Garden",
            "Patio",
            {1: ChildDeviceName(name="Garden"), 2: ChildDeviceName(name="Patio")},
            id="literal",
        ),
        pytest.param(
            "1\x00\x00",
            "2\x00",
            {1: _channel("1"), 2: _channel("2")},
            id="null_padded_numbers",
        ),
        pytest.param("Garden", " ", {}, id="blank_label"),
        pytest.param("Garden", "garden", {}, id="duplicate_literal"),
    ],
)
def test_vendor_label_names(
    value_1: str, value_2: str, expected: dict[int, ChildDeviceName]
) -> None:
    """Test vendor FixedLabels are normalized for the whole group."""
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            **TP_LINK_DUAL_OUTDOOR_PLUG,
            "1/64/0": _fixed_label("Position", value_1),
            "2/64/0": _fixed_label("Position", value_2),
        },
    )
    assert get_child_device_names(node) == expected


def test_vendor_label_requires_listed_product() -> None:
    """Test FixedLabels are only used for products in the vendor labeling list."""
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            "1/64/0": _fixed_label("Position", "1"),
            "2/64/0": _fixed_label("Position", "2"),
        },
    )
    assert get_child_device_names(node) == {}


def test_vendor_label_falls_through_blank_label() -> None:
    """Test a blank value for one listed label name falls through to the next."""
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            # Inovelli VTM30 is listed with "label", "name" and "button".
            "0/40/2": 4961,
            "0/40/4": 16,
            "1/64/0": [{"0": "label", "1": " "}, {"0": "name", "1": "Fan"}],
            "2/64/0": [{"0": "label", "1": ""}, {"0": "name", "1": "Light"}],
        },
    )
    assert get_child_device_names(node) == {
        1: ChildDeviceName(name="Fan"),
        2: ChildDeviceName(name="Light"),
    }


def test_vendor_label_disabled_for_product() -> None:
    """Test no labels are used for a product listed without label names."""
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            # Inovelli VTM36 is listed with None.
            "0/40/2": 4961,
            "0/40/4": 4,
            "1/64/0": _fixed_label("label", "1"),
            "2/64/0": _fixed_label("label", "2"),
        },
    )
    assert get_child_device_names(node) == {}


def test_user_label_not_used() -> None:
    """Test UserLabels, which are writable over Matter, don't name child devices."""
    node = create_node_from_fixture(
        NODE_FIXTURE,
        {
            **TP_LINK_DUAL_OUTDOOR_PLUG,
            "1/65/0": _fixed_label("Position", "1"),
            "2/65/0": _fixed_label("Position", "2"),
        },
    )
    assert get_child_device_names(node) == {}


@pytest.mark.parametrize(
    ("tags_lights", "expected"),
    [
        pytest.param(
            [_number(1), _number(2), _number(3)],
            {},
            id="colliding_groups",
        ),
        pytest.param(
            [_number(4), _number(5), _number(6)],
            {e: _channel(str(e)) for e in range(1, 7)},
            id="distinct_groups",
        ),
        pytest.param(
            [_position(TOP), _position(MIDDLE), _position(BOTTOM)],
            {
                1: _channel("1"),
                2: _channel("2"),
                3: _channel("3"),
                4: _key("position_top"),
                5: _key("position_middle"),
                6: _key("position_bottom"),
            },
            id="different_sources",
        ),
    ],
)
def test_names_distinct_across_groups(
    tags_lights: list[list[dict[str, Any]]], expected: dict[int, ChildDeviceName]
) -> None:
    """Test groups whose names collide with another group's don't split."""
    node = create_node_from_fixture(
        "tapo_smart_wi_fi_power_strip",
        {
            "1/29/4": _number(1),
            "2/29/4": _number(2),
            "3/29/4": _number(3),
            **{
                f"{endpoint_id}/29/0": [{"0": OnOffLight.device_type, "1": 1}]
                for endpoint_id in (4, 5, 6)
            },
            **{
                f"{endpoint_id}/29/4": tags
                for endpoint_id, tags in zip((4, 5, 6), tags_lights, strict=True)
            },
        },
    )
    with patch(
        "homeassistant.components.matter.helpers.CHILD_DEVICE_TYPES",
        {OnOffPlugInUnit, OnOffLight},
    ):
        assert get_child_device_names(node) == expected


def _composed_part(
    endpoint_id: int, device_type: int, parts: list[int], tag: int | None = None
) -> dict[str, Any]:
    """Return the Descriptor cluster attributes of a brand new composed part.

    Unlike an existing fixture endpoint, a newly introduced one needs its full
    set of Descriptor attributes, not only the ones a test overrides.
    """
    attribute_list = [0, 1, 2, 3, 65528, 65529, 65531, 65532, 65533]
    attributes = {
        f"{endpoint_id}/29/0": [{"0": device_type, "1": 1}],
        f"{endpoint_id}/29/1": [29],
        f"{endpoint_id}/29/2": [],
        f"{endpoint_id}/29/3": parts,
        f"{endpoint_id}/29/65528": [],
        f"{endpoint_id}/29/65529": [],
        f"{endpoint_id}/29/65532": 0,
        f"{endpoint_id}/29/65533": 3,
    }
    if tag is not None:
        attributes[f"{endpoint_id}/29/4"] = _phase(tag)
        attribute_list = [0, 1, 2, 3, 4, 65528, 65529, 65531, 65532, 65533]
    attributes[f"{endpoint_id}/29/65531"] = attribute_list
    return attributes


def test_names_distinct_within_scope_only() -> None:
    """Test groups on different bridged devices can reuse the same names.

    Two identical multi-phase meters behind the same bridge, e.g. added one
    after the other, each resolve their phase sensors to the same "Phase 1" /
    "Phase 2" names, but on their own bridged device, so they don't collide.
    """
    node = create_node_from_fixture(
        "mock_composed_bridge",
        {
            "4/29/0": [{"0": 1296, "1": 1}],
            "4/29/4": _phase(AC_PHASE_1),
            "5/29/0": [{"0": 1296, "1": 1}],
            "5/29/4": _phase(AC_PHASE_2),
            **_composed_part(10, 19, [11, 12]),
            **_composed_part(11, 1296, [], AC_PHASE_1),
            **_composed_part(12, 1296, [], AC_PHASE_2),
        },
    )
    assert get_child_device_names(node) == {
        4: _phase_name("1"),
        5: _phase_name("2"),
        11: _phase_name("1"),
        12: _phase_name("2"),
    }


def _composed_meter(
    endpoint_id: int, part_ids: list[int], tags: list[list[dict[str, Any]]]
) -> dict[str, Any]:
    """Return a composed Electrical Sensor meter with tagged composed parts."""
    attributes = _composed_part(endpoint_id, 1296, part_ids)
    for part_id, part_tags in zip(part_ids, tags, strict=True):
        attributes |= _composed_part(part_id, 1296, [], AC)
        attributes[f"{part_id}/29/4"] = part_tags
    return attributes


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        pytest.param(
            {
                **_composed_meter(
                    10, [11, 12], [_phase(AC_PHASE_1), _phase(AC_PHASE_2)]
                ),
                **_composed_meter(
                    20, [21, 22], [_phase(AC_PHASE_1), _phase(AC_PHASE_2)]
                ),
            },
            {},
            id="two_composed_meters",
        ),
        pytest.param(
            {
                "1/29/4": _number(1),
                "2/29/4": _number(2),
                **_composed_meter(
                    10, [11, 12, 13], [_number(0), _number(1), _number(2)]
                ),
            },
            {1: _channel("1"), 2: _channel("2")},
            id="outlets_win_over_composed_meter",
        ),
    ],
)
def test_names_distinct_on_node_device(
    attributes: dict[str, Any], expected: dict[int, ChildDeviceName]
) -> None:
    """Test groups of composed parts collide on the node device they share.

    On a node that isn't a bridge, all child devices hang off the node device,
    also those of composed parts below different endpoints, so their names must
    be distinct across these groups too. A group of the node device's own
    endpoints keeps its names over a group of composed parts.
    """
    node = create_node_from_fixture(NODE_FIXTURE, attributes)

    assert get_child_device_names(node) == expected


def test_measuring_outlets_dont_link_to_phase_sensors() -> None:
    """Test a type filtered out by Power Topology doesn't link groups.

    The composed outlets 3 and 4 also advertise Electrical Sensor, but their
    Power Topology names another endpoint, so they don't split by that type.
    The phase sensors 5 and 6, visited after the outlets, mustn't join the
    outlet group through it, as the merged group couldn't be named.
    """
    outlet_attributes: dict[str, Any] = {}
    for endpoint_id, number in ((3, 1), (4, 2)):
        outlet_attributes |= {
            f"{endpoint_id}/29/0": [{"0": 266, "1": 1}, {"0": 1296, "1": 1}],
            f"{endpoint_id}/29/4": _number(number),
            f"{endpoint_id}/156/0": [5],
            f"{endpoint_id}/156/65532": 4,
        }
    node = create_node_from_fixture(
        "mock_composed_bridge",
        {
            "2/29/3": [3, 4, 5, 6],
            **outlet_attributes,
            "5/29/0": [{"0": 1296, "1": 1}],
            "5/29/4": _phase(AC_PHASE_1),
            **_composed_part(6, 1296, [], AC_PHASE_2),
        },
    )

    assert get_child_device_names(node) == {
        3: _channel("1"),
        4: _channel("2"),
        5: _phase_name("1"),
        6: _phase_name("2"),
    }


def test_child_device_names_cached_until_invalidated() -> None:
    """Test the names of a node are cached until they are invalidated."""
    node = create_node_from_fixture(
        TAPO_STRIP_FIXTURE, TAPO_STRIP_NUMBER_TAG_ATTRIBUTES
    )
    names = get_child_device_names(node)
    assert names == {e: _channel(str(e)) for e in range(1, 7)}

    node.update_attribute("1/29/4", [])

    assert get_child_device_names(node) is names

    invalidate_child_device_names(node)

    assert get_child_device_names(node) == {}


def test_electrical_sensor_siblings_dont_split_on_their_own() -> None:
    """Test ordinary Electrical Sensor siblings never split by their own tags.

    An Electrical Sensor measuring one output of a multi-socket device is
    placed on that output's child device through Power Topology (see
    `get_child_device_owner`), never by grouping as an ordinary node-device
    sibling, even when it carries its own distinguishing tags.
    """
    node = create_node_from_fixture(
        "tapo_smart_wi_fi_power_strip",
        {f"{endpoint_id}/29/4": _number(endpoint_id) for endpoint_id in range(7, 13)},
    )
    assert get_child_device_names(node) == {}


def test_electrical_sensor_siblings_dont_compete_with_their_outlets() -> None:
    """Test Electrical Sensor siblings tagged like their outlets don't collide.

    Before, an Electrical Sensor measuring a socket was itself a splittable
    ordinary sibling, so tagging it with the same number as its socket made
    both groups resolve to the same names and collide, and neither split.
    """
    node = create_node_from_fixture(
        "tapo_smart_wi_fi_power_strip",
        {
            **TAPO_STRIP_NUMBER_TAG_ATTRIBUTES,
            **{
                f"{endpoint_id}/29/4": _number(endpoint_id - 6)
                for endpoint_id in range(7, 13)
            },
        },
    )
    assert get_child_device_names(node) == {
        endpoint_id: _channel(str(endpoint_id)) for endpoint_id in range(1, 7)
    }


def test_literal_name_collides_with_translated_name() -> None:
    """Test a literal name compares equal to the translated name it reads as."""
    assert ChildDeviceName(name="TOP").comparison_key == _key("position_top")
    assert ChildDeviceName(name="2").comparison_key == _channel("2")
    assert ChildDeviceName(name="Garden").comparison_key == ChildDeviceName(
        name="garden"
    )


@pytest.mark.parametrize("mfg_code", [None, NullValue])
def test_null_manufacturer_code_is_standard(mfg_code: Any) -> None:
    """Test both None and NullValue manufacturer codes mark a standard tag."""
    endpoints = []
    for endpoint_id, position in ((1, TOP), (2, BOTTOM)):
        endpoint = MagicMock(endpoint_id=endpoint_id)
        endpoint.get_attribute_value.side_effect = lambda _, attribute, pos=position: (
            [
                clusters.Globals.Structs.semtag(
                    mfgCode=mfg_code,
                    namespaceID=NAMESPACE_COMMON_POSITION,
                    tag=pos,
                    label=None,
                )
            ]
            if attribute is clusters.Descriptor.Attributes.TagList
            else None
        )
        endpoints.append(endpoint)

    assert resolve_group_names(endpoints) == {
        1: _key("position_top"),
        2: _key("position_bottom"),
    }
