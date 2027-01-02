"""Test KNX entity suggestions generated from functional block semantics."""

from dataclasses import dataclass
from typing import Annotated, Any
from unittest.mock import patch

import probatio
import pytest

from homeassistant.components.knx.project import STORAGE_KEY as KNX_PROJECT_STORAGE_KEY
from homeassistant.components.knx.storage.dpa import (
    FB343,
    FB344,
    FB345,
    FB417,
    FB418,
    FB802,
    FB803,
    FB804,
    FB1002,
    FB1014,
    FB1021,
    FB1101,
    FB1102,
    FB1103,
    FB1104,
    FB1105,
    FB1110,
    functional_block,
)
from homeassistant.components.knx.storage.entity_store_schema import (
    KNX_SCHEMA_FOR_PLATFORM,
    REGISTRY_SCHEMA_FOR_PLATFORM,
)
from homeassistant.components.knx.storage.entity_suggestions.functional_blocks import (
    GroupSelectOptionRef,
    _build_platform_suggestion,
    _collect_dpa_index,
    _functional_block_platforms,
)
from homeassistant.components.knx.storage.knx_selector import GroupAddressConfig, ga
from homeassistant.const import Platform

from . import KnxEntityGenerator, KnxSuggestionGetter
from .conftest import KNXTestKit

DPT_SWITCH = {"main": 1, "sub": 1}
DPT_PERCENT = {"main": 5, "sub": 1}
DPT_COLOR_TEMP_ABS = {"main": 7, "sub": 600}
DPT_COLOR_RGB = {"main": 232, "sub": 600}
DPT_COLOR_RGBW = {"main": 251, "sub": 600}
DPT_FAN_STAGE = {"main": 5, "sub": 10}
DPT_TEMPERATURE = {"main": 9, "sub": 1}
DPT_HVAC_MODE = {"main": 20, "sub": 102}
DPT_HEAT_COOL = {"main": 1, "sub": 100}
DPT_ACTIVE_ENERGY = {"main": 13, "sub": 10}
DPT_POWER = {"main": 14, "sub": 56}


def _channel(
    name: str, fbs: list[str] | None, com_object_ids: list[str]
) -> dict[str, Any]:
    return {
        "identifier": name,
        "name": name,
        "communication_object_ids": com_object_ids,
        "functional_blocks": fbs,
    }


def _com_object(dpas: list[str] | None, ga_links: list[str]) -> dict[str, Any]:
    return {"dpas": dpas, "group_address_links": ga_links}


def _group_address(address: str, dpt: dict[str, int] | None) -> dict[str, Any]:
    return {"name": f"GA {address}", "address": address, "description": "", "dpt": dpt}


TEST_PROJECT_INFO = {
    "xknxproject_version": "3.9.0",
    "group_address_style": "ThreeLevel",
}

TEST_PROJECT: dict[str, Any] = {
    "info": TEST_PROJECT_INFO,
    "group_addresses": {
        "1/0/1": _group_address("1/0/1", DPT_SWITCH),
        "1/0/2": _group_address("1/0/2", DPT_SWITCH),
        "1/0/3": _group_address("1/0/3", DPT_SWITCH),
        "1/0/4": _group_address("1/0/4", DPT_SWITCH),
        "1/0/5": _group_address("1/0/5", DPT_PERCENT),  # wrong DPT for a switch GA
        "2/0/1": _group_address("2/0/1", DPT_SWITCH),
        "2/0/2": _group_address("2/0/2", DPT_SWITCH),
        "2/0/3": _group_address("2/0/3", DPT_PERCENT),
        "2/0/4": _group_address("2/0/4", DPT_PERCENT),
        "2/0/5": _group_address("2/0/5", DPT_PERCENT),
        "2/0/6": _group_address("2/0/6", DPT_PERCENT),
        "2/0/7": _group_address("2/0/7", DPT_SWITCH),
        "5/0/1": _group_address("5/0/1", DPT_SWITCH),
        "5/0/2": _group_address("5/0/2", DPT_SWITCH),
        "5/0/3": _group_address("5/0/3", DPT_PERCENT),
        "5/0/4": _group_address("5/0/4", DPT_PERCENT),
        "5/0/5": _group_address("5/0/5", DPT_COLOR_TEMP_ABS),
        "5/0/6": _group_address("5/0/6", DPT_COLOR_TEMP_ABS),
        "6/0/1": _group_address("6/0/1", DPT_SWITCH),
        "6/0/2": _group_address("6/0/2", DPT_SWITCH),
        "6/0/3": _group_address("6/0/3", DPT_COLOR_RGB),
        "6/0/4": _group_address("6/0/4", DPT_COLOR_RGB),
        "6/0/5": _group_address("6/0/5", DPT_COLOR_RGBW),
        "6/1/1": _group_address("6/1/1", DPT_PERCENT),
        "6/1/2": _group_address("6/1/2", DPT_PERCENT),
        "6/1/3": _group_address("6/1/3", DPT_PERCENT),
        "6/1/4": _group_address("6/1/4", DPT_PERCENT),
        "6/1/5": _group_address("6/1/5", DPT_PERCENT),
        "6/1/6": _group_address("6/1/6", DPT_PERCENT),
        "7/0/1": _group_address("7/0/1", DPT_SWITCH),
        "7/0/2": _group_address("7/0/2", DPT_SWITCH),
        "7/0/3": _group_address("7/0/3", None),
        "7/1/1": _group_address("7/1/1", DPT_SWITCH),
        "7/1/2": _group_address("7/1/2", DPT_SWITCH),
        "7/1/3": _group_address("7/1/3", DPT_SWITCH),
        "7/2/1": _group_address("7/2/1", DPT_PERCENT),
        "7/2/2": _group_address("7/2/2", DPT_PERCENT),
        "7/2/3": _group_address("7/2/3", DPT_SWITCH),
        "7/2/4": _group_address("7/2/4", DPT_FAN_STAGE),
        "7/4/1": _group_address("7/4/1", DPT_TEMPERATURE),
        "7/4/2": _group_address("7/4/2", DPT_TEMPERATURE),
        "7/4/3": _group_address("7/4/3", DPT_PERCENT),
        "7/4/4": _group_address("7/4/4", None),
        "7/4/5": _group_address("7/4/5", {"main": 255, "sub": 1}),
        "7/5/1": _group_address("7/5/1", DPT_PERCENT),
        "7/5/2": _group_address("7/5/2", DPT_PERCENT),
        "7/7/1": _group_address("7/7/1", DPT_TEMPERATURE),
        "7/7/2": _group_address("7/7/2", DPT_TEMPERATURE),
        "7/7/3": _group_address("7/7/3", DPT_TEMPERATURE),
        "7/7/4": _group_address("7/7/4", DPT_HVAC_MODE),
        "7/7/5": _group_address("7/7/5", DPT_HVAC_MODE),
        "7/7/6": _group_address("7/7/6", DPT_PERCENT),
        "7/7/7": _group_address("7/7/7", {"main": 9, "sub": 2}),
        "7/7/8": _group_address("7/7/8", DPT_HEAT_COOL),
        "7/7/9": _group_address("7/7/9", DPT_PERCENT),
        "7/7/10": _group_address("7/7/10", DPT_PERCENT),
        "7/6/1": _group_address("7/6/1", DPT_ACTIVE_ENERGY),
        "7/6/2": _group_address("7/6/2", DPT_POWER),
    },
    "devices": {
        "1.1.1": {
            "name": "Schaltaktor",
            "channels": {
                # channel ids are only unique within a device - colliding on purpose
                "CH-1": _channel(
                    "Ausgang 1", ["417"], ["co-1", "co-2", "co-4", "co-missing"]
                ),
                "CH-2": _channel("Ausgang 2", ["417"], ["co-3"]),
                "CH-3": _channel("Unsupported FB", ["999"], []),
                "CH-4": _channel("No semantics", None, ["co-1"]),
            },
        },
        "1.1.2": {
            "name": "Jalousieaktor",
            "channels": {
                "CH-1": _channel(
                    "Jalousie 1",
                    ["800"],
                    ["co-10", "co-11", "co-12", "co-13", "co-14", "co-15", "co-16"],
                ),
            },
        },
        "1.1.3": {
            "name": "Schaltaktor 2",
            "channels": {
                # same channel name as 1.1.1 CH-1 - names get device name prefixed
                "CH-1": _channel("Ausgang 1", ["417"], ["co-20"]),
                # write GA has non-matching DPT - no valid suggestion
                "CH-2": _channel("Wrong DPT", ["417"], ["co-21"]),
            },
        },
        "1.2.1": {
            "name": "TW Aktor",
            "channels": {
                "CH-1": _channel(
                    "Tunable White",
                    ["427"],
                    ["co-50", "co-51", "co-52", "co-53", "co-54", "co-55"],
                ),
            },
        },
        "1.2.2": {
            "name": "RGB Aktor",
            "channels": {
                # com objects for combined AND individual colour addresses
                "CH-1": _channel(
                    "RGB",
                    ["423"],
                    [
                        "co-60",
                        "co-61",
                        "co-62",
                        "co-63",
                        "co-70",
                        "co-71",
                        "co-72",
                        "co-73",
                        "co-74",
                        "co-75",
                    ],
                ),
            },
        },
        "1.3.1": {
            "name": "Binäreingang",
            "channels": {
                "CH-1": _channel("Eingang 1", ["1014"], ["co-100", "co-101"]),
            },
        },
        "1.3.2": {
            "name": "Binärausgang",
            "channels": {
                "CH-1": _channel(
                    "Digitalausgang", ["1018"], ["co-110", "co-111", "co-112"]
                ),
            },
        },
        "1.3.3": {
            "name": "Lüftungsaktor",
            "channels": {
                "CH-1": _channel(
                    "Lüfter", ["372"], ["co-120", "co-121", "co-122", "co-123"]
                ),
            },
        },
        "1.3.5": {
            "name": "Temperatursensor",
            "channels": {
                "CH-1": _channel("Raumtemperatur", ["321"], ["co-140"]),
            },
        },
        "1.3.6": {
            "name": "Analogaktor",
            "channels": {
                "CH-1": _channel("Analogausgang", ["1019"], ["co-150", "co-151"]),
            },
        },
        "1.3.8": {
            "name": "Raumtemperaturregler",
            "channels": {
                "CH-1": _channel(
                    "Regler",
                    ["321", "398", "399"],
                    [
                        "co-170",
                        "co-171",
                        "co-172",
                        "co-173",
                        "co-174",
                        "co-175",
                        "co-176",
                        "co-177",
                        "co-178",
                        "co-179",
                    ],
                ),
            },
        },
        "1.3.7": {
            "name": "Energiezähler",
            "channels": {
                "CH-1": _channel("Stromzähler", ["1104"], ["co-160", "co-161"]),
            },
        },
    },
    "locations": {
        "P-1": {
            "type": "Room",
            "identifier": "P-1",
            "name": "Room",
            "devices": ["1.1.2"],
            "spaces": {},
        }
    },
    "communication_objects": {
        "co-1": _com_object(["417.52"], ["1/0/1", "1/0/2"]),
        "co-2": _com_object(["417.51"], ["1/0/3"]),
        "co-3": _com_object(["417.52"], ["1/0/4"]),
        "co-4": _com_object(["417.69"], ["1/0/4"]),  # no config key for this DPA
        "co-10": _com_object(["800.81"], ["2/0/1"]),
        "co-11": _com_object(["800.82"], ["2/0/2"]),
        "co-12": _com_object(["800.71"], ["2/0/3"]),
        "co-13": _com_object(["800.85"], ["2/0/4"]),
        "co-14": _com_object(["800.72"], ["2/0/5"]),
        "co-15": _com_object(["800.56"], ["2/0/6"]),
        "co-16": _com_object(["800.75", "800.51"], ["2/0/7"]),
        "co-20": _com_object(["417.52"], ["1/0/1"]),
        "co-21": _com_object(["417.52"], ["1/0/5"]),
        "co-50": _com_object(["427.62"], ["5/0/1"]),
        "co-51": _com_object(["427.51"], ["5/0/2"]),
        "co-52": _com_object(["427.70"], ["5/0/3"]),
        "co-53": _com_object(["427.52"], ["5/0/4"]),
        "co-54": _com_object(["427.81"], ["5/0/5"]),
        "co-55": _com_object(["427.75"], ["5/0/6"]),
        "co-60": _com_object(["423.51"], ["6/0/1"]),
        "co-61": _com_object(["423.80"], ["6/0/2"]),
        "co-62": _com_object(["423.52"], ["6/0/3"]),
        "co-63": _com_object(["423.81"], ["6/0/4"]),
        "co-70": _com_object(["423.58"], ["6/1/1"]),
        "co-71": _com_object(["423.83"], ["6/1/2"]),
        "co-72": _com_object(["423.61"], ["6/1/3"]),
        "co-73": _com_object(["423.84"], ["6/1/4"]),
        "co-74": _com_object(["423.64"], ["6/1/5"]),
        "co-75": _com_object(["423.85"], ["6/1/6"]),
        "co-100": _com_object(["1014.51"], ["7/0/1", "7/0/2"]),
        "co-101": _com_object(["1014.52"], ["7/0/3"]),  # no config key for this DPA
        "co-110": _com_object(["1018.51"], ["7/1/1"]),
        "co-111": _com_object(["1018.52"], ["7/1/2"]),
        "co-112": _com_object(["1018.54"], ["7/1/3"]),  # no config key for this DPA
        "co-120": _com_object(["372.51"], ["7/2/1"]),
        "co-121": _com_object(["372.55"], ["7/2/2"]),
        "co-122": _com_object(["372.54"], ["7/2/3"]),  # no config key for this DPA
        "co-123": _com_object(["372.56"], ["7/2/4"]),  # no config key for this DPA
        "co-140": _com_object(["321.51"], ["7/4/1", "7/4/3", "7/4/2"]),
        "co-150": _com_object(["1019.51"], ["7/5/1"]),
        "co-151": _com_object(["1019.52"], ["7/5/2"]),
        "co-170": _com_object(["321.51"], ["7/7/1"]),
        "co-171": _com_object(["398.56"], ["7/7/2"]),
        "co-172": _com_object(["399.101"], ["7/7/3"]),
        "co-173": _com_object(["398.53"], ["7/7/4"]),
        "co-174": _com_object(["399.100"], ["7/7/5"]),
        "co-175": _com_object(["399.102"], ["7/7/6"]),
        "co-176": _com_object(["398.57"], ["7/7/7"]),  # no config key for this DPA
        "co-177": _com_object(["399.109"], ["7/7/8"]),
        "co-178": _com_object(["399.74"], ["7/7/9"]),
        "co-179": _com_object(["399.112"], ["7/7/10"]),
        "co-160": _com_object(["1104.147"], ["7/6/2"]),  # no config key for this DPA
        "co-161": _com_object(["1104.101"], ["7/6/1"]),
    },
}


def _test_channel(device: str, channel: str) -> dict[str, Any]:
    return TEST_PROJECT["devices"][device]["channels"][channel]


def test_collect_dpa_index() -> None:
    """Test DPA index generation from entity store schemas."""
    # every platform schema shall be indexable - raises on duplicate annotations
    for platform in KNX_SCHEMA_FOR_PLATFORM:
        _collect_dpa_index(platform)

    light_index = _collect_dpa_index(Platform.LIGHT)
    target = light_index["417.52"]
    assert target.path == ("ga_switch",)
    assert target.slot == "write"
    assert target.group_select is None

    target = light_index["418.51"]
    assert target.path == ("ga_switch",)
    assert target.slot == "state"

    # group select options are tracked with their option index
    target = light_index["423.52"]
    assert target.path == ("color", "ga_color")
    assert target.slot == "write"
    assert target.group_select == GroupSelectOptionRef(("color",), 0)

    target = light_index["423.84"]
    assert target.path == ("color", "ga_green_brightness")
    assert target.slot == "state"
    assert target.group_select == GroupSelectOptionRef(("color",), 1)

    assert "999.99" not in light_index


@dataclass(kw_only=True, slots=True)
class _DuplicateDpaConfig:
    """Schema annotating one DPA on two keys."""

    ga_first: Annotated[
        GroupAddressConfig | None, ga(dpa_write=[FB417.SWITCH_ON_OFF])
    ] = None
    ga_second: Annotated[
        GroupAddressConfig | None,
        ga(dpa_write=[FB418.SWITCH_ON_OFF, FB417.SWITCH_ON_OFF]),
    ] = None


def test_collect_dpa_index_duplicate_annotation() -> None:
    """Test that a DPA annotated on multiple keys of one schema is rejected."""
    with (
        patch.dict(
            KNX_SCHEMA_FOR_PLATFORM,
            {Platform.LIGHT: probatio.DataclassSchema(_DuplicateDpaConfig)},
        ),
        pytest.raises(ValueError, match="417.52"),
    ):
        _collect_dpa_index.__wrapped__(Platform.LIGHT)


def test_functional_block_platforms() -> None:
    """Test the functional block to platform map derived from schema annotations."""
    assert _functional_block_platforms() == {
        "343": [Platform.BINARY_SENSOR],
        "344": [Platform.BINARY_SENSOR],
        "345": [Platform.BINARY_SENSOR],
        "372": [Platform.FAN],
        # light is the default for FB 417
        "417": [Platform.LIGHT, Platform.LOCK, Platform.SWITCH],
        "418": [Platform.LIGHT],
        "422": [Platform.LIGHT],
        "423": [Platform.LIGHT],
        "427": [Platform.LIGHT],
        "800": [Platform.COVER],
        "802": [Platform.BINARY_SENSOR],
        "803": [Platform.BINARY_SENSOR],
        "804": [Platform.BINARY_SENSOR],
        "1002": [Platform.BINARY_SENSOR],
        "1014": [Platform.BINARY_SENSOR],
        "1021": [Platform.BINARY_SENSOR],
        # switch is the default here
        "1018": [Platform.SWITCH, Platform.LOCK],
        "180": [Platform.SENSOR],
        "187": [Platform.SENSOR],
        "320": [Platform.SENSOR],
        "321": [Platform.CLIMATE, Platform.SENSOR],
        "322": [Platform.SENSOR],
        "323": [Platform.SENSOR],
        "324": [Platform.SENSOR],
        "325": [Platform.SENSOR],
        "326": [Platform.SENSOR],
        "327": [Platform.SENSOR],
        "328": [Platform.SENSOR],
        "329": [Platform.SENSOR],
        "330": [Platform.SENSOR],
        "331": [Platform.SENSOR],
        "332": [Platform.SENSOR],
        "333": [Platform.SENSOR],
        "336": [Platform.SENSOR],
        "337": [Platform.CLIMATE, Platform.SENSOR],
        "338": [Platform.SENSOR],
        "339": [Platform.SENSOR],
        "348": [Platform.SENSOR],
        "398": [Platform.CLIMATE],
        "399": [Platform.CLIMATE],
        "409": [Platform.SENSOR],
        "410": [Platform.SENSOR],
        "1013": [Platform.SENSOR],
        "1015": [Platform.SENSOR],
        "1016": [Platform.SENSOR],
        "1019": [Platform.NUMBER],
        "1101": [Platform.SENSOR],
        "1102": [Platform.SENSOR],
        "1103": [Platform.SENSOR],
        "1104": [Platform.SENSOR],
        "1105": [Platform.SENSOR],
        "1110": [Platform.SENSOR],
    }


@pytest.mark.parametrize("platform", [Platform.LIGHT, Platform.SWITCH])
def test_switch_and_light_suggestion(platform: Platform) -> None:
    """Test FB 417 suggestions with state, passive and unmatched DPAs."""
    channel = _test_channel("1.1.1", "CH-1")
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, platform)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "ga_switch": {"write": "1/0/1", "state": "1/0/3", "passive": ["1/0/2"]}
    }
    # missing com objects are skipped; DPAs without config key are reported
    assert suggestion["unmatched"] == ["417.69"]
    # group addresses carry their project name
    assert suggestion["matched_group_addresses"] == [
        {"address": "1/0/1", "name": "GA 1/0/1"},
        {"address": "1/0/2", "name": "GA 1/0/2"},
        {"address": "1/0/3", "name": "GA 1/0/3"},
    ]


def test_cover_suggestion() -> None:
    """Test FB 800 suggestion."""
    channel = _test_channel("1.1.2", "CH-1")
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.COVER)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "ga_up_down": {"write": "2/0/1"},
        "ga_step": {"write": "2/0/2"},
        "ga_position_set": {"write": "2/0/3"},
        "ga_position_state": {"state": "2/0/4"},
        "ga_angle": {"write": "2/0/5", "state": "2/0/6"},
    }
    assert suggestion["unmatched"] == ["800.51", "800.75"]


def test_invalid_dpt_dropped() -> None:
    """Test that a write GA with non-matching DPT yields no suggestion."""
    channel = _test_channel("1.1.3", "CH-2")
    assert _build_platform_suggestion(TEST_PROJECT, channel, Platform.SWITCH) is None


def test_tunable_white_suggestion() -> None:
    """Test FB 427 suggestion with `dpt` derived from the group address."""
    channel = _test_channel("1.2.1", "CH-1")
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.LIGHT)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "ga_switch": {"write": "5/0/1", "state": "5/0/2"},
        "ga_brightness": {"write": "5/0/3", "state": "5/0/4"},
        "ga_color_temp": {"write": "5/0/5", "state": "5/0/6", "dpt": "7.600"},
    }


def test_combined_color_preferred() -> None:
    """Test that the first matched group select option wins."""
    channel = _test_channel("1.2.2", "CH-1")
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.LIGHT)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "ga_switch": {"write": "6/0/1", "state": "6/0/2"},
        "color": {"ga_color": {"write": "6/0/3", "state": "6/0/4", "dpt": "232.600"}},
    }
    # individual colour DPAs were dropped in favor of the combined option
    assert suggestion["unmatched"] == [
        "423.58",
        "423.61",
        "423.64",
        "423.83",
        "423.84",
        "423.85",
    ]
    assert "6/1/1" not in [
        ga["address"] for ga in suggestion["matched_group_addresses"]
    ]


def _with_com_objects(**com_objects: dict[str, Any]) -> dict[str, Any]:
    """Return the test project extended by additional com objects."""
    return {
        **TEST_PROJECT,
        "communication_objects": TEST_PROJECT["communication_objects"] | com_objects,
    }


def test_passive_address_with_other_dpt_dropped() -> None:
    """Test passive addresses are checked against the DPT of their key."""
    project = _with_com_objects(
        # 1/0/5 is DPT 5.001 - not a valid switch address
        **{"co-90": _com_object(["417.52"], ["1/0/1", "1/0/5", "1/0/2"])},
        # 5/0/3 is DPT 5.001 - a valid colour temperature DPT, but not the one
        # of the key, which is set from the first address (7.600)
        **{"co-91": _com_object(["427.81"], ["5/0/5", "5/0/3"])},
    )
    suggestion = _build_platform_suggestion(
        project, _channel("Mixed", ["417"], ["co-90"]), Platform.SWITCH
    )
    assert suggestion is not None
    assert suggestion["knx"] == {"ga_switch": {"write": "1/0/1", "passive": ["1/0/2"]}}
    assert "1/0/5" not in [
        ga["address"] for ga in suggestion["matched_group_addresses"]
    ]

    suggestion = _build_platform_suggestion(
        project, _channel("TW", ["427"], ["co-50", "co-91"]), Platform.LIGHT
    )
    assert suggestion is not None
    assert suggestion["knx"]["ga_color_temp"] == {"write": "5/0/5", "dpt": "7.600"}


@pytest.mark.parametrize(
    "com_object_ids",
    [["co-60", "co-62", "co-92"], ["co-60", "co-92", "co-62"]],
    ids=["write_first", "state_first"],
)
def test_conflicting_dpt_dropped(com_object_ids: list[str]) -> None:
    """Test a state address resolving to another DPT than the write address is dropped."""
    project = _with_com_objects(
        # RGBW state for an RGB write address - both valid colour DPTs on their own
        **{"co-92": _com_object(["423.82"], ["6/0/5"])},
    )
    channel = _channel("RGB", ["423"], com_object_ids)
    suggestion = _build_platform_suggestion(project, channel, Platform.LIGHT)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "ga_switch": {"write": "6/0/1"},
        "color": {"ga_color": {"write": "6/0/3", "dpt": "232.600"}},
    }
    assert suggestion["unmatched"] == ["423.82"]


def test_incomplete_preferred_color_option_skipped() -> None:
    """Test an incomplete preferred option doesn't hide a complete one."""
    # combined colour only provides a state address - not enough for `ga_color`
    channel = _channel(
        "RGB",
        ["423"],
        [
            "co-60",
            "co-61",
            "co-63",
            "co-70",
            "co-71",
            "co-72",
            "co-73",
            "co-74",
            "co-75",
        ],
    )
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.LIGHT)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "ga_switch": {"write": "6/0/1", "state": "6/0/2"},
        "color": {
            "ga_red_brightness": {"write": "6/1/1", "state": "6/1/2"},
            "ga_green_brightness": {"write": "6/1/3", "state": "6/1/4"},
            "ga_blue_brightness": {"write": "6/1/5", "state": "6/1/6"},
        },
    }
    assert suggestion["unmatched"] == ["423.81"]


def test_individual_color_without_combined() -> None:
    """Test individual colour addresses are used when no combined com objects exist."""
    channel = _channel(
        "RGB einzeln",
        ["423"],
        ["co-60", "co-61", "co-70", "co-71", "co-72", "co-73", "co-74", "co-75"],
    )
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.LIGHT)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "ga_switch": {"write": "6/0/1", "state": "6/0/2"},
        "color": {
            "ga_red_brightness": {"write": "6/1/1", "state": "6/1/2"},
            "ga_green_brightness": {"write": "6/1/3", "state": "6/1/4"},
            "ga_blue_brightness": {"write": "6/1/5", "state": "6/1/6"},
        },
    }


def test_incomplete_config_dropped() -> None:
    """Test that a config failing the platform schema yields no suggestion."""
    # individual colour addresses without the required blue channel
    channel = _channel("RGB unvollständig", ["423"], ["co-60", "co-70", "co-72"])
    assert _build_platform_suggestion(TEST_PROJECT, channel, Platform.LIGHT) is None


def test_binary_sensor_suggestion() -> None:
    """Test FB 1014 suggestion of a state only platform."""
    channel = _test_channel("1.3.1", "CH-1")
    suggestion = _build_platform_suggestion(
        TEST_PROJECT, channel, Platform.BINARY_SENSOR
    )
    assert suggestion is not None
    assert suggestion["knx"] == {"ga_sensor": {"state": "7/0/1", "passive": ["7/0/2"]}}
    assert suggestion["unmatched"] == ["1014.52"]
    assert suggestion["matched_group_addresses"] == [
        {"address": "7/0/1", "name": "GA 7/0/1"},
        {"address": "7/0/2", "name": "GA 7/0/2"},
    ]


@pytest.mark.parametrize(
    "dpa",
    [
        FB343.WINDOW_STATUS,
        FB344.DEW_POINT_STATUS,
        FB345.PRESENCE_STATUS,
        FB802.WIND_ALARM,
        FB803.RAIN_ALARM,
        FB804.FROST_ALARM,
        FB1002.IN_ALARM,
        FB1014.DIGITAL_INPUT_VALUE,
        FB1021.LOCK,
    ],
)
def test_binary_sensor_functional_blocks(dpa: str) -> None:
    """Test the status DPAs of binary sensor functional blocks."""
    project = _with_com_objects(**{"co-90": _com_object([dpa], ["7/0/1"])})
    channel = _channel("Sensor", [functional_block(dpa)], ["co-90"])
    suggestion = _build_platform_suggestion(project, channel, Platform.BINARY_SENSOR)
    assert suggestion is not None
    assert suggestion["knx"] == {"ga_sensor": {"state": "7/0/1"}}
    assert suggestion["unmatched"] == []


@pytest.mark.parametrize(
    ("dpa", "dpt_sub", "registry"),
    [
        # more specific than the "opening" the entity derives from DPT 1.019
        pytest.param(FB343.WINDOW_STATUS, 19, {"device_class": "window"}, id="window"),
        pytest.param(
            FB345.PRESENCE_STATUS, 1, {"device_class": "occupancy"}, id="presence"
        ),
        # the entity derives "occupancy" from DPT 1.018 by itself
        pytest.param(FB345.PRESENCE_STATUS, 18, {}, id="presence_by_dpt"),
        pytest.param(FB803.RAIN_ALARM, 5, {"device_class": "moisture"}, id="rain"),
        pytest.param(FB804.FROST_ALARM, 5, {"device_class": "cold"}, id="frost"),
        pytest.param(FB802.WIND_ALARM, 5, {}, id="wind"),
        pytest.param(FB1014.DIGITAL_INPUT_VALUE, 1, {}, id="digital_input"),
    ],
)
def test_binary_sensor_suggested_device_class(
    dpa: str, dpt_sub: int, registry: dict[str, str]
) -> None:
    """Test the device class a datapoint tells beyond the DPT is suggested."""
    project = {
        **_with_com_objects(**{"co-90": _com_object([dpa], ["7/0/9"])}),
        "group_addresses": TEST_PROJECT["group_addresses"]
        | {"7/0/9": _group_address("7/0/9", {"main": 1, "sub": dpt_sub})},
    }
    channel = _channel("Sensor", [functional_block(dpa)], ["co-90"])
    suggestion = _build_platform_suggestion(project, channel, Platform.BINARY_SENSOR)
    assert suggestion is not None
    assert suggestion["registry"] == registry
    assert REGISTRY_SCHEMA_FOR_PLATFORM[Platform.BINARY_SENSOR](registry) == registry


def test_binary_sensor_invalid_dpt_dropped() -> None:
    """Test that a state GA with non-matching DPT yields no suggestion."""
    # 1/0/5 is DPT 5.001 - not a valid binary sensor address
    project = _with_com_objects(**{"co-90": _com_object(["345.51"], ["1/0/5"])})
    channel = _channel("Präsenz", ["345"], ["co-90"])
    assert _build_platform_suggestion(project, channel, Platform.BINARY_SENSOR) is None


def test_digital_output_suggestion() -> None:
    """Test FB 1018 suggestion."""
    channel = _test_channel("1.3.2", "CH-1")
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.SWITCH)
    assert suggestion is not None
    assert suggestion["knx"] == {"ga_switch": {"write": "7/1/1", "state": "7/1/2"}}
    assert suggestion["registry"] == {}
    assert suggestion["unmatched"] == ["1018.54"]
    # FB 1018 is not representable as light
    assert _build_platform_suggestion(TEST_PROJECT, channel, Platform.LIGHT) is None


def test_fan_suggestion() -> None:
    """Test FB 372 suggestion using the percentage speed option."""
    channel = _test_channel("1.3.3", "CH-1")
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.FAN)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "speed": {"ga_speed": {"write": "7/2/1", "state": "7/2/2"}}
    }
    assert suggestion["unmatched"] == ["372.54", "372.56"]


def test_fan_without_write_address_dropped() -> None:
    """Test that a fan without a speed write address yields no suggestion."""
    channel = _channel("Lüfter Status", ["372"], ["co-121", "co-123"])
    assert _build_platform_suggestion(TEST_PROJECT, channel, Platform.FAN) is None


def test_fan_invalid_dpt_dropped() -> None:
    """Test that a speed GA with non-matching DPT yields no suggestion."""
    # 7/2/4 is DPT 5.010 - not valid for the percentage speed address
    project = _with_com_objects(**{"co-90": _com_object(["372.51"], ["7/2/4"])})
    channel = _channel("Lüfter Stufen", ["372"], ["co-90"])
    assert _build_platform_suggestion(project, channel, Platform.FAN) is None


def test_sensor_suggestion() -> None:
    """Test FB 321 suggestion setting the DPT of a dpt-class selector."""
    channel = _test_channel("1.3.5", "CH-1")
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.SENSOR)
    assert suggestion is not None
    # passive addresses are decoded with the DPT of the state address
    assert suggestion["knx"] == {
        "ga_sensor": {"state": "7/4/1", "dpt": "9.001", "passive": ["7/4/2"]}
    }
    assert suggestion["unmatched"] == []
    assert suggestion["matched_group_addresses"] == [
        {"address": "7/4/1", "name": "GA 7/4/1"},
        {"address": "7/4/2", "name": "GA 7/4/2"},
    ]


@pytest.mark.parametrize(
    "group_address",
    [
        "7/4/4",  # no DPT set in the project
        "7/4/5",  # DPT 255.001 is not supported
        "1/0/1",  # DPT 1.001 is not a numeric or string DPT
    ],
)
def test_sensor_unsupported_dpt_dropped(group_address: str) -> None:
    """Test that a dpt-class selector requires a supported DPT of its classes."""
    project = _with_com_objects(**{"co-90": _com_object(["321.51"], [group_address])})
    channel = _channel("Temperatursensor", ["321"], ["co-90"])
    assert _build_platform_suggestion(project, channel, Platform.SENSOR) is None


def test_number_suggestion() -> None:
    """Test FB 1019 suggestion."""
    channel = _test_channel("1.3.6", "CH-1")
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.NUMBER)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "ga_sensor": {"write": "7/5/1", "state": "7/5/2", "dpt": "5.001"}
    }
    assert suggestion["unmatched"] == []


def test_number_state_with_other_dpt_dropped() -> None:
    """Test that a state address is dropped if its DPT differs from the write address."""
    # 7/4/1 is DPT 9.001 - numeric, but not the DPT of the write address
    project = _with_com_objects(**{"co-90": _com_object(["1019.52"], ["7/4/1"])})
    channel = _channel("Analogausgang", ["1019"], ["co-90", "co-150"])
    suggestion = _build_platform_suggestion(project, channel, Platform.NUMBER)
    assert suggestion is not None
    assert suggestion["knx"] == {"ga_sensor": {"write": "7/5/1", "dpt": "5.001"}}
    assert suggestion["unmatched"] == ["1019.52"]


def test_number_non_numeric_dpt_dropped() -> None:
    """Test that a write address with a non-numeric DPT yields no suggestion."""
    # 1/0/1 is DPT 1.001
    project = _with_com_objects(**{"co-90": _com_object(["1019.51"], ["1/0/1"])})
    channel = _channel("Analogausgang", ["1019"], ["co-90"])
    assert _build_platform_suggestion(project, channel, Platform.NUMBER) is None


def test_climate_suggestion() -> None:
    """Test climate suggestion of a channel combining FB 321, 398 and 399."""
    channel = _test_channel("1.3.8", "CH-1")
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.CLIMATE)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "ga_temperature_current": {"state": "7/7/1"},
        "target_temperature": {
            "ga_temperature_target": {"write": "7/7/2", "state": "7/7/3"}
        },
        "ga_operation_mode": {"write": "7/7/4", "state": "7/7/5"},
        "ga_valve": {"state": "7/7/6"},
        "ga_heat_cool": {"state": "7/7/8"},
        "ga_fan_speed": {"write": "7/7/9", "state": "7/7/10", "dpt": "5.001"},
    }
    assert suggestion["unmatched"] == ["398.57"]


def test_climate_controller_temperature_input() -> None:
    """Test the room temperature input of a controller as current temperature."""
    project = _with_com_objects(**{"co-90": _com_object(["399.56"], ["7/7/1"])})
    # no room temperature sensor functional block in the channel
    channel = _channel("Regler", ["398", "399"], ["co-90", "co-171"])
    suggestion = _build_platform_suggestion(project, channel, Platform.CLIMATE)
    assert suggestion is not None
    assert suggestion["knx"] == {
        "ga_temperature_current": {"state": "7/7/1"},
        "target_temperature": {"ga_temperature_target": {"write": "7/7/2"}},
    }
    assert suggestion["unmatched"] == []


def test_climate_fan_step_and_change_over() -> None:
    """Test fan speed in steps and a writable heat/cool address."""
    project = _with_com_objects(
        # 7/2/4 is DPT 5.010 - 7/7/10 is DPT 5.001, not the DPT of the write address
        **{"co-90": _com_object(["399.75"], ["7/2/4"])},
        **{"co-91": _com_object(["399.64"], ["7/7/8"])},
    )
    channel = _channel(
        "Regler",
        ["321", "398", "399"],
        ["co-170", "co-171", "co-179", "co-90", "co-91"],
    )
    suggestion = _build_platform_suggestion(project, channel, Platform.CLIMATE)
    assert suggestion is not None
    assert suggestion["knx"]["ga_fan_speed"] == {"write": "7/2/4", "dpt": "5.010"}
    assert suggestion["knx"]["ga_heat_cool"] == {"write": "7/7/8"}
    assert suggestion["unmatched"] == ["399.112"]


@pytest.mark.parametrize(
    "com_object_ids",
    [
        # no current temperature
        ["co-171", "co-172", "co-173"],
        # no address to set the target temperature
        ["co-170", "co-172", "co-173"],
    ],
)
def test_incomplete_climate_dropped(com_object_ids: list[str]) -> None:
    """Test that a climate entity requires current and settable target temperature."""
    channel = _channel("Regler", ["321", "398", "399"], com_object_ids)
    assert _build_platform_suggestion(TEST_PROJECT, channel, Platform.CLIMATE) is None


def test_meter_suggestion() -> None:
    """Test FB 1104 suggestion of the consumption value."""
    channel = _test_channel("1.3.7", "CH-1")
    suggestion = _build_platform_suggestion(TEST_PROJECT, channel, Platform.SENSOR)
    assert suggestion is not None
    assert suggestion["knx"] == {"ga_sensor": {"state": "7/6/1", "dpt": "13.010"}}
    # one sensor per channel - other values of a meter are not suggested
    assert suggestion["unmatched"] == ["1104.147"]


@pytest.mark.parametrize(
    "dpa",
    [
        FB1101.CURRENT_ENERGY_CONSUMPTION,
        FB1102.CURRENT_ENERGY_CONSUMPTION,
        FB1103.CURRENT_VOLUME_CONSUMPTION,
        FB1104.CURRENT_ENERGY_CONSUMPTION,
        FB1105.CURRENT_VOLUME_CONSUMPTION,
        FB1110.CURRENT_ENERGY_CONSUMPTION,
    ],
)
def test_meter_functional_blocks(dpa: str) -> None:
    """Test the consumption DPAs of metering functional blocks."""
    project = _with_com_objects(**{"co-90": _com_object([dpa], ["7/6/1"])})
    channel = _channel("Zähler", [functional_block(dpa)], ["co-90"])
    suggestion = _build_platform_suggestion(project, channel, Platform.SENSOR)
    assert suggestion is not None
    assert suggestion["knx"] == {"ga_sensor": {"state": "7/6/1", "dpt": "13.010"}}


async def test_ws_get_entity_suggestions(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
    hass_storage: dict[str, Any],
) -> None:
    """Test the knx/get_entity_suggestions command."""
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {"version": 1, "data": TEST_PROJECT}
    await knx.setup_integration()
    result = await get_entity_suggestions()

    assert result["providers"]["fb"] == {
        "state": "ok",
        "functional_blocks_found": [
            "1014",
            "1018",
            "1019",
            "1104",
            "321",
            "372",
            "398",
            "399",
            "417",
            "423",
            "427",
            "800",
            "999",
        ],
    }
    suggestions = {suggestion["id"]: suggestion for suggestion in result["suggestions"]}
    assert sorted(suggestions) == [
        "fb_1.1.1_CH-1",
        "fb_1.1.1_CH-2",
        "fb_1.1.2_CH-1",
        "fb_1.1.3_CH-1",
        "fb_1.2.1_CH-1",
        "fb_1.2.2_CH-1",
        "fb_1.3.1_CH-1",
        "fb_1.3.2_CH-1",
        "fb_1.3.3_CH-1",
        "fb_1.3.5_CH-1",
        "fb_1.3.6_CH-1",
        "fb_1.3.7_CH-1",
        "fb_1.3.8_CH-1",
    ]

    switch_actuator = suggestions["fb_1.1.1_CH-1"]
    assert switch_actuator["source"] == "fb"
    assert switch_actuator["group_id"] == "1.1.1"
    assert switch_actuator["group_name"] == "Schaltaktor"
    # a device no space lists
    assert switch_actuator["space_id"] is None
    assert suggestions["fb_1.1.2_CH-1"]["space_id"] == "P-1"
    assert switch_actuator["metadata"] == {"functional_blocks": ["417"]}
    assert switch_actuator["secondary_info"] == "Ausgang 1"
    # light is the default for FB 417
    assert switch_actuator["platform_options"] == ["light", "lock", "switch"]
    assert (
        switch_actuator["suggestions"]["light"]["knx"]["ga_switch"]["write"] == "1/0/1"
    )
    assert switch_actuator["existing_entity_ids"] == []

    # ambiguous channel names get the device name prefixed
    assert switch_actuator["suggested_name"] == "Schaltaktor Ausgang 1"
    assert suggestions["fb_1.1.3_CH-1"]["suggested_name"] == ("Schaltaktor 2 Ausgang 1")
    assert suggestions["fb_1.1.1_CH-2"]["suggested_name"] == "Ausgang 2"

    assert suggestions["fb_1.1.2_CH-1"]["platform_options"] == ["cover"]
    assert suggestions["fb_1.3.1_CH-1"]["platform_options"] == ["binary_sensor"]
    assert suggestions["fb_1.3.2_CH-1"]["platform_options"] == ["switch", "lock"]
    assert suggestions["fb_1.3.3_CH-1"]["platform_options"] == ["fan"]
    assert suggestions["fb_1.3.6_CH-1"]["platform_options"] == ["number"]
    # a room temperature sensor is only suggested as climate with a controller
    assert suggestions["fb_1.3.5_CH-1"]["platform_options"] == ["sensor"]
    assert suggestions["fb_1.3.8_CH-1"]["platform_options"] == ["climate", "sensor"]
    assert suggestions["fb_1.3.5_CH-1"]["suggestions"]["sensor"]["knx"] == {
        "ga_sensor": {"state": "7/4/1", "dpt": "9.001", "passive": ["7/4/2"]}
    }


async def test_ws_get_entity_suggestions_duplicates(
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
    get_entity_suggestions: KnxSuggestionGetter,
    hass_storage: dict[str, Any],
) -> None:
    """Test that entities using suggested group addresses are reported."""
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {"version": 1, "data": TEST_PROJECT}
    await knx.setup_integration()
    entity = await create_ui_entity(Platform.SWITCH, {"ga_switch": {"write": "1/0/4"}})

    result = await get_entity_suggestions()
    suggestions = {suggestion["id"]: suggestion for suggestion in result["suggestions"]}
    assert suggestions["fb_1.1.1_CH-2"]["existing_entity_ids"] == [entity.entity_id]
    assert suggestions["fb_1.1.2_CH-1"]["existing_entity_ids"] == []


async def test_ws_get_entity_suggestions_no_project(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
) -> None:
    """Test suggestions without project data."""
    await knx.setup_integration()
    result = await get_entity_suggestions()
    assert result["suggestions"] == []
    assert result["providers"]["fb"] == {"state": "no_project"}


async def test_ws_get_entity_suggestions_outdated_parser(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
    hass_storage: dict[str, Any],
) -> None:
    """Test suggestions for a project imported with an old parser version."""
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {
        "version": 1,
        "data": {
            **TEST_PROJECT,
            "info": {**TEST_PROJECT_INFO, "xknxproject_version": "3.8.0"},
        },
    }
    await knx.setup_integration()
    result = await get_entity_suggestions()
    assert result["suggestions"] == []
    assert result["providers"]["fb"] == {
        "state": "outdated_parser",
        "parser_version": "3.8.0",
    }


async def test_ws_get_entity_suggestions_no_semantics(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
    hass_storage: dict[str, Any],
) -> None:
    """Test suggestions for a project without semantics information."""
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {
        "version": 1,
        "data": {
            "info": TEST_PROJECT_INFO,
            "group_addresses": {},
            "devices": {
                "1.1.1": {
                    "name": "Aktor",
                    "channels": {"CH-1": _channel("Ausgang", None, [])},
                }
            },
            "communication_objects": {},
        },
    }
    await knx.setup_integration()
    result = await get_entity_suggestions()
    assert result["suggestions"] == []
    assert result["providers"]["fb"] == {"state": "no_semantics"}
